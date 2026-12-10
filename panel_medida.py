"""Maquetación moderna y responsive para la pestaña 'Medida' (`LogicPanel.datos`).

Reorganiza mediante layouts dinámicos de PySide6 todos los widgets existentes de
`PanelPrincipal.py` dentro de `panel.datos`, eliminando coordenadas fijas
(`setGeometry`), fuentes heredadas inconsistentes y superposiciones, sin alterar
ningún nombre de atributo, señal ni comportamiento del backend (`MIOPATIA_BE`,
`MIOPATIA_visa`, `MIOPATIA_dataview`, `panel_secciones`).
"""

from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets


ESTILO_PANEL_MEDIDA = """
QWidget#datos {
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
QFrame#tarjeta_grafica_viva,
QFrame#tarjeta_grafica_csv,
QFrame#tarjeta_consola {
    background-color: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 8px;
}
QLabel#titulo_panel_medida {
    font-family: "Segoe UI";
    font-size: 12pt;
    font-weight: 700;
    color: #0f172a;
}
QLabel#titulo_tarjeta {
    font-family: "Segoe UI";
    font-size: 10pt;
    font-weight: 700;
    color: #1e293b;
}
QTextBrowser#textBrowser {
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


def _limpiar_fuente_etiqueta(lbl: QtWidgets.QLabel, negrita: bool = False, tam_pt: int = 9) -> None:
    """Unifica tipografía eliminando fuentes heredadas (Courier 10 Pitch / MS Shell Dlg 2)."""
    font = QtGui.QFont("Segoe UI", tam_pt)
    font.setBold(negrita)
    lbl.setFont(font)
    lbl.setStyleSheet("color: #334155;")


def _organizar_subpestana_barrido(
    tab_widget: QtWidgets.QWidget,
    lbl_fi, edit_fi,
    lbl_ff, edit_ff,
    lbl_np, edit_np,
    lbl_vo, edit_vo,
    grp_shunt, rb_auto, rb_fijo, combo_shunt,
    grp_tipo, rb_lin, rb_log,
    grp_modo, rb_single, rb_updown, lbl_ciclos, edit_ciclos,
    grp_filtro, rb_f_off, rb_f_on,
    btn_configurar,
) -> None:
    """Reorganiza las pestañas 2P y 4P con layouts dinámicos limpios y sin solapamientos."""
    lbl_fi.setText("Frec. ini. (Hz)")
    lbl_ff.setText("Frec. fin. (Hz)")
    lbl_np.setText("Puntos")
    lbl_vo.setText("V. osc. (V)")
    lbl_ciclos.setText("Ciclos [0-10]:")

    grp_shunt.setTitle("Selección de shunt")
    grp_tipo.setTitle("Tipo de barrido")
    grp_modo.setTitle("Modo de barrido")

    for lbl in (lbl_fi, lbl_ff, lbl_np, lbl_vo, lbl_ciclos):
        _limpiar_fuente_etiqueta(lbl, negrita=False, tam_pt=9)

    for ed in (edit_fi, edit_ff, edit_np, edit_vo):
        ed.setMinimumHeight(28)
        ed.setMinimumWidth(70)
        ed.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
    edit_ciclos.setMinimumHeight(28)
    edit_ciclos.setFixedWidth(58)

    for rb in (rb_auto, rb_fijo, rb_lin, rb_log, rb_single, rb_updown, rb_f_off, rb_f_on):
        rb.setMinimumHeight(22)

    # Grupo Shunt
    lay_shunt = QtWidgets.QVBoxLayout(grp_shunt)
    lay_shunt.setContentsMargins(8, 12, 8, 8)
    lay_shunt.setSpacing(6)
    lay_shunt.addWidget(rb_auto)
    lay_shunt.addWidget(rb_fijo)
    combo_shunt.setMinimumHeight(28)
    combo_shunt.setMinimumWidth(140)
    lay_shunt.addWidget(combo_shunt)

    # Grupo Tipo de barrido
    lay_tipo = QtWidgets.QHBoxLayout(grp_tipo)
    lay_tipo.setContentsMargins(8, 12, 8, 8)
    lay_tipo.setSpacing(10)
    lay_tipo.addWidget(rb_lin)
    lay_tipo.addWidget(rb_log)
    lay_tipo.addStretch(1)

    # Grupo Modo de barrido + ciclos
    lay_modo = QtWidgets.QVBoxLayout(grp_modo)
    lay_modo.setContentsMargins(8, 12, 8, 8)
    lay_modo.setSpacing(6)
    lay_modo.addWidget(rb_single)
    lay_modo.addWidget(rb_updown)
    fila_ciclos = QtWidgets.QHBoxLayout()
    fila_ciclos.setSpacing(6)
    fila_ciclos.addWidget(lbl_ciclos)
    fila_ciclos.addWidget(edit_ciclos)
    fila_ciclos.addStretch(1)
    lay_modo.addLayout(fila_ciclos)

    # Grupo Altas Frecuencias
    lay_filtro = QtWidgets.QHBoxLayout(grp_filtro)
    lay_filtro.setContentsMargins(8, 12, 8, 8)
    lay_filtro.setSpacing(14)
    lay_filtro.addWidget(rb_f_off)
    lay_filtro.addWidget(rb_f_on)
    lay_filtro.addStretch(1)

    # Columna izquierda de la subpestaña: parámetros + shunt
    col_izq = QtWidgets.QVBoxLayout()
    col_izq.setSpacing(8)
    form_params = QtWidgets.QFormLayout()
    form_params.setContentsMargins(2, 2, 2, 2)
    form_params.setHorizontalSpacing(6)
    form_params.setVerticalSpacing(6)
    form_params.setLabelAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
    form_params.addRow(lbl_fi, edit_fi)
    form_params.addRow(lbl_ff, edit_ff)
    form_params.addRow(lbl_np, edit_np)
    form_params.addRow(lbl_vo, edit_vo)
    col_izq.addLayout(form_params)
    col_izq.addWidget(grp_shunt)
    col_izq.addStretch(1)

    # Columna derecha de la subpestaña: tipo, modo, altas frec
    col_der = QtWidgets.QVBoxLayout()
    col_der.setSpacing(8)
    col_der.addWidget(grp_tipo)
    col_der.addWidget(grp_modo)
    col_der.addWidget(grp_filtro)
    col_der.addStretch(1)

    fila_cols = QtWidgets.QHBoxLayout()
    fila_cols.setSpacing(8)
    fila_cols.addLayout(col_izq, stretch=1)
    fila_cols.addLayout(col_der, stretch=1)

    btn_configurar.setMinimumHeight(34)

    lay_tab = QtWidgets.QVBoxLayout(tab_widget)
    lay_tab.setContentsMargins(8, 8, 8, 8)
    lay_tab.setSpacing(8)
    lay_tab.addLayout(fila_cols, stretch=1)
    lay_tab.addWidget(btn_configurar)


def reorganizar_panel_medida(panel) -> None:
    """Aplica el diseño moderno y responsive a `panel.datos` conservando todos sus widgets."""
    datos = panel.datos
    datos.setMinimumSize(QtCore.QSize(0, 0))
    datos.setStyleSheet(ESTILO_PANEL_MEDIDA)

    # Limpiar chrome innecesario del TabWidget (sin botones cerrar 'x' ni añadir '+')
    panel.tab_config.setTabsClosable(False)
    if hasattr(panel.tab_config, "tabBar") and hasattr(panel.tab_config.tabBar, "setAddButtonVisible"):
        panel.tab_config.tabBar.setAddButtonVisible(False)
    panel.tab_config.setTabMinimumWidth(105)
    panel.tab_config.setTabMaximumWidth(155)
    panel.tab_config.setTabText(0, "2 Puntas (2P)")
    panel.tab_config.setTabText(1, "4 Puntas (4P)")

    # 1. Reorganizar subpestañas 2P y 4P dentro de tab_config
    _organizar_subpestana_barrido(
        panel.tab_2p,
        panel.label_44, panel.f_inicial,
        panel.label_46, panel.f_final,
        panel.label_42, panel.n_puntos,
        panel.label_53, panel.vosc,
        panel.groupBox_shunt, panel.radioButton_autoshunt, panel.radioButton_shunt_fijo, panel.comboBox_shunt_fijo,
        panel.groupBox, panel.radioButton_lineal, panel.radioButton_log,
        panel.groupBox_4, panel.radioButton_single, panel.radioButton_updown, panel.label_58, panel.n_ciclos,
        panel.groupBox_filtro, panel.radioButton_filtro_OFF, panel.radioButton_filtro_ON,
        panel.CONFIGURAR,
    )
    _organizar_subpestana_barrido(
        panel.tab_4p,
        panel.label_44_4p, panel.f_inicial_4p,
        panel.label_46_4p, panel.f_final_4p,
        panel.label_42_4p, panel.n_puntos_4p,
        panel.label_53_4p, panel.vosc_4p,
        panel.groupBox_shunt_4p, panel.radioButton_autoshunt_4p, panel.radioButton_shunt_fijo_4p, panel.comboBox_shunt_fijo_4p,
        panel.groupBox_barrido_tipo_4p, panel.radioButton_lineal_4p, panel.radioButton_log_4p,
        panel.groupBox_barrido_modo_4p, panel.radioButton_single_4p, panel.radioButton_updown_4p, panel.label_58_4p, panel.n_ciclos_4p,
        panel.groupBox_filtro_4p, panel.radioButton_filtro_OFF_4p, panel.radioButton_filtro_ON_4p,
        panel.CONFIGURAR_4P,
    )
    panel.shunt.hide()

    # 2. Tarjeta de Conexión y Modelo (groupBox_61)
    panel.label_169.setText("IP Red Pitaya:")
    panel.label_modelo.setText("Modelo:")
    _limpiar_fuente_etiqueta(panel.label_169, negrita=False, tam_pt=9)
    _limpiar_fuente_etiqueta(panel.label_modelo, negrita=False, tam_pt=9)
    panel.load_path_18.setMinimumHeight(30)
    panel.load_path_18.setMinimumWidth(130)
    panel.CONEXION_1.setMinimumHeight(30)
    panel.CONEXION_1.setMinimumWidth(105)

    lay_conn = QtWidgets.QVBoxLayout(panel.groupBox_61)
    lay_conn.setContentsMargins(10, 14, 10, 10)
    lay_conn.setSpacing(8)
    fila_ip = QtWidgets.QHBoxLayout()
    fila_ip.setSpacing(8)
    fila_ip.addWidget(panel.label_169)
    fila_ip.addWidget(panel.load_path_18, stretch=1)
    fila_ip.addWidget(panel.CONEXION_1)
    lay_conn.addLayout(fila_ip)

    # Rejilla 2x2 limpia para los 4 modelos (nunca desborda en horizontal)
    grid_mod = QtWidgets.QGridLayout()
    grid_mod.setHorizontalSpacing(12)
    grid_mod.setVerticalSpacing(4)
    grid_mod.addWidget(panel.label_modelo, 0, 0, 2, 1, alignment=QtCore.Qt.AlignVCenter)
    grid_mod.addWidget(panel.radioButton_modelo_2p, 0, 1)
    grid_mod.addWidget(panel.radioButton_modelo_4p, 0, 2)
    grid_mod.addWidget(panel.radioButton_modelo_4p_configurable, 1, 1)
    grid_mod.addWidget(panel.radioButton_modelo_4p_plus, 1, 2)
    grid_mod.setColumnStretch(3, 1)
    lay_conn.addLayout(grid_mod)

    # 3. Tarjeta de Adquisición (MEDIR + barra de progreso)
    grp_adq = QtWidgets.QGroupBox("Adquisición")
    lay_adq = QtWidgets.QVBoxLayout(grp_adq)
    lay_adq.setContentsMargins(10, 14, 10, 10)
    lay_adq.setSpacing(8)
    panel.MEDIR.setMinimumHeight(42)
    font_medir = QtGui.QFont("Segoe UI", 12)
    font_medir.setBold(True)
    panel.MEDIR.setFont(font_medir)
    panel.progressBar.setMinimumHeight(14)
    lay_adq.addWidget(panel.MEDIR)
    lay_adq.addWidget(panel.progressBar)

    # 4. Tarjeta de Gráfica y Suavizado (groupBox_2)
    panel.groupBox_2.setTitle("Visualización y Suavizado")
    _limpiar_fuente_etiqueta(panel.label_16, negrita=False, tam_pt=9)
    _limpiar_fuente_etiqueta(panel.label_17, negrita=False, tam_pt=9)
    _limpiar_fuente_etiqueta(panel.label_60, negrita=False, tam_pt=9)
    panel.label_16.setText("Eje rojo:")
    panel.label_17.setText("Eje azul:")
    panel.label_60.setText("k [1-9]:")
    panel.REDRAW_MEASURE.setText("Redibujar")
    panel.REDRAW_MEASURE.setMinimumHeight(32)
    panel.REDRAW_MEASURE.setMinimumWidth(92)
    panel.comboBox_trazaA.setMinimumHeight(28)
    panel.comboBox_trazaB.setMinimumHeight(28)
    panel.k_factor.setMinimumHeight(28)
    panel.k_factor.setFixedWidth(50)

    lay_plot = QtWidgets.QGridLayout(panel.groupBox_2)
    lay_plot.setContentsMargins(10, 14, 10, 10)
    lay_plot.setHorizontalSpacing(8)
    lay_plot.setVerticalSpacing(6)
    lay_plot.addWidget(panel.label_16, 0, 0)
    lay_plot.addWidget(panel.comboBox_trazaA, 0, 1)
    lay_plot.addWidget(panel.REDRAW_MEASURE, 0, 2, 2, 1)
    lay_plot.addWidget(panel.label_17, 1, 0)
    lay_plot.addWidget(panel.comboBox_trazaB, 1, 1)
    lay_plot.setColumnStretch(1, 1)

    fila_smooth = QtWidgets.QHBoxLayout()
    fila_smooth.setSpacing(8)
    fila_smooth.addWidget(panel.SMOOTH_ON)
    fila_smooth.addWidget(panel.SMOOTH_OFF)
    fila_smooth.addSpacing(6)
    fila_smooth.addWidget(panel.label_60)
    fila_smooth.addWidget(panel.k_factor)
    fila_smooth.addStretch(1)
    lay_plot.addLayout(fila_smooth, 2, 0, 1, 3)

    # 5. Tarjeta de Ficheros CSV (groupBox_18)
    panel.groupBox_18.setTitle("Ficheros CSV")
    panel.LOAD_M.setText("Cargar CSV")
    panel.SAVE_M.setText("Guardar CSV")
    for w in (panel.LOAD_M, panel.SAVE_M, panel.load_path, panel.save_path,
              panel.toolButton_load, panel.toolButton_save):
        w.setMinimumHeight(28)
    panel.toolButton_load.setFixedWidth(34)
    panel.toolButton_save.setFixedWidth(34)
    panel.LOAD_M.setMinimumWidth(98)
    panel.SAVE_M.setMinimumWidth(98)

    lay_csv = QtWidgets.QGridLayout(panel.groupBox_18)
    lay_csv.setContentsMargins(10, 14, 10, 10)
    lay_csv.setHorizontalSpacing(6)
    lay_csv.setVerticalSpacing(6)
    lay_csv.addWidget(panel.load_path, 0, 0)
    lay_csv.addWidget(panel.toolButton_load, 0, 1)
    lay_csv.addWidget(panel.LOAD_M, 0, 2)
    lay_csv.addWidget(panel.save_path, 1, 0)
    lay_csv.addWidget(panel.toolButton_save, 1, 1)
    lay_csv.addWidget(panel.SAVE_M, 1, 2)
    lay_csv.setColumnStretch(0, 1)

    # 6. Tarjeta de Base de Datos HDF5
    grp_db = QtWidgets.QGroupBox("Base de Datos HDF5")
    lay_db = QtWidgets.QVBoxLayout(grp_db)
    lay_db.setContentsMargins(10, 14, 10, 10)
    lay_db.setSpacing(8)

    for lbl in (panel.label_37, panel.label_38, panel.label_39, panel.label_40, panel.label_41):
        _limpiar_fuente_etiqueta(lbl, negrita=True, tam_pt=8)
    panel.label_37.setText("Último sujeto:")
    panel.label_38.setText("Última medida:")
    panel.label_39.setText("Sujeto")
    panel.label_40.setText("Medida")
    panel.label_41.setText("Estado")
    panel.label_36.hide()

    for lcd in (panel.last_pollo, panel.last_medida):
        lcd.setSegmentStyle(QtWidgets.QLCDNumber.SegmentStyle.Flat)
        lcd.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        lcd.setFixedSize(52, 28)

    fila_ultimos = QtWidgets.QHBoxLayout()
    fila_ultimos.setSpacing(8)
    fila_ultimos.addWidget(panel.label_37)
    fila_ultimos.addWidget(panel.last_pollo)
    fila_ultimos.addSpacing(12)
    fila_ultimos.addWidget(panel.label_38)
    fila_ultimos.addWidget(panel.last_medida)
    fila_ultimos.addStretch(1)
    lay_db.addLayout(fila_ultimos)

    grid_sel = QtWidgets.QGridLayout()
    grid_sel.setHorizontalSpacing(8)
    grid_sel.setVerticalSpacing(2)
    for col, (lbl, sb) in enumerate((
        (panel.label_39, panel.spinBox_pollo_db),
        (panel.label_40, panel.spinBox_medida_db),
        (panel.label_41, panel.spinBox_pollo_db_2),
    )):
        lbl.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        sb.setMinimumHeight(32)
        sb.setMinimumWidth(90)
        grid_sel.addWidget(lbl, 0, col)
        grid_sel.addWidget(sb, 1, col)
    lay_db.addLayout(grid_sel)

    panel.load_path_db.setMinimumHeight(28)
    panel.toolButton_load_db.setMinimumHeight(28)
    panel.toolButton_load_db.setFixedWidth(34)
    panel.SAVE_DB.setText("Guardar en BD")
    panel.SAVE_DB.setMinimumHeight(30)
    panel.SAVE_DB.setMinimumWidth(112)

    fila_db_file = QtWidgets.QHBoxLayout()
    fila_db_file.setSpacing(6)
    fila_db_file.addWidget(panel.load_path_db, stretch=1)
    fila_db_file.addWidget(panel.toolButton_load_db)
    fila_db_file.addWidget(panel.SAVE_DB)
    lay_db.addLayout(fila_db_file)

    # 7. Columna izquierda con scroll
    col_controles = QtWidgets.QWidget()
    lay_izq = QtWidgets.QVBoxLayout(col_controles)
    lay_izq.setContentsMargins(4, 4, 8, 4)
    lay_izq.setSpacing(8)

    panel.label.setObjectName("titulo_panel_medida")
    panel.label.setText("Medida y Control — Red Pitaya")
    panel.SAVE_cfg.setText("Guardar config.")
    panel.SAVE_cfg.setMinimumHeight(28)
    cab_izq = QtWidgets.QHBoxLayout()
    cab_izq.setSpacing(8)
    cab_izq.addWidget(panel.label, stretch=1)
    cab_izq.addWidget(panel.SAVE_cfg)
    lay_izq.addLayout(cab_izq)

    lay_izq.addWidget(panel.groupBox_61)

    panel.tab_config.setMinimumHeight(420)
    lay_izq.addWidget(panel.tab_config)

    lay_izq.addWidget(grp_adq)
    lay_izq.addWidget(panel.groupBox_2)
    lay_izq.addWidget(panel.groupBox_18)
    lay_izq.addWidget(grp_db)
    lay_izq.addStretch(1)

    scroll_izq = QtWidgets.QScrollArea()
    scroll_izq.setWidgetResizable(True)
    scroll_izq.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
    scroll_izq.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
    scroll_izq.setWidget(col_controles)
    scroll_izq.setMinimumWidth(480)

    panel.frame_4.hide()

    # 8. Columna derecha: Gráfica en vivo + Gráfica CSV + Registro (QSplitter vertical)
    panel.frame_2.setObjectName("tarjeta_grafica_viva")
    panel.frame_2.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
    panel.label_3.setObjectName("titulo_tarjeta")
    panel.label_3.setText("Espectro Medido (en vivo)")
    panel.verticalLayoutWidget.setSizePolicy(
        QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding
    )
    lay_f2 = QtWidgets.QVBoxLayout(panel.frame_2)
    lay_f2.setContentsMargins(10, 8, 10, 8)
    lay_f2.setSpacing(4)
    lay_f2.addWidget(panel.label_3)
    lay_f2.addWidget(panel.verticalLayoutWidget, stretch=1)

    panel.frame_3.setObjectName("tarjeta_grafica_csv")
    panel.frame_3.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
    panel.label_4.setObjectName("titulo_tarjeta")
    panel.label_4.setText("Espectro Cargado (CSV)")
    panel.verticalLayoutWidget_2.setSizePolicy(
        QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding
    )
    lay_f3 = QtWidgets.QVBoxLayout(panel.frame_3)
    lay_f3.setContentsMargins(10, 8, 10, 8)
    lay_f3.setSpacing(4)
    lay_f3.addWidget(panel.label_4)
    lay_f3.addWidget(panel.verticalLayoutWidget_2, stretch=1)

    frame_log = QtWidgets.QFrame()
    frame_log.setObjectName("tarjeta_consola")
    lay_log = QtWidgets.QVBoxLayout(frame_log)
    lay_log.setContentsMargins(10, 8, 10, 8)
    lay_log.setSpacing(4)
    lbl_log = QtWidgets.QLabel("Registro de actividad")
    lbl_log.setObjectName("titulo_tarjeta")
    panel.textBrowser.setMinimumHeight(80)
    lay_log.addWidget(lbl_log)
    lay_log.addWidget(panel.textBrowser, stretch=1)

    splitter_der = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
    splitter_der.setChildrenCollapsible(False)
    splitter_der.addWidget(panel.frame_2)
    splitter_der.addWidget(panel.frame_3)
    splitter_der.addWidget(frame_log)
    splitter_der.setStretchFactor(0, 5)
    splitter_der.setStretchFactor(1, 4)
    splitter_der.setStretchFactor(2, 2)
    splitter_der.setSizes([380, 320, 120])

    # 9. Splitter horizontal raíz dentro de `panel.datos`
    splitter_raiz = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
    splitter_raiz.setChildrenCollapsible(False)
    splitter_raiz.addWidget(scroll_izq)
    splitter_raiz.addWidget(splitter_der)
    splitter_raiz.setStretchFactor(0, 0)
    splitter_raiz.setStretchFactor(1, 1)
    splitter_raiz.setSizes([540, 900])

    lay_raiz = QtWidgets.QVBoxLayout(datos)
    lay_raiz.setContentsMargins(10, 10, 10, 10)
    lay_raiz.setSpacing(0)
    lay_raiz.addWidget(splitter_raiz)
