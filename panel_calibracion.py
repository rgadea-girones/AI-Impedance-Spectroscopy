"""Panel gráfico de Autocalibración por Inversión Matemática (AFE 4P Kelvin).

Sustituye la antigua pestaña de calibración GPIB del Agilent 4294A por una interfaz
moderna en PySide6 orientada al AFE modular de Red Pitaya Gen 2, con edición de
parámetros físicos, persistencia en JSON y comparación visual Cruda vs. Autocalibrada.
"""

from __future__ import annotations

import csv
import os
import numpy as np
from PySide6 import QtCore, QtWidgets
from matplotlib.backends.backend_qtagg import (
    FigureCanvasQTAgg as FigureCanvas,
    NavigationToolbar2QT as NavigationToolbar,
)
from matplotlib.figure import Figure

from calibracion_analitica import (
    ARCHIVO_CALIBRACION_DEFECTO,
    BANCO_SHUNT_HARDWARE,
    BANCO_SHUNT_SIMULACION_V4,
    ParametrosAFE,
    calibrar_k_adc_flash,
)


class CalibracionPanel(QtWidgets.QWidget):
    """Subinterfaz de la pestaña 'Calibración' para inversión analítica 4P."""

    calibracion_aplicada = QtCore.Signal()

    def __init__(self, data, visa=None, backend=None, parent=None):
        super().__init__(parent)
        self.setObjectName("CalibracionPanel")
        self.sd = data
        self.vi = visa
        self.be = backend
        self._bloqueando_ui = True

        if not hasattr(self.sd, "calibracion_params") or self.sd.calibracion_params is None:
            self.sd.calibracion_params = ParametrosAFE.cargar_json()

        self._construir_ui()
        self.cargar_desde_params(self.sd.calibracion_params)
        self.actualizar_grafica()

    def _crear_spin(self, minimo, maximo, decimales, paso, sufijo=""):
        sp = QtWidgets.QDoubleSpinBox()
        sp.setRange(minimo, maximo)
        sp.setDecimals(decimales)
        sp.setSingleStep(paso)
        if sufijo:
            sp.setSuffix(f" {sufijo}")
        sp.setMinimumWidth(120)
        sp.valueChanged.connect(self._on_parametro_cambiado)
        return sp

    def _construir_ui(self):
        layout_raiz = QtWidgets.QHBoxLayout(self)
        layout_raiz.setContentsMargins(12, 12, 12, 12)
        layout_raiz.setSpacing(12)

        # ---- COLUMNA IZQUIERDA: controles y parámetros físicos ----
        panel_izq = QtWidgets.QWidget()
        lay_izq = QtWidgets.QVBoxLayout(panel_izq)
        lay_izq.setContentsMargins(0, 0, 0, 0)
        lay_izq.setSpacing(8)

        titulo = QtWidgets.QLabel("Autocalibración por Inversión Matemática (4P Kelvin)")
        titulo.setStyleSheet("font-size: 13pt; font-weight: bold;")
        lay_izq.addWidget(titulo)

        self.chk_activa = QtWidgets.QCheckBox("Activar autocalibración analítica en cada medida")
        self.chk_activa.setStyleSheet("font-weight: bold; font-size: 10pt;")
        self.chk_activa.stateChanged.connect(self._on_toggle_activa)
        lay_izq.addWidget(self.chk_activa)

        self.lbl_estado = QtWidgets.QLabel("Estado: Desactivada")
        self.lbl_estado.setWordWrap(True)
        self.lbl_estado.setStyleSheet(
            "padding: 6px; border-radius: 4px; background: #f1f5f9; color: #334155;"
        )
        lay_izq.addWidget(self.lbl_estado)

        # Grupo 1: INA AD8421 + U8
        grp_ina = QtWidgets.QGroupBox("Etapa Tensión — INA (AD8421) + Switch U8")
        form_ina = QtWidgets.QFormLayout(grp_ina)
        self.sp_r_in_ina = self._crear_spin(0.001, 100.0, 3, 0.1, "TΩ")
        self.sp_r_bias_ina = self._crear_spin(0.1, 10000.0, 2, 10.0, "MΩ")
        self.sp_c_in_ina = self._crear_spin(0.0, 100.0, 2, 0.5, "pF")
        self.sp_c_u8_off = self._crear_spin(0.0, 100.0, 2, 0.5, "pF")
        self.sp_c_u8_off.setToolTip(
            "Capacitancia parásita OFF del switch U8 (ADG4612) sobre Sense+/Sense- (13 pF en AFE_ver06; 0 si no está montado)."
        )
        self.sp_f_p_ina = self._crear_spin(0.0, 200.0, 2, 1.0, "MHz")
        self.sp_f_p_ina.setToolTip(
            "Polo de retardo de grupo del AD8421 (11 MHz en AFE_ver06; 0 = ancho de banda ideal / v4)."
        )
        form_ina.addRow("R_in diferencial:", self.sp_r_in_ina)
        form_ina.addRow("R_bias a masa:", self.sp_r_bias_ina)
        form_ina.addRow("C_in entrada INA:", self.sp_c_in_ina)
        form_ina.addRow("C_u8_off (U8 Sense):", self.sp_c_u8_off)
        form_ina.addRow("Polo f_p AD8421:", self.sp_f_p_ina)
        lay_izq.addWidget(grp_ina)

        # Grupo 2: TIA AD844 + ADG4612 + ADC
        grp_tia = QtWidgets.QGroupBox("Etapa Corriente — TIA (AD844 TZ/OUT) + ADG4612")
        form_tia = QtWidgets.QFormLayout(grp_tia)
        self.sp_r_in_adc = self._crear_spin(0.01, 100.0, 3, 0.1, "MΩ")
        self.sp_c_in_adc = self._crear_spin(0.0, 200.0, 2, 1.0, "pF")
        self.sp_c_in_adc.setToolTip("En AFE_ver06 pin 6 OUT aísla ADC2 del nodo TZ (0 pF); en v4/ver05 = 10 pF.")
        self.sp_c_f = self._crear_spin(0.0, 100.0, 2, 0.5, "pF")
        self.sp_c_leak = self._crear_spin(0.0, 100.0, 2, 0.5, "pF")
        self.sp_c_tz_base = self._crear_spin(0.0, 300.0, 2, 1.0, "pF")
        self.sp_c_tz_base.setToolTip(
            "Capacitancia fija en nodo TZ por los canales OFF del multiplexor U2 ADG4612 (77 pF en AFE_ver06 -> 93.5 pF total con 1 sw ON)."
        )
        self.sp_r_sw_on = self._crear_spin(0.0, 100.0, 2, 0.5, "Ω")
        self.sp_c_sw = self._crear_spin(0.0, 100.0, 2, 1.0, "pF")
        self.sp_f_p_ad844 = self._crear_spin(0.0, 500.0, 1, 5.0, "MHz")
        self.sp_f_p_ad844.setToolTip("Polo del buffer pin 6 OUT del AD844 (60 MHz en AFE_ver06; 0 = ideal / v4).")
        self.sp_delay_ns = self._crear_spin(-200.0, 200.0, 2, 1.0, "ns")
        form_tia.addRow("R carga nodo TZ:", self.sp_r_in_adc)
        form_tia.addRow("C_in ADC en TZ:", self.sp_c_in_adc)
        form_tia.addRow("C_f nodo TZ:", self.sp_c_f)
        form_tia.addRow("C_leak PCB/cable:", self.sp_c_leak)
        form_tia.addRow("C_tz base U2 (OFF):", self.sp_c_tz_base)
        form_tia.addRow("R_ON switch ADG4612:", self.sp_r_sw_on)
        form_tia.addRow("C_sw por switch ON:", self.sp_c_sw)
        form_tia.addRow("Polo f_p AD844:", self.sp_f_p_ad844)
        form_tia.addRow("Compensación retardo:", self.sp_delay_ns)
        lay_izq.addWidget(grp_tia)

        # Grupo 3: Contactos Electrodo-Tejido
        grp_cont = QtWidgets.QGroupBox("Contactos Electrodo–Tejido (De-embedding Fv)")
        form_cont = QtWidgets.QFormLayout(grp_cont)
        self.chk_flash = QtWidgets.QCheckBox("Extracción Flash automática (< 80 Hz si hay MODULOB)")
        self.chk_flash.stateChanged.connect(self._on_parametro_cambiado)
        form_cont.addRow(self.chk_flash)

        self.sp_r_contact = self._crear_spin(0.0, 5000.0, 2, 5.0, "kΩ")
        self.sp_r_contact.setToolTip(
            "Valor usado en modo manual o como respaldo cuando el bitstream no expone MODULOB."
        )
        self.sp_c_p = self._crear_spin(0.0, 200.0, 2, 0.5, "pF")
        self.sp_r_tia_inv = self._crear_spin(0.0, 500.0, 1, 5.0, "Ω")
        form_cont.addRow("R_contact manual/respaldo:", self.sp_r_contact)
        form_cont.addRow("C_p parásita contacto:", self.sp_c_p)
        form_cont.addRow("R_in TIA inversora:", self.sp_r_tia_inv)

        # Calibración en banco de k_adc_flash usando la resistencia patrón (p. ej. R11 = 1 kΩ)
        self.sp_r_patron = self._crear_spin(1.0, 1000000.0, 1, 100.0, "Ω")
        self.sp_r_patron.setValue(1000.0)
        self.sp_r_patron.setToolTip("Resistencia patrón conocida entre terminales (R11 = 1 kΩ en AFE_ver06).")
        self.lbl_k_adc = QtWidgets.QLabel("5.234e-10")
        self.lbl_k_adc.setStyleSheet("font-family: Consolas; font-weight: bold;")
        self.btn_calibrar_flash = QtWidgets.QPushButton("Calibrar k_adc_flash con R patrón")
        self.btn_calibrar_flash.setToolTip(
            "Conecta R patrón (p. ej. R11 = 1 kΩ), realiza una medida con f < 80 Hz y pulsa este botón."
        )
        self.btn_calibrar_flash.clicked.connect(self.calibrar_flash_con_patron)
        form_cont.addRow("R patrón (R11):", self.sp_r_patron)
        form_cont.addRow("k_adc_flash activo:", self.lbl_k_adc)
        form_cont.addRow(self.btn_calibrar_flash)
        lay_izq.addWidget(grp_cont)

        # Botones de acción
        grid_btn = QtWidgets.QGridLayout()
        self.btn_aplicar = QtWidgets.QPushButton("Aplicar a medida actual")
        self.btn_aplicar.setMinimumHeight(34)
        self.btn_aplicar.clicked.connect(self.aplicar_a_medida_actual)

        self.btn_consolidar = QtWidgets.QPushButton("Guardar como defecto")
        self.btn_consolidar.clicked.connect(self.guardar_defecto)

        self.btn_cargar = QtWidgets.QPushButton("Cargar perfil (.json)")
        self.btn_cargar.clicked.connect(self.cargar_perfil_dialogo)

        self.btn_guardar = QtWidgets.QPushButton("Exportar perfil (.json)")
        self.btn_guardar.clicked.connect(self.guardar_perfil_dialogo)

        self.btn_fabrica = QtWidgets.QPushButton("Preset AFE_ver06 (PCB)")
        self.btn_fabrica.setToolTip("Carga los parámetros validados en LTspice 26.2 para AFE_ver06.kicad_sch (±9.09 V, TZ/OUT sep., U8 13 pF).")
        self.btn_fabrica.clicked.connect(self.restaurar_fabrica)

        self.btn_preset_v4 = QtWidgets.QPushButton("Preset Sim. v4 / ver05")
        self.btn_preset_v4.setToolTip("Carga los parámetros del banco de simulación Symphony/Nettype v4.")
        self.btn_preset_v4.clicked.connect(self.restaurar_preset_v4)

        self.btn_cargar_sim = QtWidgets.QPushButton("Probar con CSV simulación v4 (offline)")
        self.btn_cargar_sim.setToolTip(
            "Carga un CSV de simulación Symphony/Nettype v4 (con modulo_b y curva Golden) para probar sin Red Pitaya."
        )
        self.btn_cargar_sim.clicked.connect(self.cargar_simulacion_v4_dialogo)

        grid_btn.addWidget(self.btn_aplicar, 0, 0, 1, 2)
        grid_btn.addWidget(self.btn_fabrica, 1, 0)
        grid_btn.addWidget(self.btn_preset_v4, 1, 1)
        grid_btn.addWidget(self.btn_consolidar, 2, 0, 1, 2)
        grid_btn.addWidget(self.btn_cargar, 3, 0)
        grid_btn.addWidget(self.btn_guardar, 3, 1)
        grid_btn.addWidget(self.btn_cargar_sim, 4, 0, 1, 2)
        lay_izq.addLayout(grid_btn)
        lay_izq.addStretch(1)

        scroll_izq = QtWidgets.QScrollArea()
        scroll_izq.setWidgetResizable(True)
        scroll_izq.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        scroll_izq.setWidget(panel_izq)
        scroll_izq.setMinimumWidth(370)
        scroll_izq.setMaximumWidth(450)
        layout_raiz.addWidget(scroll_izq)

        # ---- COLUMNA DERECHA: gráfica comparativa Cruda vs. Autocalibrada ----
        panel_der = QtWidgets.QWidget()
        lay_der = QtWidgets.QVBoxLayout(panel_der)
        lay_der.setContentsMargins(0, 0, 0, 0)
        lay_der.setSpacing(6)

        self.fig = Figure(figsize=(6.5, 5.5), dpi=100)
        self.canvas = FigureCanvas(self.fig)
        self.toolbar = NavigationToolbar(self.canvas, panel_der)
        self.ax_mag = self.fig.add_subplot(211)
        self.ax_fase = self.fig.add_subplot(212, sharex=self.ax_mag)

        lay_der.addWidget(self.toolbar)
        lay_der.addWidget(self.canvas, stretch=1)

        self.lbl_resumen = QtWidgets.QLabel(
            "Realiza o carga una medida para comparar el espectro crudo frente a la inversión analítica."
        )
        self.lbl_resumen.setWordWrap(True)
        self.lbl_resumen.setStyleSheet(
            "font-family: Consolas; font-size: 8.5pt; padding: 6px; "
            "background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 4px;"
        )
        lay_der.addWidget(self.lbl_resumen)

        layout_raiz.addWidget(panel_der, stretch=1)

    def leer_params(self) -> ParametrosAFE:
        """Construye un `ParametrosAFE` con los valores actuales de la interfaz."""
        prev = getattr(self.sd, "calibracion_params", None)
        r_banco = prev.r_banco if isinstance(prev, ParametrosAFE) else BANCO_SHUNT_HARDWARE
        k_adc_flash = prev.k_adc_flash if isinstance(prev, ParametrosAFE) else 5.234e-10
        perfil_hw = prev.perfil_hw if isinstance(prev, ParametrosAFE) else "afe_ver06"
        vosc = float(self.sd.def_cfg.get("vosc", {}).get("value", 0.5)) if hasattr(self.sd, "def_cfg") and isinstance(self.sd.def_cfg, dict) else 0.5
        return ParametrosAFE(
            activa=self.chk_activa.isChecked(),
            perfil_hw=perfil_hw,
            r_in_ina=self.sp_r_in_ina.value() * 1.0e12,
            r_bias_ina=self.sp_r_bias_ina.value() * 1.0e6,
            c_in_ina=self.sp_c_in_ina.value() * 1.0e-12,
            c_u8_off=self.sp_c_u8_off.value() * 1.0e-12,
            f_p_ina_hz=self.sp_f_p_ina.value() * 1.0e6,
            r_in_adc=self.sp_r_in_adc.value() * 1.0e6,
            c_in_adc=self.sp_c_in_adc.value() * 1.0e-12,
            c_f=self.sp_c_f.value() * 1.0e-12,
            c_leak=self.sp_c_leak.value() * 1.0e-12,
            c_tz_base=self.sp_c_tz_base.value() * 1.0e-12,
            r_sw_on=self.sp_r_sw_on.value(),
            c_sw=self.sp_c_sw.value() * 1.0e-12,
            f_p_ad844_hz=self.sp_f_p_ad844.value() * 1.0e6,
            r_in_tia_inv=self.sp_r_tia_inv.value(),
            delay_ns=self.sp_delay_ns.value(),
            c_p=self.sp_c_p.value() * 1.0e-12,
            r_contact_manual=self.sp_r_contact.value() * 1.0e3,
            usar_flash_r_contact=self.chk_flash.isChecked(),
            k_adc_flash=k_adc_flash,
            v_gen_amp_v=vosc,
            r_banco=r_banco,
        )

    def cargar_desde_params(self, params: ParametrosAFE) -> None:
        """Sincroniza los controles de la UI con un objeto `ParametrosAFE`."""
        self._bloqueando_ui = True
        try:
            self.chk_activa.setChecked(bool(params.activa))
            self.sp_r_in_ina.setValue(params.r_in_ina / 1.0e12)
            self.sp_r_bias_ina.setValue(params.r_bias_ina / 1.0e6)
            self.sp_c_in_ina.setValue(params.c_in_ina / 1.0e-12)
            self.sp_c_u8_off.setValue(params.c_u8_off / 1.0e-12)
            self.sp_f_p_ina.setValue(params.f_p_ina_hz / 1.0e6)
            self.sp_r_in_adc.setValue(params.r_in_adc / 1.0e6)
            self.sp_c_in_adc.setValue(params.c_in_adc / 1.0e-12)
            self.sp_c_f.setValue(params.c_f / 1.0e-12)
            self.sp_c_leak.setValue(params.c_leak / 1.0e-12)
            self.sp_c_tz_base.setValue(params.c_tz_base / 1.0e-12)
            self.sp_r_sw_on.setValue(params.r_sw_on)
            self.sp_c_sw.setValue(params.c_sw / 1.0e-12)
            self.sp_f_p_ad844.setValue(params.f_p_ad844_hz / 1.0e6)
            self.sp_delay_ns.setValue(params.delay_ns)
            self.chk_flash.setChecked(bool(params.usar_flash_r_contact))
            self.sp_r_contact.setValue(params.r_contact_manual / 1.0e3)
            self.sp_c_p.setValue(params.c_p / 1.0e-12)
            self.sp_r_tia_inv.setValue(params.r_in_tia_inv)
            self.lbl_k_adc.setText(f"{params.k_adc_flash:.4e}")
            self.sd.calibracion_params = params
        finally:
            self._bloqueando_ui = False
        self._refrescar_estado()

    def _on_parametro_cambiado(self, *_):
        if self._bloqueando_ui:
            return
        self.sd.calibracion_params = self.leer_params()
        self._refrescar_estado()

    def _on_toggle_activa(self, *_):
        if self._bloqueando_ui:
            return
        self.sd.calibracion_params = self.leer_params()
        self._refrescar_estado()
        if len(getattr(self.sd, "freq", [])) > 0:
            self.aplicar_a_medida_actual()

    def _refrescar_estado(self):
        p = self.sd.calibracion_params
        res = getattr(self.sd, "ultimo_resultado_cal", None)
        if not p.activa:
            self.lbl_estado.setText("Estado: Desactivada (se muestran medidas crudas)")
            self.lbl_estado.setStyleSheet(
                "padding: 6px; border-radius: 4px; background: #f1f5f9; color: #334155;"
            )
            return
        if res is not None:
            origen = "Flash (< 80 Hz)" if res.origen_r_contact == "flash" else "Manual"
            texto = f"Estado: ACTIVA | R_contact = {res.r_contact_usado / 1e3:.2f} kΩ ({origen})"
        else:
            modo = "Flash auto (respaldo manual)" if p.usar_flash_r_contact else "Manual"
            texto = f"Estado: ACTIVA | Modo R_contact: {modo} ({p.r_contact_manual / 1e3:.2f} kΩ)"
        self.lbl_estado.setText(texto)
        self.lbl_estado.setStyleSheet(
            "padding: 6px; border-radius: 4px; background: #dcfce7; color: #166534; font-weight: bold;"
        )

    def calibrar_flash_con_patron(self, mostrar_dialogo: bool = True):
        """Calibra `k_adc_flash` a partir de la medida actual sobre una R patrón (p. ej. R11 = 1 kΩ)."""
        params = self.leer_params()
        r_patron = float(self.sp_r_patron.value())
        try:
            res = calibrar_k_adc_flash(
                freq_hz=getattr(self.sd, "freq", []),
                z_mod_raw=getattr(self.sd, "Z_mod_raw", []),
                mag_i_raw=getattr(self.sd, "mag_i_raw", None),
                r_patron_ohm=r_patron,
                params=params,
            )
        except ValueError as exc:
            if mostrar_dialogo:
                QtWidgets.QMessageBox.warning(self, "Calibración Flash (k_adc_flash)", str(exc))
            return None

        params.k_adc_flash = res.k_adc_flash
        self.cargar_desde_params(params)
        if len(getattr(self.sd, "freq", [])) > 0:
            self.aplicar_a_medida_actual()
        if mostrar_dialogo:
            QtWidgets.QMessageBox.information(
                self,
                "Calibración Flash completada",
                f"k_adc_flash calibrado = {res.k_adc_flash:.6e}\n"
                f"Puntos usados (< {params.f_max_flash_hz:.0f} Hz): {res.n_puntos}\n"
                f"R patrón: {res.r_patron_ohm:.1f} Ω\n"
                f"R_contact residual sobre patrón: {res.r_contact_residual_ohm:.1f} Ω\n\n"
                "Pulsa 'Guardar como defecto' para conservar esta constante en futuras sesiones.",
            )
        return res

    def aplicar_a_medida_actual(self):
        """Aplica (o desactiva) la autocalibración sobre los datos actuales en memoria."""
        self.sd.calibracion_params = self.leer_params()
        if self.vi is not None and hasattr(self.vi, "aplicar_autocalibracion"):
            self.vi.aplicar_autocalibracion(params=self.sd.calibracion_params)
        self._refrescar_estado()
        self.actualizar_grafica()
        if self.be is not None and hasattr(self.be, "redraw_measure") and len(self.sd.freq) > 0:
            self.be.redraw_measure()
        self.calibracion_aplicada.emit()

    def guardar_defecto(self):
        params = self.leer_params()
        self.sd.calibracion_params = params
        params.guardar_json(ARCHIVO_CALIBRACION_DEFECTO)
        QtWidgets.QMessageBox.information(
            self,
            "Calibración Analítica",
            f"Parámetros guardados por defecto en:\n{ARCHIVO_CALIBRACION_DEFECTO}",
        )

    def restaurar_fabrica(self):
        params = ParametrosAFE.preset_afe_ver06(activa=self.chk_activa.isChecked())
        self.cargar_desde_params(params)
        if len(getattr(self.sd, "freq", [])) > 0:
            self.aplicar_a_medida_actual()

    def restaurar_preset_v4(self):
        params = ParametrosAFE.preset_symphony_v4(activa=self.chk_activa.isChecked())
        self.cargar_desde_params(params)
        if len(getattr(self.sd, "freq", [])) > 0:
            self.aplicar_a_medida_actual()

    def guardar_perfil_dialogo(self):
        ruta, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Exportar perfil de calibración analítica", "", "JSON (*.json)"
        )
        if ruta:
            params = self.leer_params()
            self.sd.calibracion_params = params
            params.guardar_json(ruta)

    def cargar_perfil_dialogo(self):
        ruta, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Cargar perfil de calibración analítica", "", "JSON (*.json)"
        )
        if ruta and os.path.isfile(ruta):
            params = ParametrosAFE.cargar_json(ruta)
            self.cargar_desde_params(params)
            if len(getattr(self.sd, "freq", [])) > 0:
                self.aplicar_a_medida_actual()

    def cargar_simulacion_v4_csv(self, ruta: str, medida: int = 0) -> bool:
        """Carga un CSV del banco de simulación v4 (sujeto 0 crudo + modulo_b + sujeto 2 Golden)."""
        s0, s2 = [], []
        with open(ruta, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if int(row.get("medida", -1)) != medida:
                    continue
                sujeto = int(row.get("sujeto", -1))
                if sujeto == 0:
                    s0.append(row)
                elif sujeto == 2:
                    s2.append(row)
        if not s0:
            return False

        freq = np.array([float(r["frecuencia"]) for r in s0], dtype=float)
        z_raw = np.array([float(r["modulo"]) for r in s0], dtype=float)
        fase_raw_rad = np.deg2rad(np.array([float(r["fase"]) for r in s0], dtype=float))
        mag_i_raw = np.array([float(r["modulo_b"]) for r in s0], dtype=float)

        estados_sw = np.where(freq < 10000.0, 0b0001, np.where(freq < 100000.0, 0b0011, 0b0110))
        shunt_eff = np.where(freq < 10000.0, 2000.0, np.where(freq < 100000.0, 667.67, 333.33))

        self.sd.freq = freq
        self.sd.Z_mod_raw = z_raw
        self.sd.Z_fase_raw = fase_raw_rad
        self.sd.Z_mod_data = z_raw.copy()
        self.sd.Z_fase_data = fase_raw_rad.copy()
        self.sd.estados_shunt_medida = estados_sw
        self.sd.shunt_nominal_override = shunt_eff
        self.sd.mag_i_raw = mag_i_raw if np.any(mag_i_raw > 0.0) else None

        if s2:
            mapa_g = {round(float(r["frecuencia"]), 3): (float(r["modulo"]), float(r["fase"])) for r in s2}
            g_mag, g_fase = [], []
            for f_hz in freq:
                val = mapa_g.get(round(float(f_hz), 3))
                if val is None:
                    g_mag.append(np.nan)
                    g_fase.append(np.nan)
                else:
                    g_mag.append(val[0])
                    g_fase.append(np.deg2rad(val[1]))
            self.sd.Z_mod_golden = np.array(g_mag, dtype=float)
            self.sd.Z_fase_golden = np.array(g_fase, dtype=float)
        else:
            self.sd.Z_mod_golden = None
            self.sd.Z_fase_golden = None

        params = ParametrosAFE.preset_symphony_v4(activa=True)
        params.usar_flash_r_contact = True
        self.cargar_desde_params(params)
        self.aplicar_a_medida_actual()
        return True

    def cargar_simulacion_v4_dialogo(self):
        carpeta_sim = os.path.normpath(
            os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                "..",
                "concepto_correlacion_sympony_altas_frecuencias2_dispersiones",
                "sim",
                "resultados",
            )
        )
        inicio = carpeta_sim if os.path.isdir(carpeta_sim) else ""
        ruta, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Seleccionar CSV de simulación v4", inicio, "CSV (*.csv)"
        )
        if ruta and os.path.isfile(ruta):
            if not self.cargar_simulacion_v4_csv(ruta):
                QtWidgets.QMessageBox.warning(
                    self,
                    "Simulación v4",
                    "El CSV seleccionado no tiene el formato esperado (columnas sujeto, medida, frecuencia, modulo, fase, modulo_b).",
                )

    def actualizar_grafica(self):
        """Dibuja la comparativa Cruda vs. Autocalibrada (|Z| y Fase en grados)."""
        self.ax_mag.clear()
        self.ax_fase.clear()

        freq = np.asarray(getattr(self.sd, "freq", []), dtype=float)
        z_raw = np.asarray(getattr(self.sd, "Z_mod_raw", []), dtype=float)
        fase_raw_rad = np.asarray(getattr(self.sd, "Z_fase_raw", []), dtype=float)
        z_act = np.asarray(getattr(self.sd, "Z_mod_data", []), dtype=float)
        fase_act_rad = np.asarray(getattr(self.sd, "Z_fase_data", []), dtype=float)

        if len(freq) == 0 or len(z_act) != len(freq):
            self.ax_mag.set_title("Módulo |Z| (Ω) — Sin medida cargada")
            self.ax_fase.set_title("Fase (°)")
            self.ax_mag.grid(True, alpha=0.3)
            self.ax_fase.grid(True, alpha=0.3)
            self.fig.tight_layout()
            self.canvas.draw()
            return

        tiene_raw = len(z_raw) == len(freq) and len(fase_raw_rad) == len(freq)
        activa = bool(self.sd.calibracion_params.activa)

        if tiene_raw:
            self.ax_mag.semilogx(freq, z_raw, "--", color="#64748b", linewidth=1.3, label="Cruda (raw)")
            self.ax_fase.semilogx(
                freq, np.rad2deg(fase_raw_rad), "--", color="#64748b", linewidth=1.3, label="Cruda (raw)"
            )

        etiqueta = "Autocalibrada (inversión analítica)" if activa else "Activa (sin autocalibrar)"
        self.ax_mag.semilogx(freq, z_act, "-", color="#2563eb", linewidth=1.8, label=etiqueta)
        self.ax_fase.semilogx(freq, np.rad2deg(fase_act_rad), "-", color="#dc2626", linewidth=1.8, label=etiqueta)

        z_gold = getattr(self.sd, "Z_mod_golden", None)
        f_gold = getattr(self.sd, "Z_fase_golden", None)
        if z_gold is not None and f_gold is not None and len(z_gold) == len(freq):
            self.ax_mag.semilogx(freq, z_gold, ":", color="#16a34a", linewidth=2.0, label="Golden (referencia)")
            self.ax_fase.semilogx(
                freq, np.rad2deg(f_gold), ":", color="#16a34a", linewidth=2.0, label="Golden (referencia)"
            )

        self.ax_mag.set_ylabel("|Z| (Ω)")
        self.ax_mag.set_title("Comparativa Espectro Crudo vs. Inversión Matemática")
        self.ax_mag.grid(True, which="both", alpha=0.3)
        self.ax_mag.legend(loc="best", fontsize=8)

        self.ax_fase.set_xlabel("Frecuencia (Hz)")
        self.ax_fase.set_ylabel("Fase (°)")
        self.ax_fase.grid(True, which="both", alpha=0.3)
        self.ax_fase.legend(loc="best", fontsize=8)

        self.fig.tight_layout()
        self.canvas.draw()

        # Resumen numérico en la frecuencia máxima del barrido
        idx_max = int(np.argmax(freq))
        f_max = freq[idx_max]
        res = getattr(self.sd, "ultimo_resultado_cal", None)
        if activa and tiene_raw and res is not None:
            origen = "Flash" if res.origen_r_contact == "flash" else "Manual"
            self.lbl_resumen.setText(
                f"f_max = {f_max/1e3:.1f} kHz | "
                f"|Z|: {z_raw[idx_max]:.1f} Ω -> {z_act[idx_max]:.1f} Ω | "
                f"Fase: {np.rad2deg(fase_raw_rad[idx_max]):+.2f}° -> {np.rad2deg(fase_act_rad[idx_max]):+.2f}° | "
                f"R_contact = {res.r_contact_usado/1e3:.2f} kΩ ({origen})"
            )
        else:
            self.lbl_resumen.setText(
                f"f_max = {f_max/1e3:.1f} kHz | |Z| = {z_act[idx_max]:.1f} Ω | "
                f"Fase = {np.rad2deg(fase_act_rad[idx_max]):+.2f}° | Autocalibración desactivada"
            )
        self._refrescar_estado()
