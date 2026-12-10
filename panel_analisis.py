"""Maquetación moderna y responsive para la pestaña 'Análisis' (`LogicPanel.analisis`).

Reorganiza mediante layouts dinámicos de PySide6 todos los widgets existentes de
`PanelPrincipal.py` dentro de `panel.analisis`, eliminando coordenadas fijas
(`setGeometry`) y manteniendo 100 % la compatibilidad con `MIOPATIA_BE`,
`MIOPATIA_dataview` y `miopatia.py`.
"""

from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets
from qfluentwidgets import PrimaryPushButton


ESTILO_PANEL_ANALISIS = """
QWidget#analisis {
    background-color: #f8fafc;
}
QGroupBox {
    background-color: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 8px;
    margin-top: 10px;
    padding: 10px 10px 8px 10px;
    font-family: "Segoe UI";
    font-size: 9pt;
    font-weight: 600;
    color: #1e293b;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 10px;
    padding: 0 6px;
    color: #0f172a;
}
QFrame#tarjeta_grafica_analisis,
QFrame#tarjeta_consola_analisis {
    background-color: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 8px;
}
QLabel#titulo_panel_analisis {
    font-family: "Segoe UI";
    font-size: 12pt;
    font-weight: 700;
    color: #0f172a;
}
QLabel#titulo_tarjeta_analisis {
    font-family: "Segoe UI";
    font-size: 10pt;
    font-weight: 700;
    color: #1e293b;
}
QTextBrowser#textBrowser_4 {
    background-color: #f8fafc;
    border: 1px solid #e2e8f0;
    border-radius: 6px;
    font-family: Consolas, "Cascadia Mono", monospace;
    font-size: 8.5pt;
    color: #1e293b;
}
QSplitter::handle {
    background-color: #e2e8f0;
    border-radius: 2px;
}
QSplitter::handle:hover {
    background-color: #94a3b8;
}
"""


def _estilizar_etiqueta(lbl: QtWidgets.QLabel, negrita: bool = False, tam_pt: int = 9) -> None:
    font = QtGui.QFont("Segoe UI", tam_pt)
    font.setBold(negrita)
    lbl.setFont(font)
    lbl.setStyleSheet("color: #334155;")


def reorganizar_panel_analisis(panel) -> None:
    """Aplica el diseño moderno y responsive a `panel.analisis` conservando todos sus widgets."""
    analisis = panel.analisis
    analisis.setMinimumSize(QtCore.QSize(0, 0))
    analisis.setStyleSheet(ESTILO_PANEL_ANALISIS)

    # 1. Tarjeta de Origen HDF5 y Selección (reutiliza groupBox_60)
    panel.groupBox_60.setTitle("Base de Datos HDF5")
    panel.label_167.setText("Sujeto:")
    panel.label_168.setText("Medida:")
    panel.label_170.setText("Rango:")
    lbl_magnitud = QtWidgets.QLabel("Magnitud:")
    lbl_rango_tipo = QtWidgets.QLabel("Aplicar rango a:")
    for lbl in (panel.label_167, panel.label_168, panel.label_170, lbl_magnitud, lbl_rango_tipo):
        _estilizar_etiqueta(lbl, negrita=False, tam_pt=9)

    panel.load_path_17.setMinimumHeight(30)
    panel.load_path_17.setPlaceholderText("Ruta del fichero .h5...")
    panel.toolButton_load_17.setMinimumHeight(30)
    panel.toolButton_load_17.setFixedWidth(34)

    for sb in (panel.spinBox_pollo_6, panel.spinBox_medida_6):
        sb.setMinimumHeight(30)
        sb.setMinimumWidth(92)

    panel.comboBox_trazaA_4.setMinimumHeight(30)
    panel.load_path_19.setMinimumHeight(30)
    panel.load_path_19.setPlaceholderText("ej. 1-5, 8 (vacío = selección única)")

    panel.RANGO_OBJETO.setText("Por sujeto")
    panel.RANGO_MEDIDA.setText("Por medida")
    panel.RANGO_OBJETO.setMinimumHeight(24)
    panel.RANGO_MEDIDA.setMinimumHeight(24)

    lay_hdf = QtWidgets.QVBoxLayout(panel.groupBox_60)
    lay_hdf.setContentsMargins(10, 14, 10, 10)
    lay_hdf.setSpacing(8)

    fila_h5 = QtWidgets.QHBoxLayout()
    fila_h5.setSpacing(6)
    fila_h5.addWidget(panel.load_path_17, stretch=1)
    fila_h5.addWidget(panel.toolButton_load_17)
    lay_hdf.addLayout(fila_h5)

    grid_sel = QtWidgets.QGridLayout()
    grid_sel.setHorizontalSpacing(8)
    grid_sel.setVerticalSpacing(8)
    grid_sel.addWidget(panel.label_167, 0, 0)
    grid_sel.addWidget(panel.spinBox_pollo_6, 0, 1)
    grid_sel.addWidget(panel.label_168, 0, 2)
    grid_sel.addWidget(panel.spinBox_medida_6, 0, 3)
    grid_sel.addWidget(lbl_magnitud, 1, 0)
    grid_sel.addWidget(panel.comboBox_trazaA_4, 1, 1, 1, 3)
    grid_sel.addWidget(panel.label_170, 2, 0)
    grid_sel.addWidget(panel.load_path_19, 2, 1, 1, 3)
    grid_sel.setColumnStretch(1, 1)
    grid_sel.setColumnStretch(3, 1)
    lay_hdf.addLayout(grid_sel)

    fila_rango_tipo = QtWidgets.QHBoxLayout()
    fila_rango_tipo.setSpacing(12)
    fila_rango_tipo.addWidget(lbl_rango_tipo)
    fila_rango_tipo.addWidget(panel.RANGO_OBJETO)
    fila_rango_tipo.addWidget(panel.RANGO_MEDIDA)
    fila_rango_tipo.addStretch(1)
    lay_hdf.addLayout(fila_rango_tipo)

    # 2. Tarjeta de Tipo de Análisis, Suavizado y Acción Principal
    grp_opciones = QtWidgets.QGroupBox("Opciones de Análisis y Suavizado")
    lay_opc = QtWidgets.QVBoxLayout(grp_opciones)
    lay_opc.setContentsMargins(10, 14, 10, 10)
    lay_opc.setSpacing(10)

    lbl_tipo = QtWidgets.QLabel("Modo:")
    _estilizar_etiqueta(lbl_tipo, negrita=False, tam_pt=9)
    panel.radioButton_tipoanalisis_3.setMinimumHeight(24)
    panel.radioButton_tipoanalisis_4.setMinimumHeight(24)

    fila_tipo = QtWidgets.QHBoxLayout()
    fila_tipo.setSpacing(12)
    fila_tipo.addWidget(lbl_tipo)
    fila_tipo.addWidget(panel.radioButton_tipoanalisis_3)
    fila_tipo.addWidget(panel.radioButton_tipoanalisis_4)
    fila_tipo.addStretch(1)
    lay_opc.addLayout(fila_tipo)

    panel.SMOOTH_ON_2.setMinimumHeight(24)
    panel.SMOOTH_OFF_2.setMinimumHeight(24)
    panel.label_61.setText("k [1-9]:")
    _estilizar_etiqueta(panel.label_61, negrita=False, tam_pt=9)
    panel.k_factor_2.setMinimumHeight(28)
    panel.k_factor_2.setFixedWidth(52)

    fila_smooth = QtWidgets.QHBoxLayout()
    fila_smooth.setSpacing(10)
    fila_smooth.addWidget(panel.SMOOTH_ON_2)
    fila_smooth.addWidget(panel.SMOOTH_OFF_2)
    fila_smooth.addSpacing(6)
    fila_smooth.addWidget(panel.label_61)
    fila_smooth.addWidget(panel.k_factor_2)
    fila_smooth.addStretch(1)
    lay_opc.addLayout(fila_smooth)

    # Promover VER_ANALISIS a PrimaryPushButton nativo de Fluent (antes de conectar señales en miopatia.py)
    if not isinstance(panel.VER_ANALISIS, PrimaryPushButton):
        antiguo = panel.VER_ANALISIS
        nuevo = PrimaryPushButton("Ver Análisis", grp_opciones)
        nuevo.setObjectName("VER_ANALISIS")
        antiguo.hide()
        antiguo.deleteLater()
        panel.VER_ANALISIS = nuevo
    else:
        panel.VER_ANALISIS.setText("Ver Análisis")
    panel.VER_ANALISIS.setMinimumHeight(40)
    font_ver = QtGui.QFont("Segoe UI", 10)
    font_ver.setBold(True)
    panel.VER_ANALISIS.setFont(font_ver)
    lay_opc.addWidget(panel.VER_ANALISIS)

    # 3. Tarjeta de Exportación a Excel
    grp_excel = QtWidgets.QGroupBox("Exportar a Excel")
    lay_excel = QtWidgets.QVBoxLayout(grp_excel)
    lay_excel.setContentsMargins(10, 14, 10, 10)
    lay_excel.setSpacing(8)

    panel.save_path_19.setMinimumHeight(30)
    panel.save_path_19.setPlaceholderText("Ruta de salida (.xlsx)...")
    panel.toolButton_load_18.setMinimumHeight(30)
    panel.toolButton_load_18.setFixedWidth(34)
    panel.GUARDAR_EXCEL.setText("Exportar a Excel")
    panel.GUARDAR_EXCEL.setMinimumHeight(34)
    panel.progressBar_2.setMinimumHeight(14)

    fila_excel = QtWidgets.QHBoxLayout()
    fila_excel.setSpacing(6)
    fila_excel.addWidget(panel.save_path_19, stretch=1)
    fila_excel.addWidget(panel.toolButton_load_18)
    lay_excel.addLayout(fila_excel)
    lay_excel.addWidget(panel.GUARDAR_EXCEL)
    lay_excel.addWidget(panel.progressBar_2)

    # 4. Columna izquierda con scroll
    col_controles = QtWidgets.QWidget()
    lay_izq = QtWidgets.QVBoxLayout(col_controles)
    lay_izq.setContentsMargins(4, 4, 8, 4)
    lay_izq.setSpacing(10)

    panel.label_161.setObjectName("titulo_panel_analisis")
    panel.label_161.setText("Análisis de Medidas — HDF5")
    lay_izq.addWidget(panel.label_161)
    lay_izq.addWidget(panel.groupBox_60)
    lay_izq.addWidget(grp_opciones)
    lay_izq.addWidget(grp_excel)
    lay_izq.addStretch(1)

    scroll_izq = QtWidgets.QScrollArea()
    scroll_izq.setWidgetResizable(True)
    scroll_izq.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
    scroll_izq.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
    scroll_izq.setWidget(col_controles)
    scroll_izq.setMinimumWidth(390)

    # 5. Columna derecha: Visor Matplotlib (`frame_14`) + Registro (`textBrowser_4`)
    panel.frame_14.setObjectName("tarjeta_grafica_analisis")
    panel.frame_14.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
    lbl_grafica = QtWidgets.QLabel("Visor de Espectros")
    lbl_grafica.setObjectName("titulo_tarjeta_analisis")
    panel.verticalLayoutWidget_11.setSizePolicy(
        QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding
    )
    lay_f14 = QtWidgets.QVBoxLayout(panel.frame_14)
    lay_f14.setContentsMargins(10, 8, 10, 8)
    lay_f14.setSpacing(4)
    lay_f14.addWidget(lbl_grafica)
    lay_f14.addWidget(panel.verticalLayoutWidget_11, stretch=1)

    frame_log = QtWidgets.QFrame()
    frame_log.setObjectName("tarjeta_consola_analisis")
    lay_log = QtWidgets.QVBoxLayout(frame_log)
    lay_log.setContentsMargins(10, 8, 10, 8)
    lay_log.setSpacing(4)
    lbl_log = QtWidgets.QLabel("Registro de actividad")
    lbl_log.setObjectName("titulo_tarjeta_analisis")
    panel.textBrowser_4.setMinimumHeight(80)
    lay_log.addWidget(lbl_log)
    lay_log.addWidget(panel.textBrowser_4, stretch=1)

    splitter_der = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
    splitter_der.setChildrenCollapsible(False)
    splitter_der.addWidget(panel.frame_14)
    splitter_der.addWidget(frame_log)
    splitter_der.setStretchFactor(0, 5)
    splitter_der.setStretchFactor(1, 1)
    splitter_der.setSizes([660, 150])

    # 6. Splitter horizontal raíz dentro de `panel.analisis`
    splitter_raiz = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
    splitter_raiz.setChildrenCollapsible(False)
    splitter_raiz.addWidget(scroll_izq)
    splitter_raiz.addWidget(splitter_der)
    splitter_raiz.setStretchFactor(0, 0)
    splitter_raiz.setStretchFactor(1, 1)
    splitter_raiz.setSizes([450, 990])

    lay_raiz = QtWidgets.QVBoxLayout(analisis)
    lay_raiz.setContentsMargins(10, 10, 10, 10)
    lay_raiz.setSpacing(0)
    lay_raiz.addWidget(splitter_raiz)
