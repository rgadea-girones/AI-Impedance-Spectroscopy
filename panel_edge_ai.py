"""
Panel Gráfico 'IA / Edge' — Centro de Operaciones CIAICO (PC <-> Red Pitaya Gen 2)
==================================================================================
Integra en la aplicación de escritorio `miopatia.py` los 3 métodos del Trío Final CIAICO:
  - Pestaña 1: BiSweep-GRU (8+8)   [Softmax / CORAL ordinal, Q8.8 int16 ARM/FPGA]
  - Pestaña 2: ResConv1D-LiteRT    [ReLU puro + BN fusionado + NoiseAug, Softmax / CORAL]
  - Pestaña 3: RBF-SVM (Clásico)   [Kernel RBF Nyström / LS-SVM no neuronal]

Modos de trabajo:
  - Modo Training (Offline en PC): entrenamiento sobre HDF de Miopatía, carpetas CSV 4P
    o datasets DRT `.npz` (Repo 4), con Split 60/20/20 o Group 5-Fold CV por lomo.
  - Modo Inferencia:
      * Offline (PC Python)           : clasificación local instantánea y Matriz de Confusión.
      * Online Edge (ARM Red Pitaya)  : inferencia ejecutada en el Cortex-A9 de la Red Pitaya
                                        con retorno JSON al PC por SSH.
  - Despliegue ARM: generación de paquete C99 autocontenido, transferencia SFTP, compilación
    remota con NEON SIMD y benchmark de latencia real en Red Pitaya.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
from PySide6 import QtCore, QtWidgets
from matplotlib.backends.backend_qtagg import (
    FigureCanvasQTAgg as FigureCanvas,
    NavigationToolbar2QT as NavigationToolbar,
)
from matplotlib.figure import Figure

from edge_ai_core import (
    EdgeAIModelBundle,
    METHOD_BISWEEP_GRU,
    METHOD_LABELS,
    METHOD_RBF_SVM,
    METHOD_RESCONV1D,
    compute_classification_metrics,
    extract_live_spectrum_from_data,
    load_eis_dataset,
    predict_batch_offline,
    predict_single_offline,
    train_edge_model,
)
from edge_ai_drt import (
    calibrate_priors_from_experimental,
    generate_synthetic_drt_dataset,
    get_base_priors_for_experiment,
)
from edge_ai_redpitaya import (
    DEFAULT_REMOTE_BASE,
    benchmark_on_redpitaya,
    check_redpitaya_edge_status,
    deploy_to_redpitaya_ssh,
    generate_arm_deploy_package,
    infer_batch_on_redpitaya,
    infer_single_on_redpitaya,
)


MODELOS_IA_ROOT = Path("modelos_ia")

EXPERIMENTOS_CIAICO: list[dict[str, Any]] = [
    {
        "slug": "descongelaciones",
        "label": "Descongelaciones (C0 / C1 / C2)",
        "state_map": "0:C0,2:C1,4:C2",
        "collapse_yake_2cl": False,
        "custom_map": False,
    },
    {
        "slug": "yake_5niveles",
        "label": "YAKE — 5 grados (A, B+, B, B-, C)",
        "state_map": "0:A,1:B+,2:B,3:B-,4:C",
        "collapse_yake_2cl": False,
        "custom_map": False,
    },
    {
        "slug": "yake_2clases",
        "label": "YAKE — 2 clases ({A,B+} vs {B,B-,C})",
        "state_map": "0:A,1:B+,2:B,3:B-,4:C",
        "collapse_yake_2cl": True,
        "custom_map": False,
    },
    {
        "slug": "personalizado",
        "label": "Personalizado (mapeo manual)",
        "state_map": "0:C0,1:C1,2:C2",
        "collapse_yake_2cl": False,
        "custom_map": True,
    },
]


# ==============================================================================
# Hilos QThread para no bloquear la interfaz gráfica
# ==============================================================================
class TrainWorker(QtCore.QThread):
    progreso = QtCore.Signal(int, str)
    completado = QtCore.Signal(dict)
    error = QtCore.Signal(str)

    def __init__(self, dataset_cfg: dict[str, Any], train_cfg: dict[str, Any], parent=None):
        super().__init__(parent)
        self.dataset_cfg = dataset_cfg
        self.train_cfg = train_cfg

    def run(self):
        try:
            self.progreso.emit(2, f"Cargando base de datos: {self.dataset_cfg['source_path']}...")
            ds = load_eis_dataset(**self.dataset_cfg)
            aud = ds["audit"]
            self.progreso.emit(
                5,
                f"Dataset listo: {len(ds['y'])} espectros válidos "
                f"(rechazados R<=0: {aud['rejected_r_neg']}, Lin-KK: {aud['rejected_linkk']}), "
                f"clases={ds['class_names']}",
            )
            res = train_edge_model(
                ds,
                progress_cb=lambda p, msg: self.progreso.emit(int(p), str(msg)),
                **self.train_cfg,
            )
            res["audit"] = aud
            self.completado.emit(res)
        except Exception as exc:
            self.error.emit(str(exc))


class SSHActionWorker(QtCore.QThread):
    log = QtCore.Signal(str)
    completado = QtCore.Signal(dict)
    error = QtCore.Signal(str)

    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs

    def run(self):
        try:
            if "log_cb" in self.kwargs and self.kwargs["log_cb"] == "emit":
                self.kwargs["log_cb"] = self.log.emit
            res = self.fn(*self.args, **self.kwargs)
            self.completado.emit(res if isinstance(res, dict) else {"result": res})
        except Exception as exc:
            self.error.emit(str(exc))


class DRTActionWorker(QtCore.QThread):
    progreso = QtCore.Signal(int, str)
    completado = QtCore.Signal(dict)
    error = QtCore.Signal(str)

    def __init__(self, fn, kwargs: dict[str, Any], parent=None):
        super().__init__(parent)
        self.fn = fn
        self.kwargs = dict(kwargs)

    def run(self):
        try:
            self.kwargs["progress_cb"] = lambda p, msg: self.progreso.emit(int(p), str(msg))
            res = self.fn(**self.kwargs)
            self.completado.emit(res)
        except Exception as exc:
            self.error.emit(str(exc))


class CalibradoDRTTab(QtWidgets.QWidget):
    """Pestaña 'Calibrado DRT': recalibra priors desde datos experimentales y genera datasets .npz."""

    def __init__(self, parent_panel: "EdgeAIPanel"):
        super().__init__(parent_panel)
        self.panel = parent_panel
        self.priors: dict[str, Any] = get_base_priors_for_experiment(parent_panel.experimento_slug())
        self.last_priors_path: Path | None = None
        self.last_npz_path: Path | None = None
        self._last_exp_z: dict[str, np.ndarray] = {}
        self._last_freqs_exp: np.ndarray | None = None
        self._worker: QtCore.QThread | None = None
        self._construir_ui()
        self.on_experimento_cambiado()

    def _construir_ui(self):
        raiz = QtWidgets.QHBoxLayout(self)
        raiz.setContentsMargins(8, 8, 8, 8)
        raiz.setSpacing(10)

        # ---- COLUMNA IZQUIERDA ----
        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setMinimumWidth(430)
        self.scroll.setMaximumWidth(480)

        cont_izq = QtWidgets.QWidget()
        lay_izq = QtWidgets.QVBoxLayout(cont_izq)
        lay_izq.setContentsMargins(0, 0, 8, 0)
        lay_izq.setSpacing(8)

        # --- Grupo 1: Calibración experimental de priors DRT ---
        grp_cal = QtWidgets.QGroupBox("1. Calibración de Priors DRT (Datos Experimentales)")
        lay_cal = QtWidgets.QVBoxLayout(grp_cal)
        form_cal = QtWidgets.QFormLayout()
        form_cal.setSpacing(6)

        row_band = QtWidgets.QHBoxLayout()
        self.sp_fmin = QtWidgets.QDoubleSpinBox()
        self.sp_fmin.setRange(10.0, 10000.0)
        self.sp_fmin.setDecimals(0)
        self.sp_fmin.setValue(500.0)
        self.sp_fmin.setSuffix(" Hz")

        self.sp_fmax_khz = QtWidgets.QDoubleSpinBox()
        self.sp_fmax_khz.setRange(10.0, 2000.0)
        self.sp_fmax_khz.setDecimals(0)
        self.sp_fmax_khz.setValue(100.0)
        self.sp_fmax_khz.setSuffix(" kHz")
        row_band.addWidget(self.sp_fmin)
        row_band.addWidget(QtWidgets.QLabel("a"))
        row_band.addWidget(self.sp_fmax_khz)
        form_cal.addRow("Banda ajuste:", row_band)

        row_pre = QtWidgets.QHBoxLayout()
        btn_3p = QtWidgets.QPushButton("3P (≤100 kHz)")
        btn_3p.clicked.connect(lambda: (self.sp_fmin.setValue(500.0), self.sp_fmax_khz.setValue(100.0)))
        btn_4p = QtWidgets.QPushButton("4P (≤1 MHz)")
        btn_4p.clicked.connect(lambda: (self.sp_fmin.setValue(100.0), self.sp_fmax_khz.setValue(1000.0)))
        row_pre.addWidget(btn_3p)
        row_pre.addWidget(btn_4p)
        form_cal.addRow("Preset banda:", row_pre)
        lay_cal.addLayout(form_cal)

        self.btn_calibrar = QtWidgets.QPushButton("Calibrar priors desde BD experimental")
        self.btn_calibrar.setMinimumHeight(32)
        self.btn_calibrar.setStyleSheet("font-weight: bold;")
        self.btn_calibrar.clicked.connect(self._on_calibrar_clicked)
        lay_cal.addWidget(self.btn_calibrar)

        row_pio = QtWidgets.QHBoxLayout()
        self.btn_guardar_priors = QtWidgets.QPushButton("Guardar JSON")
        self.btn_guardar_priors.clicked.connect(self._on_guardar_priors_clicked)
        self.btn_cargar_priors = QtWidgets.QPushButton("Cargar JSON")
        self.btn_cargar_priors.clicked.connect(self._on_cargar_priors_clicked)
        self.btn_reset_priors = QtWidgets.QPushButton("Base v0")
        self.btn_reset_priors.clicked.connect(self._on_reset_priors_clicked)
        row_pio.addWidget(self.btn_guardar_priors)
        row_pio.addWidget(self.btn_cargar_priors)
        row_pio.addWidget(self.btn_reset_priors)
        lay_cal.addLayout(row_pio)

        self.progress_bar = QtWidgets.QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        lay_cal.addWidget(self.progress_bar)

        self.lbl_priors_estado = QtWidgets.QLabel("")
        self.lbl_priors_estado.setWordWrap(True)
        self.lbl_priors_estado.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred
        )
        self.lbl_priors_estado.setStyleSheet(
            "padding: 6px; border-radius: 4px; background: #f1f5f9; color: #334155; font-size: 8.3pt;"
        )
        lay_cal.addWidget(self.lbl_priors_estado)
        lay_izq.addWidget(grp_cal)

        # --- Grupo 2: Generador Sintético DRT (.npz) ---
        grp_gen = QtWidgets.QGroupBox("2. Generador de Dataset Sintético DRT (.npz)")
        lay_gen = QtWidgets.QVBoxLayout(grp_gen)
        form_gen = QtWidgets.QFormLayout()
        form_gen.setSpacing(6)

        self.sp_n_per_class = QtWidgets.QSpinBox()
        self.sp_n_per_class.setRange(20, 5000)
        self.sp_n_per_class.setSingleStep(100)
        self.sp_n_per_class.setValue(1000)
        form_gen.addRow("Muestras / clase:", self.sp_n_per_class)

        self.sp_n_freqs = QtWidgets.QSpinBox()
        self.sp_n_freqs.setRange(40, 200)
        self.sp_n_freqs.setValue(100)
        form_gen.addRow("Puntos frecuencia:", self.sp_n_freqs)

        self.sp_seed = QtWidgets.QSpinBox()
        self.sp_seed.setRange(0, 999999)
        self.sp_seed.setValue(2026)
        form_gen.addRow("Semilla:", self.sp_seed)
        lay_gen.addLayout(form_gen)

        self.chk_activar_npz = QtWidgets.QCheckBox("Activar .npz generado para entrenar")
        self.chk_activar_npz.setChecked(True)
        lay_gen.addWidget(self.chk_activar_npz)

        self.btn_generar_npz = QtWidgets.QPushButton("Generar dataset sintético (.npz)")
        self.btn_generar_npz.setMinimumHeight(32)
        self.btn_generar_npz.setStyleSheet("font-weight: bold;")
        self.btn_generar_npz.clicked.connect(self._on_generar_npz_clicked)
        lay_gen.addWidget(self.btn_generar_npz)

        self.btn_usar_npz = QtWidgets.QPushButton("Usar último .npz generado para entrenar")
        self.btn_usar_npz.setEnabled(False)
        self.btn_usar_npz.clicked.connect(self._activar_ultimo_npz)
        lay_gen.addWidget(self.btn_usar_npz)

        self.lbl_npz_estado = QtWidgets.QLabel("Aún no se ha generado un dataset sintético para este experimento.")
        self.lbl_npz_estado.setWordWrap(True)
        self.lbl_npz_estado.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred
        )
        self.lbl_npz_estado.setStyleSheet(
            "padding: 5px; border-radius: 4px; background: #f1f5f9; color: #334155; font-size: 8pt;"
        )
        lay_gen.addWidget(self.lbl_npz_estado)
        lay_izq.addWidget(grp_gen)

        lay_izq.addStretch(1)
        self.scroll.setWidget(cont_izq)
        raiz.addWidget(self.scroll)

        # ---- COLUMNA DERECHA: Gráficas |Z(f)| y DRT gamma(ln tau) + Log ----
        col_der = QtWidgets.QVBoxLayout()
        col_der.setSpacing(6)

        self.fig = Figure(figsize=(7.5, 4.4), dpi=100)
        self.canvas = FigureCanvas(self.fig)
        self.toolbar = NavigationToolbar(self.canvas, self)
        self.ax_z = self.fig.add_subplot(121)
        self.ax_drt = self.fig.add_subplot(122)
        self._dibujar_placeholder()

        col_der.addWidget(self.toolbar)
        col_der.addWidget(self.canvas, stretch=1)

        self.txt_log = QtWidgets.QPlainTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.setMaximumHeight(130)
        self.txt_log.setPlaceholderText("Registro de calibración DRT (Lin-KK, GCV, Tikhonov NNLS) y generación .npz...")
        col_der.addWidget(self.txt_log)
        raiz.addLayout(col_der, stretch=1)

    def log(self, msg: str):
        ts = datetime.now().strftime("%H:%M:%S")
        self.txt_log.appendPlainText(f"[{ts}] {msg}")

    def _set_busy(self, busy: bool):
        for btn in (
            self.btn_calibrar,
            self.btn_guardar_priors,
            self.btn_cargar_priors,
            self.btn_reset_priors,
            self.btn_generar_npz,
        ):
            btn.setEnabled(not busy)
        self.btn_usar_npz.setEnabled((not busy) and self.last_npz_path is not None and self.last_npz_path.exists())

    def _drt_dir(self) -> Path:
        return self.panel.modelos_root_actual() / "drt_calibrado"

    def _actualizar_etiqueta_priors(self):
        meta = self.priors.get("metadata", {})
        status = meta.get("status", "base_v0")
        clases = list(self.priors.get("classes", {}).keys())
        cal = meta.get("calibration_summary")
        if cal:
            extra = (
                f"\nBarridos Lin-KK: {cal.get('sweeps_passed_linkk')}/{cal.get('sweeps_total')} "
                f"| λ_GCV={cal.get('lambda_gcv_uniform', 0):.3e}"
            )
            style = "padding: 6px; border-radius: 4px; background: #ecfdf5; color: #065f46; font-size: 8.3pt;"
        else:
            extra = "\nPlantilla física v0 (4P / AFE_ver06) — lista para calibrar con datos experimentales."
            style = "padding: 6px; border-radius: 4px; background: #f1f5f9; color: #334155; font-size: 8.3pt;"
        ruta = f"\nJSON: {self.last_priors_path.name}" if self.last_priors_path else ""
        self.lbl_priors_estado.setText(f"Priors activos: {status}\nClases: {', '.join(clases)}{extra}{ruta}")
        self.lbl_priors_estado.setToolTip(str(self.last_priors_path) if self.last_priors_path else "")
        self.lbl_priors_estado.setStyleSheet(style)

    def on_experimento_cambiado(self):
        slug = self.panel.experimento_slug()
        p_cal = self._drt_dir() / "priors_calibrados.json"
        if p_cal.exists():
            try:
                self.priors = json.loads(p_cal.read_text(encoding="utf-8"))
                self.last_priors_path = p_cal
            except Exception:
                self.priors = get_base_priors_for_experiment(slug)
                self.last_priors_path = None
        else:
            self.priors = get_base_priors_for_experiment(slug)
            self.last_priors_path = None

        self._last_exp_z = {}
        self._last_freqs_exp = None
        self._actualizar_etiqueta_priors()

        npzs = sorted(self._drt_dir().glob("dataset_drt_*.npz")) if self._drt_dir().exists() else []
        if npzs:
            self.last_npz_path = npzs[-1]
            self.btn_usar_npz.setEnabled(True)
            self.lbl_npz_estado.setText(f"Último .npz disponible: {self.last_npz_path.name}")
            self.lbl_npz_estado.setToolTip(str(self.last_npz_path))
        else:
            self.last_npz_path = None
            self.btn_usar_npz.setEnabled(False)
            self.lbl_npz_estado.setText("Aún no se ha generado un dataset sintético para este experimento.")
            self.lbl_npz_estado.setToolTip("")
        self._dibujar_placeholder()

    def _dibujar_placeholder(self):
        self.ax_z.clear()
        self.ax_drt.clear()
        self.ax_z.text(0.5, 0.5, "Espectros |Z(f)|\n(Experimental vs Sintético DRT)", ha="center", va="center", color="#64748b")
        self.ax_z.set_xticks([]); self.ax_z.set_yticks([])
        self.ax_drt.text(0.5, 0.5, "Espectro DRT γ(ln τ)\npor clase", ha="center", va="center", color="#64748b")
        self.ax_drt.set_xticks([]); self.ax_drt.set_yticks([])
        self.fig.tight_layout()
        self.canvas.draw_idle()

    def _dibujar_espectros(
        self,
        freqs_syn: np.ndarray | None = None,
        syn_z: dict[str, np.ndarray] | None = None,
        f_tau: np.ndarray | None = None,
        drt_map: dict[str, np.ndarray] | None = None,
        titulo_drt: str = "Espectro DRT γ(ln τ)",
    ):
        self.ax_z.clear()
        if self._last_freqs_exp is not None and self._last_exp_z:
            for cname, zm in self._last_exp_z.items():
                self.ax_z.loglog(self._last_freqs_exp / 1e3, zm, lw=1.8, label=f"{cname} (exp)")
        if freqs_syn is not None and syn_z:
            for cname, zm in syn_z.items():
                self.ax_z.loglog(freqs_syn / 1e3, zm, ls="--", lw=1.6, label=f"{cname} (DRT)")
        self.ax_z.set_xlabel("Frecuencia (kHz)", fontsize=8.5)
        self.ax_z.set_ylabel("|Z(f)| (Ω)", fontsize=8.5)
        self.ax_z.set_title("Impedancia |Z(f)| por clase", fontsize=9, fontweight="bold")
        self.ax_z.grid(True, which="both", alpha=0.3)
        self.ax_z.legend(fontsize=7.5, ncol=2)

        if f_tau is not None and drt_map:
            self.ax_drt.clear()
            for cname, g in drt_map.items():
                self.ax_drt.semilogx(f_tau / 1e3, g, lw=1.7, label=cname)
            self.ax_drt.set_xlabel("Frecuencia característica f_τ (kHz)", fontsize=8.5)
            self.ax_drt.set_ylabel("γ(ln τ) (Ω)", fontsize=8.5)
            self.ax_drt.set_title(titulo_drt, fontsize=9, fontweight="bold")
            self.ax_drt.grid(True, which="both", alpha=0.3)
            self.ax_drt.legend(fontsize=8)
        self.fig.tight_layout()
        self.canvas.draw_idle()

    # ---------------- Acciones de calibración y generación ----------------
    def _on_calibrar_clicked(self):
        try:
            ds_cfg = self.panel.obtener_config_dataset()
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Base de datos no válida", str(exc))
            return

        if Path(ds_cfg["source_path"]).suffix.lower() == ".npz":
            QtWidgets.QMessageBox.information(
                self,
                "Fuente experimental requerida",
                "Para calibrar los priors DRT selecciona en la barra superior un fichero experimental '.hdf' o una carpeta con CSV 4P.",
            )
            return

        es_custom = bool(self.panel.experimento_actual()["custom_map"])
        base_p = None if es_custom else get_base_priors_for_experiment(self.panel.experimento_slug())
        out_json = self._drt_dir() / "priors_calibrados.json"
        kwargs = {
            "source_path": ds_cfg["source_path"],
            "base_priors": base_p,
            "state_map_str": ds_cfg["state_map_str"],
            "fmin_hz": float(self.sp_fmin.value()),
            "fmax_hz": float(self.sp_fmax_khz.value()) * 1e3,
            "max_kk_rms_pct": float(ds_cfg["max_kk_pct"]),
            "out_json_path": out_json,
            "auto_discover_classes": es_custom,
        }
        self._set_busy(True)
        self.progress_bar.setValue(0)
        self.log(f"Iniciando calibración DRT desde {ds_cfg['source_path']}...")
        self._worker = DRTActionWorker(calibrate_priors_from_experimental, kwargs, parent=self)
        self._worker.progreso.connect(self._on_progreso)
        self._worker.completado.connect(self._on_calibracion_ok)
        self._worker.error.connect(self._on_error)
        self._worker.start()

    def _on_progreso(self, pct: int, msg: str):
        self.progress_bar.setValue(pct)
        self.log(msg)

    def _on_calibracion_ok(self, res: dict[str, Any]):
        self._set_busy(False)
        self.progress_bar.setValue(100)
        self.priors = res["priors"]
        self.last_priors_path = res.get("saved_json")
        self._last_exp_z = res.get("exp_z_med_by_class", {})
        self._last_freqs_exp = res.get("freqs_plot_hz")
        self._actualizar_etiqueta_priors()
        self._dibujar_espectros(
            f_tau=res.get("f_tau_hz"),
            drt_map=res.get("mean_drt_by_class"),
            titulo_drt="DRT experimental invertida (Tikhonov NNLS)",
        )
        rep = res["report"]
        for cname, st in rep["classes"].items():
            self.log(
                f"  Clase {cname} (n={st['n']}): R_inf={st['R_inf_mean']} Ω | "
                f"dR_beta={st['dR_beta_mean']} Ω | fc={st['fc_beta_khz_mean']} kHz | alpha={st['alpha_eq_mean']}"
            )

    def _on_guardar_priors_clicked(self):
        self._drt_dir().mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M")
        sug = self._drt_dir().resolve() / f"priors_drt_{self.panel.experimento_slug()}_{ts}.json"
        dest, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Guardar priors DRT JSON", str(sug), "JSON (*.json)")
        if not dest:
            return
        Path(dest).write_text(json.dumps(self.priors, indent=2, ensure_ascii=False), encoding="utf-8")
        self.last_priors_path = Path(dest)
        self._actualizar_etiqueta_priors()
        self.log(f"Priors DRT guardados en {dest}")

    def _on_cargar_priors_clicked(self):
        start_dir = str(self._drt_dir().resolve()) if self._drt_dir().exists() else os.getcwd()
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Cargar priors DRT JSON", start_dir, "JSON (*.json)")
        if not path:
            return
        try:
            self.priors = json.loads(Path(path).read_text(encoding="utf-8"))
            self.last_priors_path = Path(path)
            self._actualizar_etiqueta_priors()
            self.log(f"Priors DRT cargados desde {path}")
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Error cargando priors", str(exc))

    def _on_reset_priors_clicked(self):
        self.priors = get_base_priors_for_experiment(self.panel.experimento_slug())
        self.last_priors_path = None
        self._actualizar_etiqueta_priors()
        self.log("Restaurados los priors físicos base v0 (4P / AFE_ver06).")

    def _on_generar_npz_clicked(self):
        slug = self.panel.experimento_slug()
        n_pc = int(self.sp_n_per_class.value())
        n_f = int(self.sp_n_freqs.value())
        n_cls = len(self.priors["classes"])
        out_npz = self._drt_dir() / f"dataset_drt_{slug}_{n_pc * n_cls}m_{n_f}f.npz"
        kwargs = {
            "priors": self.priors,
            "n_per_class": n_pc,
            "n_freqs": n_f,
            "collapse_yake_2cl": bool(self.panel.experimento_actual()["collapse_yake_2cl"]),
            "seed": int(self.sp_seed.value()),
            "out_npz_path": out_npz,
        }
        self._set_busy(True)
        self.progress_bar.setValue(0)
        self.log(f"Generando dataset sintético DRT ({n_pc} x {n_cls} = {n_pc * n_cls} muestras)...")
        self._worker = DRTActionWorker(generate_synthetic_drt_dataset, kwargs, parent=self)
        self._worker.progreso.connect(self._on_progreso)
        self._worker.completado.connect(self._on_generacion_ok)
        self._worker.error.connect(self._on_error)
        self._worker.start()

    def _on_generacion_ok(self, res: dict[str, Any]):
        self._set_busy(False)
        self.progress_bar.setValue(100)
        self.last_npz_path = res.get("saved_npz")
        self.btn_usar_npz.setEnabled(self.last_npz_path is not None and self.last_npz_path.exists())
        npz_name = self.last_npz_path.name if self.last_npz_path else ""
        self.lbl_npz_estado.setText(
            f"Dataset .npz listo ({res['n_samples']} muestras, clases={res['class_names']}): {npz_name}"
        )
        self.lbl_npz_estado.setToolTip(str(self.last_npz_path) if self.last_npz_path else "")
        self.lbl_npz_estado.setStyleSheet(
            "padding: 5px; border-radius: 4px; background: #eff6ff; color: #1e40af; font-size: 8pt;"
        )
        self._dibujar_espectros(
            freqs_syn=res.get("freqs_hz"),
            syn_z=res.get("syn_z_med_by_class"),
            f_tau=res.get("f_tau_hz"),
            drt_map=res.get("syn_drt_med_by_class"),
            titulo_drt="DRT sintética generada γ(ln τ)",
        )
        if self.chk_activar_npz.isChecked():
            self._activar_ultimo_npz()

    def _activar_ultimo_npz(self):
        if self.last_npz_path is None or not self.last_npz_path.exists():
            return
        self.panel.cmb_fuente.setCurrentIndex(3)
        self.panel.txt_ruta_datos.setText(str(self.last_npz_path.resolve()))
        self.log(f"Dataset .npz activado en la barra superior para entrenar: {self.last_npz_path.name}")

    def _on_error(self, msg: str):
        self._set_busy(False)
        self.log(f"ERROR DRT: {msg}")
        QtWidgets.QMessageBox.warning(self, "Error en calibración / generación DRT", msg)


# ==============================================================================
# Pestaña individual para cada uno de los 3 métodos seleccionados
# ==============================================================================
class MetodoEdgeTab(QtWidgets.QWidget):
    """Sub-panel reutilizable para BiSweep-GRU, ResConv1D-LiteRT o RBF-SVM."""

    def __init__(self, method: str, parent_panel: "EdgeAIPanel"):
        super().__init__(parent_panel)
        self.method = method
        self.panel = parent_panel
        self.bundle: EdgeAIModelBundle | None = None
        self.last_deploy_dir: Path | None = None
        self._worker: QtCore.QThread | None = None
        self._construir_ui()
        self._autodetectar_modelo_previo()

    def _construir_ui(self):
        raiz = QtWidgets.QHBoxLayout(self)
        raiz.setContentsMargins(8, 8, 8, 8)
        raiz.setSpacing(10)

        # ---- COLUMNA IZQUIERDA (ScrollArea responsive) ----
        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setMinimumWidth(430)
        self.scroll.setMaximumWidth(480)

        cont_izq = QtWidgets.QWidget()
        lay_izq = QtWidgets.QVBoxLayout(cont_izq)
        lay_izq.setContentsMargins(0, 0, 8, 0)
        lay_izq.setSpacing(8)

        # --- Grupo 1: Modo Training (Offline PC) ---
        grp_tr = QtWidgets.QGroupBox(f"1. Modo Training (Offline PC) — {METHOD_LABELS[self.method]}")
        lay_tr = QtWidgets.QVBoxLayout(grp_tr)
        form_tr = QtWidgets.QFormLayout()
        form_tr.setSpacing(6)

        if self.method in (METHOD_BISWEEP_GRU, METHOD_RESCONV1D):
            self.cmb_loss = QtWidgets.QComboBox()
            self.cmb_loss.addItems(["Softmax (CE)", "Ordinal CORAL"])
            self.cmb_loss.setCurrentIndex(1)  # CORAL por defecto para clases ordenadas
            form_tr.addRow("Cabeza de salida:", self.cmb_loss)

            self.sp_epochs = QtWidgets.QSpinBox()
            self.sp_epochs.setRange(5, 300)
            self.sp_epochs.setValue(60)
            form_tr.addRow("Épocas:", self.sp_epochs)

            if self.method == METHOD_RESCONV1D:
                self.sp_noise_aug = QtWidgets.QDoubleSpinBox()
                self.sp_noise_aug.setRange(0.0, 15.0)
                self.sp_noise_aug.setDecimals(1)
                self.sp_noise_aug.setSingleStep(0.5)
                self.sp_noise_aug.setValue(3.0)
                self.sp_noise_aug.setSuffix(" %")
                form_tr.addRow("NoiseAug (AFE):", self.sp_noise_aug)
        else:
            self.cmb_loss = None
            self.sp_epochs = None
            self.sp_proto = QtWidgets.QSpinBox()
            self.sp_proto.setRange(20, 600)
            self.sp_proto.setSingleStep(10)
            self.sp_proto.setValue(150)
            form_tr.addRow("Prototipos Nyström:", self.sp_proto)

        self.cmb_val = QtWidgets.QComboBox()
        self.cmb_val.addItems(["Split 60/20/20 estratificado", "Group 5-Fold CV por lomo"])
        form_tr.addRow("Validación:", self.cmb_val)
        lay_tr.addLayout(form_tr)

        self.btn_entrenar = QtWidgets.QPushButton("Entrenar (Offline PC)")
        self.btn_entrenar.setMinimumHeight(32)
        self.btn_entrenar.setStyleSheet("font-weight: bold;")
        self.btn_entrenar.clicked.connect(self._on_entrenar_clicked)
        lay_tr.addWidget(self.btn_entrenar)

        row_mod_io = QtWidgets.QHBoxLayout()
        self.btn_guardar_modelo = QtWidgets.QPushButton("Guardar modelo como...")
        self.btn_guardar_modelo.setMinimumHeight(30)
        self.btn_guardar_modelo.clicked.connect(self._on_guardar_modelo_clicked)

        self.btn_cargar_modelo = QtWidgets.QPushButton("Cargar modelo...")
        self.btn_cargar_modelo.setMinimumHeight(30)
        self.btn_cargar_modelo.clicked.connect(self._on_cargar_modelo_clicked)
        row_mod_io.addWidget(self.btn_guardar_modelo)
        row_mod_io.addWidget(self.btn_cargar_modelo)
        lay_tr.addLayout(row_mod_io)

        self.progress_bar = QtWidgets.QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        lay_tr.addWidget(self.progress_bar)

        self.lbl_modelo_estado = QtWidgets.QLabel("Sin modelo cargado. Entrena o carga una carpeta de modelos_ia/.")
        self.lbl_modelo_estado.setWordWrap(True)
        self.lbl_modelo_estado.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred
        )
        self.lbl_modelo_estado.setStyleSheet(
            "padding: 6px; border-radius: 4px; background: #f1f5f9; color: #334155; font-size: 8.5pt;"
        )
        lay_tr.addWidget(self.lbl_modelo_estado)
        lay_izq.addWidget(grp_tr)

        # --- Grupo 2: Modo Inferencia (Offline PC / Online Edge RP) ---
        grp_inf = QtWidgets.QGroupBox("2. Modo Inferencia (Offline PC / Online Edge Red Pitaya)")
        lay_inf = QtWidgets.QVBoxLayout(grp_inf)

        row_inf_btn = QtWidgets.QHBoxLayout()
        self.btn_inferir_actual = QtWidgets.QPushButton("Clasificar medida actual")
        self.btn_inferir_actual.setMinimumHeight(32)
        self.btn_inferir_actual.setStyleSheet("font-weight: bold;")
        self.btn_inferir_actual.clicked.connect(lambda: self.clasificar_medida_actual(silencioso=False))

        self.btn_evaluar_lote = QtWidgets.QPushButton("Matriz de Confusión (lote)")
        self.btn_evaluar_lote.setMinimumHeight(32)
        self.btn_evaluar_lote.clicked.connect(self._on_evaluar_lote_clicked)
        row_inf_btn.addWidget(self.btn_inferir_actual)
        row_inf_btn.addWidget(self.btn_evaluar_lote)
        lay_inf.addLayout(row_inf_btn)

        self.card_pred = QtWidgets.QFrame()
        self.card_pred.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)
        self.card_pred.setStyleSheet(
            "QFrame { background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 6px; }"
        )
        lay_card = QtWidgets.QVBoxLayout(self.card_pred)
        lay_card.setContentsMargins(10, 8, 10, 8)
        lay_card.setSpacing(4)

        self.lbl_pred_clase = QtWidgets.QLabel("Predicción: —")
        self.lbl_pred_clase.setStyleSheet("font-size: 14pt; font-weight: bold; color: #0f172a; border: none;")
        lay_card.addWidget(self.lbl_pred_clase)

        self.lbl_pred_detalle = QtWidgets.QLabel("Ejecuta una clasificación sobre la medida activa o un lote.")
        self.lbl_pred_detalle.setWordWrap(True)
        self.lbl_pred_detalle.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred
        )
        self.lbl_pred_detalle.setStyleSheet("font-size: 8.5pt; color: #475569; border: none;")
        lay_card.addWidget(self.lbl_pred_detalle)
        lay_inf.addWidget(self.card_pred)
        lay_izq.addWidget(grp_inf)

        # --- Grupo 3: Despliegue ARM Red Pitaya ---
        grp_rp = QtWidgets.QGroupBox("3. Generación y Despliegue ARM (Red Pitaya Gen 2)")
        lay_rp = QtWidgets.QVBoxLayout(grp_rp)
        lay_rp.setSpacing(6)

        self.btn_generar_c99 = QtWidgets.QPushButton("Generar ejecutable C99 ARM (local)")
        self.btn_generar_c99.setMinimumHeight(30)
        self.btn_generar_c99.clicked.connect(self._on_generar_c99_clicked)
        lay_rp.addWidget(self.btn_generar_c99)

        row_rp_ssh = QtWidgets.QHBoxLayout()
        self.btn_deploy_ssh = QtWidgets.QPushButton("Transferir y compilar en RP (SSH)")
        self.btn_deploy_ssh.setMinimumHeight(30)
        self.btn_deploy_ssh.clicked.connect(self._on_deploy_ssh_clicked)

        self.btn_bench_rp = QtWidgets.QPushButton("Medir latencia RP")
        self.btn_bench_rp.setMinimumHeight(30)
        self.btn_bench_rp.clicked.connect(self._on_bench_rp_clicked)
        row_rp_ssh.addWidget(self.btn_deploy_ssh)
        row_rp_ssh.addWidget(self.btn_bench_rp)
        lay_rp.addLayout(row_rp_ssh)

        self.lbl_deploy_estado = QtWidgets.QLabel(
            f"Destino ARM: {self.panel.remote_base_actual()}/{self.method}/ciaico_edge_infer"
        )
        self.lbl_deploy_estado.setWordWrap(True)
        self.lbl_deploy_estado.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred
        )
        self.lbl_deploy_estado.setStyleSheet(
            "padding: 5px; border-radius: 4px; background: #f1f5f9; color: #334155; font-size: 8pt;"
        )
        lay_rp.addWidget(self.lbl_deploy_estado)
        lay_izq.addWidget(grp_rp)

        lay_izq.addStretch(1)
        self.scroll.setWidget(cont_izq)
        raiz.addWidget(self.scroll)

        # ---- COLUMNA DERECHA: Gráficas (Matriz de Confusión + Curvas/Probs) y Log ----
        col_der = QtWidgets.QVBoxLayout()
        col_der.setSpacing(6)

        self.fig = Figure(figsize=(7.5, 4.4), dpi=100)
        self.canvas = FigureCanvas(self.fig)
        self.toolbar = NavigationToolbar(self.canvas, self)
        self.ax_cm = self.fig.add_subplot(121)
        self.ax_aux = self.fig.add_subplot(122)
        self._dibujar_placeholder()

        col_der.addWidget(self.toolbar)
        col_der.addWidget(self.canvas, stretch=1)

        self.txt_log = QtWidgets.QPlainTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.setMaximumHeight(130)
        self.txt_log.setPlaceholderText("Registro de entrenamiento, inferencia y transferencia SSH...")
        col_der.addWidget(self.txt_log)

        raiz.addLayout(col_der, stretch=1)

    # ---------------- Utilidades visuales y estado ----------------
    def log(self, msg: str):
        ts = datetime.now().strftime("%H:%M:%S")
        self.txt_log.appendPlainText(f"[{ts}] {msg}")

    def _set_busy(self, busy: bool):
        for btn in (
            self.btn_entrenar,
            self.btn_guardar_modelo,
            self.btn_cargar_modelo,
            self.btn_inferir_actual,
            self.btn_evaluar_lote,
            self.btn_generar_c99,
            self.btn_deploy_ssh,
            self.btn_bench_rp,
        ):
            btn.setEnabled(not busy)

    def _autodetectar_modelo_previo(self):
        exp_root = self.panel.modelos_root_actual()
        default_dir = exp_root / self.method
        if (default_dir / "modelo_ciaico.json").exists():
            try:
                self.cargar_bundle(EdgeAIModelBundle.load(default_dir))
            except Exception:
                self._limpiar_modelo_activo()
        else:
            self._limpiar_modelo_activo()

        deploy_dir = exp_root / f"deploy_arm_{self.method}"
        if (deploy_dir / "deploy_metadata.json").exists():
            self.last_deploy_dir = deploy_dir
            self.lbl_deploy_estado.setText(
                f"Paquete C99 listo en: {deploy_dir}\n"
                f"Destino RP: {self.panel.remote_base_actual()}/{self.method}/ciaico_edge_infer"
            )
            self.lbl_deploy_estado.setStyleSheet(
                "padding: 5px; border-radius: 4px; background: #eff6ff; color: #1e40af; font-size: 8pt;"
            )
        else:
            self.last_deploy_dir = None
            self.lbl_deploy_estado.setText(
                f"Destino ARM: {self.panel.remote_base_actual()}/{self.method}/ciaico_edge_infer"
            )
            self.lbl_deploy_estado.setStyleSheet(
                "padding: 5px; border-radius: 4px; background: #f1f5f9; color: #334155; font-size: 8pt;"
            )

    def _limpiar_modelo_activo(self):
        self.bundle = None
        exp_lbl = self.panel.experimento_actual()["label"]
        self.lbl_modelo_estado.setText(
            f"Sin modelo guardado para «{exp_lbl}».\nEntrena o carga una carpeta de modelo."
        )
        self.lbl_modelo_estado.setStyleSheet(
            "padding: 6px; border-radius: 4px; background: #f1f5f9; color: #334155; font-size: 8.5pt;"
        )
        self.lbl_pred_clase.setText("Predicción: —")
        self.lbl_pred_detalle.setText("Ejecuta una clasificación sobre la medida activa o un lote.")
        self._dibujar_placeholder()

    def on_experimento_cambiado(self):
        self._autodetectar_modelo_previo()

    def cargar_bundle(self, bundle: EdgeAIModelBundle):
        if bundle.method != self.method:
            raise ValueError(
                f"El modelo cargado es de tipo '{bundle.method}', no corresponde a la pestaña '{self.method}'."
            )
        self.bundle = bundle
        em = bundle.metadata.get("eval_metrics", {})
        acc_txt = f"Acc={em['accuracy']*100:.1f}% | QWK={em['qwk']:.3f}" if "accuracy" in em else "Cargado"
        ruta_txt = f"\nGuardado en: {bundle.bundle_dir}" if bundle.bundle_dir is not None else ""
        self.lbl_modelo_estado.setText(
            f"Modelo activo: {METHOD_LABELS[bundle.method]} ({bundle.loss_mode.upper()})\n"
            f"Clases: {', '.join(bundle.class_names)} | {acc_txt}{ruta_txt}"
        )
        self.lbl_modelo_estado.setStyleSheet(
            "padding: 6px; border-radius: 4px; background: #ecfdf5; color: #065f46; font-size: 8.5pt;"
        )
        if "confusion_matrix" in em:
            self._dibujar_matriz_confusion(
                np.asarray(em["confusion_matrix"], dtype=np.int64),
                bundle.class_names,
                titulo=f"Última evaluación ({em.get('accuracy', 0)*100:.1f}% | QWK={em.get('qwk', 0):.2f})",
            )

    def _dibujar_placeholder(self):
        self.ax_cm.clear()
        self.ax_aux.clear()
        self.ax_cm.text(0.5, 0.5, "Matriz de Confusión\n(entrena o evalúa un lote)", ha="center", va="center", color="#64748b")
        self.ax_cm.set_xticks([]); self.ax_cm.set_yticks([])
        self.ax_aux.text(0.5, 0.5, "Curvas de entrenamiento\n/ Probabilidades inferencia", ha="center", va="center", color="#64748b")
        self.ax_aux.set_xticks([]); self.ax_aux.set_yticks([])
        self.fig.tight_layout()
        self.canvas.draw_idle()

    def _dibujar_matriz_confusion(self, cm: np.ndarray, class_names: list[str], titulo: str = "Matriz de Confusión"):
        self.ax_cm.clear()
        k = len(class_names)
        row_sums = np.maximum(cm.sum(axis=1, keepdims=True), 1)
        cm_norm = cm / row_sums
        self.ax_cm.imshow(cm_norm, cmap="Blues", vmin=0.0, vmax=1.0, aspect="auto")
        self.ax_cm.set_xticks(range(k))
        self.ax_cm.set_yticks(range(k))
        self.ax_cm.set_xticklabels(class_names, fontsize=8, rotation=20 if k > 3 else 0)
        self.ax_cm.set_yticklabels(class_names, fontsize=8)
        self.ax_cm.set_xlabel("Predicho", fontsize=8.5)
        self.ax_cm.set_ylabel("Real", fontsize=8.5)
        self.ax_cm.set_title(titulo, fontsize=9, fontweight="bold")
        for i in range(k):
            for j in range(k):
                color = "white" if cm_norm[i, j] > 0.55 else "#0f172a"
                self.ax_cm.text(
                    j, i, f"{int(cm[i, j])}\n({cm_norm[i, j]*100:.0f}%)",
                    ha="center", va="center", color=color, fontsize=7.5, fontweight="bold",
                )
        self.fig.tight_layout()
        self.canvas.draw_idle()

    def _dibujar_curvas_entrenamiento(self, history: dict[str, list[float]]):
        self.ax_aux.clear()
        tr_l = history.get("train_loss", [])
        va_l = history.get("val_loss", [])
        if tr_l:
            ep = np.arange(1, len(tr_l) + 1)
            self.ax_aux.plot(ep, tr_l, label="Train loss", lw=1.6, color="#2563eb")
            if va_l:
                self.ax_aux.plot(ep, va_l, label="Val loss", lw=1.6, color="#dc2626")
            self.ax_aux.set_xlabel("Época", fontsize=8.5)
            self.ax_aux.set_ylabel("Pérdida", fontsize=8.5)
            self.ax_aux.set_title("Convergencia Training", fontsize=9, fontweight="bold")
            self.ax_aux.grid(True, alpha=0.3)
            self.ax_aux.legend(fontsize=8)
        else:
            self.ax_aux.text(0.5, 0.5, "Modelo convexo cerrado\n(sin épocas iterativas)", ha="center", va="center", color="#334155")
            self.ax_aux.set_xticks([]); self.ax_aux.set_yticks([])
        self.fig.tight_layout()
        self.canvas.draw_idle()

    def _dibujar_resultado_inferencia(self, res: dict[str, Any]):
        self.ax_aux.clear()
        probs = res.get("probs", [])
        loss_mode = res.get("loss_mode", "ce")
        if loss_mode == "coral" and self.bundle is not None:
            labels = [f">{self.bundle.class_names[i]}" for i in range(len(probs))]
            titulo = "Termómetro Ordinal CORAL P(y > k)"
        elif self.bundle is not None:
            labels = self.bundle.class_names[: len(probs)]
            titulo = "Confianza por clase"
        else:
            labels = [str(i) for i in range(len(probs))]
            titulo = "Scores"
        xs = np.arange(len(probs))
        colors = ["#16a34a" if p >= 0.5 else "#64748b" for p in probs]
        self.ax_aux.bar(xs, probs, color=colors, edgecolor="#0f172a", linewidth=0.6)
        if loss_mode == "coral":
            self.ax_aux.axhline(0.5, color="#dc2626", ls="--", lw=1.1, label="Umbral 0.5")
        self.ax_aux.set_ylim(0.0, 1.08)
        self.ax_aux.set_xticks(xs)
        self.ax_aux.set_xticklabels(labels, fontsize=8, rotation=15 if len(labels) > 3 else 0)
        self.ax_aux.set_title(titulo, fontsize=9, fontweight="bold")
        self.ax_aux.grid(True, axis="y", alpha=0.3)
        self.fig.tight_layout()
        self.canvas.draw_idle()

    # ---------------- 1. Training Offline PC ----------------
    def _on_entrenar_clicked(self):
        try:
            ds_cfg = self.panel.obtener_config_dataset()
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Datos no válidos", str(exc))
            return

        loss_mode = "ce"
        epochs = 60
        noise_aug = 0.0
        n_proto = 150
        if self.cmb_loss is not None:
            loss_mode = "coral" if self.cmb_loss.currentIndex() == 1 else "ce"
        if self.sp_epochs is not None:
            epochs = int(self.sp_epochs.value())
        if hasattr(self, "sp_noise_aug"):
            noise_aug = float(self.sp_noise_aug.value())
        if hasattr(self, "sp_proto"):
            n_proto = int(self.sp_proto.value())

        val_scheme = "group_5fold" if self.cmb_val.currentIndex() == 1 else "split"
        save_dir = self.panel.modelos_root_actual() / self.method

        train_cfg = {
            "method": self.method,
            "loss_mode": loss_mode,
            "val_scheme": val_scheme,
            "epochs": epochs,
            "noise_aug_pct": noise_aug,
            "n_proto": n_proto,
            "save_dir": save_dir,
        }

        self._set_busy(True)
        self.progress_bar.setValue(0)
        self.log(f"Iniciando Training Offline ({METHOD_LABELS[self.method]}, {loss_mode.upper()}, {val_scheme})...")
        self._worker = TrainWorker(ds_cfg, train_cfg, parent=self)
        self._worker.progreso.connect(self._on_train_progreso)
        self._worker.completado.connect(self._on_train_completado)
        self._worker.error.connect(self._on_train_error)
        self._worker.start()

    def _on_train_progreso(self, pct: int, msg: str):
        self.progress_bar.setValue(pct)
        self.log(msg)

    def _on_train_completado(self, res: dict[str, Any]):
        self._set_busy(False)
        self.progress_bar.setValue(100)
        bundle: EdgeAIModelBundle = res["bundle"]
        metrics = res["metrics"]
        self.cargar_bundle(bundle)
        self._dibujar_curvas_entrenamiento(res["history"])
        self._dibujar_matriz_confusion(
            np.asarray(metrics["confusion_matrix"], dtype=np.int64),
            bundle.class_names,
            titulo=(
                f"Test ({bundle.metadata.get('val_scheme', '')}) — "
                f"Acc={metrics['accuracy']*100:.1f}% | F1={metrics['macro_f1']*100:.1f}% | QWK={metrics['qwk']:.2f}"
            ),
        )
        self.log(
            f"Modelo guardado en {bundle.bundle_dir} | Acc={metrics['accuracy']*100:.2f}% | "
            f"Acc±1={metrics['acc_within_1']*100:.1f}% | QWK={metrics['qwk']:.3f} | "
            f"Tiempo={res['train_time_s']:.1f}s"
        )

    def _on_train_error(self, msg: str):
        self._set_busy(False)
        self.log(f"ERROR en entrenamiento: {msg}")
        QtWidgets.QMessageBox.warning(self, "Error de entrenamiento", msg)

    def guardar_modelo_en(self, dest_dir: str | Path) -> Path:
        if self.bundle is None:
            raise ValueError("No hay ningún modelo entrenado o cargado en esta pestaña.")
        saved = self.bundle.save(dest_dir)
        self.cargar_bundle(self.bundle)
        self.log(f"Modelo guardado en {saved}")
        return saved

    def _on_guardar_modelo_clicked(self):
        if self.bundle is None:
            QtWidgets.QMessageBox.information(
                self, "Sin modelo", "Entrena o carga primero un modelo antes de guardarlo."
            )
            return
        exp_root = self.panel.modelos_root_actual()
        exp_root.mkdir(parents=True, exist_ok=True)
        cls_tag = "_".join(c.replace("+", "p").replace("-", "m").replace("(", "").replace(")", "").replace(",", "_")
                           for c in self.bundle.class_names)[:28]
        ts = datetime.now().strftime("%Y%m%d_%H%M")
        suggested = exp_root.resolve() / f"{self.method}_{self.bundle.loss_mode}_{cls_tag}_{ts}"
        dest, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Guardar modelo CIAICO (se creará una carpeta con este nombre)",
            str(suggested),
            "Carpeta de modelo CIAICO (*)",
        )
        if not dest:
            return
        try:
            saved = self.guardar_modelo_en(dest)
            QtWidgets.QMessageBox.information(
                self,
                "Modelo guardado",
                f"Modelo guardado correctamente en:\n{saved}\n\n"
                "Puedes recuperarlo en cualquier momento con 'Cargar modelo...'.",
            )
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Error al guardar modelo", str(exc))

    def _on_cargar_modelo_clicked(self):
        exp_root = self.panel.modelos_root_actual()
        start_dir = str(exp_root.resolve()) if exp_root.exists() else (
            str(MODELOS_IA_ROOT.resolve()) if MODELOS_IA_ROOT.exists() else os.getcwd()
        )
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, "Seleccionar carpeta de modelo CIAICO", start_dir)
        if not folder:
            return
        try:
            bundle = EdgeAIModelBundle.load(folder)
            self.cargar_bundle(bundle)
            self.log(f"Modelo cargado correctamente desde {folder}")
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Error al cargar modelo", str(exc))

    # ---------------- 2. Inferencia (Offline PC / Online Edge RP) ----------------
    def clasificar_medida_actual(self, silencioso: bool = False) -> dict[str, Any] | None:
        if self.bundle is None:
            if not silencioso:
                QtWidgets.QMessageBox.information(self, "Sin modelo", "Entrena o carga primero un modelo en esta pestaña.")
            return None
        try:
            freqs, Z = extract_live_spectrum_from_data(self.panel.sd)
        except Exception as exc:
            if not silencioso:
                QtWidgets.QMessageBox.warning(self, "Medida no disponible", str(exc))
            return None

        online = self.panel.es_modo_online()
        try:
            if online:
                res = infer_single_on_redpitaya(
                    self.panel.vi, self.bundle, freqs, Z, remote_base=self.panel.remote_base_actual()
                )
                modo_txt = f"ONLINE Edge ARM (ARM={res['latency_ms']:.3f} ms | SSH={res['roundtrip_ms']:.1f} ms)"
            else:
                res = predict_single_offline(self.bundle, freqs, Z)
                modo_txt = f"OFFLINE PC Python ({res['latency_ms']:.3f} ms)"
        except Exception as exc:
            self.log(f"ERROR en inferencia: {exc}")
            if not silencioso:
                QtWidgets.QMessageBox.warning(self, "Error de inferencia", str(exc))
            return None

        self.lbl_pred_clase.setText(f"Predicción: {res['pred_label']}")
        kk_warn = " [AVISO: Lin-KK alto]" if res["kk_rms_pct"] > self.panel.sp_kk_max.value() else " [OK]"
        probs_str = ", ".join(f"{p:.2f}" for p in res["probs"])
        self.lbl_pred_detalle.setText(
            f"Modo: {modo_txt}\n"
            f"Calidad física Lin-KK: {res['kk_rms_pct']:.2f}%{kk_warn}\n"
            f"Salidas ({res['loss_mode'].upper()}): [{probs_str}]"
        )
        self._dibujar_resultado_inferencia(res)
        self.log(f"Inferencia [{modo_txt}] -> {res['pred_label']} (Lin-KK={res['kk_rms_pct']:.2f}%)")
        return res

    def _on_evaluar_lote_clicked(self):
        self.evaluar_lote(mostrar_dialogos=True)

    def evaluar_lote(self, mostrar_dialogos: bool = False) -> dict[str, Any] | None:
        if self.bundle is None:
            if mostrar_dialogos:
                QtWidgets.QMessageBox.information(self, "Sin modelo", "Entrena o carga primero un modelo en esta pestaña.")
            return None
        try:
            ds_cfg = self.panel.obtener_config_dataset()
            ds = load_eis_dataset(**ds_cfg)
        except Exception as exc:
            if mostrar_dialogos:
                QtWidgets.QMessageBox.warning(self, "Error al cargar lote", str(exc))
            return None

        if ds["class_names"] != self.bundle.class_names:
            msg = (
                f"Las clases del lote ({ds['class_names']}) no coinciden con las del modelo "
                f"({self.bundle.class_names}). Comprueba que el Experimento seleccionado coincide con el lote."
            )
            self.log(f"AVISO: {msg}")
            if mostrar_dialogos:
                QtWidgets.QMessageBox.warning(self, "Clases incompatibles", msg)
            return None

        online = self.panel.es_modo_online()
        try:
            if online:
                preds, _, timing = infer_batch_on_redpitaya(
                    self.panel.vi, self.bundle, ds["X"], remote_base=self.panel.remote_base_actual()
                )
                modo_lbl = f"Online Edge RP ({timing['arm_mean_ms']:.2f} ms/muestra)"
            else:
                preds, _, dt_ms = predict_batch_offline(self.bundle, ds["X"])
                modo_lbl = f"Offline PC ({dt_ms / max(len(ds['X']), 1):.2f} ms/muestra)"
        except Exception as exc:
            self.log(f"ERROR evaluando lote: {exc}")
            if mostrar_dialogos:
                QtWidgets.QMessageBox.warning(self, "Error evaluando lote", str(exc))
            return None

        metrics = compute_classification_metrics(ds["y"], preds, self.bundle.class_names)
        self._dibujar_matriz_confusion(
            np.asarray(metrics["confusion_matrix"], dtype=np.int64),
            self.bundle.class_names,
            titulo=(
                f"Lote N={len(ds['y'])} [{modo_lbl}]\n"
                f"Acc={metrics['accuracy']*100:.1f}% | F1={metrics['macro_f1']*100:.1f}% | QWK={metrics['qwk']:.2f}"
            ),
        )
        self.log(
            f"Evaluación lote [{modo_lbl}] N={len(ds['y'])}: Acc={metrics['accuracy']*100:.2f}% | "
            f"Macro-F1={metrics['macro_f1']*100:.2f}% | Acc±1={metrics['acc_within_1']*100:.1f}% | QWK={metrics['qwk']:.3f}"
        )
        return metrics

    # ---------------- 3. Generación C99 y Despliegue SSH ARM ----------------
    def generar_paquete_c99(self, out_dir: str | Path | None = None) -> dict[str, Any]:
        if self.bundle is None:
            raise ValueError("Entrena o carga primero un modelo antes de generar el ejecutable ARM.")
        target = (
            Path(out_dir) if out_dir is not None
            else (self.panel.modelos_root_actual() / f"deploy_arm_{self.method}")
        )
        info = generate_arm_deploy_package(self.bundle, target)
        self.last_deploy_dir = info["deploy_dir"]
        rbase = self.panel.remote_base_actual()
        self.lbl_deploy_estado.setText(
            f"Paquete C99 listo en: {info['deploy_dir']}\n"
            f"weights.h: {info['weights_bytes']/1024:.1f} KB | Destino RP: {rbase}/{self.method}/"
        )
        self.lbl_deploy_estado.setStyleSheet(
            "padding: 5px; border-radius: 4px; background: #eff6ff; color: #1e40af; font-size: 8pt;"
        )
        self.log(f"Paquete C99 ARM generado en {info['deploy_dir']} ({info['weights_bytes']/1024:.1f} KB)")
        return info

    def _on_generar_c99_clicked(self):
        try:
            self.generar_paquete_c99()
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Generación C99", str(exc))

    def _on_deploy_ssh_clicked(self):
        try:
            if self.last_deploy_dir is None or not (self.last_deploy_dir / "deploy_metadata.json").exists():
                self.generar_paquete_c99()
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Despliegue Red Pitaya", str(exc))
            return

        self._set_busy(True)
        self.log("Iniciando transferencia SFTP y compilación remota ARM en Red Pitaya...")
        self._worker = SSHActionWorker(
            deploy_to_redpitaya_ssh,
            self.panel.vi,
            self.last_deploy_dir,
            self.panel.remote_base_actual(),
            log_cb="emit",
        )
        self._worker.log.connect(self.log)
        self._worker.completado.connect(self._on_deploy_ok)
        self._worker.error.connect(self._on_ssh_error)
        self._worker.start()

    def _on_deploy_ok(self, res: dict[str, Any]):
        self._set_busy(False)
        b = res.get("bench", {})
        self.lbl_deploy_estado.setText(
            f"DESPLEGADO en Red Pitaya ({res.get('compile_target', 'rp')}): {res.get('remote_bin')}\n"
            f"Latencia ARM verificada: media={b.get('mean_ms', 0):.3f} ms | p99={b.get('p99_ms', 0):.3f} ms"
        )
        self.lbl_deploy_estado.setStyleSheet(
            "padding: 5px; border-radius: 4px; background: #ecfdf5; color: #065f46; font-size: 8pt;"
        )
        self.panel.actualizar_estado_rp()

    def _on_bench_rp_clicked(self):
        self._set_busy(True)
        self.log(f"Ejecutando benchmark ARM (--bench 500) en Red Pitaya para {self.method}...")
        self._worker = SSHActionWorker(
            benchmark_on_redpitaya, self.panel.vi, self.method, 500, self.panel.remote_base_actual()
        )
        self._worker.completado.connect(self._on_bench_ok)
        self._worker.error.connect(self._on_ssh_error)
        self._worker.start()

    def _on_bench_ok(self, res: dict[str, Any]):
        self._set_busy(False)
        self.log(
            f"Benchmark ARM Red Pitaya ({res.get('iters')} iters): "
            f"media={res.get('mean_ms', 0):.3f} ms | p50={res.get('p50_ms', 0):.3f} ms | p99={res.get('p99_ms', 0):.3f} ms"
        )
        self.lbl_deploy_estado.setText(
            f"Benchmark ARM ({res.get('iters')} iters): media={res.get('mean_ms', 0):.3f} ms | "
            f"p50={res.get('p50_ms', 0):.3f} ms | p99={res.get('p99_ms', 0):.3f} ms"
        )

    def _on_ssh_error(self, msg: str):
        self._set_busy(False)
        self.log(f"ERROR Red Pitaya SSH: {msg}")
        QtWidgets.QMessageBox.warning(self, "Comunicación Red Pitaya (SSH)", msg)


# ==============================================================================
# Panel principal 'IA / Edge' integrado en FluentWindow
# ==============================================================================
class EdgeAIPanel(QtWidgets.QWidget):
    """Centro de Operaciones IA / Edge con 3 pestañas (BiSweep-GRU, ResConv1D-LiteRT, RBF-SVM)."""

    def __init__(self, data, visa=None, backend=None, parent=None):
        super().__init__(parent)
        self.setObjectName("EdgeAIPanel")
        self.sd = data
        self.vi = visa
        self.be = backend
        self._construir_ui()

    def _construir_ui(self):
        raiz = QtWidgets.QVBoxLayout(self)
        raiz.setContentsMargins(12, 10, 12, 10)
        raiz.setSpacing(8)

        # Cabecera superior
        header = QtWidgets.QHBoxLayout()
        titulo = QtWidgets.QLabel("Centro de Operaciones IA / Edge (PC Offline <-> Red Pitaya ARM Online)")
        titulo.setStyleSheet("font-size: 13pt; font-weight: bold;")
        header.addWidget(titulo)
        header.addStretch(1)

        self.lbl_rp_status = QtWidgets.QLabel("Red Pitaya Edge: sin comprobar")
        self.lbl_rp_status.setStyleSheet(
            "padding: 4px 10px; border-radius: 4px; background: #f1f5f9; color: #334155; font-size: 8.5pt;"
        )
        header.addWidget(self.lbl_rp_status)

        self.btn_comprobar_rp = QtWidgets.QPushButton("Comprobar RP")
        self.btn_comprobar_rp.clicked.connect(self.actualizar_estado_rp)
        header.addWidget(self.btn_comprobar_rp)
        raiz.addLayout(header)

        # Barra compartida de Experimento, Base de Datos y Modo de Ejecución
        grp_top = QtWidgets.QGroupBox("Experimento, Base de Datos y Modo de Inferencia")
        lay_top = QtWidgets.QVBoxLayout(grp_top)
        lay_top.setSpacing(6)

        row1 = QtWidgets.QHBoxLayout()
        lbl_exp = QtWidgets.QLabel("Experimento:")
        lbl_exp.setStyleSheet("font-weight: bold;")
        row1.addWidget(lbl_exp)

        self.cmb_experimento = QtWidgets.QComboBox()
        for exp in EXPERIMENTOS_CIAICO:
            self.cmb_experimento.addItem(exp["label"])
        self.cmb_experimento.setMinimumWidth(250)
        row1.addWidget(self.cmb_experimento)

        row1.addSpacing(8)
        row1.addWidget(QtWidgets.QLabel("Fuente:"))
        self.cmb_fuente = QtWidgets.QComboBox()
        self.cmb_fuente.addItems([
            "BD activa Miopatía (.hdf)",
            "Fichero .hdf / .h5",
            "Carpeta CSV 4P",
            "Dataset DRT .npz (Repo 4)",
        ])
        self.cmb_fuente.currentIndexChanged.connect(self._on_fuente_cambiada)
        row1.addWidget(self.cmb_fuente)

        self.txt_ruta_datos = QtWidgets.QLineEdit()
        self.txt_ruta_datos.setPlaceholderText("Ruta al fichero .hdf, .npz o carpeta CSV 4P...")
        row1.addWidget(self.txt_ruta_datos, stretch=1)

        self.btn_examinar = QtWidgets.QPushButton("Examinar...")
        self.btn_examinar.clicked.connect(self._on_examinar_datos)
        row1.addWidget(self.btn_examinar)

        self.lbl_mapeo = QtWidgets.QLabel("Mapeo:")
        self.txt_state_map = QtWidgets.QLineEdit(EXPERIMENTOS_CIAICO[0]["state_map"])
        self.txt_state_map.setMaximumWidth(175)
        self.txt_state_map.setToolTip("Mapeo de columna 'Estado' en HDF: ej. '0:C0,2:C1,4:C2' o '0:A,1:B+,2:B,3:B-,4:C'")
        row1.addWidget(self.lbl_mapeo)
        row1.addWidget(self.txt_state_map)
        lay_top.addLayout(row1)

        row2 = QtWidgets.QHBoxLayout()
        self.chk_linkk = QtWidgets.QCheckBox("Filtro Lin-KK")
        self.chk_linkk.setChecked(True)
        row2.addWidget(self.chk_linkk)

        self.sp_kk_max = QtWidgets.QDoubleSpinBox()
        self.sp_kk_max.setRange(0.5, 25.0)
        self.sp_kk_max.setDecimals(1)
        self.sp_kk_max.setValue(2.5)
        self.sp_kk_max.setSuffix(" %")
        self.sp_kk_max.setMaximumWidth(80)
        row2.addWidget(self.sp_kk_max)

        row2.addSpacing(20)
        row2.addWidget(QtWidgets.QLabel("Inferencia:"))
        self.rb_offline = QtWidgets.QRadioButton("Offline (PC Python)")
        self.rb_online = QtWidgets.QRadioButton("Online Edge (ARM Red Pitaya)")
        self.rb_offline.setChecked(True)
        self.bg_modo_inf = QtWidgets.QButtonGroup(self)
        self.bg_modo_inf.addButton(self.rb_offline, 0)
        self.bg_modo_inf.addButton(self.rb_online, 1)
        row2.addWidget(self.rb_offline)
        row2.addWidget(self.rb_online)

        row2.addStretch(1)
        self.chk_auto_clasificar = QtWidgets.QCheckBox("Auto-clasificar tras cada medida")
        row2.addWidget(self.chk_auto_clasificar)
        lay_top.addLayout(row2)

        raiz.addWidget(grp_top)

        # Pestañas: 0) Calibrado DRT + 3 métodos seleccionados del Trío Final
        self.tabs = QtWidgets.QTabWidget()
        self.tab_drt = CalibradoDRTTab(self)
        self.tab_bisweep = MetodoEdgeTab(METHOD_BISWEEP_GRU, self)
        self.tab_resconv1d = MetodoEdgeTab(METHOD_RESCONV1D, self)
        self.tab_rbf_svm = MetodoEdgeTab(METHOD_RBF_SVM, self)

        self.tabs.addTab(self.tab_drt, "Calibrado DRT")
        self.tabs.addTab(self.tab_bisweep, "BiSweep-GRU (8+8)")
        self.tabs.addTab(self.tab_resconv1d, "ResConv1D-LiteRT")
        self.tabs.addTab(self.tab_rbf_svm, "RBF-SVM (Clásico)")
        raiz.addWidget(self.tabs, stretch=1)

        self.cmb_experimento.currentIndexChanged.connect(self._on_experimento_cambiado)
        self._aplicar_visibilidad_experimento()
        self._on_fuente_cambiada(0)

    def experimento_actual(self) -> dict[str, Any]:
        idx = self.cmb_experimento.currentIndex()
        if idx < 0 or idx >= len(EXPERIMENTOS_CIAICO):
            idx = 0
        return EXPERIMENTOS_CIAICO[idx]

    def experimento_slug(self) -> str:
        return str(self.experimento_actual()["slug"])

    def modelos_root_actual(self) -> Path:
        return MODELOS_IA_ROOT / self.experimento_slug()

    def remote_base_actual(self) -> str:
        return f"{DEFAULT_REMOTE_BASE}/{self.experimento_slug()}"

    def _aplicar_visibilidad_experimento(self):
        exp = self.experimento_actual()
        es_custom = bool(exp["custom_map"])
        self.lbl_mapeo.setVisible(es_custom)
        self.txt_state_map.setVisible(es_custom)
        if not es_custom:
            self.txt_state_map.setText(exp["state_map"])

    def _on_experimento_cambiado(self, _idx: int):
        self._aplicar_visibilidad_experimento()
        self.tab_drt.on_experimento_cambiado()
        for tab in (self.tab_bisweep, self.tab_resconv1d, self.tab_rbf_svm):
            tab.on_experimento_cambiado()

    def _on_fuente_cambiada(self, idx: int):
        if idx == 0:
            db_path = str(self.sd.def_cfg.get("io_h5file_name", "")) if hasattr(self.sd, "def_cfg") else ""
            self.txt_ruta_datos.setText(db_path)

    def _on_examinar_datos(self):
        idx = self.cmb_fuente.currentIndex()
        if idx == 2:
            path = QtWidgets.QFileDialog.getExistingDirectory(self, "Seleccionar carpeta con CSV 4P", os.getcwd())
        elif idx == 3:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, "Seleccionar dataset DRT (.npz)", os.getcwd(), "NumPy NPZ (*.npz);;Todos (*.*)"
            )
        else:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, "Seleccionar base de datos HDF", os.getcwd(), "HDF5 (*.hdf *.h5);;Todos (*.*)"
            )
        if path:
            self.txt_ruta_datos.setText(path)

    def es_modo_online(self) -> bool:
        return self.rb_online.isChecked()

    def obtener_config_dataset(self) -> dict[str, Any]:
        if self.cmb_fuente.currentIndex() == 0 and not self.txt_ruta_datos.text().strip():
            self._on_fuente_cambiada(0)
        ruta = self.txt_ruta_datos.text().strip()
        if not ruta:
            raise ValueError("Especifica primero la ruta de la base de datos (.hdf, carpeta CSV 4P o .npz).")
        exp = self.experimento_actual()
        smap = self.txt_state_map.text().strip() if exp["custom_map"] else exp["state_map"]
        return {
            "source_path": ruta,
            "state_map_str": smap,
            "use_linkk_filter": self.chk_linkk.isChecked(),
            "max_kk_pct": float(self.sp_kk_max.value()),
            "collapse_yake_2cl": bool(exp["collapse_yake_2cl"]),
        }

    def tab_activa(self) -> QtWidgets.QWidget:
        return self.tabs.currentWidget()

    def actualizar_estado_rp(self):
        tab = self.tab_activa()
        method = tab.method if isinstance(tab, MetodoEdgeTab) else METHOD_BISWEEP_GRU
        exp_slug = self.experimento_slug()
        st = check_redpitaya_edge_status(self.vi, method, self.remote_base_actual())
        if st["ssh_ok"] and st["binary_ready"]:
            self.lbl_rp_status.setText(f"Red Pitaya Edge: LISTO ({exp_slug}/{method})")
            self.lbl_rp_status.setStyleSheet(
                "padding: 4px 10px; border-radius: 4px; background: #ecfdf5; color: #065f46; font-size: 8.5pt; font-weight: bold;"
            )
        elif st["ssh_ok"]:
            self.lbl_rp_status.setText(f"Red Pitaya SSH OK (falta desplegar {exp_slug}/{method})")
            self.lbl_rp_status.setStyleSheet(
                "padding: 4px 10px; border-radius: 4px; background: #fffbeb; color: #92400e; font-size: 8.5pt;"
            )
        else:
            self.lbl_rp_status.setText("Red Pitaya desconectada (solo modo Offline PC)")
            self.lbl_rp_status.setStyleSheet(
                "padding: 4px 10px; border-radius: 4px; background: #fef2f2; color: #991b1b; font-size: 8.5pt;"
            )

    def on_nueva_medida(self):
        """Gancho llamado por `BACK_END` al finalizar un barrido o cargar una medida."""
        if not self.chk_auto_clasificar.isChecked():
            return
        tab = self.tab_activa()
        if isinstance(tab, MetodoEdgeTab) and tab.bundle is not None:
            tab.clasificar_medida_actual(silencioso=True)
