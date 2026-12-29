"""
Generador de Ejecutables C99 ARM y Cliente SSH Edge para Red Pitaya Gen 2
=========================================================================
Proyecto CIAICO — Puente de despliegue y clasificacion Online Edge desde `miopatia.py`.

Funcionalidades:
  1. Exportacion directa de cualquier `EdgeAIModelBundle` (BiSweep-GRU Q8.8,
     ResConv1D-LiteRT FP32 BN-fusionado o RBF-SVM Nystrom FP32) a un paquete
     C99 autocontenido (0 dependencias externas, compilable con `gcc -O3 -std=c99`).
  2. Ejecutable ARM unificado `ciaico_edge_infer` con protocolo JSON:
       - `--stdin`       : clasifica 1 espectro [100x4] y devuelve JSON con latencia ARM
       - `--batch-stdin` : clasifica N espectros en 1 unica llamada SSH (Matriz de Confusion Online)
       - `--bench [N]`   : mide latencia real en ARM Cortex-A9 (media, p50, p99)
  3. Transferencia SFTP, compilacion remota con NEON (`-mcpu=cortex-a9 -mfpu=neon`)
     e inferencia Online Edge reutilizando la sesion SSH de `MIOPATIA_visa.VISA`.
"""

from __future__ import annotations

import json
import posixpath
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import numpy as np

from edge_ai_core import (
    EdgeAIModelBundle,
    METHOD_BISWEEP_GRU,
    METHOD_RBF_SVM,
    METHOD_RESCONV1D,
    build_features_from_z,
    interpolate_spectrum_to_grid,
    lin_kk_rms_pct,
)


DEFAULT_REMOTE_BASE = "/root/ciaico_edge_ai"


# ==============================================================================
# 1. Utilidades de formato C99 y cuantizacion Q8.8 bit-accurate
# ==============================================================================
def _fmt_float_array(name: str, arr: np.ndarray, cols: int = 8) -> str:
    flat = np.asarray(arr, dtype=np.float32).ravel()
    lines = [f"static const float {name}[{len(flat)}] = {{"]
    for i in range(0, len(flat), cols):
        chunk = ", ".join(f"{float(v):.7e}f" for v in flat[i : i + cols])
        comma = "," if i + cols < len(flat) else ""
        lines.append(f"    {chunk}{comma}")
    lines.append("};")
    return "\n".join(lines)


def _fmt_int16_array(name: str, arr: np.ndarray, cols: int = 12) -> str:
    flat = np.asarray(arr, dtype=np.int16).ravel()
    lines = [f"static const int16_t {name}[{len(flat)}] = {{"]
    for i in range(0, len(flat), cols):
        chunk = ", ".join(f"{int(v):6d}" for v in flat[i : i + cols])
        comma = "," if i + cols < len(flat) else ""
        lines.append(f"    {chunk}{comma}")
    lines.append("};")
    return "\n".join(lines)


def _fmt_string_array(name: str, items: list[str]) -> str:
    escaped = [json.dumps(str(s), ensure_ascii=True) for s in items]
    return f"static const char *{name}[{len(items)}] = {{ " + ", ".join(escaped) + " };"


def _quantize_q88(arr: np.ndarray, frac_bits: int = 8) -> np.ndarray:
    scale = float(1 << frac_bits)
    q = np.rint(np.asarray(arr, dtype=np.float64) * scale)
    return np.clip(q, -32768, 32767).astype(np.int16)


def _extract_coral_thresholds(bundle: EdgeAIModelBundle) -> np.ndarray:
    if bundle.coral_thresholds is not None and len(bundle.coral_thresholds) > 0:
        return np.asarray(bundle.coral_thresholds, dtype=np.float32)
    if bundle.resconv1d_fused is not None and "coral_thresholds" in bundle.resconv1d_fused:
        return np.asarray(bundle.resconv1d_fused["coral_thresholds"], dtype=np.float32)
    if bundle.torch_state is not None and "coral_t0" in bundle.torch_state:
        t0 = bundle.torch_state["coral_t0"].detach().cpu().numpy().astype(np.float64)
        deltas = bundle.torch_state.get("coral_deltas")
        if deltas is None:
            return t0.astype(np.float32)
        d_np = deltas.detach().cpu().numpy().astype(np.float64)
        gaps = np.log1p(np.exp(np.clip(d_np, -40.0, 40.0))) + 1e-3
        return np.concatenate([t0, t0 + np.cumsum(gaps)]).astype(np.float32)
    raise ValueError("El modelo está marcado como CORAL pero no contiene umbrales `coral_thresholds`.")


# ==============================================================================
# 2. Exportadores de cabeceras de pesos (`weights.h`) para los 3 metodos
# ==============================================================================
def build_resconv1d_weights_header(bundle: EdgeAIModelBundle) -> str:
    if bundle.resconv1d_fused is None:
        raise ValueError("El bundle ResConv1D no contiene pesos BN-fusionados (`resconv1d_fused`).")
    fz = bundle.resconv1d_fused
    n_freqs = int(len(bundle.freqs_hz))
    c_in = int(len(bundle.scaler_mean))
    ch = int(fz["stem_w"].shape[0])
    n_classes = int(len(bundle.class_names))
    is_coral = 1 if bundle.loss_mode == "coral" else 0
    n_logits = (n_classes - 1) if is_coral else n_classes
    inv_std = (1.0 / np.maximum(bundle.scaler_std.astype(np.float64), 1e-6)).astype(np.float32)

    parts = [
        "/* Autogenerado por Centro de Operaciones IA / Edge (Proyecto CIAICO) */",
        "#pragma once",
        "#include <stdint.h>",
        "",
        f'#define CIAICO_METHOD_NAME "{METHOD_RESCONV1D}"',
        f'#define CIAICO_LOSS_MODE "{bundle.loss_mode}"',
        f"#define RESCONV1D_N_FREQS {n_freqs}",
        f"#define RESCONV1D_C_IN {c_in}",
        f"#define RESCONV1D_CH {ch}",
        f"#define RESCONV1D_N_CLASSES {n_classes}",
        f"#define RESCONV1D_IS_CORAL {is_coral}",
        f"#define RESCONV1D_N_LOGITS {n_logits}",
        "#define CIAICO_N_FREQS RESCONV1D_N_FREQS",
        "#define CIAICO_C_IN RESCONV1D_C_IN",
        "#define CIAICO_N_CLASSES RESCONV1D_N_CLASSES",
        "#define CIAICO_N_LOGITS RESCONV1D_N_LOGITS",
        "",
        _fmt_string_array("CIAICO_CLASS_NAMES", bundle.class_names),
        _fmt_float_array("RESCONV1D_SCALER_MEAN", bundle.scaler_mean),
        _fmt_float_array("RESCONV1D_SCALER_INV_STD", inv_std),
        "",
        _fmt_float_array("RESCONV1D_STEM_W", fz["stem_w"]),
        _fmt_float_array("RESCONV1D_STEM_B", fz["stem_b"]),
    ]
    for i in range(1, 5):
        parts.append(_fmt_float_array(f"RESCONV1D_B{i}_C1_W", fz[f"b{i}_c1_w"]))
        parts.append(_fmt_float_array(f"RESCONV1D_B{i}_C1_B", fz[f"b{i}_c1_b"]))
        parts.append(_fmt_float_array(f"RESCONV1D_B{i}_C2_W", fz[f"b{i}_c2_w"]))
        parts.append(_fmt_float_array(f"RESCONV1D_B{i}_C2_B", fz[f"b{i}_c2_b"]))
    parts.append(_fmt_float_array("RESCONV1D_HEAD_FC_W", fz["head_fc_w"]))
    parts.append(_fmt_float_array("RESCONV1D_HEAD_FC_B", fz["head_fc_b"]))
    parts.append(_fmt_float_array("RESCONV1D_CLASSIFIER_W", fz["classifier_w"]))
    if is_coral:
        thr = _extract_coral_thresholds(bundle)
        parts.append(_fmt_float_array("RESCONV1D_CORAL_THRESHOLDS", thr))
    else:
        parts.append(_fmt_float_array("RESCONV1D_CLASSIFIER_B", fz["classifier_b"]))
    parts.append("")
    return "\n".join(parts)


def build_bisweep_gru_weights_header(bundle: EdgeAIModelBundle, frac_bits: int = 8, lut_size: int = 512, lut_xmax: float = 8.0) -> str:
    if bundle.torch_state is None:
        raise ValueError("El bundle BiSweep-GRU no contiene `torch_state`.")
    st = bundle.torch_state
    n_freqs = int(len(bundle.freqs_hz))
    c_in = int(len(bundle.scaler_mean))
    n_classes = int(len(bundle.class_names))
    is_coral = 1 if bundle.loss_mode == "coral" else 0
    n_logits = (n_classes - 1) if is_coral else n_classes
    one_q = 1 << frac_bits
    lut_xmax_q = int(round(lut_xmax * one_q))
    inv_std = (1.0 / np.maximum(bundle.scaler_std.astype(np.float64), 1e-6)).astype(np.float32)

    xs = np.linspace(-lut_xmax, lut_xmax, lut_size, dtype=np.float64)
    sig_lut_q = _quantize_q88(1.0 / (1.0 + np.exp(-xs)), frac_bits=frac_bits)
    tanh_lut_q = _quantize_q88(np.tanh(xs), frac_bits=frac_bits)

    def _t(key: str) -> np.ndarray:
        val = st[key]
        return val.detach().cpu().numpy() if hasattr(val, "detach") else np.asarray(val)

    parts = [
        "/* Autogenerado por Centro de Operaciones IA / Edge (Proyecto CIAICO) — Q8.8 bit-accurate */",
        "#pragma once",
        "#include <stdint.h>",
        "",
        f'#define CIAICO_METHOD_NAME "{METHOD_BISWEEP_GRU}"',
        f'#define CIAICO_LOSS_MODE "{bundle.loss_mode}"',
        f"#define BISWEEP_FRAC_BITS {frac_bits}",
        f"#define BISWEEP_ONE_Q {one_q}",
        f"#define BISWEEP_LUT_SIZE {lut_size}",
        f"#define BISWEEP_LUT_XMAX_Q {lut_xmax_q}",
        f"#define BISWEEP_N_FREQS {n_freqs}",
        f"#define BISWEEP_C_IN {c_in}",
        f"#define BISWEEP_N_CLASSES {n_classes}",
        f"#define BISWEEP_IS_CORAL {is_coral}",
        f"#define BISWEEP_N_LOGITS {n_logits}",
        "#define CIAICO_N_FREQS BISWEEP_N_FREQS",
        "#define CIAICO_C_IN BISWEEP_C_IN",
        "#define CIAICO_N_CLASSES BISWEEP_N_CLASSES",
        "#define CIAICO_N_LOGITS BISWEEP_N_LOGITS",
        "",
        _fmt_string_array("CIAICO_CLASS_NAMES", bundle.class_names),
        _fmt_float_array("BISWEEP_SCALER_MEAN", bundle.scaler_mean),
        _fmt_float_array("BISWEEP_SCALER_INV_STD", inv_std),
        "",
        _fmt_int16_array("SIGMOID_LUT_Q", sig_lut_q),
        _fmt_int16_array("TANH_LUT_Q", tanh_lut_q),
        "",
        _fmt_int16_array("FORWARD_GRU_WEIGHT_IH_L0_Q", _quantize_q88(_t("forward_gru.weight_ih_l0"), frac_bits)),
        _fmt_int16_array("FORWARD_GRU_WEIGHT_HH_L0_Q", _quantize_q88(_t("forward_gru.weight_hh_l0"), frac_bits)),
        _fmt_int16_array("FORWARD_GRU_BIAS_IH_L0_Q", _quantize_q88(_t("forward_gru.bias_ih_l0"), frac_bits)),
        _fmt_int16_array("FORWARD_GRU_BIAS_HH_L0_Q", _quantize_q88(_t("forward_gru.bias_hh_l0"), frac_bits)),
        _fmt_int16_array("BACKWARD_GRU_WEIGHT_IH_L0_Q", _quantize_q88(_t("backward_gru.weight_ih_l0"), frac_bits)),
        _fmt_int16_array("BACKWARD_GRU_WEIGHT_HH_L0_Q", _quantize_q88(_t("backward_gru.weight_hh_l0"), frac_bits)),
        _fmt_int16_array("BACKWARD_GRU_BIAS_IH_L0_Q", _quantize_q88(_t("backward_gru.bias_ih_l0"), frac_bits)),
        _fmt_int16_array("BACKWARD_GRU_BIAS_HH_L0_Q", _quantize_q88(_t("backward_gru.bias_hh_l0"), frac_bits)),
        _fmt_int16_array("HEAD_FC_WEIGHT_Q", _quantize_q88(_t("head_fc.weight"), frac_bits)),
        _fmt_int16_array("HEAD_FC_BIAS_Q", _quantize_q88(_t("head_fc.bias"), frac_bits)),
        _fmt_int16_array("CLASSIFIER_WEIGHT_Q", _quantize_q88(_t("classifier.weight"), frac_bits)),
    ]
    if is_coral:
        thr = _extract_coral_thresholds(bundle)
        parts.append(_fmt_int16_array("CORAL_THRESHOLDS_Q", _quantize_q88(thr, frac_bits)))
    else:
        parts.append(_fmt_int16_array("CLASSIFIER_BIAS_Q", _quantize_q88(_t("classifier.bias"), frac_bits)))
    parts.append("")
    return "\n".join(parts)


def build_rbf_svm_weights_header(bundle: EdgeAIModelBundle) -> str:
    if bundle.rbf_params is None:
        raise ValueError("El bundle RBF-SVM no contiene `rbf_params`.")
    rp = bundle.rbf_params
    n_freqs = int(len(bundle.freqs_hz))
    c_in = int(len(bundle.scaler_mean))
    n_classes = int(len(bundle.class_names))
    inv_std = (1.0 / np.maximum(bundle.scaler_std.astype(np.float64), 1e-6)).astype(np.float32)

    parts = [
        "/* Autogenerado por Centro de Operaciones IA / Edge (Proyecto CIAICO) — RBF-SVM Nystrom */",
        "#pragma once",
        "#include <stdint.h>",
        "",
        f'#define CIAICO_METHOD_NAME "{METHOD_RBF_SVM}"',
        f'#define CIAICO_LOSS_MODE "{bundle.loss_mode}"',
        f"#define RBF_N_FREQS {n_freqs}",
        f"#define RBF_C_IN {c_in}",
        f"#define RBF_N_BINS {int(rp['n_bins'])}",
        f"#define RBF_N_PROTO {int(rp['n_proto'])}",
        f"#define RBF_FEAT_DIM {int(rp['feat_dim'])}",
        f"#define RBF_N_CLASSES {n_classes}",
        f"#define RBF_GAMMA {float(rp['gamma']):.8e}f",
        "#define CIAICO_N_FREQS RBF_N_FREQS",
        "#define CIAICO_C_IN RBF_C_IN",
        "#define CIAICO_N_CLASSES RBF_N_CLASSES",
        "#define CIAICO_N_LOGITS RBF_N_CLASSES",
        "",
        _fmt_string_array("CIAICO_CLASS_NAMES", bundle.class_names),
        _fmt_float_array("RBF_SCALER_MEAN", bundle.scaler_mean),
        _fmt_float_array("RBF_SCALER_INV_STD", inv_std),
        "",
        _fmt_float_array("RBF_PROTOS", rp["protos"]),
        _fmt_float_array("RBF_ALPHA", rp["alpha"]),
        "",
    ]
    return "\n".join(parts)


# ==============================================================================
# 3. Motores C99 embebidos (0 warnings con -Wall -Wextra -Werror) y CLI JSON
# ==============================================================================
_RESCONV1D_INFER_H = r"""/* Motor C99 puro ResConv1D-LiteRT (BN fusionado, ReLU) — Red Pitaya ARM Cortex-A9 */
#pragma once
#include <stddef.h>

static inline float rc1d_relu(float v) { return v > 0.0f ? v : 0.0f; }

static inline void rc1d_conv1d_same(
    const float *in_cl, int c_in, int L,
    const float *w_oik, const float *b_o,
    int c_out, int K, int dilation, int apply_relu, float *out_cl
) {
    const int pad = dilation * (K - 1) / 2;
    for (int oc = 0; oc < c_out; ++oc) {
        float *dst = out_cl + (size_t)oc * (size_t)L;
        const float bias = b_o[oc];
        for (int t = 0; t < L; ++t) dst[t] = bias;
        const float *w_oc = w_oik + (size_t)oc * (size_t)(c_in * K);
        for (int ic = 0; ic < c_in; ++ic) {
            const float *src = in_cl + (size_t)ic * (size_t)L;
            const float *w_k = w_oc + (size_t)ic * (size_t)K;
            for (int k = 0; k < K; ++k) {
                const float wk = w_k[k];
                const int shift = k * dilation - pad;
                int t_start = shift < 0 ? -shift : 0;
                int t_end = L - (shift > 0 ? shift : 0);
                for (int t = t_start; t < t_end; ++t) {
                    dst[t] += wk * src[t + shift];
                }
            }
        }
        if (apply_relu) {
            for (int t = 0; t < L; ++t) dst[t] = rc1d_relu(dst[t]);
        }
    }
}

static inline void rc1d_resblock(
    float *x_cl, float *tmp1_cl, float *tmp2_cl,
    const float *w1, const float *b1, const float *w2, const float *b2, int dilation
) {
    const int ch = RESCONV1D_CH;
    const int L = RESCONV1D_N_FREQS;
    rc1d_conv1d_same(x_cl, ch, L, w1, b1, ch, 3, dilation, 1, tmp1_cl);
    rc1d_conv1d_same(tmp1_cl, ch, L, w2, b2, ch, 3, dilation, 0, tmp2_cl);
    const int total = ch * L;
    for (int i = 0; i < total; ++i) x_cl[i] = rc1d_relu(x_cl[i] + tmp2_cl[i]);
}

static inline int resconv1d_infer_scaled(const float *x_scaled_fc, float *logits_out) {
    const int F = RESCONV1D_N_FREQS;
    const int C = RESCONV1D_C_IN;
    const int CH = RESCONV1D_CH;
    float x_cf[RESCONV1D_C_IN * RESCONV1D_N_FREQS];
    float h_cl[RESCONV1D_CH * RESCONV1D_N_FREQS];
    float tmp1[RESCONV1D_CH * RESCONV1D_N_FREQS];
    float tmp2[RESCONV1D_CH * RESCONV1D_N_FREQS];

    for (int t = 0; t < F; ++t)
        for (int c = 0; c < C; ++c)
            x_cf[c * F + t] = x_scaled_fc[t * C + c];

    rc1d_conv1d_same(x_cf, C, F, RESCONV1D_STEM_W, RESCONV1D_STEM_B, CH, 5, 1, 1, h_cl);
    rc1d_resblock(h_cl, tmp1, tmp2, RESCONV1D_B1_C1_W, RESCONV1D_B1_C1_B, RESCONV1D_B1_C2_W, RESCONV1D_B1_C2_B, 1);
    rc1d_resblock(h_cl, tmp1, tmp2, RESCONV1D_B2_C1_W, RESCONV1D_B2_C1_B, RESCONV1D_B2_C2_W, RESCONV1D_B2_C2_B, 2);
    rc1d_resblock(h_cl, tmp1, tmp2, RESCONV1D_B3_C1_W, RESCONV1D_B3_C1_B, RESCONV1D_B3_C2_W, RESCONV1D_B3_C2_B, 4);
    rc1d_resblock(h_cl, tmp1, tmp2, RESCONV1D_B4_C1_W, RESCONV1D_B4_C1_B, RESCONV1D_B4_C2_W, RESCONV1D_B4_C2_B, 8);

    float feat[2 * RESCONV1D_CH];
    const float inv_f = 1.0f / (float)F;
    for (int c = 0; c < CH; ++c) {
        const float *row = h_cl + c * F;
        float sum = 0.0f, mx = row[0];
        for (int t = 0; t < F; ++t) {
            float v = row[t];
            sum += v;
            if (v > mx) mx = v;
        }
        feat[c] = sum * inv_f;
        feat[CH + c] = mx;
    }

    float z[16];
    for (int i = 0; i < 16; ++i) {
        const float *w_row = RESCONV1D_HEAD_FC_W + i * (2 * CH);
        float acc = RESCONV1D_HEAD_FC_B[i];
        for (int j = 0; j < 2 * CH; ++j) acc += w_row[j] * feat[j];
        z[i] = rc1d_relu(acc);
    }

#if RESCONV1D_IS_CORAL
    float score = 0.0f;
    for (int j = 0; j < 16; ++j) score += RESCONV1D_CLASSIFIER_W[j] * z[j];
    int pred = 0;
    for (int k = 0; k < RESCONV1D_N_LOGITS; ++k) {
        float lg = score - RESCONV1D_CORAL_THRESHOLDS[k];
        if (logits_out) logits_out[k] = lg;
        if (lg > 0.0f) pred += 1;
    }
    return pred;
#else
    int best_c = 0;
    float best_v = -1e30f;
    for (int c = 0; c < RESCONV1D_N_CLASSES; ++c) {
        const float *w_row = RESCONV1D_CLASSIFIER_W + c * 16;
        float acc = RESCONV1D_CLASSIFIER_B[c];
        for (int j = 0; j < 16; ++j) acc += w_row[j] * z[j];
        if (logits_out) logits_out[c] = acc;
        if (acc > best_v) { best_v = acc; best_c = c; }
    }
    return best_c;
#endif
}

static inline int ciaico_infer_raw(const float *x_raw_fc, float *logits_out) {
    float x_sc[RESCONV1D_N_FREQS * RESCONV1D_C_IN];
    for (int t = 0; t < RESCONV1D_N_FREQS; ++t) {
        for (int c = 0; c < RESCONV1D_C_IN; ++c) {
            int idx = t * RESCONV1D_C_IN + c;
            x_sc[idx] = (x_raw_fc[idx] - RESCONV1D_SCALER_MEAN[c]) * RESCONV1D_SCALER_INV_STD[c];
        }
    }
    return resconv1d_infer_scaled(x_sc, logits_out);
}
"""

_BISWEEP_GRU_INFER_H = r"""/* Motor C99 bit-accurate Q8.8 (int16_t + LUT 512) para BiSweep-GRU — Red Pitaya ARM Cortex-A9 */
#pragma once
#include <math.h>
#include <stdint.h>

#define BSG_H 8
#define BSG_C 4
#define BSG_HALF (1 << (BISWEEP_FRAC_BITS - 1))

static inline int16_t bsg_sat16(int32_t v) {
    if (v > 32767) return 32767;
    if (v < -32768) return -32768;
    return (int16_t)v;
}

static inline int16_t bsg_qmul(int16_t a, int16_t b) {
    int32_t prod = (int32_t)a * (int32_t)b;
    return bsg_sat16((prod + BSG_HALF) >> BISWEEP_FRAC_BITS);
}

static inline int16_t bsg_lut_lookup(const int16_t *lut, int16_t x_q) {
    int32_t xc = (int32_t)x_q;
    if (xc < -BISWEEP_LUT_XMAX_Q) xc = -BISWEEP_LUT_XMAX_Q;
    if (xc >  BISWEEP_LUT_XMAX_Q) xc =  BISWEEP_LUT_XMAX_Q;
    const int32_t num = (xc + BISWEEP_LUT_XMAX_Q) * (BISWEEP_LUT_SIZE - 1);
    const int32_t den = 2 * BISWEEP_LUT_XMAX_Q;
    int32_t idx = (num + den / 2) / den;
    if (idx < 0) idx = 0;
    if (idx >= BISWEEP_LUT_SIZE) idx = BISWEEP_LUT_SIZE - 1;
    return lut[idx];
}

static inline void bsg_run_branch(
    const int16_t *x_q, int n_freqs, int reverse,
    const int16_t *w_ih, const int16_t *w_hh,
    const int16_t *b_ih, const int16_t *b_hh, int16_t *h_out
) {
    int16_t h[BSG_H] = {0, 0, 0, 0, 0, 0, 0, 0};
    int16_t b_r[BSG_H], b_z[BSG_H];
    for (int i = 0; i < BSG_H; ++i) {
        b_r[i] = bsg_sat16((int32_t)b_ih[i] + (int32_t)b_hh[i]);
        b_z[i] = bsg_sat16((int32_t)b_ih[BSG_H + i] + (int32_t)b_hh[BSG_H + i]);
    }
    for (int step = 0; step < n_freqs; ++step) {
        const int t = reverse ? (n_freqs - 1 - step) : step;
        const int16_t *xt = x_q + t * BSG_C;
        int16_t h_next[BSG_H];
        for (int i = 0; i < BSG_H; ++i) {
            int32_t acc_in = 0, acc_rec = 0;
            const int16_t *wir = w_ih + i * BSG_C;
            const int16_t *whr = w_hh + i * BSG_H;
            for (int c = 0; c < BSG_C; ++c) acc_in += (int32_t)xt[c] * (int32_t)wir[c];
            for (int j = 0; j < BSG_H; ++j) acc_rec += (int32_t)h[j] * (int32_t)whr[j];
            int16_t r_in = bsg_sat16(((acc_in + BSG_HALF) >> BISWEEP_FRAC_BITS) + b_r[i]);
            int16_t r_rc = bsg_sat16((acc_rec + BSG_HALF) >> BISWEEP_FRAC_BITS);
            int16_t r_t = bsg_lut_lookup(SIGMOID_LUT_Q, bsg_sat16((int32_t)r_in + (int32_t)r_rc));

            acc_in = 0; acc_rec = 0;
            const int16_t *wiz = w_ih + (BSG_H + i) * BSG_C;
            const int16_t *whz = w_hh + (BSG_H + i) * BSG_H;
            for (int c = 0; c < BSG_C; ++c) acc_in += (int32_t)xt[c] * (int32_t)wiz[c];
            for (int j = 0; j < BSG_H; ++j) acc_rec += (int32_t)h[j] * (int32_t)whz[j];
            int16_t z_in = bsg_sat16(((acc_in + BSG_HALF) >> BISWEEP_FRAC_BITS) + b_z[i]);
            int16_t z_rc = bsg_sat16((acc_rec + BSG_HALF) >> BISWEEP_FRAC_BITS);
            int16_t z_t = bsg_lut_lookup(SIGMOID_LUT_Q, bsg_sat16((int32_t)z_in + (int32_t)z_rc));

            acc_in = 0; acc_rec = 0;
            const int16_t *win = w_ih + (2 * BSG_H + i) * BSG_C;
            const int16_t *whn = w_hh + (2 * BSG_H + i) * BSG_H;
            for (int c = 0; c < BSG_C; ++c) acc_in += (int32_t)xt[c] * (int32_t)win[c];
            for (int j = 0; j < BSG_H; ++j) acc_rec += (int32_t)h[j] * (int32_t)whn[j];
            int16_t n_in = bsg_sat16(((acc_in + BSG_HALF) >> BISWEEP_FRAC_BITS) + b_ih[2 * BSG_H + i]);
            int16_t n_rc = bsg_sat16(((acc_rec + BSG_HALF) >> BISWEEP_FRAC_BITS) + b_hh[2 * BSG_H + i]);
            int16_t n_t = bsg_lut_lookup(TANH_LUT_Q, bsg_sat16((int32_t)n_in + (int32_t)bsg_qmul(r_t, n_rc)));

            int16_t one_m_z = (int16_t)(BISWEEP_ONE_Q - z_t);
            h_next[i] = bsg_sat16((int32_t)bsg_qmul(one_m_z, n_t) + (int32_t)bsg_qmul(z_t, h[i]));
        }
        for (int i = 0; i < BSG_H; ++i) h[i] = h_next[i];
    }
    for (int i = 0; i < BSG_H; ++i) h_out[i] = h[i];
}

static inline int bisweep_gru_q88_infer(const int16_t *x_scaled_q88, int n_freqs, int16_t *logits_out) {
    int16_t emb[16];
    bsg_run_branch(x_scaled_q88, n_freqs, 0,
        FORWARD_GRU_WEIGHT_IH_L0_Q, FORWARD_GRU_WEIGHT_HH_L0_Q,
        FORWARD_GRU_BIAS_IH_L0_Q, FORWARD_GRU_BIAS_HH_L0_Q, emb);
    bsg_run_branch(x_scaled_q88, n_freqs, 1,
        BACKWARD_GRU_WEIGHT_IH_L0_Q, BACKWARD_GRU_WEIGHT_HH_L0_Q,
        BACKWARD_GRU_BIAS_IH_L0_Q, BACKWARD_GRU_BIAS_HH_L0_Q, emb + 8);

    int16_t fc_act[16];
    for (int i = 0; i < 16; ++i) {
        int32_t acc = 0;
        const int16_t *w_row = HEAD_FC_WEIGHT_Q + i * 16;
        for (int j = 0; j < 16; ++j) acc += (int32_t)emb[j] * (int32_t)w_row[j];
        int16_t pre = bsg_sat16(((acc + BSG_HALF) >> BISWEEP_FRAC_BITS) + HEAD_FC_BIAS_Q[i]);
        fc_act[i] = bsg_lut_lookup(TANH_LUT_Q, pre);
    }

#if BISWEEP_IS_CORAL
    int32_t acc_g = 0;
    for (int j = 0; j < 16; ++j) acc_g += (int32_t)fc_act[j] * (int32_t)CLASSIFIER_WEIGHT_Q[j];
    int16_t g_q = bsg_sat16((acc_g + BSG_HALF) >> BISWEEP_FRAC_BITS);
    int pred = 0;
    for (int k = 0; k < BISWEEP_N_LOGITS; ++k) {
        int16_t lg = bsg_sat16((int32_t)g_q - (int32_t)CORAL_THRESHOLDS_Q[k]);
        if (logits_out) logits_out[k] = lg;
        if (g_q > CORAL_THRESHOLDS_Q[k]) pred += 1;
    }
    return pred;
#else
    int best_c = 0;
    int16_t best_v = -32768;
    for (int c = 0; c < BISWEEP_N_CLASSES; ++c) {
        int32_t acc = 0;
        const int16_t *w_row = CLASSIFIER_WEIGHT_Q + c * 16;
        for (int j = 0; j < 16; ++j) acc += (int32_t)fc_act[j] * (int32_t)w_row[j];
        int16_t lg = bsg_sat16(((acc + BSG_HALF) >> BISWEEP_FRAC_BITS) + CLASSIFIER_BIAS_Q[c]);
        if (logits_out) logits_out[c] = lg;
        if (c == 0 || lg > best_v) { best_v = lg; best_c = c; }
    }
    return best_c;
#endif
}

static inline int ciaico_infer_raw(const float *x_raw_fc, float *logits_out) {
    int16_t x_q[BISWEEP_N_FREQS * BISWEEP_C_IN];
    for (int t = 0; t < BISWEEP_N_FREQS; ++t) {
        for (int c = 0; c < BISWEEP_C_IN; ++c) {
            int idx = t * BISWEEP_C_IN + c;
            float sc = (x_raw_fc[idx] - BISWEEP_SCALER_MEAN[c]) * BISWEEP_SCALER_INV_STD[c];
            x_q[idx] = bsg_sat16((int32_t)lrintf(sc * (float)BISWEEP_ONE_Q));
        }
    }
    int16_t lg_q[BISWEEP_N_LOGITS];
    int pred = bisweep_gru_q88_infer(x_q, BISWEEP_N_FREQS, lg_q);
    if (logits_out) {
        const float inv_q = 1.0f / (float)BISWEEP_ONE_Q;
        for (int k = 0; k < BISWEEP_N_LOGITS; ++k) logits_out[k] = (float)lg_q[k] * inv_q;
    }
    return pred;
}
"""

_RBF_SVM_INFER_H = r"""/* Motor C99 puro RBF-Kernel SVM / Nystrom — Red Pitaya ARM Cortex-A9 */
#pragma once
#include <math.h>

static inline int rbf_svm_infer_scaled(const float *x_scaled_fc, float *scores_out) {
    const int bins = RBF_N_BINS;
    const int C = RBF_C_IN;
    const int step = RBF_N_FREQS / bins;
    const float inv_step = 1.0f / (float)step;
    float feat[RBF_FEAT_DIM];

    for (int b = 0; b < bins; ++b) {
        for (int c = 0; c < C; ++c) {
            float acc = 0.0f;
            for (int s = 0; s < step; ++s) acc += x_scaled_fc[(b * step + s) * C + c];
            feat[b * C + c] = acc * inv_step;
        }
    }

    float scores[RBF_N_CLASSES];
    for (int c = 0; c < RBF_N_CLASSES; ++c) scores[c] = 0.0f;

    for (int m = 0; m < RBF_N_PROTO; ++m) {
        const float *p = RBF_PROTOS + m * RBF_FEAT_DIM;
        float dist2 = 0.0f;
        for (int d = 0; d < RBF_FEAT_DIM; ++d) {
            float diff = feat[d] - p[d];
            dist2 += diff * diff;
        }
        float k_val = expf(-RBF_GAMMA * dist2);
        const float *a = RBF_ALPHA + m * RBF_N_CLASSES;
        for (int c = 0; c < RBF_N_CLASSES; ++c) scores[c] += k_val * a[c];
    }

    int best_c = 0;
    for (int c = 0; c < RBF_N_CLASSES; ++c) {
        if (scores_out) scores_out[c] = scores[c];
        if (scores[c] > scores[best_c]) best_c = c;
    }
    return best_c;
}

static inline int ciaico_infer_raw(const float *x_raw_fc, float *logits_out) {
    float x_sc[RBF_N_FREQS * RBF_C_IN];
    for (int t = 0; t < RBF_N_FREQS; ++t) {
        for (int c = 0; c < RBF_C_IN; ++c) {
            int idx = t * RBF_C_IN + c;
            x_sc[idx] = (x_raw_fc[idx] - RBF_SCALER_MEAN[c]) * RBF_SCALER_INV_STD[c];
        }
    }
    return rbf_svm_infer_scaled(x_sc, logits_out);
}
"""

_CIAICO_EDGE_INFER_C = r"""/*
 * ciaico_edge_infer.c — Ejecutable Edge ARM (Red Pitaya Gen 2) del Proyecto CIAICO
 * ================================================================================
 * Modos:
 *   ./ciaico_edge_infer --stdin          : lee N_FREQS*C_IN floats por stdin y devuelve JSON
 *   ./ciaico_edge_infer --batch-stdin    : lee N y N espectros por stdin y devuelve JSON lote
 *   ./ciaico_edge_infer --bench [iters]  : mide latencia real ARM (mean, p50, p99) en JSON
 */
#define _POSIX_C_SOURCE 200809L

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "weights.h"
#include "infer_engine.h"

static double now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1000.0 + (double)ts.tv_nsec * 1e-6;
}

static int cmp_double(const void *a, const void *b) {
    double da = *(const double *)a;
    double db = *(const double *)b;
    return (da > db) - (da < db);
}

static int read_spectrum(float *buf, int count) {
    for (int i = 0; i < count; ++i) {
        if (scanf("%f", &buf[i]) != 1) return 0;
    }
    return 1;
}

static void print_logits_json(const float *logits, int n) {
    putchar('[');
    for (int i = 0; i < n; ++i) {
        printf("%s%.6f", i > 0 ? "," : "", (double)logits[i]);
    }
    putchar(']');
}

int main(int argc, char **argv) {
    const int total_in = CIAICO_N_FREQS * CIAICO_C_IN;

    if (argc >= 2 && strcmp(argv[1], "--stdin") == 0) {
        float x_raw[CIAICO_N_FREQS * CIAICO_C_IN];
        float logits[CIAICO_N_LOGITS];
        if (!read_spectrum(x_raw, total_in)) {
            fprintf(stderr, "Error: se esperaban %d floats por stdin.\n", total_in);
            return 2;
        }
        double t0 = now_ms();
        int pred = ciaico_infer_raw(x_raw, logits);
        double dt = now_ms() - t0;

        printf("{\"mode\":\"online_redpitaya\",\"method\":\"%s\",\"loss_mode\":\"%s\","
               "\"pred_id\":%d,\"pred_label\":\"%s\",\"logits\":",
               CIAICO_METHOD_NAME, CIAICO_LOSS_MODE, pred, CIAICO_CLASS_NAMES[pred]);
        print_logits_json(logits, CIAICO_N_LOGITS);
        printf(",\"latency_ms\":%.4f}\n", dt);
        return 0;
    }

    if (argc >= 2 && strcmp(argv[1], "--batch-stdin") == 0) {
        int n_samples = 0;
        if (scanf("%d", &n_samples) != 1 || n_samples <= 0) {
            fprintf(stderr, "Error: cabecera N invalida en --batch-stdin.\n");
            return 2;
        }
        int *preds = (int *)malloc((size_t)n_samples * sizeof(int));
        float *all_logits = (float *)malloc((size_t)n_samples * (size_t)CIAICO_N_LOGITS * sizeof(float));
        float x_raw[CIAICO_N_FREQS * CIAICO_C_IN];
        if (!preds || !all_logits) {
            fprintf(stderr, "Error de memoria.\n");
            free(preds);
            free(all_logits);
            return 3;
        }
        double t_acc = 0.0;
        for (int s = 0; s < n_samples; ++s) {
            if (!read_spectrum(x_raw, total_in)) {
                fprintf(stderr, "Error leyendo espectro %d/%d.\n", s, n_samples);
                free(preds);
                free(all_logits);
                return 2;
            }
            double t0 = now_ms();
            preds[s] = ciaico_infer_raw(x_raw, all_logits + (size_t)s * (size_t)CIAICO_N_LOGITS);
            t_acc += (now_ms() - t0);
        }

        printf("{\"mode\":\"online_redpitaya\",\"method\":\"%s\",\"loss_mode\":\"%s\","
               "\"n_samples\":%d,\"preds\":[",
               CIAICO_METHOD_NAME, CIAICO_LOSS_MODE, n_samples);
        for (int s = 0; s < n_samples; ++s) printf("%s%d", s > 0 ? "," : "", preds[s]);
        printf("],\"logits\":[");
        for (int s = 0; s < n_samples; ++s) {
            if (s > 0) putchar(',');
            print_logits_json(all_logits + (size_t)s * (size_t)CIAICO_N_LOGITS, CIAICO_N_LOGITS);
        }
        printf("],\"latency_ms_total\":%.4f,\"latency_ms_mean\":%.4f}\n",
               t_acc, t_acc / (double)n_samples);

        free(preds);
        free(all_logits);
        return 0;
    }

    int iters = 500;
    if (argc >= 3 && strcmp(argv[1], "--bench") == 0) {
        iters = atoi(argv[2]);
        if (iters < 1) iters = 1;
    } else if (argc >= 2 && strcmp(argv[1], "--bench") != 0) {
        fprintf(stderr, "Uso: %s [--stdin | --batch-stdin | --bench [iters]]\n", argv[0]);
        return 1;
    }

    float x_sample[CIAICO_N_FREQS * CIAICO_C_IN];
    for (int t = 0; t < CIAICO_N_FREQS; ++t) {
        x_sample[t * CIAICO_C_IN + 0] = 3.5f - 0.005f * (float)t;
        x_sample[t * CIAICO_C_IN + 1] = -25.0f;
        x_sample[t * CIAICO_C_IN + 2] = 0.9063f;
        x_sample[t * CIAICO_C_IN + 3] = -0.4226f;
    }

    float logits[CIAICO_N_LOGITS];
    int last_pred = 0;
    for (int w = 0; w < 5; ++w) last_pred = ciaico_infer_raw(x_sample, logits);

    double *times = (double *)malloc((size_t)iters * sizeof(double));
    if (!times) return 3;
    double sum = 0.0;
    for (int i = 0; i < iters; ++i) {
        double t0 = now_ms();
        last_pred = ciaico_infer_raw(x_sample, logits);
        double dt = now_ms() - t0;
        times[i] = dt;
        sum += dt;
    }
    qsort(times, (size_t)iters, sizeof(double), cmp_double);
    double mean_ms = sum / (double)iters;
    double p50_ms = times[iters / 2];
    double p99_ms = times[(int)((iters - 1) * 0.99)];

    printf("{\"mode\":\"bench\",\"method\":\"%s\",\"loss_mode\":\"%s\","
           "\"iters\":%d,\"mean_ms\":%.4f,\"p50_ms\":%.4f,\"p99_ms\":%.4f,\"pred_id\":%d}\n",
           CIAICO_METHOD_NAME, CIAICO_LOSS_MODE, iters, mean_ms, p50_ms, p99_ms, last_pred);
    free(times);
    return 0;
}
"""

_MAKEFILE_TXT = """# Makefile autogenerado por Centro de Operaciones IA / Edge (Proyecto CIAICO)
CC ?= gcc
CFLAGS_COMMON = -O3 -std=c99 -Wall -Wextra -Werror
CFLAGS_RP = $(CFLAGS_COMMON) -mcpu=cortex-a9 -mfpu=neon -mfloat-abi=hard
LDFLAGS = -lm

.PHONY: rp pc clean

rp:
\t$(CC) $(CFLAGS_RP) -o ciaico_edge_infer ciaico_edge_infer.c $(LDFLAGS)

pc:
\t$(CC) $(CFLAGS_COMMON) -o ciaico_edge_infer ciaico_edge_infer.c $(LDFLAGS)

clean:
\trm -f ciaico_edge_infer
"""


def generate_arm_deploy_package(bundle: EdgeAIModelBundle, out_dir: str | Path) -> dict[str, Any]:
    """Genera el paquete C99 completo para compilar y ejecutar en el ARM de la Red Pitaya."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    if bundle.method == METHOD_RESCONV1D:
        weights_h = build_resconv1d_weights_header(bundle)
        infer_h = _RESCONV1D_INFER_H
    elif bundle.method == METHOD_BISWEEP_GRU:
        weights_h = build_bisweep_gru_weights_header(bundle)
        infer_h = _BISWEEP_GRU_INFER_H
    elif bundle.method == METHOD_RBF_SVM:
        weights_h = build_rbf_svm_weights_header(bundle)
        infer_h = _RBF_SVM_INFER_H
    else:
        raise ValueError(f"Método no soportado para despliegue C99 ARM: {bundle.method}")

    (out / "weights.h").write_text(weights_h, encoding="utf-8", newline="\n")
    (out / "infer_engine.h").write_text(infer_h, encoding="utf-8", newline="\n")
    (out / "ciaico_edge_infer.c").write_text(_CIAICO_EDGE_INFER_C, encoding="utf-8", newline="\n")
    (out / "Makefile").write_text(_MAKEFILE_TXT, encoding="utf-8", newline="\n")

    meta = {
        "method": bundle.method,
        "loss_mode": bundle.loss_mode,
        "class_names": list(bundle.class_names),
        "n_freqs": int(len(bundle.freqs_hz)),
        "c_in": int(len(bundle.scaler_mean)),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "files": ["weights.h", "infer_engine.h", "ciaico_edge_infer.c", "Makefile", "deploy_metadata.json"],
    }
    (out / "deploy_metadata.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8", newline="\n")

    return {
        "deploy_dir": out,
        "method": bundle.method,
        "loss_mode": bundle.loss_mode,
        "files": [out / f for f in meta["files"]],
        "weights_bytes": (out / "weights.h").stat().st_size,
    }


# ==============================================================================
# 4. Cliente SSH para transferencia, compilacion remota e inferencia Online Edge
# ==============================================================================
def _get_paramiko_client(visa: Any):
    """Obtiene el cliente Paramiko subyacente a `VISA._get_ssh()`."""
    if visa is None:
        raise ConnectionError("No hay objeto VISA disponible. Conecta primero con la Red Pitaya.")
    try:
        ssh_machine = visa._get_ssh()
    except Exception as exc:
        raise ConnectionError(f"No se pudo abrir la sesión SSH con la Red Pitaya: {exc}") from exc
    client = getattr(ssh_machine, "_client", None)
    if client is None:
        raise ConnectionError("La sesión SSH activa no expone un cliente Paramiko compatible.")
    return client


def _exec_ssh_command(
    client: Any,
    cmd: str,
    stdin_payload: str | None = None,
    timeout: float = 30.0,
) -> tuple[int, str, str]:
    stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout)
    if stdin_payload is not None:
        stdin.write(stdin_payload)
        stdin.flush()
        if hasattr(stdin, "channel") and hasattr(stdin.channel, "shutdown_write"):
            stdin.channel.shutdown_write()
    out_raw = stdout.read()
    err_raw = stderr.read()
    out_txt = out_raw.decode("utf-8", errors="replace") if isinstance(out_raw, (bytes, bytearray)) else str(out_raw)
    err_txt = err_raw.decode("utf-8", errors="replace") if isinstance(err_raw, (bytes, bytearray)) else str(err_raw)
    rc = stdout.channel.recv_exit_status() if hasattr(stdout, "channel") else 0
    return int(rc), out_txt.strip(), err_txt.strip()


def remote_binary_path(method: str, remote_base: str = DEFAULT_REMOTE_BASE) -> str:
    return posixpath.join(remote_base, method, "ciaico_edge_infer")


def deploy_to_redpitaya_ssh(
    visa: Any,
    deploy_dir: str | Path,
    remote_base: str = DEFAULT_REMOTE_BASE,
    log_cb: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Transfiere el paquete C99 por SFTP, compila en el ARM Cortex-A9 y verifica con --bench 20."""
    ddir = Path(deploy_dir)
    meta_path = ddir / "deploy_metadata.json"
    if not meta_path.exists():
        raise FileNotFoundError(f"No existe deploy_metadata.json en {ddir}. Genera primero el paquete C99.")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    method = meta["method"]
    rdir = posixpath.join(remote_base, method)
    rbin = remote_binary_path(method, remote_base)

    def _log(msg: str):
        if log_cb:
            log_cb(msg)

    client = _get_paramiko_client(visa)
    _log(f"Creando directorio remoto {rdir} en Red Pitaya...")
    rc, _, err = _exec_ssh_command(client, f"mkdir -p {rdir}", timeout=15.0)
    if rc != 0:
        raise RuntimeError(f"Error creando directorio remoto {rdir}: {err}")

    _log("Transfiriendo fuentes C99 y cabeceras de pesos por SFTP...")
    sftp = client.open_sftp()
    try:
        for fname in meta["files"]:
            local_f = ddir / fname
            remote_f = posixpath.join(rdir, fname)
            sftp.put(str(local_f), remote_f)
            _log(f"  -> {fname} ({local_f.stat().st_size / 1024:.1f} KB)")
    finally:
        sftp.close()

    _log("Compilando ejecutable nativo ARM Cortex-A9 (NEON SIMD) en Red Pitaya...")
    rc, out_make, err_make = _exec_ssh_command(client, f"cd {rdir} && make rp", timeout=90.0)
    compile_target = "rp"
    if rc != 0:
        _log(f"Aviso: 'make rp' falló ({err_make}). Reintentando con flags genéricos 'make pc'...")
        rc, out_make, err_make = _exec_ssh_command(client, f"cd {rdir} && make pc", timeout=90.0)
        compile_target = "pc"
        if rc != 0:
            raise RuntimeError(f"Error compilando en Red Pitaya:\n{out_make}\n{err_make}")

    _log("Verificando ejecutable recién compilado en Red Pitaya (--bench 20)...")
    rc, out_bench, err_bench = _exec_ssh_command(client, f"{rbin} --bench 20", timeout=30.0)
    if rc != 0:
        raise RuntimeError(f"El ejecutable compilado falló al arrancar: {err_bench}")
    bench = json.loads(out_bench.splitlines()[-1])
    _log(f"Despliegue OK ({compile_target}): latencia ARM media = {bench['mean_ms']:.3f} ms")

    return {
        "ok": True,
        "method": method,
        "compile_target": compile_target,
        "remote_dir": rdir,
        "remote_bin": rbin,
        "bench": bench,
        "compiler_output": out_make,
    }


def _logits_to_probs(logits_list: list[float], loss_mode: str) -> list[float]:
    arr = np.asarray(logits_list, dtype=np.float64)
    if loss_mode == "coral":
        return [round(float(1.0 / (1.0 + np.exp(-np.clip(v, -40.0, 40.0)))), 4) for v in arr]
    ex = np.exp(arr - np.max(arr))
    return [round(float(v), 4) for v in (ex / np.sum(ex))]


def infer_single_on_redpitaya(
    visa: Any,
    bundle: EdgeAIModelBundle,
    freqs_hz: np.ndarray,
    z_complex: np.ndarray,
    remote_base: str = DEFAULT_REMOTE_BASE,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Envia el espectro a la Red Pitaya, clasifica en Edge ARM y devuelve el resultado al PC."""
    kk_rms = lin_kk_rms_pct(freqs_hz, z_complex)
    z_grid = interpolate_spectrum_to_grid(freqs_hz, z_complex, bundle.freqs_hz)
    x_raw = build_features_from_z(z_grid)  # [100, 4]
    payload = " ".join(f"{float(v):.6f}" for v in x_raw.ravel()) + "\n"

    client = _get_paramiko_client(visa)
    rbin = remote_binary_path(bundle.method, remote_base)
    t0 = time.perf_counter()
    rc, out_txt, err_txt = _exec_ssh_command(client, f"{rbin} --stdin", stdin_payload=payload, timeout=timeout)
    roundtrip_ms = (time.perf_counter() - t0) * 1000.0
    if rc != 0:
        raise RuntimeError(
            f"Error ejecutando inferencia Edge en Red Pitaya ({rbin}): {err_txt or out_txt}. "
            "Asegúrate de haber transferido y compilado primero el ejecutable ARM."
        )
    res = json.loads(out_txt.splitlines()[-1])
    logits = [round(float(v), 4) for v in res["logits"]]
    res["logits"] = logits
    res["probs"] = _logits_to_probs(logits, res.get("loss_mode", bundle.loss_mode))
    res["kk_rms_pct"] = round(kk_rms, 2)
    res["roundtrip_ms"] = round(roundtrip_ms, 2)
    return res


def infer_batch_on_redpitaya(
    visa: Any,
    bundle: EdgeAIModelBundle,
    X_raw: np.ndarray,
    remote_base: str = DEFAULT_REMOTE_BASE,
    timeout: float = 60.0,
) -> tuple[np.ndarray, np.ndarray, dict[str, float]]:
    """Evalua un lote completo en Edge ARM (1 sola sesion SSH) para generar Matriz de Confusion Online."""
    X_arr = np.asarray(X_raw, dtype=np.float32)
    n_samples = int(len(X_arr))
    lines = [str(n_samples)]
    for i in range(n_samples):
        lines.append(" ".join(f"{float(v):.6f}" for v in X_arr[i].ravel()))
    payload = "\n".join(lines) + "\n"

    client = _get_paramiko_client(visa)
    rbin = remote_binary_path(bundle.method, remote_base)
    t0 = time.perf_counter()
    rc, out_txt, err_txt = _exec_ssh_command(client, f"{rbin} --batch-stdin", stdin_payload=payload, timeout=timeout)
    roundtrip_ms = (time.perf_counter() - t0) * 1000.0
    if rc != 0:
        raise RuntimeError(f"Error en inferencia por lotes Edge ({rbin}): {err_txt or out_txt}")
    res = json.loads(out_txt.splitlines()[-1])
    preds = np.asarray(res["preds"], dtype=np.int64)
    logits = np.asarray(res["logits"], dtype=np.float32)
    timing = {
        "arm_total_ms": float(res["latency_ms_total"]),
        "arm_mean_ms": float(res["latency_ms_mean"]),
        "ssh_roundtrip_ms": round(roundtrip_ms, 2),
    }
    return preds, logits, timing


def benchmark_on_redpitaya(
    visa: Any,
    method: str,
    iters: int = 500,
    remote_base: str = DEFAULT_REMOTE_BASE,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Ejecuta --bench <iters> en el ARM de la Red Pitaya y devuelve media, p50 y p99."""
    client = _get_paramiko_client(visa)
    rbin = remote_binary_path(method, remote_base)
    rc, out_txt, err_txt = _exec_ssh_command(client, f"{rbin} --bench {int(iters)}", timeout=timeout)
    if rc != 0:
        raise RuntimeError(f"Error en benchmark remoto ({rbin}): {err_txt or out_txt}")
    return json.loads(out_txt.splitlines()[-1])


def check_redpitaya_edge_status(
    visa: Any,
    method: str,
    remote_base: str = DEFAULT_REMOTE_BASE,
) -> dict[str, Any]:
    """Comprueba si hay SSH activo y si el ejecutable del metodo esta desplegado en Red Pitaya."""
    rbin = remote_binary_path(method, remote_base)
    try:
        client = _get_paramiko_client(visa)
        rc, out, _ = _exec_ssh_command(client, f"test -x {rbin} && echo READY || echo MISSING", timeout=5.0)
        return {"ssh_ok": True, "binary_ready": (rc == 0 and "READY" in out), "remote_bin": rbin}
    except Exception as exc:
        return {"ssh_ok": False, "binary_ready": False, "remote_bin": rbin, "error": str(exc)}
