"""Maquetación moderna y responsive para la pestaña 'Ajuste Gompertz' (`LogicPanel.fit`).

Reorganiza mediante layouts dinámicos de PySide6 todos los widgets existentes de
`PanelPrincipal.py` dentro de `panel.fit`, eliminando coordenadas fijas
(`setGeometry`), fuentes heredadas inconsistentes y la imagen rota heredada,
sin alterar nombres de atributos, señales ni comportamiento de `MIOPATIA_BE`.
"""

from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets


ESTILO_PANEL_GOMPERTZ = """
QWidget#fit {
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
QFrame#tarjeta_grafica_gompertz,
QFrame#tarjeta_consola_gompertz {
    background-color: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 8px;
}
QLabel#titulo_panel_gompertz {
    font-family: "Segoe UI";
    font-size: 12pt;
    font-weight: 700;
    color: #0f172a;
}
QLabel#titulo_tarjeta_gompertz {
    font-family: "Segoe UI";
    font-size: 10pt;
    font-weight: 700;
    color: #1e293b;
}
QTextBrowser#textBrowser_3 {
    background-color: #f8fafc;
    border: 1px solid #e2e8f0;
    border-radius: 6px;
    font-family: Consolas, "Cascadia Mono", monospace;
    font-size: 8.5pt;
    color: #1e293b;
}
QLCDNumber {
    background-color: #f1f5f9;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    color: #0f172a;
}
QSplitter::handle {
    background-color: #e2e8f0;
    border-radius: 2px;
}
QSplitter::handle:hover {
    background-color: #94a3b8;
}
"""


def _estilizar_etiqueta(
    lbl: QtWidgets.QLabel,
    negrita: bool = False,
    tam_pt: int = 9,
    color: str = "#334155",
) -> None:
    font = QtGui.QFont("Segoe UI", tam_pt)
    font.setBold(negrita)
    lbl.setFont(font)
    lbl.setStyleSheet(f"color: {color};")


def _organizar_bloque_gompertz(
    grp: QtWidgets.QGroupBox,
    titulo: str,
    filas: list[tuple[QtWidgets.QLabel, str, QtWidgets.QLineEdit, QtWidgets.QLineEdit, QtWidgets.QLineEdit]],
) -> None:
    """Organiza una tarjeta Gompertz (1, 2 o 3) en una rejilla clara Mín / Inicial / Máx."""
    grp.setTitle(titulo)
    grid = QtWidgets.QGridLayout(grp)
    grid.setContentsMargins(6, 4, 6, 4)
    grid.setHorizontalSpacing(4)
    grid.setVerticalSpacing(5)

    for col, cab in enumerate(("Mín.", "Inicial", "Máx."), start=1):
        lbl_cab = QtWidgets.QLabel(cab)
        lbl_cab.setAlignment(QtCore.Qt.AlignCenter)
        _estilizar_etiqueta(lbl_cab, negrita=True, tam_pt=8, color="#64748b")
        grid.addWidget(lbl_cab, 0, col)

    for fila_idx, (lbl, texto, ed_l, ed_v, ed_h) in enumerate(filas, start=1):
        lbl.setText(texto)
        lbl.setAlignment(QtCore.Qt.AlignCenter)
        _estilizar_etiqueta(lbl, negrita=True, tam_pt=9, color="#0f172a")
        lbl.setFixedWidth(14)
        grid.addWidget(lbl, fila_idx, 0)
        for col_idx, ed in enumerate((ed_l, ed_v, ed_h), start=1):
            ed.setMinimumHeight(26)
            ed.setMinimumWidth(40)
            ed.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
            grid.addWidget(ed, fila_idx, col_idx)

    for col in (1, 2, 3):
        grid.setColumnStretch(col, 1)


def reorganizar_panel_gompertz(panel) -> None:
    """Aplica el diseño moderno y responsive a `panel.fit` conservando todos sus widgets."""
    fit = panel.fit
    fit.setMinimumSize(QtCore.QSize(0, 0))
    fit.setStyleSheet(ESTILO_PANEL_GOMPERTZ)

    # Ocultar etiqueta de imagen legacy rota (../../.designer/.../ecuacion_gompertz.gif)
    panel.label_7.hide()

    # 1. Tarjeta de Configuración de Ajuste (groupBox_16) + acción principal AJUSTA
    panel.groupBox_16.setTitle("Configuración del Ajuste")
    panel.label_22.setText("Magnitud:")
    panel.label_35.setText("Método:")
    panel.label_31.setText("Núm. funciones:")
    panel.label_27.setText("Rango frecuencias (Hz):")
    for lbl in (panel.label_22, panel.label_35, panel.label_31, panel.label_27):
        _estilizar_etiqueta(lbl, negrita=False, tam_pt=9)

    panel.comboBox_mag_fit.setMinimumHeight(30)
    panel.comboBox_fit_alg.setMinimumHeight(30)
    panel.n_func.setMinimumHeight(28)
    panel.f_low.setMinimumHeight(28)
    panel.f_high.setMinimumHeight(28)
    panel.f_low.setPlaceholderText("F. mín (Hz)")
    panel.f_high.setPlaceholderText("F. máx (Hz)")

    panel.AJUSTA.setText("Ajustar Medida Actual")
    panel.AJUSTA.setMinimumHeight(38)
    font_ajusta = QtGui.QFont("Segoe UI", 10)
    font_ajusta.setBold(True)
    panel.AJUSTA.setFont(font_ajusta)

    lay_cfg = QtWidgets.QVBoxLayout(panel.groupBox_16)
    lay_cfg.setContentsMargins(10, 14, 10, 10)
    lay_cfg.setSpacing(8)

    grid_cfg = QtWidgets.QGridLayout()
    grid_cfg.setHorizontalSpacing(8)
    grid_cfg.setVerticalSpacing(6)
    grid_cfg.addWidget(panel.label_22, 0, 0)
    grid_cfg.addWidget(panel.comboBox_mag_fit, 0, 1)
    grid_cfg.addWidget(panel.label_35, 1, 0)
    grid_cfg.addWidget(panel.comboBox_fit_alg, 1, 1)
    grid_cfg.addWidget(panel.label_31, 2, 0)
    grid_cfg.addWidget(panel.n_func, 2, 1)
    grid_cfg.setColumnStretch(1, 1)
    lay_cfg.addLayout(grid_cfg)

    lay_cfg.addWidget(panel.label_27)
    fila_freq = QtWidgets.QHBoxLayout()
    fila_freq.setSpacing(6)
    lbl_guion = QtWidgets.QLabel("—")
    _estilizar_etiqueta(lbl_guion, negrita=False, tam_pt=9, color="#64748b")
    fila_freq.addWidget(panel.f_low, stretch=1)
    fila_freq.addWidget(lbl_guion)
    fila_freq.addWidget(panel.f_high, stretch=1)
    lay_cfg.addLayout(fila_freq)
    lay_cfg.addWidget(panel.AJUSTA)

    # 2. Tarjeta de Base de Datos HDF5 + Estado (groupBox_17)
    panel.groupBox_17.setTitle("Datos desde Base de Datos HDF5")
    panel.label_8.setText("Sujeto:")
    panel.label_9.setText("Medida:")
    panel.label_63.setText("Estado obtenido:")
    panel.label_65.setText("Estado deseado:")
    panel.label_62.hide()
    panel.label_64.hide()
    for lbl in (panel.label_8, panel.label_9, panel.label_63, panel.label_65):
        _estilizar_etiqueta(lbl, negrita=False, tam_pt=9)

    panel.load_path_4.setMinimumHeight(30)
    panel.load_path_4.setPlaceholderText("Ruta del fichero .h5...")
    panel.toolButton_load_4.setMinimumHeight(30)
    panel.toolButton_load_4.setFixedWidth(34)

    for sb in (panel.spinBox_pollo, panel.spinBox_medida):
        sb.setMinimumHeight(30)
        sb.setMinimumWidth(85)

    # Normalizar spinBox_pollo_db_3 (heredaba 18pt Sans en PanelPrincipal.py)
    font_sb = QtGui.QFont("Segoe UI", 10)
    panel.spinBox_pollo_db_3.setFont(font_sb)
    panel.spinBox_pollo_db_3.setMinimumHeight(30)
    panel.spinBox_pollo_db_3.setMinimumWidth(78)

    panel.last_medida_2.setSegmentStyle(QtWidgets.QLCDNumber.SegmentStyle.Flat)
    panel.last_medida_2.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
    panel.last_medida_2.setFixedSize(48, 28)

    font_btn = QtGui.QFont("Segoe UI", 9)
    for btn, txt in (
        (panel.LOAD_fit_data_2, "Ajustar desde BD"),
        (panel.SAVE_fit, "Guardar ajuste"),
        (panel.SAVE_fit_2, "Guardar estado"),
    ):
        btn.setFont(font_btn)
        btn.setText(txt)
        btn.setMinimumHeight(32)

    lay_h5 = QtWidgets.QVBoxLayout(panel.groupBox_17)
    lay_h5.setContentsMargins(10, 14, 10, 10)
    lay_h5.setSpacing(8)

    fila_h5_path = QtWidgets.QHBoxLayout()
    fila_h5_path.setSpacing(6)
    fila_h5_path.addWidget(panel.load_path_4, stretch=1)
    fila_h5_path.addWidget(panel.toolButton_load_4)
    lay_h5.addLayout(fila_h5_path)

    grid_h5_sel = QtWidgets.QGridLayout()
    grid_h5_sel.setHorizontalSpacing(8)
    grid_h5_sel.setVerticalSpacing(6)
    grid_h5_sel.addWidget(panel.label_8, 0, 0)
    grid_h5_sel.addWidget(panel.spinBox_pollo, 0, 1)
    grid_h5_sel.addWidget(panel.label_9, 0, 2)
    grid_h5_sel.addWidget(panel.spinBox_medida, 0, 3)
    grid_h5_sel.setColumnStretch(1, 1)
    grid_h5_sel.setColumnStretch(3, 1)
    lay_h5.addLayout(grid_h5_sel)

    fila_h5_btns = QtWidgets.QHBoxLayout()
    fila_h5_btns.setSpacing(8)
    fila_h5_btns.addWidget(panel.LOAD_fit_data_2, stretch=1)
    fila_h5_btns.addWidget(panel.SAVE_fit, stretch=1)
    lay_h5.addLayout(fila_h5_btns)

    sep = QtWidgets.QFrame()
    sep.setFrameShape(QtWidgets.QFrame.Shape.HLine)
    sep.setStyleSheet("color: #e2e8f0;")
    lay_h5.addWidget(sep)

    grid_estado = QtWidgets.QGridLayout()
    grid_estado.setHorizontalSpacing(8)
    grid_estado.setVerticalSpacing(6)
    grid_estado.addWidget(panel.label_63, 0, 0)
    grid_estado.addWidget(panel.last_medida_2, 0, 1, alignment=QtCore.Qt.AlignLeft)
    grid_estado.addWidget(panel.label_65, 1, 0)
    grid_estado.addWidget(panel.spinBox_pollo_db_3, 1, 1)
    grid_estado.addWidget(panel.SAVE_fit_2, 1, 2)
    grid_estado.setColumnStretch(2, 1)
    lay_h5.addLayout(grid_estado)

    # 3. Tarjeta de Datos desde CSV (groupBox_10)
    panel.groupBox_10.setTitle("Datos desde Fichero CSV")
    panel.load_path_3.setMinimumHeight(30)
    panel.load_path_3.setPlaceholderText("Ruta del fichero .csv...")
    panel.toolButton_load_3.setMinimumHeight(30)
    panel.toolButton_load_3.setFixedWidth(34)
    panel.LOAD_fit_data.setText("Ajustar datos CSV")
    panel.LOAD_fit_data.setMinimumHeight(32)

    lay_csv = QtWidgets.QVBoxLayout(panel.groupBox_10)
    lay_csv.setContentsMargins(10, 14, 10, 10)
    lay_csv.setSpacing(8)
    fila_csv = QtWidgets.QHBoxLayout()
    fila_csv.setSpacing(6)
    fila_csv.addWidget(panel.load_path_3, stretch=1)
    fila_csv.addWidget(panel.toolButton_load_3)
    lay_csv.addLayout(fila_csv)
    lay_csv.addWidget(panel.LOAD_fit_data)

    # 4. Columna izquierda con scroll
    col_controles = QtWidgets.QWidget()
    lay_izq = QtWidgets.QVBoxLayout(col_controles)
    lay_izq.setContentsMargins(4, 4, 8, 4)
    lay_izq.setSpacing(10)

    panel.label_5.setObjectName("titulo_panel_gompertz")
    panel.label_5.setText("Ajuste de Gompertz")
    lay_izq.addWidget(panel.label_5)
    lay_izq.addWidget(panel.groupBox_16)
    lay_izq.addWidget(panel.groupBox_17)
    lay_izq.addWidget(panel.groupBox_10)
    lay_izq.addStretch(1)

    scroll_izq = QtWidgets.QScrollArea()
    scroll_izq.setWidgetResizable(True)
    scroll_izq.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
    scroll_izq.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
    scroll_izq.setWidget(col_controles)
    scroll_izq.setMinimumWidth(360)

    # 5. Gráfica superior derecha (frame_5 / mpl_3)
    panel.frame_5.setObjectName("tarjeta_grafica_gompertz")
    panel.frame_5.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
    lbl_grafica = QtWidgets.QLabel("Curva Experimental y Ajuste Gompertz")
    lbl_grafica.setObjectName("titulo_tarjeta_gompertz")
    panel.verticalLayoutWidget_3.setSizePolicy(
        QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding
    )
    lay_f5 = QtWidgets.QVBoxLayout(panel.frame_5)
    lay_f5.setContentsMargins(10, 8, 10, 8)
    lay_f5.setSpacing(4)
    lay_f5.addWidget(lbl_grafica)
    lay_f5.addWidget(panel.verticalLayoutWidget_3, stretch=1)

    # 6. Panel inferior izquierdo: Valores Iniciales y Límites (A + Gompertz 1, 2, 3)
    panel.label_6.hide()
    grp_limites = QtWidgets.QGroupBox("Valores Iniciales y Límites")
    lay_lim = QtWidgets.QVBoxLayout(grp_limites)
    lay_lim.setContentsMargins(8, 10, 8, 8)
    lay_lim.setSpacing(6)

    # Fila compacta para Offset A
    panel.label_23.setText("Offset A:")
    _estilizar_etiqueta(panel.label_23, negrita=True, tam_pt=9, color="#0f172a")
    fila_a = QtWidgets.QHBoxLayout()
    fila_a.setSpacing(6)
    fila_a.addWidget(panel.label_23)
    for eti, ed in (
        ("Mín.", panel.param_A1_L),
        ("Inicial", panel.param_A1),
        ("Máx.", panel.param_A1_H),
    ):
        l_sub = QtWidgets.QLabel(eti)
        _estilizar_etiqueta(l_sub, negrita=True, tam_pt=8, color="#64748b")
        ed.setMinimumHeight(26)
        ed.setMinimumWidth(62)
        ed.setMaximumWidth(105)
        fila_a.addWidget(l_sub)
        fila_a.addWidget(ed)
    fila_a.addStretch(1)
    lay_lim.addLayout(fila_a)

    # Bloques Gompertz 1, 2 y 3 en paralelo
    _organizar_bloque_gompertz(
        panel.groupBox_11,
        "Gompertz 1",
        [
            (panel.label_24, "B", panel.param_B1_L, panel.param_B1, panel.param_B1_H),
            (panel.label_25, "C", panel.param_C1_L, panel.param_C1, panel.param_C1_H),
            (panel.label_26, "D", panel.param_D1_L, panel.param_D1, panel.param_D1_H),
        ],
    )
    _organizar_bloque_gompertz(
        panel.groupBox_12,
        "Gompertz 2",
        [
            (panel.label_28, "B", panel.param_B2_L, panel.param_B2, panel.param_B2_H),
            (panel.label_29, "C", panel.param_C2_L, panel.param_C2, panel.param_C2_H),
            (panel.label_30, "D", panel.param_D2_L, panel.param_D2, panel.param_D2_H),
        ],
    )
    _organizar_bloque_gompertz(
        panel.groupBox_15,
        "Gompertz 3",
        [
            (panel.label_32, "B", panel.param_B3_L, panel.param_B3, panel.param_B3_H),
            (panel.label_33, "C", panel.param_C3_L, panel.param_C3, panel.param_C3_H),
            (panel.label_34, "D", panel.param_D3_L, panel.param_D3, panel.param_D3_H),
        ],
    )

    fila_g = QtWidgets.QHBoxLayout()
    fila_g.setSpacing(6)
    fila_g.addWidget(panel.groupBox_11, stretch=1)
    fila_g.addWidget(panel.groupBox_12, stretch=1)
    fila_g.addWidget(panel.groupBox_15, stretch=1)
    lay_lim.addLayout(fila_g, stretch=1)

    scroll_limites = QtWidgets.QScrollArea()
    scroll_limites.setWidgetResizable(True)
    scroll_limites.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
    scroll_limites.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
    scroll_limites.setWidget(grp_limites)

    # 7. Panel inferior derecho: Resultados del ajuste (textBrowser_3)
    frame_log = QtWidgets.QFrame()
    frame_log.setObjectName("tarjeta_consola_gompertz")
    lay_log = QtWidgets.QVBoxLayout(frame_log)
    lay_log.setContentsMargins(10, 8, 10, 8)
    lay_log.setSpacing(4)
    lbl_log = QtWidgets.QLabel("Resultados del Ajuste")
    lbl_log.setObjectName("titulo_tarjeta_gompertz")
    panel.textBrowser_3.setMinimumHeight(100)
    lay_log.addWidget(lbl_log)
    lay_log.addWidget(panel.textBrowser_3, stretch=1)

    splitter_inf = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
    splitter_inf.setChildrenCollapsible(False)
    splitter_inf.addWidget(scroll_limites)
    splitter_inf.addWidget(frame_log)
    splitter_inf.setStretchFactor(0, 7)
    splitter_inf.setStretchFactor(1, 3)
    splitter_inf.setSizes([720, 310])

    # 8. Columna derecha vertical: Gráfica arriba + (Límites | Resultados) abajo
    splitter_der = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
    splitter_der.setChildrenCollapsible(False)
    splitter_der.addWidget(panel.frame_5)
    splitter_der.addWidget(splitter_inf)
    splitter_der.setStretchFactor(0, 5)
    splitter_der.setStretchFactor(1, 3)
    splitter_der.setSizes([520, 290])

    # 9. Splitter horizontal raíz dentro de `panel.fit`
    splitter_raiz = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
    splitter_raiz.setChildrenCollapsible(False)
    splitter_raiz.addWidget(scroll_izq)
    splitter_raiz.addWidget(splitter_der)
    splitter_raiz.setStretchFactor(0, 0)
    splitter_raiz.setStretchFactor(1, 1)
    splitter_raiz.setSizes([390, 1030])

    lay_raiz = QtWidgets.QVBoxLayout(fit)
    lay_raiz.setContentsMargins(10, 10, 10, 10)
    lay_raiz.setSpacing(0)
    lay_raiz.addWidget(splitter_raiz)
