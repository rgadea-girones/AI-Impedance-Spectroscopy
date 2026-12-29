"""
Calibración Experimental de Priors DRT y Generador Sintético (.npz) — Proyecto CIAICO
=====================================================================================
Módulo autocontenido integrado en `AI-Impedance-Spectroscopy` que implementa el
Procedimiento 3 completo desde la aplicación de escritorio:

  1) Lectura de barridos experimentales (`.hdf`/`.h5` de Miopatía o Zenodo, y carpetas CSV 4P)
     con reconstrucción polar segura (`Z_mod`/`Z_Fase`) y filtro de causalidad `Lin-KK`.
  2) Selección uniforme de regularización `lambda` por GCV (Generalized Cross-Validation)
     e inversión DRT convexa (Tikhonov L2 + NNLS) para extraer biomarcadores físicos
     (`R_inf`, `dR_beta`, `f_c_beta`, `alpha_eq`, `dR_alpha_lf`) por clase.
  3) Recalibración del JSON de priors biofísicos (Descongelaciones `C0/C1/C2` o `YAKE`
     5 grados / 2 clases).
  4) Generación rápida vectorizada de datasets sintéticos DRT a través del modelo discreto
     Tustin @ 125 MSPS de `AFE_ver06` + *autoshunt* + contactos 4P asimétricos + ruido 14b,
     guardando ficheros `.npz` listos para entrenar `BiSweep-GRU`, `ResConv1D-LiteRT` y `RBF-SVM`.
"""

from __future__ import annotations

import copy
import json
import math
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd
from scipy.optimize import lsq_linear

from edge_ai_core import DEFAULT_FREQS_GRID, lin_kk_rms_pct, parse_state_map


# ==============================================================================
# 1. Plantillas base de Priors Biofisicos DRT (v0, 4P / AFE_ver06)
# ==============================================================================
_COMMON_DRT_CFG = {
    "drt_grid": {
        "f_tau_min_hz": 50.0,
        "f_tau_max_hz": 2000000.0,
        "n_tau_nodes": 96,
    },
    "hil_16poles": {
        "n_poles": 16,
        "f_pole_min_hz": 120.0,
        "f_pole_max_hz": 1200000.0,
        "fs_hz": 125000000.0,
        "coeff_bits": 18,
        "acc_bits": 40,
        "adc_dac_bits": 14,
    },
    "afe_ver06": {
        "r_in_tia_ohm": 50.0,
        "r_sw_on_ohm": 7.5,
        "c_u8_off_f": 1.3e-11,
        "c_in_ina_f": 3.0e-12,
        "c_tz_total_f": 9.35e-11,
        "r_rc_ohm": 49.9,
        "c_rc_f": 1.5e-10,
        "f_p_ad844_hz": 60000000.0,
        "f_p_ina_gd_hz": 11000000.0,
        "equiv_rel_noise_std": 0.0015,
    },
    "contacts_4p": {
        "r_force_log10_min": 2.7,
        "r_force_log10_max": 4.3,
        "r_sense_log10_min": 3.0,
        "r_sense_log10_max": 4.7,
        "asymmetry_min": 0.85,
        "asymmetry_max": 1.15,
    },
}

BASE_PRIORS_C0_C1_C2: dict[str, Any] = {
    "metadata": {
        "schema_version": "1.1",
        "task_name": "c0_c1_c2",
        "status": "provisional_literature_prior_v0",
        "description": "Priors biofísicos DRT base (v0) para descongelaciones C0, C1 y C2 en atún congelado.",
    },
    **copy.deepcopy(_COMMON_DRT_CFG),
    "classes": {
        "C0": {
            "class_id": 0,
            "label": "C0 (0 descongelaciones - membranas intactas)",
            "R_inf_ohm": {"mean": 1350.0, "std": 95.0, "min": 1050.0, "max": 1700.0},
            "beta1_cole": {
                "dR_ohm": {"mean": 7600.0, "std": 650.0, "min": 5600.0, "max": 9800.0},
                "f_c_hz": {"mean": 24000.0, "std": 3200.0, "min": 14000.0, "max": 36000.0},
                "alpha": {"mean": 0.82, "std": 0.035, "min": 0.72, "max": 0.92},
            },
            "beta2_gauss": {
                "dR_ohm": {"mean": 950.0, "std": 180.0, "min": 400.0, "max": 1500.0},
                "f_c_hz": {"mean": 145000.0, "std": 22000.0, "min": 80000.0, "max": 240000.0},
                "sigma_ln": {"mean": 0.45, "std": 0.06, "min": 0.28, "max": 0.70},
            },
            "alpha_lf_gauss": {
                "dR_ohm": {"mean": 1550.0, "std": 260.0, "min": 800.0, "max": 2400.0},
                "f_c_hz": {"mean": 260.0, "std": 45.0, "min": 140.0, "max": 450.0},
                "sigma_ln": {"mean": 0.55, "std": 0.07, "min": 0.35, "max": 0.85},
            },
        },
        "C1": {
            "class_id": 1,
            "label": "C1 (1 descongelación - rotura parcial y recristalización)",
            "R_inf_ohm": {"mean": 1280.0, "std": 95.0, "min": 980.0, "max": 1620.0},
            "beta1_cole": {
                "dR_ohm": {"mean": 4650.0, "std": 550.0, "min": 3100.0, "max": 6400.0},
                "f_c_hz": {"mean": 39000.0, "std": 5200.0, "min": 24000.0, "max": 58000.0},
                "alpha": {"mean": 0.69, "std": 0.045, "min": 0.56, "max": 0.82},
            },
            "beta2_gauss": {
                "dR_ohm": {"mean": 1250.0, "std": 220.0, "min": 600.0, "max": 2000.0},
                "f_c_hz": {"mean": 185000.0, "std": 28000.0, "min": 100000.0, "max": 300000.0},
                "sigma_ln": {"mean": 0.56, "std": 0.07, "min": 0.35, "max": 0.82},
            },
            "alpha_lf_gauss": {
                "dR_ohm": {"mean": 1420.0, "std": 250.0, "min": 700.0, "max": 2200.0},
                "f_c_hz": {"mean": 250.0, "std": 45.0, "min": 130.0, "max": 440.0},
                "sigma_ln": {"mean": 0.58, "std": 0.07, "min": 0.35, "max": 0.88},
            },
        },
        "C2": {
            "class_id": 2,
            "label": "C2 (2 descongelaciones - colapso severo de membranas)",
            "R_inf_ohm": {"mean": 1210.0, "std": 95.0, "min": 920.0, "max": 1550.0},
            "beta1_cole": {
                "dR_ohm": {"mean": 2550.0, "std": 420.0, "min": 1400.0, "max": 3900.0},
                "f_c_hz": {"mean": 62000.0, "std": 8500.0, "min": 38000.0, "max": 95000.0},
                "alpha": {"mean": 0.56, "std": 0.050, "min": 0.42, "max": 0.70},
            },
            "beta2_gauss": {
                "dR_ohm": {"mean": 1050.0, "std": 210.0, "min": 450.0, "max": 1750.0},
                "f_c_hz": {"mean": 230000.0, "std": 36000.0, "min": 120000.0, "max": 380000.0},
                "sigma_ln": {"mean": 0.68, "std": 0.08, "min": 0.42, "max": 0.95},
            },
            "alpha_lf_gauss": {
                "dR_ohm": {"mean": 1300.0, "std": 240.0, "min": 650.0, "max": 2100.0},
                "f_c_hz": {"mean": 240.0, "std": 45.0, "min": 120.0, "max": 420.0},
                "sigma_ln": {"mean": 0.62, "std": 0.08, "min": 0.38, "max": 0.92},
            },
        },
    },
}

BASE_PRIORS_YAKE_5N: dict[str, Any] = {
    "metadata": {
        "schema_version": "1.1",
        "task_name": "yake_5niveles",
        "ordinal_order": ["A", "B+", "B", "B-", "C"],
        "recommended_loss_mode": "coral",
        "status": "provisional_template_yake_v0",
        "description": "Priors biofísicos DRT base (v0) para clasificación ordinal YAKE (A, B+, B, B-, C).",
    },
    **copy.deepcopy(_COMMON_DRT_CFG),
    "classes": {
        "A": {
            "class_id": 0,
            "label": "A (Óptimo sashimi - sin YAKE)",
            "R_inf_ohm": {"mean": 1380.0, "std": 90.0, "min": 1080.0, "max": 1720.0},
            "beta1_cole": {
                "dR_ohm": {"mean": 7800.0, "std": 620.0, "min": 5800.0, "max": 9900.0},
                "f_c_hz": {"mean": 23000.0, "std": 2800.0, "min": 14000.0, "max": 34000.0},
                "alpha": {"mean": 0.83, "std": 0.030, "min": 0.74, "max": 0.92},
            },
            "beta2_gauss": {
                "dR_ohm": {"mean": 920.0, "std": 160.0, "min": 400.0, "max": 1450.0},
                "f_c_hz": {"mean": 140000.0, "std": 20000.0, "min": 80000.0, "max": 230000.0},
                "sigma_ln": {"mean": 0.44, "std": 0.055, "min": 0.28, "max": 0.68},
            },
            "alpha_lf_gauss": {
                "dR_ohm": {"mean": 1580.0, "std": 240.0, "min": 850.0, "max": 2450.0},
                "f_c_hz": {"mean": 260.0, "std": 42.0, "min": 140.0, "max": 440.0},
                "sigma_ln": {"mean": 0.54, "std": 0.065, "min": 0.35, "max": 0.82},
            },
        },
        "B+": {
            "class_id": 1,
            "label": "B+ (YAKE incipiente / muy leve)",
            "R_inf_ohm": {"mean": 1310.0, "std": 90.0, "min": 1020.0, "max": 1650.0},
            "beta1_cole": {
                "dR_ohm": {"mean": 6100.0, "std": 580.0, "min": 4300.0, "max": 8100.0},
                "f_c_hz": {"mean": 31000.0, "std": 3900.0, "min": 19000.0, "max": 46000.0},
                "alpha": {"mean": 0.76, "std": 0.035, "min": 0.65, "max": 0.87},
            },
            "beta2_gauss": {
                "dR_ohm": {"mean": 1080.0, "std": 185.0, "min": 480.0, "max": 1700.0},
                "f_c_hz": {"mean": 162000.0, "std": 23000.0, "min": 90000.0, "max": 265000.0},
                "sigma_ln": {"mean": 0.50, "std": 0.060, "min": 0.32, "max": 0.75},
            },
            "alpha_lf_gauss": {
                "dR_ohm": {"mean": 1490.0, "std": 240.0, "min": 780.0, "max": 2300.0},
                "f_c_hz": {"mean": 255.0, "std": 42.0, "min": 135.0, "max": 430.0},
                "sigma_ln": {"mean": 0.56, "std": 0.068, "min": 0.35, "max": 0.85},
            },
        },
        "B": {
            "class_id": 2,
            "label": "B (YAKE moderado)",
            "R_inf_ohm": {"mean": 1240.0, "std": 90.0, "min": 960.0, "max": 1580.0},
            "beta1_cole": {
                "dR_ohm": {"mean": 4500.0, "std": 520.0, "min": 2950.0, "max": 6300.0},
                "f_c_hz": {"mean": 42000.0, "std": 5400.0, "min": 26000.0, "max": 62000.0},
                "alpha": {"mean": 0.68, "std": 0.042, "min": 0.56, "max": 0.80},
            },
            "beta2_gauss": {
                "dR_ohm": {"mean": 1220.0, "std": 210.0, "min": 560.0, "max": 1950.0},
                "f_c_hz": {"mean": 188000.0, "std": 28000.0, "min": 100000.0, "max": 305000.0},
                "sigma_ln": {"mean": 0.57, "std": 0.068, "min": 0.36, "max": 0.84},
            },
            "alpha_lf_gauss": {
                "dR_ohm": {"mean": 1400.0, "std": 235.0, "min": 720.0, "max": 2200.0},
                "f_c_hz": {"mean": 248.0, "std": 43.0, "min": 130.0, "max": 425.0},
                "sigma_ln": {"mean": 0.59, "std": 0.072, "min": 0.36, "max": 0.88},
            },
        },
        "B-": {
            "class_id": 3,
            "label": "B- (YAKE marcado)",
            "R_inf_ohm": {"mean": 1170.0, "std": 90.0, "min": 900.0, "max": 1500.0},
            "beta1_cole": {
                "dR_ohm": {"mean": 3100.0, "std": 440.0, "min": 1800.0, "max": 4600.0},
                "f_c_hz": {"mean": 56000.0, "std": 7400.0, "min": 35000.0, "max": 84000.0},
                "alpha": {"mean": 0.60, "std": 0.046, "min": 0.46, "max": 0.74},
            },
            "beta2_gauss": {
                "dR_ohm": {"mean": 1120.0, "std": 205.0, "min": 480.0, "max": 1820.0},
                "f_c_hz": {"mean": 215000.0, "std": 33000.0, "min": 115000.0, "max": 350000.0},
                "sigma_ln": {"mean": 0.64, "std": 0.075, "min": 0.40, "max": 0.90},
            },
            "alpha_lf_gauss": {
                "dR_ohm": {"mean": 1310.0, "std": 230.0, "min": 650.0, "max": 2100.0},
                "f_c_hz": {"mean": 240.0, "std": 44.0, "min": 125.0, "max": 415.0},
                "sigma_ln": {"mean": 0.61, "std": 0.075, "min": 0.38, "max": 0.90},
            },
        },
        "C": {
            "class_id": 4,
            "label": "C (YAKE severo / atún quemado)",
            "R_inf_ohm": {"mean": 1100.0, "std": 90.0, "min": 840.0, "max": 1420.0},
            "beta1_cole": {
                "dR_ohm": {"mean": 1950.0, "std": 360.0, "min": 950.0, "max": 3150.0},
                "f_c_hz": {"mean": 74000.0, "std": 10000.0, "min": 45000.0, "max": 112000.0},
                "alpha": {"mean": 0.52, "std": 0.050, "min": 0.38, "max": 0.66},
            },
            "beta2_gauss": {
                "dR_ohm": {"mean": 950.0, "std": 195.0, "min": 380.0, "max": 1600.0},
                "f_c_hz": {"mean": 245000.0, "std": 38000.0, "min": 130000.0, "max": 400000.0},
                "sigma_ln": {"mean": 0.70, "std": 0.080, "min": 0.44, "max": 0.96},
            },
            "alpha_lf_gauss": {
                "dR_ohm": {"mean": 1220.0, "std": 225.0, "min": 580.0, "max": 1980.0},
                "f_c_hz": {"mean": 232.0, "std": 45.0, "min": 120.0, "max": 405.0},
                "sigma_ln": {"mean": 0.64, "std": 0.080, "min": 0.40, "max": 0.94},
            },
        },
    },
}


def get_base_priors_for_experiment(exp_slug: str) -> dict[str, Any]:
    if exp_slug in ("yake_5niveles", "yake_2clases"):
        return copy.deepcopy(BASE_PRIORS_YAKE_5N)
    return copy.deepcopy(BASE_PRIORS_C0_C1_C2)


def build_dynamic_priors_template(class_names: list[str], task_name: str = "personalizado") -> dict[str, Any]:
    """Construye automáticamente un JSON esqueleto de priors DRT para cualquier lista de clases nuevas."""
    classes_dict: dict[str, Any] = {}
    for cid, cname in enumerate(class_names):
        classes_dict[str(cname)] = {
            "class_id": int(cid),
            "label": str(cname),
            "R_inf_ohm": {"mean": 1200.0, "std": 150.0, "min": 50.0, "max": 10000.0},
            "beta1_cole": {
                "dR_ohm": {"mean": 4500.0, "std": 800.0, "min": 50.0, "max": 50000.0},
                "f_c_hz": {"mean": 35000.0, "std": 8000.0, "min": 2000.0, "max": 400000.0},
                "alpha": {"mean": 0.70, "std": 0.08, "min": 0.35, "max": 0.95},
            },
            "beta2_gauss": {
                "dR_ohm": {"mean": 800.0, "std": 200.0, "min": 10.0, "max": 15000.0},
                "f_c_hz": {"mean": 180000.0, "std": 35000.0, "min": 80000.0, "max": 400000.0},
                "sigma_ln": {"mean": 0.55, "std": 0.08, "min": 0.25, "max": 0.95},
            },
            "alpha_lf_gauss": {
                "dR_ohm": {"mean": 1200.0, "std": 300.0, "min": 10.0, "max": 15000.0},
                "f_c_hz": {"mean": 250.0, "std": 60.0, "min": 60.0, "max": 1200.0},
                "sigma_ln": {"mean": 0.58, "std": 0.08, "min": 0.25, "max": 0.95},
            },
        }
    return {
        "metadata": {
            "schema_version": "1.1",
            "task_name": str(task_name),
            "ordinal_order": [str(c) for c in class_names],
            "status": "auto_template_custom",
            "description": f"Esquema DRT generado automáticamente para clases personalizadas: {', '.join(class_names)}.",
        },
        **copy.deepcopy(_COMMON_DRT_CFG),
        "classes": classes_dict,
    }


# ==============================================================================
# 2. Motor matematico DRT (Fuoss-Kirkwood, GCV, Tikhonov NNLS, AFE_ver06)
# ==============================================================================
def build_tau_grid(f_min_hz: float, f_max_hz: float, n_nodes: int) -> tuple[np.ndarray, np.ndarray, float]:
    tau_min = 1.0 / (2.0 * np.pi * f_max_hz)
    tau_max = 1.0 / (2.0 * np.pi * f_min_hz)
    ln_tau = np.linspace(np.log(tau_min), np.log(tau_max), n_nodes, dtype=np.float64)
    return np.exp(ln_tau), ln_tau, float(ln_tau[1] - ln_tau[0])


def fuoss_kirkwood_drt(ln_tau: np.ndarray, dR_ohm: np.ndarray, f_c_hz: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    ln_tau_arr = np.asarray(ln_tau, dtype=np.float64)
    dR = np.asarray(dR_ohm, dtype=np.float64)
    f_c = np.asarray(f_c_hz, dtype=np.float64)
    a = np.clip(np.asarray(alpha, dtype=np.float64), 0.15, 0.995)
    ln_tau0 = np.log(1.0 / (2.0 * np.pi * f_c))
    diff = ln_tau_arr[None, :] - ln_tau0[:, None]
    a_b, dR_b = a[:, None], dR[:, None]
    sin_term = np.sin((1.0 - a_b) * np.pi)
    cos_term = np.cos((1.0 - a_b) * np.pi)
    denom = np.maximum(np.cosh(np.clip(a_b * diff, -40.0, 40.0)) - cos_term, 1e-12)
    return (dR_b / (2.0 * np.pi)) * (sin_term / denom)


def gaussian_logtau_drt(ln_tau: np.ndarray, d_ln_tau: float, dR_ohm: np.ndarray, f_c_hz: np.ndarray, sigma_ln: np.ndarray) -> np.ndarray:
    ln_tau_arr = np.asarray(ln_tau, dtype=np.float64)
    dR = np.asarray(dR_ohm, dtype=np.float64)
    f_c = np.asarray(f_c_hz, dtype=np.float64)
    sig = np.maximum(np.asarray(sigma_ln, dtype=np.float64), 0.05)
    ln_tau0 = np.log(1.0 / (2.0 * np.pi * f_c))
    raw = np.exp(-0.5 * ((ln_tau_arr[None, :] - ln_tau0[:, None]) / sig[:, None]) ** 2)
    area = np.maximum(np.sum(raw, axis=1, keepdims=True) * d_ln_tau, 1e-12)
    return raw * (dR[:, None] / area)


def _sample_trunc_normal(rng: np.random.Generator, spec: dict[str, float], n: int) -> np.ndarray:
    return np.clip(rng.normal(spec["mean"], spec["std"], size=n), spec["min"], spec["max"])


def _build_drt_design_matrices(freqs_hz: np.ndarray, tau: np.ndarray, d_ln_tau: float):
    w = 2.0 * np.pi * freqs_hz
    wt = np.outer(w, tau)
    K_re = (1.0 / (1.0 + wt ** 2)) * d_ln_tau
    K_im = (-wt / (1.0 + wt ** 2)) * d_ln_tau
    A_re = np.hstack([np.ones((len(freqs_hz), 1)), K_re])
    A_im = np.hstack([np.zeros((len(freqs_hz), 1)), K_im])
    A_full = np.vstack([A_re, A_im])
    M = len(tau)
    L2 = np.zeros((M - 2, M + 1), dtype=np.float64)
    for i in range(M - 2):
        L2[i, i + 1] = 1.0
        L2[i, i + 2] = -2.0
        L2[i, i + 3] = 1.0
    return A_full, K_re, K_im, L2


def select_lambda_gcv(freqs_hz: np.ndarray, Z_meas: np.ndarray, tau: np.ndarray, d_ln_tau: float) -> float:
    lam_grid = np.logspace(-3, 0, 19)
    A_full, _, _, L2 = _build_drt_design_matrices(freqs_hz, tau, d_ln_tau)
    y_vec = np.concatenate([Z_meas.real, Z_meas.imag])
    w_row = np.concatenate([1.0 / np.maximum(np.abs(Z_meas), 1.0)] * 2)
    Aw = A_full * w_row[:, None]
    yw = y_vec * w_row
    scale_L = float(np.linalg.norm(Aw, ord="fro") / max(np.linalg.norm(L2, ord="fro"), 1e-12))
    Lw = scale_L * L2
    n_obs = Aw.shape[0]
    AtA, LtL, Aty = Aw.T @ Aw, Lw.T @ Lw, Aw.T @ yw
    eye = 1e-12 * np.eye(AtA.shape[0])
    scores = np.zeros(len(lam_grid), dtype=np.float64)
    for idx, lam in enumerate(lam_grid):
        M_inv = np.linalg.inv(AtA + lam * LtL + eye)
        resid = yw - Aw @ (M_inv @ Aty)
        tr_H = float(np.trace(Aw @ M_inv @ Aw.T))
        denom = max((1.0 - tr_H / n_obs) ** 2, 1e-12)
        scores[idx] = float(np.mean(resid ** 2)) / denom
    return float(lam_grid[int(np.argmin(scores))])


def invert_drt_tikhonov_nnls(
    freqs_hz: np.ndarray, Z_meas: np.ndarray, tau: np.ndarray, d_ln_tau: float, lam: float = 0.05
) -> dict[str, Any]:
    A_full, K_re, K_im, L2 = _build_drt_design_matrices(freqs_hz, tau, d_ln_tau)
    y_vec = np.concatenate([Z_meas.real, Z_meas.imag])
    w_row = np.concatenate([1.0 / np.maximum(np.abs(Z_meas), 1.0)] * 2)
    Aw = A_full * w_row[:, None]
    yw = y_vec * w_row
    scale_L = float(np.linalg.norm(Aw, ord="fro") / max(np.linalg.norm(L2, ord="fro"), 1e-12))
    A_reg = np.vstack([Aw, math.sqrt(lam) * scale_L * L2])
    y_reg = np.concatenate([yw, np.zeros(L2.shape[0])])
    res = lsq_linear(A_reg, y_reg, bounds=(0.0, np.inf))
    R_inf_hat = float(res.x[0])
    gamma_hat = res.x[1:]
    Z_fit = R_inf_hat + (K_re + 1j * K_im) @ gamma_hat
    rel_re = (Z_meas.real - Z_fit.real) / np.maximum(np.abs(Z_meas), 1.0)
    rel_im = (Z_meas.imag - Z_fit.imag) / np.maximum(np.abs(Z_meas), 1.0)
    return {
        "R_inf_hat": R_inf_hat,
        "gamma_hat": gamma_hat,
        "Z_fit": Z_fit,
        "rms_rel_res_pct": float(100.0 * np.sqrt(0.5 * (np.mean(rel_re ** 2) + np.mean(rel_im ** 2)))),
    }


def extract_drt_biomarkers(tau: np.ndarray, ln_tau: np.ndarray, d_ln_tau: float, R_inf_ohm: float, gamma: np.ndarray) -> dict[str, float]:
    f_tau = 1.0 / (2.0 * np.pi * tau)
    mask_beta = (f_tau >= 2.0e3) & (f_tau <= 5.0e5)
    mask_alpha = f_tau < 1.5e3

    g_b, ln_b = gamma[mask_beta], ln_tau[mask_beta]
    dR_beta = float(np.sum(g_b) * d_ln_tau)
    if dR_beta > 1e-6:
        mu_ln_b = float(np.sum(g_b * ln_b) * d_ln_tau / dR_beta)
        var_ln_b = float(np.sum(g_b * (ln_b - mu_ln_b) ** 2) * d_ln_tau / dR_beta)
        sigma_beta = float(np.sqrt(max(var_ln_b, 1e-6)))
        f_c_beta = float(1.0 / (2.0 * np.pi * np.exp(mu_ln_b)))
    else:
        sigma_beta, f_c_beta = 0.0, 0.0

    g_a, ln_a = gamma[mask_alpha], ln_tau[mask_alpha]
    dR_alpha = float(np.sum(g_a) * d_ln_tau)
    f_c_alpha = float(1.0 / (2.0 * np.pi * np.exp(float(np.sum(g_a * ln_a) * d_ln_tau / dR_alpha)))) if dR_alpha > 1e-6 else 0.0
    alpha_eq = float(np.clip(1.08 - 0.34 * sigma_beta, 0.35, 0.95))
    return {
        "R_inf_ohm": float(R_inf_ohm),
        "dR_beta_ohm": dR_beta,
        "f_c_beta_hz": f_c_beta,
        "sigma_beta_ln": sigma_beta,
        "alpha_cole_eq": alpha_eq,
        "dR_alpha_lf_ohm": dR_alpha,
        "f_c_alpha_hz": f_c_alpha,
    }


def _robust_stat_block(vals: np.ndarray, floor_val: float, ceil_val: float | None = None) -> dict[str, float]:
    arr = np.asarray(vals, dtype=np.float64)
    arr = arr[np.isfinite(arr)]
    if len(arr) == 0:
        return {"mean": floor_val, "std": 0.1 * max(floor_val, 1.0), "min": floor_val, "max": ceil_val or (2.0 * floor_val)}
    mean = float(np.mean(arr))
    std = float(np.std(arr, ddof=1)) if len(arr) > 1 else 0.10 * abs(mean)
    vmin = max(floor_val, float(np.percentile(arr, 5) - 0.5 * std))
    vmax = float(np.percentile(arr, 95) + 0.5 * std)
    if ceil_val is not None:
        vmax = min(ceil_val, vmax)
    if vmax <= vmin:
        vmax = vmin + max(std, 1e-3)
    return {"mean": round(mean, 4), "std": round(max(std, 1e-4), 4), "min": round(vmin, 4), "max": round(vmax, 4)}


# ==============================================================================
# 3. Lector experimental y calibracion de priors DRT
# ==============================================================================
def _norm_col(name: str) -> str:
    txt = unicodedata.normalize("NFKD", str(name))
    txt = "".join(ch for ch in txt if not unicodedata.combining(ch))
    return txt.strip().lower().replace(" ", "_")


def load_experimental_sweeps(
    source_path: str | Path,
    state_map_str: str,
    allowed_classes: tuple[str, ...] | None = None,
    fmin_hz: float = 500.0,
    fmax_hz: float = 100_000.0,
) -> list[dict[str, Any]]:
    src = Path(source_path)
    if not src.exists():
        raise FileNotFoundError(f"No existe la fuente experimental: {src}")

    sweeps: list[dict[str, Any]] = []
    allowed_up = {c.upper() for c in allowed_classes} if allowed_classes is not None else None
    canonical = {c.upper(): c for c in allowed_classes} if allowed_classes is not None else {}

    if src.is_file() and src.suffix.lower() in (".hdf", ".h5"):
        smap = parse_state_map(state_map_str)
        with pd.HDFStore(src, mode="r") as store:
            keys = set(store.keys())
            if "/data/pollos_estado" in keys and "/data/tabla" in keys:
                pe = store["/data/pollos_estado"].reset_index(drop=True)
                tb = store["/data/tabla"].reset_index(drop=True)
                for idx, row in pe.iterrows():
                    est = str(row["Estado"]).strip()
                    cls_raw = smap.get(est) if smap else f"E{est}"
                    if not cls_raw:
                        continue
                    if allowed_up is not None and cls_raw.upper() not in allowed_up:
                        continue
                    cls_final = canonical.get(cls_raw.upper(), cls_raw.strip())
                    i0, i1 = int(row["Primero"]), int(row["Ultimo"])
                    sub = tb.iloc[i0 : i1 + 1].sort_values("Freq")
                    f = sub["Freq"].to_numpy(dtype=np.float64)
                    if "Z_mod" in sub.columns and "Z_Fase" in sub.columns:
                        zm = sub["Z_mod"].to_numpy(dtype=np.float64)
                        zp = sub["Z_Fase"].to_numpy(dtype=np.float64)
                        zp_rad = np.radians(zp) if np.nanmax(np.abs(zp)) > 3.5 else zp
                        Z = zm * np.exp(1j * zp_rad)
                    else:
                        Z = sub["R"].to_numpy(dtype=np.float64) + 1j * sub["X"].to_numpy(dtype=np.float64)
                    m = (f >= fmin_hz) & (f <= fmax_hz) & np.isfinite(Z.real) & np.isfinite(Z.imag) & (np.abs(Z) > 1.0) & (np.abs(Z) < 1e7) & (Z.real > 0.0)
                    if int(np.sum(m)) >= 12:
                        sweeps.append({
                            "sweep_id": f"M{row['Pollo']}_rep{row['Medida']}_{idx}",
                            "cycle_class": cls_final,
                            "freqs_hz": f[m],
                            "Z": Z[m],
                        })
            else:
                raise ValueError(f"El fichero HDF no tiene la estructura '/data/pollos_estado' + '/data/tabla'. Claves: {sorted(keys)}")
    elif src.is_dir():
        for fpath in sorted(src.rglob("*.csv")):
            df = pd.read_csv(fpath)
            cols = {_norm_col(c): c for c in df.columns}
            c_f = next((cols[k] for k in ("f_hz", "freq", "frequency", "freq_hz") if k in cols), None)
            c_cls = next((cols[k] for k in ("cycle_class", "yake_grade", "grade", "class", "clase", "label", "estado") if k in cols), None)
            if c_f is None or c_cls is None:
                continue
            has_ri = "z_re" in cols and "z_im" in cols
            has_mp = ("z_mod" in cols or "z_mag" in cols) and ("z_fase" in cols or "z_phase" in cols or "phase_deg" in cols)
            if not (has_ri or has_mp):
                continue
            c_sid = next((cols[k] for k in ("sample_id", "lomo", "lomo_id", "pollo", "fish_id") if k in cols), None)
            c_rep = next((cols[k] for k in ("quadrant_rep", "medida", "rep", "replicate", "sweep_id") if k in cols), None)
            gcols = [c_cls]
            if c_sid:
                gcols.insert(0, c_sid)
            if c_rep:
                gcols.append(c_rep)
            for key, grp in df.groupby(gcols):
                cls_raw = str(grp[c_cls].iloc[0]).strip()
                cls_val = cls_raw.upper()
                if allowed_up is not None and cls_val not in allowed_up:
                    continue
                cls_final = canonical.get(cls_val, cls_raw)
                g = grp.sort_values(c_f)
                f = g[c_f].to_numpy(dtype=np.float64)
                if has_mp:
                    c_m = cols.get("z_mod") or cols["z_mag"]
                    c_p = cols.get("z_fase") or cols.get("z_phase") or cols["phase_deg"]
                    zm = g[c_m].to_numpy(dtype=np.float64)
                    zp = g[c_p].to_numpy(dtype=np.float64)
                    zp_rad = np.radians(zp) if np.nanmax(np.abs(zp)) > 3.5 else zp
                    Z = zm * np.exp(1j * zp_rad)
                else:
                    Z = g[cols["z_re"]].to_numpy(dtype=np.float64) + 1j * g[cols["z_im"]].to_numpy(dtype=np.float64)
                m = (f >= fmin_hz) & (f <= fmax_hz) & np.isfinite(Z.real) & np.isfinite(Z.imag) & (np.abs(Z) > 1.0) & (np.abs(Z) < 1e7)
                m_bio = f[m] <= 100e3
                if int(np.sum(m)) >= 12 and not (np.any(m_bio) and np.any(Z[m][m_bio].real <= 0.0)):
                    sweeps.append({
                        "sweep_id": f"{fpath.stem}_{key}",
                        "cycle_class": cls_final,
                        "freqs_hz": f[m],
                        "Z": Z[m],
                    })
    else:
        raise ValueError("Para calibrar priors experimentales selecciona un fichero '.hdf'/'.h5' o una carpeta con CSV 4P.")

    if not sweeps:
        cls_desc = list(allowed_classes) if allowed_classes is not None else "cualquier clase"
        raise RuntimeError(
            f"No se encontraron barridos válidos en {src.name} para {cls_desc} "
            f"en la banda [{fmin_hz:.0f} Hz, {fmax_hz/1e3:.1f} kHz]."
        )
    return sweeps


def calibrate_priors_from_experimental(
    source_path: str | Path,
    base_priors: dict[str, Any] | None,
    state_map_str: str,
    fmin_hz: float = 500.0,
    fmax_hz: float = 100_000.0,
    max_kk_rms_pct: float = 2.5,
    out_json_path: str | Path | None = None,
    progress_cb: Callable[[int, str], None] | None = None,
    auto_discover_classes: bool = False,
) -> dict[str, Any]:
    """Ejecuta el pipeline completo Lin-KK -> GCV -> Tikhonov NNLS -> JSON de priors calibrado."""
    if progress_cb:
        progress_cb(5, f"Leyendo barridos experimentales de {Path(source_path).name}...")

    if auto_discover_classes or base_priors is None:
        sweeps = load_experimental_sweeps(
            source_path, state_map_str, allowed_classes=None, fmin_hz=fmin_hz, fmax_hz=fmax_hz
        )
        present = {sw["cycle_class"] for sw in sweeps}
        smap = parse_state_map(state_map_str)
        # Preservar el orden del mapeo del usuario si existe (clave para CORAL ordinal)
        ordered: list[str] = []
        for v in smap.values():
            if v in present and v not in ordered:
                ordered.append(v)
        for c in sorted(present):
            if c not in ordered:
                ordered.append(c)
        base_priors = build_dynamic_priors_template(ordered, task_name=Path(source_path).stem)
    else:
        classes_order_req = tuple(base_priors["classes"].keys())
        sweeps = load_experimental_sweeps(
            source_path, state_map_str, allowed_classes=classes_order_req, fmin_hz=fmin_hz, fmax_hz=fmax_hz
        )

    classes_order = tuple(base_priors["classes"].keys())

    grid_cfg = base_priors["drt_grid"]
    tau, ln_tau, d_ln_tau = build_tau_grid(
        grid_cfg["f_tau_min_hz"], grid_cfg["f_tau_max_hz"], int(grid_cfg["n_tau_nodes"])
    )

    if progress_cb:
        progress_cb(15, f"Aplicando filtro físico Lin-KK (RMS <= {max_kk_rms_pct:.1f}%) a {len(sweeps)} barridos...")
    valid_sweeps = []
    rejected = 0
    for sw in sweeps:
        kk = lin_kk_rms_pct(sw["freqs_hz"], sw["Z"])
        if kk <= max_kk_rms_pct:
            sc = dict(sw)
            sc["kk_rms_pct"] = kk
            valid_sweeps.append(sc)
        else:
            rejected += 1

    if not valid_sweeps:
        raise RuntimeError(
            f"Ningún barrido superó el filtro Lin-KK (RMS <= {max_kk_rms_pct:.1f}%). Evaluados: {len(sweeps)}."
        )

    if progress_cb:
        progress_cb(30, f"Lin-KK aprobados: {len(valid_sweeps)}/{len(sweeps)}. Calculando lambda GCV uniforme...")
    sample_for_gcv = valid_sweeps[: min(len(valid_sweeps), 35)]
    lams = [select_lambda_gcv(s["freqs_hz"], s["Z"], tau, d_ln_tau) for s in sample_for_gcv]
    lam_uniform = float(np.exp(np.median(np.log(lams))))

    per_class_bm: dict[str, list[dict[str, float]]] = {c: [] for c in classes_order}
    per_class_gamma: dict[str, list[np.ndarray]] = {c: [] for c in classes_order}
    per_class_z_interp: dict[str, list[np.ndarray]] = {c: [] for c in classes_order}
    freqs_plot = np.logspace(np.log10(max(fmin_hz, 500.0)), np.log10(min(fmax_hz, 1e6)), 80)

    n_val = len(valid_sweeps)
    for idx, sw in enumerate(valid_sweeps):
        inv = invert_drt_tikhonov_nnls(sw["freqs_hz"], sw["Z"], tau, d_ln_tau, lam=lam_uniform)
        bm = extract_drt_biomarkers(tau, ln_tau, d_ln_tau, inv["R_inf_hat"], inv["gamma_hat"])
        bm["inv_rms_pct"] = inv["rms_rel_res_pct"]
        bm["kk_rms_pct"] = sw["kk_rms_pct"]
        cname = sw["cycle_class"]
        if cname in per_class_bm:
            per_class_bm[cname].append(bm)
            per_class_gamma[cname].append(inv["gamma_hat"])
            log_f = np.log10(sw["freqs_hz"])
            log_g = np.log10(freqs_plot)
            zi = np.interp(log_g, log_f, sw["Z"].real) + 1j * np.interp(log_g, log_f, sw["Z"].imag)
            per_class_z_interp[cname].append(zi)
        if progress_cb and (idx == 0 or (idx + 1) % max(1, n_val // 10) == 0 or idx + 1 == n_val):
            pct = 35 + int(55 * (idx + 1) / n_val)
            progress_cb(pct, f"Inversión DRT Tikhonov NNLS: {idx+1}/{n_val} barridos...")

    updated = copy.deepcopy(base_priors)
    updated["metadata"]["status"] = f"calibrated_experimental_{Path(source_path).stem}"
    updated["metadata"]["calibrated_at"] = datetime.now().isoformat(timespec="seconds")
    updated["metadata"]["calibration_summary"] = {
        "source": str(source_path),
        "band_hz": [float(fmin_hz), float(fmax_hz)],
        "sweeps_total": len(sweeps),
        "sweeps_passed_linkk": len(valid_sweeps),
        "sweeps_rejected_linkk": rejected,
        "max_kk_rms_pct": float(max_kk_rms_pct),
        "lambda_gcv_uniform": lam_uniform,
        "counts_per_class": {k: len(v) for k, v in per_class_bm.items()},
    }

    report: dict[str, Any] = {
        "lambda_gcv_uniform": lam_uniform,
        "total": len(sweeps),
        "passed": len(valid_sweeps),
        "rejected": rejected,
        "classes": {},
    }
    mean_drt_by_class: dict[str, np.ndarray] = {}
    exp_z_med_by_class: dict[str, np.ndarray] = {}

    for cname in classes_order:
        bms = per_class_bm[cname]
        if not bms:
            continue
        r_inf_arr = np.array([b["R_inf_ohm"] for b in bms])
        dr_b_arr = np.array([b["dR_beta_ohm"] for b in bms])
        fc_b_arr = np.array([b["f_c_beta_hz"] for b in bms])
        al_eq_arr = np.array([b["alpha_cole_eq"] for b in bms])
        dr_a_arr = np.array([b["dR_alpha_lf_ohm"] for b in bms])
        fc_a_arr = np.array([b["f_c_alpha_hz"] for b in bms])

        cnode = updated["classes"][cname]
        cnode["R_inf_ohm"] = _robust_stat_block(r_inf_arr, floor_val=50.0)
        cnode["beta1_cole"]["dR_ohm"] = _robust_stat_block(0.85 * dr_b_arr, floor_val=50.0)
        cnode["beta1_cole"]["f_c_hz"] = _robust_stat_block(fc_b_arr, floor_val=2000.0, ceil_val=400000.0)
        cnode["beta1_cole"]["alpha"] = _robust_stat_block(al_eq_arr, floor_val=0.35, ceil_val=0.95)
        cnode["beta2_gauss"]["dR_ohm"] = _robust_stat_block(0.15 * dr_b_arr, floor_val=10.0)
        if np.any(dr_a_arr > 20.0):
            cnode["alpha_lf_gauss"]["dR_ohm"] = _robust_stat_block(dr_a_arr, floor_val=10.0)
            valid_fa = fc_a_arr[fc_a_arr > 50.0]
            if len(valid_fa) > 0:
                cnode["alpha_lf_gauss"]["f_c_hz"] = _robust_stat_block(valid_fa, floor_val=60.0, ceil_val=1200.0)

        mean_drt_by_class[cname] = np.mean(np.stack(per_class_gamma[cname], axis=0), axis=0)
        exp_z_med_by_class[cname] = np.median(np.abs(np.stack(per_class_z_interp[cname], axis=0)), axis=0)
        report["classes"][cname] = {
            "n": len(bms),
            "R_inf_mean": round(float(np.mean(r_inf_arr)), 1),
            "dR_beta_mean": round(float(np.mean(dr_b_arr)), 1),
            "fc_beta_khz_mean": round(float(np.mean(fc_b_arr) / 1e3), 2),
            "alpha_eq_mean": round(float(np.mean(al_eq_arr)), 3),
        }

    saved_json = None
    if out_json_path is not None:
        p_out = Path(out_json_path)
        p_out.parent.mkdir(parents=True, exist_ok=True)
        p_out.write_text(json.dumps(updated, indent=2, ensure_ascii=False), encoding="utf-8")
        saved_json = p_out

    if progress_cb:
        progress_cb(100, f"Calibración DRT completada: {len(valid_sweeps)} barridos, λ_GCV={lam_uniform:.3e}")

    return {
        "priors": updated,
        "report": report,
        "saved_json": saved_json,
        "f_tau_hz": 1.0 / (2.0 * np.pi * tau),
        "mean_drt_by_class": mean_drt_by_class,
        "freqs_plot_hz": freqs_plot,
        "exp_z_med_by_class": exp_z_med_by_class,
    }


# ==============================================================================
# 4. Generador sintetico DRT -> AFE_ver06 (NPZ listo para Edge AI)
# ==============================================================================
def generate_synthetic_drt_dataset(
    priors: dict[str, Any],
    n_per_class: int = 1000,
    n_freqs: int = 100,
    collapse_yake_2cl: bool = False,
    seed: int = 2026,
    out_npz_path: str | Path | None = None,
    progress_cb: Callable[[int, str], None] | None = None,
) -> dict[str, Any]:
    """Genera un dataset sintético DRT acoplado a AFE_ver06 y lo guarda en formato `.npz`."""
    t0 = time.perf_counter()
    classes_order = tuple(priors["classes"].keys())
    n_classes = len(classes_order)
    n_total = n_per_class * n_classes

    if progress_cb:
        progress_cb(15, f"Muestreando {n_total} espectros DRT ({n_per_class}/clase x {n_classes} clases)...")

    rng = np.random.default_rng(seed)
    grid_cfg = priors["drt_grid"]
    tau, ln_tau, d_ln_tau = build_tau_grid(
        grid_cfg["f_tau_min_hz"], grid_cfg["f_tau_max_hz"], int(grid_cfg["n_tau_nodes"])
    )
    M = len(tau)

    class_id = np.zeros(n_total, dtype=np.int64)
    R_inf = np.zeros(n_total, dtype=np.float64)
    gamma_true = np.zeros((n_total, M), dtype=np.float64)

    for k_idx, cname in enumerate(classes_order):
        cspec = priors["classes"][cname]
        s0, s1 = k_idx * n_per_class, (k_idx + 1) * n_per_class
        class_id[s0:s1] = k_idx
        R_inf[s0:s1] = _sample_trunc_normal(rng, cspec["R_inf_ohm"], n_per_class)

        b1, b2, al = cspec["beta1_cole"], cspec["beta2_gauss"], cspec["alpha_lf_gauss"]
        g_b1 = fuoss_kirkwood_drt(
            ln_tau,
            _sample_trunc_normal(rng, b1["dR_ohm"], n_per_class),
            _sample_trunc_normal(rng, b1["f_c_hz"], n_per_class),
            _sample_trunc_normal(rng, b1["alpha"], n_per_class),
        )
        g_b2 = gaussian_logtau_drt(
            ln_tau, d_ln_tau,
            _sample_trunc_normal(rng, b2["dR_ohm"], n_per_class),
            _sample_trunc_normal(rng, b2["f_c_hz"], n_per_class),
            _sample_trunc_normal(rng, b2["sigma_ln"], n_per_class),
        )
        g_al = gaussian_logtau_drt(
            ln_tau, d_ln_tau,
            _sample_trunc_normal(rng, al["dR_ohm"], n_per_class),
            _sample_trunc_normal(rng, al["f_c_hz"], n_per_class),
            _sample_trunc_normal(rng, al["sigma_ln"], n_per_class),
        )
        gamma_true[s0:s1] = g_b1 + g_b2 + g_al

    c4 = priors["contacts_4p"]
    R_fp = 10.0 ** rng.uniform(c4["r_force_log10_min"], c4["r_force_log10_max"], size=n_total)
    R_fn = R_fp * rng.uniform(c4["asymmetry_min"], c4["asymmetry_max"], size=n_total)
    R_sp = 10.0 ** rng.uniform(c4["r_sense_log10_min"], c4["r_sense_log10_max"], size=n_total)
    R_sn = R_sp * rng.uniform(c4["asymmetry_min"], c4["asymmetry_max"], size=n_total)

    if progress_cb:
        progress_cb(55, "Simulando cadena AFE_ver06 (Tustin @ 125 MSPS + autoshunt + contactos 4P + ruido 14b)...")

    freqs = DEFAULT_FREQS_GRID.copy() if n_freqs == len(DEFAULT_FREQS_GRID) else np.logspace(3, 6, n_freqs)
    afe = priors["afe_ver06"]
    fs = float(priors["hil_16poles"]["fs_hz"])
    ts = 1.0 / fs
    w = 2.0 * np.pi * freqs
    z_inv = np.exp(-1j * w * ts)
    p_modes = 1.0 / tau
    alpha_m = (2.0 * p_modes * ts) / (2.0 + p_modes * ts)
    H_tustin_MF = 0.5 * alpha_m[:, None] * (1.0 + z_inv[None, :]) / (1.0 - (1.0 - alpha_m[:, None]) * z_inv[None, :])
    H_cont_MF = 1.0 / (1.0 + 1j * np.outer(tau, w))

    weights = gamma_true * d_ln_tau
    Z_ideal = R_inf[:, None] + (weights @ H_cont_MF)
    Z_drt_tu = R_inf[:, None] + (weights @ H_tustin_MF)

    z_abs = np.abs(Z_ideal)
    r_sh = np.where(z_abs > 8000.0, 2000.0, np.where(z_abs > 3000.0, 1000.0, np.where(z_abs > 1200.0, 500.0, 100.0)))
    r_sw_on = float(afe["r_sw_on_ohm"])
    r_sh_eff = r_sh + r_sw_on
    r_loop = (R_fp + R_fn + float(afe["r_in_tia_ohm"]))[:, None]
    H_tej_v = Z_drt_tu / (r_loop + Z_drt_tu)
    H_tej_i = -r_sh_eff / (r_loop + Z_drt_tu)

    c_s = float(afe["c_u8_off_f"]) + float(afe["c_in_ina_f"])
    c_tz = float(afe["c_tz_total_f"])
    tau_rc = float(afe["r_rc_ohm"]) * float(afe["c_rc_f"])
    tau_ina = 1.0 / (2.0 * np.pi * float(afe["f_p_ina_gd_hz"]))
    tau_844 = 1.0 / (2.0 * np.pi * float(afe["f_p_ad844_hz"]))

    def _tustin_lp(p_val, zinv_val):
        a = (2.0 * p_val * ts) / (2.0 + p_val * ts)
        return (0.5 * a * (1.0 + zinv_val)) / (1.0 - (1.0 - a) * zinv_val)

    r_th_hf = 1.0 / (1.0 / R_fp[:, None] + 2.0 / R_inf[:, None])
    p_sense = 1.0 / (c_s * (0.5 * (R_sp[:, None] + R_sn[:, None]) + r_th_hf))
    p_tz = 1.0 / (r_sh_eff * c_tz)
    H_v = H_tej_v * _tustin_lp(p_sense, z_inv[None, :]) * _tustin_lp(1.0 / (tau_rc + tau_ina), z_inv)[None, :]
    H_i = H_tej_i * _tustin_lp(p_tz, z_inv[None, :]) * _tustin_lp(1.0 / (tau_rc + tau_844), z_inv)[None, :]
    Z_afe = -r_sh_eff * (H_v / H_i)

    rng_n = np.random.default_rng(seed)
    n_scale = float(afe["equiv_rel_noise_std"]) * np.abs(Z_afe)
    Z_meas = Z_afe + n_scale * (rng_n.standard_normal(Z_afe.shape) + 1j * rng_n.standard_normal(Z_afe.shape))

    out_class_names = list(classes_order)
    out_class_id = class_id.copy()
    if collapse_yake_2cl and len(out_class_names) == 5 and set(out_class_names) == {"A", "B+", "B", "B-", "C"}:
        out_class_id = (out_class_id >= 2).astype(np.int64)
        out_class_names = ["Sin_YAKE(A,B+)", "Con_YAKE(B,B-,C)"]

    # Medianas sintéticas por clase para gráfica de verificación
    syn_z_med_by_class: dict[str, np.ndarray] = {}
    syn_drt_med_by_class: dict[str, np.ndarray] = {}
    for cid, cname in enumerate(out_class_names):
        m = out_class_id == cid
        if np.any(m):
            syn_z_med_by_class[cname] = np.median(np.abs(Z_meas[m]), axis=0)
            syn_drt_med_by_class[cname] = np.mean(gamma_true[m], axis=0)

    saved_npz = None
    if out_npz_path is not None:
        if progress_cb:
            progress_cb(85, f"Guardando dataset comprimido en {Path(out_npz_path).name}...")
        p_out = Path(out_npz_path)
        p_out.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(
            p_out,
            freqs_hz=freqs.astype(np.float64),
            Z_meas_re=Z_meas.real.astype(np.float32),
            Z_meas_im=Z_meas.imag.astype(np.float32),
            Z_ideal_re=Z_ideal.real.astype(np.float32),
            Z_ideal_im=Z_ideal.imag.astype(np.float32),
            class_id=out_class_id.astype(np.int64),
            class_names=np.array(out_class_names),
            shunt_ohm=r_sh.astype(np.float32),
            priors_status=np.array([str(priors.get("metadata", {}).get("status", "unknown"))]),
        )
        saved_npz = p_out

    elapsed_s = round(time.perf_counter() - t0, 2)
    if progress_cb:
        progress_cb(100, f"Dataset .npz generado ({n_total} muestras x {len(freqs)} frec) en {elapsed_s:.2f}s.")

    return {
        "saved_npz": saved_npz,
        "n_samples": int(n_total),
        "n_freqs": int(len(freqs)),
        "class_names": out_class_names,
        "freqs_hz": freqs,
        "f_tau_hz": 1.0 / (2.0 * np.pi * tau),
        "syn_z_med_by_class": syn_z_med_by_class,
        "syn_drt_med_by_class": syn_drt_med_by_class,
        "elapsed_s": elapsed_s,
    }
