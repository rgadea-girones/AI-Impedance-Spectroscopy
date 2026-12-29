"""
Centro de Operaciones IA / Edge — Nucleo de Entrenamiento, Inferencia y Gestion de Modelos
==========================================================================================
Proyecto CIAICO (puente Repo 4 <-> Repo 2 `AI-Impedance-Spectroscopy`).

Soporta los 3 metodos seleccionados del Trio Final CIAICO:
  1) `bisweep_gru` : BiSweep-GRU (8+8) [Softmax o CORAL ordinal] + exportacion Q8.8 int16 (LUT 512)
  2) `resconv1d`   : ResConv1D-LiteRT (ReLU puro + BN fusionado + NoiseAug) [Softmax o CORAL ordinal]
  3) `rbf_svm`     : RBF-SVM Nystrom / LS-SVM clasico no neuronal (convexo, ideal pocos datos reales)

Fuentes de datos experimentales y sinteticas soportadas:
  - Bases de datos HDF de Miopatia (`/data/pollos_estado` + `/data/tabla`, lectura polar segura)
  - Carpetas con CSVs experimentales 4P (`f_Hz`, `Z_re/Z_im` o `Z_mod/Z_phase`, `sample_id`, `cycle_class/yake_grade`)
  - Datasets sinteticos DRT `.npz` generados en Repo 4 (`CIAICO_2026`)
  - Espectro individual en vivo procedente de la pestana `Medida` (`DATA`)
"""

from __future__ import annotations

import json
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

try:
    import torch
    import torch.nn as nn
    import torch.nn.functional as F
    from torch.utils.data import DataLoader, TensorDataset
    TORCH_AVAILABLE = True
except Exception:
    TORCH_AVAILABLE = False

METHOD_BISWEEP_GRU = "bisweep_gru"
METHOD_RESCONV1D = "resconv1d"
METHOD_RBF_SVM = "rbf_svm"

METHOD_LABELS = {
    METHOD_BISWEEP_GRU: "BiSweep-GRU (8+8)",
    METHOD_RESCONV1D: "ResConv1D-LiteRT",
    METHOD_RBF_SVM: "RBF-SVM (Clásico)",
}

DEFAULT_FREQS_GRID = np.logspace(3, 6, 100)  # 1 kHz - 1 MHz, 100 puntos log
KNOWN_CLASS_ORDERS = [
    ["C0", "C1", "C2"],
    ["A", "B+", "B", "B-", "C"],
    ["Sin_YAKE(A,B+)", "Con_YAKE(B,B-,C)"],
    ["NO_YAKE", "YAKE"],
]


# ==============================================================================
# 1. Utilidades fisicas (Lin-KK, features, interpolacion 1 kHz - 1 MHz, metricas)
# ==============================================================================
def _norm_col(name: str) -> str:
    txt = unicodedata.normalize("NFKD", str(name))
    txt = "".join(ch for ch in txt if not unicodedata.combining(ch))
    return txt.strip().lower().replace(" ", "_")


def infer_class_order(raw_labels: list[str]) -> list[str]:
    uniq = sorted(set(raw_labels))
    for order in KNOWN_CLASS_ORDERS:
        if set(uniq).issubset(set(order)):
            return [c for c in order if c in uniq]
    return uniq


def parse_state_map(spec: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in str(spec).split(","):
        if ":" in item:
            k, v = item.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def lin_kk_rms_pct(freqs_hz: np.ndarray, Z: np.ndarray) -> float:
    """Test lineal de Kramers-Kronig (Voigt multi-RC + L0) devolviendo RMS relativo (%)."""
    freqs = np.asarray(freqs_hz, dtype=np.float64)
    Z = np.asarray(Z, dtype=np.complex128)
    n_f = len(freqs)
    if n_f < 10:
        return 999.0
    w = 2.0 * np.pi * freqs
    n_rc = max(8, min(30, int(round(0.65 * n_f))))
    tau_kk = np.logspace(
        np.log10(1.0 / (2.0 * np.pi * freqs.max())),
        np.log10(1.0 / (2.0 * np.pi * freqs.min())),
        n_rc,
    )
    wt = np.outer(w, tau_kk)
    K_re = 1.0 / (1.0 + wt ** 2)
    K_im = -wt / (1.0 + wt ** 2)

    A_re = np.hstack([np.ones((n_f, 1)), K_re, np.zeros((n_f, 1))])
    A_im = np.hstack([np.zeros((n_f, 1)), K_im, w[:, None] * 1e-6])
    inv_mag = 1.0 / np.maximum(np.abs(Z), 1.0)
    A = np.vstack([A_re * inv_mag[:, None], A_im * inv_mag[:, None]])
    y = np.concatenate([Z.real * inv_mag, Z.imag * inv_mag])
    theta, *_ = np.linalg.lstsq(A, y, rcond=None)
    Z_kk = (A_re @ theta) + 1j * (A_im @ theta)
    res_re = 100.0 * (Z.real - Z_kk.real) / np.maximum(np.abs(Z), 1.0)
    res_im = 100.0 * (Z.imag - Z_kk.imag) / np.maximum(np.abs(Z), 1.0)
    return float(np.sqrt(0.5 * (np.mean(res_re ** 2) + np.mean(res_im ** 2))))


def build_features_from_z(z_complex: np.ndarray) -> np.ndarray:
    """Construye tensor [..., F, 4] con [log10(|Z|), phase_deg, cos(phi), sin(phi)]."""
    z_mag = np.maximum(np.abs(z_complex).astype(np.float32), 1.0)
    z_pha = np.degrees(np.angle(z_complex)).astype(np.float32)
    z_re = z_complex.real.astype(np.float32)
    z_im = z_complex.imag.astype(np.float32)
    return np.stack([np.log10(z_mag), z_pha, z_re / z_mag, z_im / z_mag], axis=-1).astype(np.float32)


def interpolate_spectrum_to_grid(
    freqs_hz: np.ndarray,
    z_complex: np.ndarray,
    freqs_grid: np.ndarray = DEFAULT_FREQS_GRID,
) -> np.ndarray:
    f = np.asarray(freqs_hz, dtype=np.float64)
    z = np.asarray(z_complex, dtype=np.complex128)
    m = np.isfinite(f) & (f > 0) & np.isfinite(z.real) & np.isfinite(z.imag)
    f, z = f[m], z[m]
    order = np.argsort(f)
    f, z = f[order], z[order]
    log_f = np.log10(f)
    log_g = np.log10(freqs_grid)
    re_i = np.interp(log_g, log_f, z.real)
    im_i = np.interp(log_g, log_f, z.imag)
    return re_i + 1j * im_i


def extract_live_spectrum_from_data(sd: Any) -> tuple[np.ndarray, np.ndarray]:
    """Extrae (freqs_hz, Z_complex) de la medida actual cargada en `MIOPATIA_data.DATA`."""
    freqs = np.asarray(getattr(sd, "freq", []), dtype=np.float64).ravel()
    z_mod = np.asarray(getattr(sd, "Z_mod_data", []), dtype=np.float64).ravel()
    z_fase = np.asarray(getattr(sd, "Z_fase_data", []), dtype=np.float64).ravel()
    if len(freqs) >= 10 and len(z_mod) == len(freqs) and len(z_fase) == len(freqs):
        # Detectar automaticamente radianes vs grados
        fa_rad = np.radians(z_fase) if np.nanmax(np.abs(z_fase)) > 3.5 else z_fase
        Z = z_mod * np.exp(1j * fa_rad)
        return freqs, Z
    r = np.asarray(getattr(sd, "R_data", []), dtype=np.float64).ravel()
    x = np.asarray(getattr(sd, "X_data", []), dtype=np.float64).ravel()
    if len(freqs) >= 10 and len(r) == len(freqs) and len(x) == len(freqs):
        return freqs, r + 1j * x
    raise ValueError("No hay ninguna medida válida cargada en la pestaña 'Medida' (se requieren >= 10 frecuencias).")


def compute_classification_metrics(
    y_true: np.ndarray,
    y_pred: np.ndarray,
    class_names: list[str],
) -> dict[str, Any]:
    k = len(class_names)
    cm = np.zeros((k, k), dtype=np.int64)
    for t, p in zip(y_true, y_pred):
        cm[int(t), int(p)] += 1

    per_class = {}
    f1s = []
    for i, name in enumerate(class_names):
        tp = int(cm[i, i])
        fp = int(cm[:, i].sum() - tp)
        fn = int(cm[i, :].sum() - tp)
        tn = int(cm.sum() - tp - fp - fn)
        prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        spec = tn / (tn + fp) if (tn + fp) > 0 else 0.0
        f1 = 2.0 * prec * rec / (prec + rec) if (prec + rec) > 0 else 0.0
        f1s.append(f1)
        per_class[name] = {
            "precision": round(prec, 4),
            "recall": round(rec, 4),
            "specificity": round(spec, 4),
            "f1": round(f1, 4),
            "support": int(cm[i, :].sum()),
        }

    acc = float(np.trace(cm) / max(cm.sum(), 1))
    diff = np.abs(np.asarray(y_true, dtype=np.float64) - np.asarray(y_pred, dtype=np.float64))
    mae_steps = float(np.mean(diff))
    acc_within_1 = float(np.mean(diff <= 1.0))

    n_tot = float(cm.sum())
    if k > 1 and n_tot > 0:
        w_mat = np.array([[((i - j) ** 2) / ((k - 1) ** 2) for j in range(k)] for i in range(k)], dtype=np.float64)
        exp_mat = np.outer(cm.sum(axis=1) / n_tot, cm.sum(axis=0) / n_tot)
        denom = float(np.sum(w_mat * exp_mat))
        qwk = 1.0 - float(np.sum(w_mat * (cm / n_tot))) / denom if denom > 1e-12 else 1.0
    else:
        qwk = 1.0

    severe_ext = int(cm[0, -1] + cm[-1, 0]) if k >= 3 else int(cm[0, 1] + cm[1, 0])
    return {
        "accuracy": round(acc, 4),
        "macro_f1": round(float(np.mean(f1s)), 4),
        "mae_steps": round(mae_steps, 4),
        "acc_within_1": round(acc_within_1, 4),
        "qwk": round(qwk, 4),
        "severe_extreme_errors": severe_ext,
        "confusion_matrix": cm.tolist(),
        "per_class": per_class,
    }


# ==============================================================================
# 2. Cargador universal de bases de datos (HDF, carpeta CSV 4P, NPZ Repo 4)
# ==============================================================================
def load_eis_dataset(
    source_path: str | Path,
    state_map_str: str = "0:A,1:B+,2:B,3:B-,4:C",
    use_linkk_filter: bool = True,
    max_kk_pct: float = 2.5,
    collapse_yake_2cl: bool = False,
    fmin_hz: float = 500.0,
    fmax_hz: float = 1.05e6,
) -> dict[str, Any]:
    """
    Carga un dataset desde:
      - fichero `.npz` (Repo 4 generador DRT)
      - fichero `.hdf` / `.h5` (formato `pollos_estado` + `tabla` de Miopatia)
      - directorio con `.csv` (protocolo 4P experimental)
    Devuelve diccionario uniforme: X [N, 100, 4], y [N], lomos [N], class_names, freqs_hz, audit.
    """
    src = Path(source_path)
    if not src.exists():
        raise FileNotFoundError(f"No existe la fuente de datos: {src}")

    freqs_grid = DEFAULT_FREQS_GRID.copy()

    # Caso A: Dataset sintetico/preparado `.npz` (Repo 4)
    if src.is_file() and src.suffix.lower() == ".npz":
        d = np.load(src, allow_pickle=True)
        freqs_in = d["freqs_hz"].astype(np.float64)
        z_all = d["Z_meas_re"].astype(np.float64) + 1j * d["Z_meas_im"].astype(np.float64)
        y_raw = d["class_id"].astype(np.int64)
        if "class_names" in d:
            class_names = [str(x) for x in d["class_names"].tolist()]
        else:
            class_names = [f"C{i}" for i in range(int(y_raw.max()) + 1)]

        if len(freqs_in) == len(freqs_grid) and np.allclose(freqs_in, freqs_grid, rtol=1e-2):
            z_grid = z_all
        else:
            z_grid = np.stack([interpolate_spectrum_to_grid(freqs_in, z_all[i], freqs_grid) for i in range(len(y_raw))], axis=0)
        X = build_features_from_z(z_grid)
        lomos = np.array([f"S_{i:05d}" for i in range(len(y_raw))])
        y = y_raw
        audit = {"source_type": "npz", "total": len(y), "passed": len(y), "rejected_r_neg": 0, "rejected_linkk": 0}
    else:
        raw_sweeps: list[dict[str, Any]] = []
        if src.is_file() and src.suffix.lower() in (".hdf", ".h5"):
            smap = parse_state_map(state_map_str)
            with pd.HDFStore(src, mode="r") as store:
                keys = set(store.keys())
                if "/data/pollos_estado" not in keys or "/data/tabla" not in keys:
                    raise ValueError(f"HDF no contiene '/data/pollos_estado' y '/data/tabla'. Claves: {sorted(keys)}")
                pe = store["/data/pollos_estado"].reset_index(drop=True)
                tb = store["/data/tabla"].reset_index(drop=True)

            for _, row in pe.iterrows():
                est = str(row["Estado"]).strip()
                if smap and est not in smap:
                    continue
                cls_name = smap[est] if smap else f"E{est}"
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
                m = (f >= fmin_hz) & (f <= fmax_hz) & np.isfinite(Z.real) & np.isfinite(Z.imag) & (np.abs(Z) > 1.0) & (np.abs(Z) < 1e7)
                if m.sum() >= 15:
                    raw_sweeps.append({"lomo_id": str(row["Pollo"]).strip(), "class_name": cls_name.upper(), "freqs_hz": f[m], "Z": Z[m]})
            src_type = "hdf"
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
                c_sid = next((cols[k] for k in ("sample_id", "lomo", "lomo_id", "pollo", "fish_id", "specimen") if k in cols), None)
                c_rep = next((cols[k] for k in ("quadrant_rep", "medida", "rep", "replicate", "sweep_id") if k in cols), None)
                gcols = [c_cls]
                if c_sid:
                    gcols.insert(0, c_sid)
                if c_rep:
                    gcols.append(c_rep)
                for key, grp in df.groupby(gcols):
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
                    if m.sum() >= 15:
                        lid = str(g[c_sid].iloc[0]).strip() if c_sid else f"{fpath.stem}_{key}"
                        raw_sweeps.append({"lomo_id": lid, "class_name": str(g[c_cls].iloc[0]).strip().upper(), "freqs_hz": f[m], "Z": Z[m]})
            src_type = "csv_dir"
        else:
            raise ValueError(f"Formato no soportado: {src.suffix}")

        kept_X, kept_cls, kept_lomo = [], [], []
        audit = {"source_type": src_type, "total": len(raw_sweeps), "passed": 0, "rejected_r_neg": 0, "rejected_linkk": 0}
        for sw in raw_sweeps:
            f, Z = sw["freqs_hz"], sw["Z"]
            if use_linkk_filter:
                m_bio = f <= 100e3
                if np.any(Z[m_bio].real <= 0.0) if np.any(m_bio) else np.any(Z.real <= 0.0):
                    audit["rejected_r_neg"] += 1
                    continue
                if lin_kk_rms_pct(f, Z) > max_kk_pct:
                    audit["rejected_linkk"] += 1
                    continue
            z_g = interpolate_spectrum_to_grid(f, Z, freqs_grid)
            kept_X.append(build_features_from_z(z_g))
            kept_cls.append(sw["class_name"])
            kept_lomo.append(sw["lomo_id"])
            audit["passed"] += 1

        if audit["passed"] < 6:
            raise RuntimeError(f"Muy pocas muestras válidas ({audit['passed']}/{audit['total']}). Revisa el mapeo de estados o el umbral Lin-KK.")

        class_names = infer_class_order(kept_cls)
        c2i = {c: i for i, c in enumerate(class_names)}
        X = np.stack(kept_X, axis=0).astype(np.float32)
        y = np.array([c2i[c] for c in kept_cls], dtype=np.int64)
        lomos = np.array(kept_lomo)

    # Agrupacion industrial opcional de YAKE a 2 clases: {A, B+} -> 0 vs {B, B-, C} -> 1
    if collapse_yake_2cl and len(class_names) == 5 and set(class_names) == {"A", "B+", "B", "B-", "C"}:
        y = (y >= 2).astype(np.int64)
        class_names = ["Sin_YAKE(A,B+)", "Con_YAKE(B,B-,C)"]

    return {
        "X": X.astype(np.float32),
        "y": y.astype(np.int64),
        "lomos": lomos,
        "class_names": class_names,
        "freqs_hz": freqs_grid,
        "audit": audit,
        "source_path": str(src),
    }


# ==============================================================================
# 3. Arquitecturas del Trio Final (BiSweep-GRU, ResConv1D-LiteRT, RBF-SVM)
# ==============================================================================
if TORCH_AVAILABLE:
    class BiSweepGRU(nn.Module):
        def __init__(self, n_features: int, n_classes: int, hidden_dim: int = 8, dropout: float = 0.25, loss_mode: str = "ce"):
            super().__init__()
            self.loss_mode = loss_mode
            self.n_classes = n_classes
            self.forward_gru = nn.GRU(n_features, hidden_dim, batch_first=True)
            self.backward_gru = nn.GRU(n_features, hidden_dim, batch_first=True)
            self.head_fc = nn.Linear(2 * hidden_dim, 16)
            self.head_act = nn.Tanh()
            self.head_drop = nn.Dropout(dropout)
            if loss_mode == "coral":
                self.classifier = nn.Linear(16, 1, bias=False)
                self.coral_t0 = nn.Parameter(torch.tensor([-0.5 * (n_classes - 2)], dtype=torch.float32))
                if n_classes > 2:
                    self.coral_deltas = nn.Parameter(torch.zeros(n_classes - 2, dtype=torch.float32))
                else:
                    self.register_parameter("coral_deltas", None)
            else:
                self.classifier = nn.Linear(16, n_classes)

        def get_coral_thresholds(self) -> torch.Tensor:
            if self.coral_deltas is None:
                return self.coral_t0
            gaps = F.softplus(self.coral_deltas) + 1e-3
            return torch.cat([self.coral_t0, self.coral_t0 + torch.cumsum(gaps, dim=0)], dim=0)

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            _, hf = self.forward_gru(x)
            _, hb = self.backward_gru(torch.flip(x, dims=[1]))
            h = self.head_drop(self.head_act(self.head_fc(torch.cat([hf[-1], hb[-1]], dim=-1))))
            if self.loss_mode == "coral":
                return self.classifier(h) - self.get_coral_thresholds()[None, :]
            return self.classifier(h)


    class ResBlock1DReLU(nn.Module):
        def __init__(self, ch: int, dilation: int):
            super().__init__()
            self.conv1 = nn.Conv1d(ch, ch, kernel_size=3, padding=dilation, dilation=dilation)
            self.bn1 = nn.BatchNorm1d(ch)
            self.conv2 = nn.Conv1d(ch, ch, kernel_size=3, padding=dilation, dilation=dilation)
            self.bn2 = nn.BatchNorm1d(ch)

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            h = F.relu(self.bn1(self.conv1(x)))
            h = self.bn2(self.conv2(h))
            return F.relu(x + h)


    class ResConv1DLiteRT(nn.Module):
        def __init__(self, n_features: int, n_classes: int, ch: int = 16, dropout: float = 0.25, loss_mode: str = "ce"):
            super().__init__()
            self.n_features = n_features
            self.n_classes = n_classes
            self.ch = ch
            self.loss_mode = loss_mode
            self.stem_conv = nn.Conv1d(n_features, ch, kernel_size=5, padding=2)
            self.stem_bn = nn.BatchNorm1d(ch)
            self.b1 = ResBlock1DReLU(ch, dilation=1)
            self.b2 = ResBlock1DReLU(ch, dilation=2)
            self.b3 = ResBlock1DReLU(ch, dilation=4)
            self.b4 = ResBlock1DReLU(ch, dilation=8)
            self.head_drop = nn.Dropout(dropout)
            self.head_fc = nn.Linear(2 * ch, 16)
            if loss_mode == "coral":
                self.classifier = nn.Linear(16, 1, bias=False)
                self.coral_t0 = nn.Parameter(torch.tensor([-0.5 * (n_classes - 2)], dtype=torch.float32))
                if n_classes > 2:
                    self.coral_deltas = nn.Parameter(torch.zeros(n_classes - 2, dtype=torch.float32))
                else:
                    self.register_parameter("coral_deltas", None)
            else:
                self.classifier = nn.Linear(16, n_classes)

        def get_coral_thresholds(self) -> torch.Tensor:
            if self.coral_deltas is None:
                return self.coral_t0
            gaps = F.softplus(self.coral_deltas) + 1e-3
            return torch.cat([self.coral_t0, self.coral_t0 + torch.cumsum(gaps, dim=0)], dim=0)

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            h = F.relu(self.stem_bn(self.stem_conv(x.transpose(1, 2))))
            h = self.b4(self.b3(self.b2(self.b1(h))))
            feat = torch.cat([h.mean(dim=-1), h.amax(dim=-1)], dim=-1)
            z = F.relu(self.head_fc(self.head_drop(feat)))
            if self.loss_mode == "coral":
                return self.classifier(z) - self.get_coral_thresholds()[None, :]
            return self.classifier(z)


def _coral_targets(y: "torch.Tensor", n_classes: int) -> "torch.Tensor":
    ks = torch.arange(n_classes - 1, device=y.device)[None, :]
    return (y[:, None] > ks).float()


def _predict_logits_np(logits: np.ndarray, loss_mode: str) -> np.ndarray:
    if loss_mode == "coral":
        return (logits > 0.0).sum(axis=1).astype(np.int64)
    return logits.argmax(axis=1).astype(np.int64)


# --- Fusion BN para ResConv1D ---
def fuse_conv_bn_weights(conv: "nn.Conv1d", bn: "nn.BatchNorm1d") -> tuple[np.ndarray, np.ndarray]:
    w = conv.weight.detach().cpu().numpy().astype(np.float64)
    b = conv.bias.detach().cpu().numpy().astype(np.float64) if conv.bias is not None else np.zeros(w.shape[0])
    gamma = bn.weight.detach().cpu().numpy().astype(np.float64)
    beta = bn.bias.detach().cpu().numpy().astype(np.float64)
    mean = bn.running_mean.detach().cpu().numpy().astype(np.float64)
    var = bn.running_var.detach().cpu().numpy().astype(np.float64)
    scale = gamma / np.sqrt(var + bn.eps)
    return (w * scale[:, None, None]).astype(np.float32), ((b - mean) * scale + beta).astype(np.float32)


def extract_resconv1d_fused(model: "ResConv1DLiteRT") -> dict[str, np.ndarray]:
    model.eval()
    fused: dict[str, np.ndarray] = {}
    fused["stem_w"], fused["stem_b"] = fuse_conv_bn_weights(model.stem_conv, model.stem_bn)
    for idx, blk in enumerate((model.b1, model.b2, model.b3, model.b4), start=1):
        fused[f"b{idx}_c1_w"], fused[f"b{idx}_c1_b"] = fuse_conv_bn_weights(blk.conv1, blk.bn1)
        fused[f"b{idx}_c2_w"], fused[f"b{idx}_c2_b"] = fuse_conv_bn_weights(blk.conv2, blk.bn2)
    fused["head_fc_w"] = model.head_fc.weight.detach().cpu().numpy().astype(np.float32)
    fused["head_fc_b"] = model.head_fc.bias.detach().cpu().numpy().astype(np.float32)
    fused["classifier_w"] = model.classifier.weight.detach().cpu().numpy().astype(np.float32)
    if model.loss_mode == "coral":
        fused["coral_thresholds"] = model.get_coral_thresholds().detach().cpu().numpy().astype(np.float32)
    else:
        fused["classifier_b"] = model.classifier.bias.detach().cpu().numpy().astype(np.float32)
    return fused


def forward_resconv1d_fused_np(X_scaled: np.ndarray, fused: dict[str, np.ndarray], loss_mode: str) -> np.ndarray:
    def conv1d_same(x: np.ndarray, w: np.ndarray, b: np.ndarray, dil: int) -> np.ndarray:
        N, _, L = x.shape
        C_out, _, K = w.shape
        pad = dil * (K - 1) // 2
        xp = np.pad(x, ((0, 0), (0, 0), (pad, pad)), mode="constant")
        out = np.broadcast_to(b[None, :, None], (N, C_out, L)).copy()
        for k_i in range(K):
            out += np.einsum("oi,nil->nol", w[:, :, k_i], xp[:, :, k_i * dil : k_i * dil + L])
        return out

    x = np.transpose(X_scaled.astype(np.float32), (0, 2, 1))
    h = np.maximum(conv1d_same(x, fused["stem_w"], fused["stem_b"], 1), 0.0)
    for idx, dil in enumerate((1, 2, 4, 8), start=1):
        r = np.maximum(conv1d_same(h, fused[f"b{idx}_c1_w"], fused[f"b{idx}_c1_b"], dil), 0.0)
        r = conv1d_same(r, fused[f"b{idx}_c2_w"], fused[f"b{idx}_c2_b"], dil)
        h = np.maximum(h + r, 0.0)
    feat = np.concatenate([h.mean(axis=-1), h.max(axis=-1)], axis=-1)
    z = np.maximum(feat @ fused["head_fc_w"].T + fused["head_fc_b"][None, :], 0.0)
    if loss_mode == "coral":
        return z @ fused["classifier_w"].T - fused["coral_thresholds"][None, :]
    return z @ fused["classifier_w"].T + fused["classifier_b"][None, :]


# --- RBF-SVM Nystrom / LS-SVM clasico ---
def _to_bins(X: np.ndarray, n_bins: int = 25) -> np.ndarray:
    N, F, C = X.shape
    return X.reshape(N, n_bins, F // n_bins, C).mean(axis=2).reshape(N, -1).astype(np.float64)


def _sqdist(A: np.ndarray, B: np.ndarray) -> np.ndarray:
    aa = np.sum(A * A, axis=1, keepdims=True)
    bb = np.sum(B * B, axis=1, keepdims=True).T
    return np.maximum(aa + bb - 2.0 * (A @ B.T), 0.0)


def fit_rbf_svm_model(
    X_tr: np.ndarray,
    y_tr: np.ndarray,
    n_classes: int,
    n_proto: int = 150,
    n_bins: int = 25,
    X_val: np.ndarray | None = None,
    y_val: np.ndarray | None = None,
    seed: int = 42,
) -> dict[str, Any]:
    """Entrena RBF-SVM Nystrom (si N_tr > n_proto) o LS-SVM exacto (si N_tr <= n_proto)."""
    Ftr = _to_bins(X_tr, n_bins)
    N = len(Ftr)
    if N <= n_proto:
        P = Ftr.copy()
    else:
        rng = np.random.default_rng(seed)
        idxs = []
        per_c = max(1, n_proto // n_classes)
        for c in range(n_classes):
            ci = np.where(y_tr == c)[0]
            if len(ci) > 0:
                idxs.append(rng.choice(ci, size=min(per_c, len(ci)), replace=False))
        P = Ftr[np.concatenate(idxs)]
    M = len(P)
    D_tr_p = _sqdist(Ftr, P)
    med_d = float(np.median(D_tr_p[D_tr_p > 0])) if np.any(D_tr_p > 0) else 1.0
    Y_oh = np.eye(n_classes, dtype=np.float64)[y_tr]

    use_val = X_val is not None and y_val is not None and len(X_val) > 0
    Fva = _to_bins(X_val, n_bins) if use_val else None
    D_va_p = _sqdist(Fva, P) if use_val else None

    best_score = -1.0
    best_gamma, best_alpha = 1.0 / max(med_d, 1e-6), None
    for g_mult in (0.15, 0.5, 1.5, 4.0):
        gamma = g_mult / max(med_d, 1e-6)
        Ktr = np.exp(-gamma * D_tr_p)
        KtK = Ktr.T @ Ktr
        KtY = Ktr.T @ Y_oh
        Kva = np.exp(-gamma * D_va_p) if use_val else None
        for lam in (1e-4, 1e-3, 1e-2, 1e-1, 1.0):
            if N == M and not use_val:
                invA = np.linalg.inv(Ktr + lam * np.eye(N))
                alpha = invA @ Y_oh
                diag_inv = np.maximum(np.diag(invA)[:, None], 1e-12)
                sc = float(np.mean((Y_oh - alpha / diag_inv).argmax(axis=1) == y_tr))
            else:
                alpha = np.linalg.solve(KtK + lam * np.eye(M), KtY)
                if use_val:
                    sc = float(np.mean((Kva @ alpha).argmax(axis=1) == y_val))
                else:
                    sc = float(np.mean((Ktr @ alpha).argmax(axis=1) == y_tr))
            if sc > best_score:
                best_score = sc
                best_gamma = gamma
                best_alpha = alpha

    return {
        "n_bins": n_bins,
        "n_proto": M,
        "feat_dim": int(P.shape[1]),
        "gamma": float(best_gamma),
        "protos": P.astype(np.float32),
        "alpha": best_alpha.astype(np.float32),
    }


def predict_rbf_svm_scores(X_scaled: np.ndarray, rbf_params: dict[str, Any]) -> np.ndarray:
    F = _to_bins(X_scaled, int(rbf_params["n_bins"]))
    D = _sqdist(F, rbf_params["protos"].astype(np.float64))
    K = np.exp(-float(rbf_params["gamma"]) * D)
    return (K @ rbf_params["alpha"].astype(np.float64)).astype(np.float32)


# ==============================================================================
# 4. Contenedor unificado de modelo entrenado (Guardar / Cargar / Inferir)
# ==============================================================================
@dataclass
class EdgeAIModelBundle:
    method: str
    loss_mode: str
    class_names: list[str]
    scaler_mean: np.ndarray
    scaler_std: np.ndarray
    freqs_hz: np.ndarray
    metadata: dict[str, Any] = field(default_factory=dict)
    # Pesos especificos segun metodo:
    torch_state: dict[str, Any] | None = None
    coral_thresholds: list[float] | None = None
    resconv1d_fused: dict[str, np.ndarray] | None = None
    rbf_params: dict[str, Any] | None = None
    bundle_dir: Path | None = None

    def save(self, out_dir: str | Path) -> Path:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        meta = {
            "method": self.method,
            "loss_mode": self.loss_mode,
            "class_names": self.class_names,
            "coral_thresholds": self.coral_thresholds,
            "saved_at": datetime.now().isoformat(timespec="seconds"),
            **self.metadata,
        }
        (out / "modelo_ciaico.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        np.savez_compressed(
            out / "scaler_and_grid.npz",
            scaler_mean=self.scaler_mean.astype(np.float32),
            scaler_std=self.scaler_std.astype(np.float32),
            freqs_hz=self.freqs_hz.astype(np.float64),
        )
        if self.method == METHOD_BISWEEP_GRU and self.torch_state is not None:
            torch.save(self.torch_state, out / "bisweep_gru_state.pt")
        elif self.method == METHOD_RESCONV1D:
            if self.torch_state is not None:
                torch.save(self.torch_state, out / "resconv1d_state.pt")
            if self.resconv1d_fused is not None:
                np.savez_compressed(
                    out / "resconv1d_fused_weights.npz",
                    scaler_mean=self.scaler_mean.astype(np.float32),
                    scaler_std=self.scaler_std.astype(np.float32),
                    freqs_hz=self.freqs_hz.astype(np.float64),
                    class_names=np.array(self.class_names),
                    loss_mode=np.array([self.loss_mode]),
                    **self.resconv1d_fused,
                )
        elif self.method == METHOD_RBF_SVM and self.rbf_params is not None:
            np.savez_compressed(
                out / "rbf_svm_weights.npz",
                n_bins=np.array([self.rbf_params["n_bins"]]),
                n_proto=np.array([self.rbf_params["n_proto"]]),
                feat_dim=np.array([self.rbf_params["feat_dim"]]),
                gamma=np.array([self.rbf_params["gamma"]], dtype=np.float64),
                protos=self.rbf_params["protos"].astype(np.float32),
                alpha=self.rbf_params["alpha"].astype(np.float32),
            )
        self.bundle_dir = out
        return out

    @classmethod
    def load(cls, bundle_dir: str | Path) -> "EdgeAIModelBundle":
        bdir = Path(bundle_dir)
        meta = json.loads((bdir / "modelo_ciaico.json").read_text(encoding="utf-8"))
        sc = np.load(bdir / "scaler_and_grid.npz")
        method = meta["method"]
        loss_mode = meta.get("loss_mode", "ce")
        class_names = list(meta["class_names"])
        coral_thr = meta.get("coral_thresholds")

        torch_state = None
        res_fused = None
        rbf_params = None

        if method == METHOD_BISWEEP_GRU:
            torch_state = torch.load(bdir / "bisweep_gru_state.pt", map_location="cpu", weights_only=False)
        elif method == METHOD_RESCONV1D:
            if (bdir / "resconv1d_state.pt").exists():
                torch_state = torch.load(bdir / "resconv1d_state.pt", map_location="cpu", weights_only=False)
            fz = np.load(bdir / "resconv1d_fused_weights.npz", allow_pickle=True)
            res_fused = {k: fz[k] for k in fz.files if k not in ("scaler_mean", "scaler_std", "freqs_hz", "class_names", "loss_mode")}
        elif method == METHOD_RBF_SVM:
            rz = np.load(bdir / "rbf_svm_weights.npz")
            rbf_params = {
                "n_bins": int(rz["n_bins"][0]),
                "n_proto": int(rz["n_proto"][0]),
                "feat_dim": int(rz["feat_dim"][0]),
                "gamma": float(rz["gamma"][0]),
                "protos": rz["protos"].astype(np.float32),
                "alpha": rz["alpha"].astype(np.float32),
            }

        return cls(
            method=method,
            loss_mode=loss_mode,
            class_names=class_names,
            scaler_mean=sc["scaler_mean"].astype(np.float32),
            scaler_std=sc["scaler_std"].astype(np.float32),
            freqs_hz=sc["freqs_hz"].astype(np.float64),
            metadata=meta,
            torch_state=torch_state,
            coral_thresholds=coral_thr,
            resconv1d_fused=res_fused,
            rbf_params=rbf_params,
            bundle_dir=bdir,
        )


def predict_batch_offline(bundle: EdgeAIModelBundle, X_raw: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    """Ejecuta inferencia offline en PC sobre X_raw [N, 100, 4]. Devuelve (preds, logits, latency_ms_total)."""
    X_sc = ((X_raw - bundle.scaler_mean[None, None, :]) / np.maximum(bundle.scaler_std[None, None, :], 1e-6)).astype(np.float32)
    t0 = time.perf_counter()
    if bundle.method == METHOD_RESCONV1D and bundle.resconv1d_fused is not None:
        logits = forward_resconv1d_fused_np(X_sc, bundle.resconv1d_fused, bundle.loss_mode)
    elif bundle.method == METHOD_BISWEEP_GRU:
        if not TORCH_AVAILABLE:
            raise RuntimeError("PyTorch no está instalado para inferencia offline de BiSweep-GRU.")
        model = BiSweepGRU(X_sc.shape[-1], len(bundle.class_names), hidden_dim=8, loss_mode=bundle.loss_mode)
        model.load_state_dict(bundle.torch_state)
        model.eval()
        with torch.no_grad():
            logits = model(torch.tensor(X_sc)).numpy()
    elif bundle.method == METHOD_RBF_SVM and bundle.rbf_params is not None:
        logits = predict_rbf_svm_scores(X_sc, bundle.rbf_params)
    else:
        raise ValueError(f"Bundle incompleto o método no reconocido: {bundle.method}")
    dt_ms = (time.perf_counter() - t0) * 1000.0
    preds = _predict_logits_np(logits, bundle.loss_mode)
    return preds, logits.astype(np.float32), dt_ms


def predict_single_offline(bundle: EdgeAIModelBundle, freqs_hz: np.ndarray, z_complex: np.ndarray) -> dict[str, Any]:
    """Clasifica un unico espectro crudo en modo Offline PC."""
    kk_rms = lin_kk_rms_pct(freqs_hz, z_complex)
    z_grid = interpolate_spectrum_to_grid(freqs_hz, z_complex, bundle.freqs_hz)
    X_raw = build_features_from_z(z_grid)[None, :, :]
    preds, logits, dt_ms = predict_batch_offline(bundle, X_raw)
    pred_id = int(preds[0])
    lg = logits[0].tolist()
    if bundle.loss_mode == "coral":
        probs = [round(float(1.0 / (1.0 + np.exp(-v))), 4) for v in lg]
    else:
        ex = np.exp(logits[0] - np.max(logits[0]))
        probs = [round(float(v), 4) for v in (ex / np.sum(ex))]
    return {
        "mode": "offline_pc",
        "method": bundle.method,
        "loss_mode": bundle.loss_mode,
        "pred_id": pred_id,
        "pred_label": bundle.class_names[pred_id],
        "logits": [round(float(v), 4) for v in lg],
        "probs": probs,
        "latency_ms": round(dt_ms, 3),
        "kk_rms_pct": round(kk_rms, 2),
    }


# ==============================================================================
# 5. Entrenamiento Offline PC (Split 60/20/20 o Group K-Fold por Lomo)
# ==============================================================================
def _stratified_split(y: np.ndarray, val_ratio: float = 0.20, test_ratio: float = 0.20, seed: int = 42):
    rng = np.random.default_rng(seed)
    tr, va, te = [], [], []
    for cls in np.unique(y):
        ci = np.where(y == cls)[0]
        rng.shuffle(ci)
        n = len(ci)
        nt = max(1, int(round(n * test_ratio))) if n >= 3 else 0
        nv = max(1, int(round(n * val_ratio))) if n >= 5 else 0
        te.append(ci[:nt])
        va.append(ci[nt : nt + nv])
        tr.append(ci[nt + nv :])
    idx_tr = np.concatenate(tr)
    idx_va = np.concatenate(va) if any(len(a) > 0 for a in va) else idx_tr[: max(1, len(idx_tr) // 5)]
    idx_te = np.concatenate(te) if any(len(a) > 0 for a in te) else idx_va
    rng.shuffle(idx_tr); rng.shuffle(idx_va); rng.shuffle(idx_te)
    return idx_tr, idx_va, idx_te


def _make_group_folds(y: np.ndarray, lomos: np.ndarray, n_folds: int = 5, seed: int = 42) -> list[set[str]]:
    rng = np.random.default_rng(seed)
    lomo_cls: dict[str, int] = {}
    for g, c in zip(lomos, y):
        lomo_cls.setdefault(str(g), int(c))
    folds: list[list[str]] = [[] for _ in range(n_folds)]
    for cls in sorted(set(lomo_cls.values())):
        cl = [g for g, c in lomo_cls.items() if c == cls]
        rng.shuffle(cl)
        for i, gid in enumerate(cl):
            folds[i % n_folds].append(gid)
    return [set(f) for f in folds]


def _train_torch_single(
    method: str,
    X_tr: np.ndarray, y_tr: np.ndarray,
    X_va: np.ndarray, y_va: np.ndarray,
    n_classes: int,
    loss_mode: str,
    epochs: int,
    lr: float,
    noise_aug_pct: float,
    seed: int,
    progress_cb: Callable[[int, str], None] | None = None,
    prog_base: int = 0,
    prog_span: int = 90,
):
    if not TORCH_AVAILABLE:
        raise RuntimeError("PyTorch no está disponible en este entorno Python.")
    torch.manual_seed(seed)
    np.random.seed(seed)
    model = (
        BiSweepGRU(X_tr.shape[-1], n_classes, hidden_dim=8, loss_mode=loss_mode)
        if method == METHOD_BISWEEP_GRU
        else ResConv1DLiteRT(X_tr.shape[-1], n_classes, ch=16, loss_mode=loss_mode)
    )
    bs = 16 if len(X_tr) < 300 else (64 if len(X_tr) < 2500 else 128)
    loader = DataLoader(TensorDataset(torch.tensor(X_tr), torch.tensor(y_tr)), batch_size=bs, shuffle=True)
    va_x, va_y = torch.tensor(X_va), torch.tensor(y_va)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=max(epochs, 1), eta_min=lr * 0.05)
    crit = nn.BCEWithLogitsLoss() if loss_mode == "coral" else nn.CrossEntropyLoss()

    best_loss = float("inf")
    best_state = None
    history = {"train_loss": [], "val_loss": [], "val_acc": []}

    for ep in range(1, epochs + 1):
        model.train()
        tr_sum, tr_n = 0.0, 0
        for bx, by in loader:
            if noise_aug_pct > 0.0 and method == METHOD_RESCONV1D:
                bx = bx + torch.randn_like(bx) * (noise_aug_pct / 100.0)
            opt.zero_grad()
            lg = model(bx)
            loss = crit(lg, _coral_targets(by, n_classes)) if loss_mode == "coral" else crit(lg, by)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 2.0)
            opt.step()
            tr_sum += float(loss.item()) * len(by)
            tr_n += len(by)
        sched.step()

        model.eval()
        with torch.no_grad():
            va_lg = model(va_x)
            va_loss = float((crit(va_lg, _coral_targets(va_y, n_classes)) if loss_mode == "coral" else crit(va_lg, va_y)).item())
            va_pred = _predict_logits_np(va_lg.numpy(), loss_mode)
            va_acc = float(np.mean(va_pred == y_va))

        history["train_loss"].append(tr_sum / max(tr_n, 1))
        history["val_loss"].append(va_loss)
        history["val_acc"].append(va_acc)
        if va_loss < best_loss:
            best_loss = va_loss
            best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
        if progress_cb and (ep == 1 or ep % max(1, epochs // 10) == 0 or ep == epochs):
            pct = prog_base + int(prog_span * ep / epochs)
            progress_cb(pct, f"Época {ep}/{epochs} | val_loss={va_loss:.4f} | val_acc={va_acc*100:.1f}%")

    if best_state is not None:
        model.load_state_dict(best_state)
    model.eval()
    return model, history


def train_edge_model(
    dataset: dict[str, Any],
    method: str,
    loss_mode: str = "ce",
    val_scheme: str = "split",   # "split" (60/20/20) o "group_5fold" (5-Fold por lomo)
    epochs: int = 80,
    lr: float = 1.5e-3,
    noise_aug_pct: float = 3.0,
    n_proto: int = 150,
    seed: int = 42,
    save_dir: str | Path | None = None,
    progress_cb: Callable[[int, str], None] | None = None,
) -> dict[str, Any]:
    """Entrena uno de los 3 metodos en PC (Offline) y devuelve el Bundle listo + metricas y matriz de confusion."""
    X, y, lomos, class_names = dataset["X"], dataset["y"], dataset["lomos"], dataset["class_names"]
    n_cls = len(class_names)
    eff_loss_mode = "ce" if method == METHOD_RBF_SVM else loss_mode
    t0 = time.perf_counter()

    history: dict[str, list[float]] = {"train_loss": [], "val_loss": [], "val_acc": []}

    if val_scheme == "group_5fold":
        n_unique_lomos = len(set(lomos.tolist()))
        n_folds = min(5, max(2, n_unique_lomos))
        folds = _make_group_folds(y, lomos, n_folds=n_folds, seed=seed)
        n_logits = (n_cls - 1) if eff_loss_mode == "coral" else n_cls
        oof_logits = np.zeros((len(y), n_logits), dtype=np.float32)

        for fi, te_set in enumerate(folds):
            te_m = np.array([str(g) in te_set for g in lomos])
            tr_m = ~te_m
            if not np.any(te_m) or not np.any(tr_m):
                continue
            mu = X[tr_m].mean(axis=(0, 1), keepdims=True)
            sd = np.maximum(X[tr_m].std(axis=(0, 1), keepdims=True), 1e-6)
            X_tr_s = ((X[tr_m] - mu) / sd).astype(np.float32)
            X_te_s = ((X[te_m] - mu) / sd).astype(np.float32)
            if progress_cb:
                progress_cb(int(80 * fi / n_folds), f"Group CV Fold {fi+1}/{n_folds}...")
            if method == METHOD_RBF_SVM:
                rbf = fit_rbf_svm_model(X_tr_s, y[tr_m], n_cls, n_proto=n_proto, seed=seed + fi)
                oof_logits[te_m] = predict_rbf_svm_scores(X_te_s, rbf)
            else:
                m_f, _ = _train_torch_single(
                    method, X_tr_s, y[tr_m], X_te_s, y[te_m], n_cls, eff_loss_mode,
                    epochs=epochs, lr=lr, noise_aug_pct=noise_aug_pct, seed=seed + fi,
                )
                with torch.no_grad():
                    oof_logits[te_m] = m_f(torch.tensor(X_te_s)).numpy()

        oof_preds = _predict_logits_np(oof_logits, eff_loss_mode)
        eval_metrics = compute_classification_metrics(y, oof_preds, class_names)

        # Entrenar modelo final con el 100% de los datos limpios para despliegue
        if progress_cb:
            progress_cb(85, "Entrenando modelo final con el 100% de los datos para despliegue...")
        sc_mean = X.mean(axis=(0, 1)).astype(np.float32)
        sc_std = np.maximum(X.std(axis=(0, 1)), 1e-6).astype(np.float32)
        X_all_s = ((X - sc_mean[None, None, :]) / sc_std[None, None, :]).astype(np.float32)
        if method == METHOD_RBF_SVM:
            rbf_final = fit_rbf_svm_model(X_all_s, y, n_cls, n_proto=n_proto, seed=seed)
            final_model = None
        else:
            final_model, history = _train_torch_single(
                method, X_all_s, y, X_all_s, y, n_cls, eff_loss_mode,
                epochs=epochs, lr=lr, noise_aug_pct=noise_aug_pct, seed=seed,
            )
            rbf_final = None
    else:
        idx_tr, idx_va, idx_te = _stratified_split(y, 0.20, 0.20, seed=seed)
        sc_mean = X[idx_tr].mean(axis=(0, 1)).astype(np.float32)
        sc_std = np.maximum(X[idx_tr].std(axis=(0, 1)), 1e-6).astype(np.float32)
        X_tr_s = ((X[idx_tr] - sc_mean[None, None, :]) / sc_std[None, None, :]).astype(np.float32)
        X_va_s = ((X[idx_va] - sc_mean[None, None, :]) / sc_std[None, None, :]).astype(np.float32)
        X_te_s = ((X[idx_te] - sc_mean[None, None, :]) / sc_std[None, None, :]).astype(np.float32)

        if method == METHOD_RBF_SVM:
            if progress_cb:
                progress_cb(30, "Ajustando RBF-SVM (selección óptima de gamma y lambda)...")
            rbf_final = fit_rbf_svm_model(X_tr_s, y[idx_tr], n_cls, n_proto=n_proto, X_val=X_va_s, y_val=y[idx_va], seed=seed)
            te_logits = predict_rbf_svm_scores(X_te_s, rbf_final)
            final_model = None
        else:
            final_model, history = _train_torch_single(
                method, X_tr_s, y[idx_tr], X_va_s, y[idx_va], n_cls, eff_loss_mode,
                epochs=epochs, lr=lr, noise_aug_pct=noise_aug_pct, seed=seed,
                progress_cb=progress_cb, prog_base=5, prog_span=88,
            )
            with torch.no_grad():
                te_logits = final_model(torch.tensor(X_te_s)).numpy()
            rbf_final = None
        te_preds = _predict_logits_np(te_logits, eff_loss_mode)
        eval_metrics = compute_classification_metrics(y[idx_te], te_preds, class_names)

    dt_s = round(time.perf_counter() - t0, 2)

    coral_thr = None
    torch_state = None
    res_fused = None
    if final_model is not None:
        torch_state = {k: v.detach().cpu().clone() for k, v in final_model.state_dict().items()}
        if eff_loss_mode == "coral":
            coral_thr = final_model.get_coral_thresholds().detach().cpu().numpy().tolist()
        if method == METHOD_RESCONV1D:
            res_fused = extract_resconv1d_fused(final_model)

    bundle = EdgeAIModelBundle(
        method=method,
        loss_mode=eff_loss_mode,
        class_names=class_names,
        scaler_mean=sc_mean,
        scaler_std=sc_std,
        freqs_hz=dataset["freqs_hz"],
        metadata={
            "val_scheme": val_scheme,
            "train_time_s": dt_s,
            "source_path": dataset.get("source_path", ""),
            "n_samples_total": int(len(y)),
            "n_lomos_total": int(len(set(lomos.tolist()))),
            "eval_metrics": eval_metrics,
        },
        torch_state=torch_state,
        coral_thresholds=coral_thr,
        resconv1d_fused=res_fused,
        rbf_params=rbf_final,
    )

    if save_dir is not None:
        bundle.save(save_dir)
    if progress_cb:
        progress_cb(100, f"Entrenamiento finalizado en {dt_s:.1f}s | Acc={eval_metrics['accuracy']*100:.2f}% | QWK={eval_metrics['qwk']:.3f}")

    return {
        "bundle": bundle,
        "metrics": eval_metrics,
        "history": history,
        "train_time_s": dt_s,
    }
