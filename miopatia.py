import sys
import os
import warnings
import numpy as np

# Fuerza a matplotlib a usar PySide6
os.environ.setdefault("QT_API", "pyside6")
os.environ.setdefault("MPLBACKEND", "QtAgg")

import matplotlib
matplotlib.use('QtAgg')
from PySide6 import QtCore, QtWidgets, QtGui
from PySide6.QtUiTools import QUiLoader
from PanelPrincipal import Ui_Form as Ui_PanelPrincipal
from qfluentwidgets import FluentWindow, FluentIcon, NavigationItemPosition

from matplotlib.backends.backend_qtagg import (
    FigureCanvasQTAgg as FigureCanvas,
    NavigationToolbar2QT as NavigationToolbar)
from matplotlib.figure import Figure
from PySide6.QtWidgets import QMessageBox
from collections import OrderedDict
import ctypes
from MIOPATIA_visa import VISA
from panel_secciones import SeccionesPanel, SHUNT_FIJO
from panel_calibracion import CalibracionPanel
from panel_edge_ai import EdgeAIPanel
from panel_medida import reorganizar_panel_medida
from panel_analisis import reorganizar_panel_analisis
from panel_gompertz import reorganizar_panel_gompertz
from MIOPATIA_data import DATA
from MIOPATIA_BE import BACK_END
from MIOPATIA_BE import BROWSERS
from MIOPATIA_dataview import DATA_VIEW


# PYINSTALLER : pyinstaller -D --specpath .\EXE miopatia.py

#version septiembre 2025
#  pyinstaller --onefile --hidden-import xarray miopatia.py


qtCreatorFile = "impedance_spectroscopy_atunes.ui"


# Ui_MainWindow, QtBaseClass = uic.loadUiType(qtCreatorFile)

warnings.filterwarnings("ignore", message="Attempted to set non-positive left xlim on a log-scaled axis.\nInvalid limit will be ignored.")

# WERG Filter out RuntimeWarnings. 
warnings.filterwarnings('ignore',category=RuntimeWarning)

class LogicPanel(QtWidgets.QWidget, Ui_PanelPrincipal):
    def __init__(self,data):
        super().__init__()
        self.setupUi(self)
        self.setObjectName("LogicPanel")
        
        # Shared data
        self.sd = data
        # Classes Instantiation

        # VISA start
        self.dv  = DATA_VIEW(self.sd,[self.textBrowser,self.textBrowser_2,self.textBrowser_4],self.textBrowser_3)
        self.vi  = VISA(self.sd,self.dv)
        self.be  = BACK_END(self,data,self.vi,self.dv)
        self.brw = BROWSERS(self,data,self.dv)


        ######### Combos Initialization and RadiButton Groups creation #########
        # Button groups creation
        def Rbutton_group(button_array):
            bg = QtWidgets.QButtonGroup(self)
            for j, btn in enumerate(button_array):
                bg.addButton(btn, j)
            return bg

        self.comboBox_trazaA.addItems(self.sd.def_cfg['comboxA'])
        self.comboBox_trazaB.addItems(self.sd.def_cfg['comboxB'])
        self.comboBox_trazaA_4.addItems(self.sd.def_cfg['comboxA'])
        self.comboBox_mag_fit.addItems(self.sd.def_cfg['comboxA'])
        self.comboBox_fit_alg.addItems(self.sd.def_cfg['combox_fit'])
        self.comboBox_shunt_fijo.addItems([
            "90.9 Ω (100 || 1k)",
            "100 Ω",
            "285.7 Ω (500 || 1k || 2k)",
            "333.3 Ω (500 || 1k)",
            "500 Ω",
            "666.7 Ω (1k || 2k)",
            "1000 Ω (1k)",
            "2000 Ω (2k)"
        ])
        self.comboBox_shunt_fijo_4p.addItems([
            "90.9 Ω (100 || 1k)",
            "100 Ω",
            "285.7 Ω (500 || 1k || 2k)",
            "333.3 Ω (500 || 1k)",
            "500 Ω",
            "666.7 Ω (1k || 2k)",
            "1000 Ω (1k)",
            "2000 Ω (2k)"
        ])
        self.bg_xaxis      = Rbutton_group([self.radioButton_lineal, self.radioButton_log])
        self.bg_xaxis_2    = Rbutton_group([self.radioButton_lineal_2, self.radioButton_log_2])
        self.bg_xaxis_4p   = Rbutton_group([self.radioButton_lineal_4p, self.radioButton_log_4p])
        self.bg_DC_2       = Rbutton_group([self.radioButton_DC_ON_2, self.radioButton_DC_OFF_2])
        self.bg_modo_barrido   = Rbutton_group([self.radioButton_single, self.radioButton_updown ])   
        # 4P usa el mismo modo de barrido: índice 0 = Single, 1 = Up-down
        self.bg_modo_barrido_2  = Rbutton_group([self.radioButton_F_Corre_2, self.radioButton_Corre_2 ])  
        self.bg_modo_barrido_4p = Rbutton_group([self.radioButton_single_4p, self.radioButton_updown_4p ])  
        self.tipo_analisis = Rbutton_group([self.radioButton_tipoanalisis_3,self.radioButton_tipoanalisis_4 ])  
        self.sel_smooth    = Rbutton_group([self.SMOOTH_ON,self.SMOOTH_OFF ])  
        self.sel_smooth_2  = Rbutton_group([self.SMOOTH_ON_2,self.SMOOTH_OFF_2 ])     
        self.sel_RANGO     = Rbutton_group([self.RANGO_OBJETO,self.RANGO_MEDIDA ])
        self.bg_filtro     = Rbutton_group([self.radioButton_filtro_OFF, self.radioButton_filtro_ON])
        self.bg_filtro_4p  = Rbutton_group([self.radioButton_filtro_OFF_4p, self.radioButton_filtro_ON_4p])
        self.bg_modo_shunt = Rbutton_group([self.radioButton_autoshunt, self.radioButton_shunt_fijo])
        self.bg_modo_shunt_4p = Rbutton_group([self.radioButton_autoshunt_4p, self.radioButton_shunt_fijo_4p])
        self.radioButton_shunt_fijo.toggled.connect(self.comboBox_shunt_fijo.setEnabled)
        self.radioButton_shunt_fijo_4p.toggled.connect(self.comboBox_shunt_fijo_4p.setEnabled)

        # Los dos modelos 4P comparten la pestaña de configuración.
        self.bg_modelo = Rbutton_group([self.radioButton_modelo_2p, self.radioButton_modelo_4p,
                                        self.radioButton_modelo_4p_configurable,
                                        self.radioButton_modelo_4p_plus])
        # setTabVisible(False) de qfluentwidgets desplaza la pestaña actual; se oculta el item directamente
        def mostrar_tab_secciones(visible):
            self.tab_config.tabBar.tabItem(2).setVisible(visible)
        def on_modelo_cambiado(btn):
            idx = self.bg_modelo.id(btn)
            if idx in (0, 1, 2, 3):
                mostrar_tab_secciones(idx == 3)
                self.tab_config.setCurrentIndex(0 if idx == 0 else 1)
                self.sd.def_cfg['modelo']['value'] = idx
        self.bg_modelo.buttonClicked.connect(on_modelo_cambiado)

        def on_tab_cambiado(idx):
            if idx == 0:
                self.radioButton_modelo_2p.setChecked(True)
                self.sd.def_cfg['modelo']['value'] = 0
            elif idx == 1:
                if self.bg_modelo.checkedId() not in (1, 2, 3):
                    self.radioButton_modelo_4p.setChecked(True)
                self.sd.def_cfg['modelo']['value'] = self.bg_modelo.checkedId()
        self.tab_config.currentChanged.connect(on_tab_cambiado)

        # Pestaña independiente: configuración por década (tipo ecualizador)
        self.tab_secciones = SeccionesPanel()
        self.tab_config.addTab(self.tab_secciones, "Secciones")
        mostrar_tab_secciones(self.radioButton_modelo_4p_plus.isChecked())
        def escribir_secciones(direcciones, vectores):
            try:
                leidos = self.vi.escribir_secciones(direcciones, vectores)
                texto = "Vectores escritos: " + ", ".join(f"0x{v:08X}" for v in vectores)
                if leidos != list(vectores):
                    texto += "\n\nAVISO, relectura distinta: " + ", ".join("?" if v is None else f"0x{v:08X}" for v in leidos)
                QMessageBox.information(self, "Secciones", texto)
            except Exception as e:
                QMessageBox.warning(self, "Secciones", f"Error al escribir: {e}")
        self.tab_secciones.escribir.connect(escribir_secciones)
        self.vi.proveedor_secciones = self.tab_secciones.vectores_defecto

        # Shunt fijo (4P): fija y bloquea los sliders de shunt de las 5 secciones
        def sincronizar_shunt_secciones(*_):
            if self.radioButton_shunt_fijo_4p.isChecked():
                self.tab_secciones.fijar_shunt(SHUNT_FIJO[self.comboBox_shunt_fijo_4p.currentIndex()])
            else:
                self.tab_secciones.fijar_shunt(None)
        self.radioButton_shunt_fijo_4p.toggled.connect(sincronizar_shunt_secciones)
        self.comboBox_shunt_fijo_4p.currentIndexChanged.connect(sincronizar_shunt_secciones)
        sincronizar_shunt_secciones()

        # Reorganiza las pestañas Medida, Análisis y Ajuste Gompertz con layouts modernos y responsive
        reorganizar_panel_medida(self)
        reorganizar_panel_analisis(self)
        reorganizar_panel_gompertz(self)
        
        self.bg_config_cal = Rbutton_group([self.radioButton_config_cal_1, self.radioButton_config_cal_2])
        self.bg_pto_cal    = Rbutton_group([self.radioButton_pto_cal_medidor, self.radioButton_pto_cal_usuario])

        #                     'avg':         {'array':['avg',      'avg_2'],  'qt':'QCheckBox'},
        ############## Widget to internal variables assignment #################
        # Autoshunt (2P) fixed frequency settings
        self.autoshunt_fijos = {'f_inicial': '10', 'f_final': '1000000', 'n_puntos': '50'}
        # Data Mirroring through GUI
        self.mirror =  {'f_inicial':   {'array':['f_inicial', 'f_inicial_2', 'f_inicial_4p'],'qt':'QLineEdit'},
                        'f_final':     {'array':['f_final',   'f_final_2',   'f_final_4p'],  'qt':'QLineEdit'},
                        'n_puntos':    {'array':['n_puntos',  'n_puntos_2',  'n_puntos_4p'],  'qt':'QLineEdit'},
                        'n_ciclos':    {'array':['n_ciclos',  'n_ciclos_2',  'n_ciclos_4p'],  'qt':'QLineEdit'},
                        'shunt':       {'array':['shunt', 'shunt_2'],  'qt':'QLineEdit'},
                        'smooth':      {'array':['sel_smooth','sel_smooth_2'], 'qt':'QButtonGroup'},
                        'k_factor':    {'array':['k_factor','k_factor_2'],  'qt':'QLineEdit'},                         
                        'vosc':        {'array':['vosc',        'vosc_2',        'vosc_4p'],   'qt':'QLineEdit'},
                        'tipo_barrido':{'array':['bg_xaxis', 'bg_xaxis_2', 'bg_xaxis_4p'],  'qt':'QButtonGroup'},
                        'DC_bias':     {'array':['bg_DC_2'],          'qt':'QButtonGroup'},
                        'nivel_DC':    {'array':['nivel_DC_2'],       'qt':'QLineEdit'},
                        'modo_barrido':{'array':['bg_modo_barrido', 'bg_modo_barrido_2', 'bg_modo_barrido_4p'],  'qt':'QButtonGroup'},
                        'filtro_senales':{'array':['bg_filtro', 'bg_filtro_4p'], 'qt':'QButtonGroup'},
                        'modo_shunt':{'array':['bg_modo_shunt', 'bg_modo_shunt_4p'], 'qt':'QButtonGroup'},
                        'shunt_fijo_idx':{'array':['comboBox_shunt_fijo', 'comboBox_shunt_fijo_4p'], 'qt':'QComboBox'}}
        # Paths
        self.paths = {'load_mfile_name':'load_path',
                      'save_mfile_name':'save_path',
                      'save_excelfile_name':'save_path_19',                      
                      'load_cal_file_name':'load_path_2',
                      'save_cal_file_name':'save_path_2',
                      'direccion_redpitaya':'load_path_18',
                      'sujetos':'load_path_19',
                      'io_h5file_name':'load_path_db'}
        # Other controls
        self.others = {'conf_cal':{'array':'bg_config_cal', 'qt':'QButtonGroup'},
                       'c_load':{'array':'c_load', 'qt':'QLineEdit'},
                       'g_load':{'array':'g_load', 'qt':'QLineEdit'},
                       'pto_cal':{'array':'bg_pto_cal', 'qt':'QButtonGroup'},
                       'RANGO':{'array':'sel_RANGO', 'qt':'QButtonGroup'},                    
                       'modelo':{'array':'bg_modelo', 'qt':'QButtonGroup'},
                    #    'smooth':{'array':'sel_filtrado', 'qt':'QButtonGroup'},
                    #    'k_factor':{'array':'k_factor',  'qt':'QLineEdit'},                       
                       'pto_tip':{'array':'tipo_analisis', 'qt':'QButtonGroup'}
                       }
        #Fit Parameters
        self.fit_param = OrderedDict(
                         [
                         ('n_func_fit',{'array':'n_func', 'qt':'QLineEdit'}),
                         ('f_low_fit' ,{'array':'f_low', 'qt':'QLineEdit'}),
                         ('f_high_fit',{'array':'f_high', 'qt':'QLineEdit'}),
                         ('param_A1',{'array':'param_A1', 'qt':'QLineEdit'}),
                         ('param_B1',{'array':'param_B1', 'qt':'QLineEdit'}),
                         ('param_C1',{'array':'param_C1', 'qt':'QLineEdit'}),
                         ('param_D1',{'array':'param_D1', 'qt':'QLineEdit'}),
                         ('param_B2',{'array':'param_B2', 'qt':'QLineEdit'}),
                         ('param_C2',{'array':'param_C2', 'qt':'QLineEdit'}),
                         ('param_D2',{'array':'param_D2', 'qt':'QLineEdit'}),
                         ('param_B3',{'array':'param_B3', 'qt':'QLineEdit'}),
                         ('param_C3',{'array':'param_C3', 'qt':'QLineEdit'}),
                         ('param_D3',{'array':'param_D3', 'qt':'QLineEdit'}),
                         ('lparam_A1_H',{'array':'param_A1_H', 'qt':'QLineEdit'}),
                         ('lparam_B1_H',{'array':'param_B1_H', 'qt':'QLineEdit'}),
                         ('lparam_C1_H',{'array':'param_C1_H', 'qt':'QLineEdit'}),
                         ('lparam_D1_H',{'array':'param_D1_H', 'qt':'QLineEdit'}),
                         ('lparam_B2_H',{'array':'param_B2_H', 'qt':'QLineEdit'}),
                         ('lparam_C2_H',{'array':'param_C2_H', 'qt':'QLineEdit'}),
                         ('lparam_D2_H',{'array':'param_D2_H', 'qt':'QLineEdit'}),
                         ('lparam_B3_H',{'array':'param_B3_H', 'qt':'QLineEdit'}),
                         ('lparam_C3_H',{'array':'param_C3_H', 'qt':'QLineEdit'}),
                         ('lparam_D3_H',{'array':'param_D3_H', 'qt':'QLineEdit'}),
                          ('lparam_A1_L',{'array':'param_A1_L', 'qt':'QLineEdit'}),
                          ('lparam_B1_L',{'array':'param_B1_L', 'qt':'QLineEdit'}),
                          ('lparam_C1_L',{'array':'param_C1_L', 'qt':'QLineEdit'}),
                          ('lparam_D1_L',{'array':'param_D1_L', 'qt':'QLineEdit'}),
                          ('lparam_B2_L',{'array':'param_B2_L', 'qt':'QLineEdit'}),
                          ('lparam_C2_L',{'array':'param_C2_L', 'qt':'QLineEdit'}),
                          ('lparam_D2_L',{'array':'param_D2_L', 'qt':'QLineEdit'}),
                          ('lparam_B3_L',{'array':'param_B3_L', 'qt':'QLineEdit'}),
                          ('lparam_C3_L',{'array':'param_C3_L', 'qt':'QLineEdit'}),
                          ('lparam_D3_L',{'array':'param_D3_L', 'qt':'QLineEdit'})
                         ]
                         )

        ########### Controls Defaults ############
        self.sd.def_cfg['filtro_senales']['value'] = 0
        self.be.default_data()
        on_modelo_cambiado(self.bg_modelo.checkedButton())


        ############# Function to Widget assignment

        # Clicked Calls
        clicked  = [{'wdg':self.toolButton_load,   'func':self.brw.load_mfile_browser},
                    {'wdg':self.toolButton_load_4,  'func':self.brw.load_h5file_browser},
                    {'wdg':self.toolButton_load_17,  'func':self.brw.load_h5file_browser2},
                    {'wdg':self.toolButton_load_18,  'func':self.brw.save_excelfile_browser},                    
                    {'wdg':self.toolButton_save,   'func':self.brw.save_mfile_browser},
                    {'wdg':self.toolButton_load_2, 'func':self.brw.load_calibration_file_browser},
                    {'wdg':self.toolButton_save_2, 'func':self.brw.save_calibration_file_browser},
                    {'wdg':self.toolButton_load_db,'func':self.brw.load_h5file_DB_browser},
                    {'wdg':self.REDRAW_MEASURE,    'func':self.be.redraw_measure},
                    {'wdg':self.MEDIR,             'func':self.be.medir},                 
                    {'wdg':self.LOAD_M,            'func':self.be.load_m},
                    {'wdg':self.SAVE_M,            'func':self.be.save_m},
                    {'wdg':self.GO_CAL,            'func':self.be.go_cal},
                    {'wdg':self.LOAD_CAL,          'func':self.be.load_cal},
                    {'wdg':self.SAVE_CAL,          'func':self.be.save_cal},
                    {'wdg':self.SAVE_cfg,          'func':self.be.save_config},
                    {'wdg':self.LOAD_fit_data,     'func':self.be.load_m_fit},
                    {'wdg':self.toolButton_load_3, 'func':self.brw.load_fit_data_browser},
                    {'wdg':self.AJUSTA,            'func':self.be.measure_fit},
                    {'wdg':self.LOAD_fit_data_2,   'func':self.be.load_h5_fit},
                    {'wdg':self.VER_ANALISIS,      'func':self.be.load_h5_analisis_selector},  
                    {'wdg':self.CONEXION_1,        'func':self.vi.conectar},    
                    {'wdg':self.CONFIGURAR,        'func':self.be.configurar},
                    {'wdg':self.CONFIGURAR_4P,     'func':self.be.configurar},
                    {'wdg':self.GUARDAR_EXCEL,      'func':self.be.load_h5_to_excel},
                    {'wdg':self.SAVE_fit,          'func':self.be.save_fit},
                    {'wdg':self.SAVE_DB,           'func':self.be.save_measure_to_DB}]

        # Fit calls
        for param in self.fit_param.values():
            getattr(self, param['array']).editingFinished.connect(self.be.store_fit)
        for i in clicked:
            i['wdg'].clicked.connect(i['func'])

        # WERG Initialise progressBar and counters.
        self.progressBar.setValue(0)
        self.progressBar_2.setValue(0)        
        self.last_pollo.display(0)
        self.last_medida.display(0)   
        self.last_medida_2.display(0)         

        # Mirrored calls
        for cfg in self.mirror.values():
            for name in cfg['array']:
                widget = getattr(self, name)
                if cfg['qt'] == 'QLineEdit':
                    widget.editingFinished.connect(self.be.store_data)
                elif cfg['qt'] == 'QButtonGroup':
                    widget.buttonClicked.connect(self.be.store_data)
                elif cfg['qt'] == 'QCheckBox':
                    widget.stateChanged.connect(self.be.store_data)
                elif cfg['qt'] == 'QComboBox':
                    widget.currentIndexChanged.connect(self.be.store_data)

        # Other widgets calls
        for cfg in self.others.values():
            widget = getattr(self, cfg['array'])
            if cfg['qt'] == 'QLineEdit':
                widget.editingFinished.connect(self.be.store_data)
            elif cfg['qt'] == 'QButtonGroup':
                widget.buttonClicked.connect(self.be.store_data)
            elif cfg['qt'] == 'QCheckBox':
                widget.stateChanged.connect(self.be.store_data)
            elif cfg['qt'] == 'QComboBox':
                widget.currentIndexChanged.connect(self.be.store_data)

        # Path edit calls
        for path_attr in self.paths.values():
            getattr(self, path_attr).editingFinished.connect(self.be.store_data)

        self.radioButton_autoshunt.toggled.connect(self.sincronizar_bloqueo_autoshunt)


    # Autoshunt (2P) only works with a fixed frequency range; lock those fields
    def sincronizar_bloqueo_autoshunt(self, *_):
        autoshunt = self.radioButton_modelo_2p.isChecked() and self.radioButton_autoshunt.isChecked()
        for nombre, valor in self.autoshunt_fijos.items():
            widget = getattr(self, nombre)
            widget.setReadOnly(autoshunt)
            if autoshunt:
                widget.setText(valor)


    # MatplotLib Widgets
    def addmpl_1(self, fig):
        # Matplotlib constructor
        self.canvas1 = FigureCanvas(fig)
        self.mpl_1.addWidget(self.canvas1, stretch=1)
        self.canvas1.show()
        self.toolbar = NavigationToolbar(self.canvas1, self.frame_2,
                                         coordinates=True)
        self.mpl_1.addWidget(self.toolbar)
        self.sd.axes['ax0'] = fig.add_subplot(111)
        self.sd.axes['ax1'] = self.sd.axes['ax0'].twinx()
        self.sd.axes['ax0'].tick_params(axis="x", labelsize=8)
        self.sd.axes['ax0'].tick_params(axis="y", labelsize=8)
        self.sd.axes['ax1'].tick_params(axis="x", labelsize=8)
        self.sd.axes['ax1'].tick_params(axis="y", labelsize=8)
        # self.sd.axes['ax2'] = self.sd.axes['ax1'].twinx()


    def addmpl_2(self, fig):
        # Matplotlib constructor
        self.canvas2 = FigureCanvas(fig)
        self.mpl_2.addWidget(self.canvas2, stretch=1)
        self.canvas2.draw()
        self.toolbar = NavigationToolbar(self.canvas2, self.frame_3,
                                         coordinates=True)
        self.mpl_2.addWidget(self.toolbar)
        self.sd.axes['ax2'] = fig.add_subplot(111)
        self.sd.axes['ax3'] = self.sd.axes['ax2'].twinx()
        self.sd.axes['ax2'].tick_params(axis="x", labelsize=8)
        self.sd.axes['ax2'].tick_params(axis="y", labelsize=8)
        self.sd.axes['ax3'].tick_params(axis="x", labelsize=8)
        self.sd.axes['ax3'].tick_params(axis="y", labelsize=8)


    def addmpl_3(self, fig):
        # Matplotlib constructor
        self.canvas3 = FigureCanvas(fig)
        self.mpl_3.addWidget(self.canvas3, stretch=1)
        self.canvas3.draw()
        self.toolbar = NavigationToolbar(self.canvas3, self.frame_5,
                                         coordinates=True)
        self.mpl_3.addWidget(self.toolbar)
        self.sd.axes['ax4'] = fig.add_subplot(111)
        self.sd.axes['ax4'].tick_params(axis="x", labelsize=8)
        self.sd.axes['ax4'].tick_params(axis="y", labelsize=8)

    def addmpl_4(self, fig):
        # Matplotlib constructor
        self.canvas4 = FigureCanvas(fig)
        self.mpl_4.addWidget(self.canvas4, stretch=1)
        self.canvas4.draw()
        self.toolbar = NavigationToolbar(self.canvas4, self.frame_14,
                                         coordinates=True)
        self.mpl_4.addWidget(self.toolbar)
        self.sd.axes['ax5'] = fig.add_subplot(111)
        self.sd.axes['ax5'].tick_params(axis="x", labelsize=8)
        self.sd.axes['ax5'].tick_params(axis="y", labelsize=8)

class ConfigPanel(QtWidgets.QWidget):
    def __init__(self, data):
        super().__init__()
        self.setObjectName("ConfigPanel")
        self.sd = data

        # 1. Crear el Layout Vertical (la "estantería" invisible)
        self.vLayout = QtWidgets.QVBoxLayout(self)

        # 2. Añadir Elemento 1: Título
        self.label_titulo = QtWidgets.QLabel("Panel de Configuración y Pruebas")
        self.label_titulo.setStyleSheet("font-size: 16pt; font-weight: bold; color: #555;")
        self.label_titulo.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.vLayout.addWidget(self.label_titulo)
        
        # 3. Añadir Elemento 2: Botón
        self.btn_entrenar = QtWidgets.QPushButton("Entrenar Modelo (Demo)")
        self.btn_entrenar.setMinimumHeight(40)
        self.btn_entrenar.clicked.connect(self.simular_entrenamiento)
        self.vLayout.addWidget(self.btn_entrenar)

        # 4. Añadir Elemento 3: Gráfica
        self.fig = Figure(figsize=(5, 4), dpi=100)
        self.canvas = FigureCanvas(self.fig)
        self.ax = self.fig.add_subplot(111)
        self.ax.plot([0, 1, 2, 3, 4], [10, 1, 20, 3, 40], label='Pérdida')
        self.ax.set_title("Gráfica de Entrenamiento")
        self.ax.legend()
        self.vLayout.addWidget(self.canvas)

    def simular_entrenamiento(self):
        # Función simple para demostrar interactividad
        self.ax.clear()
        datos = np.random.rand(10)
        self.ax.plot(datos, 'g-', label='Nueva Pérdida')
        self.ax.set_title("Entrenamiento Simulado")
        self.ax.legend()
        self.canvas.draw()

class MyApp(FluentWindow):
    def __init__(self,data):
        super().__init__()
        self.setWindowIcon(QtGui.QIcon('./atun1.jpg'))
        self.setWindowTitle("Interfaz Redpitaya")
        
        self.panel = LogicPanel(data)
        self.calibracion_panel = CalibracionPanel(data, self.panel.vi, self.panel.be)
        self.panel.be.calibracion_panel = self.calibracion_panel
        self.edge_ai_panel = EdgeAIPanel(data, self.panel.vi, self.panel.be)
        self.panel.be.edge_ai_panel = self.edge_ai_panel
        self.config_panel = ConfigPanel(data)

        self.addSubInterface(self.panel.datos, FluentIcon.APPLICATION, "Medida")
        self.addSubInterface(self.calibracion_panel, FluentIcon.SYNC, "Calibración")
        self.addSubInterface(self.panel.analisis, FluentIcon.DOCUMENT, "Análisis")
        self.addSubInterface(self.panel.fit, FluentIcon.EDIT, "Ajuste Gompertz")
        self.addSubInterface(self.edge_ai_panel, FluentIcon.ROBOT, "IA / Edge")
        self.addSubInterface(self.config_panel, FluentIcon.SETTING, "Configuración", position=NavigationItemPosition.BOTTOM)
        self.showFullScreen()

    # Close Window event treatment
    def closeEvent(self, event):
        quit_msg = "¿Seguro que quiere salir del programa?"
        reply = QMessageBox.question(self, 'Cuidado!',
                         quit_msg, QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No)

        if reply == QMessageBox.StandardButton.Yes:
            event.accept()
        else:
            event.ignore()

    # MatplotLib Widgets Proxies
    def addmpl_1(self, fig):
        self.panel.addmpl_1(fig)

    def addmpl_2(self, fig):
        self.panel.addmpl_2(fig)

    def addmpl_3(self, fig):
        self.panel.addmpl_3(fig)

    def addmpl_4(self, fig):
        self.panel.addmpl_4(fig)

if __name__ == "__main__":

    app = QtWidgets.QApplication(sys.argv)
    myappid = 'UPV.visa.4294A.1' # arbitrary string
    # ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
    app.setWindowIcon(QtGui.QIcon('atun1.jpg'))

    config_exists = os.path.isfile("miopatia.json")
    data = DATA(read=config_exists)
    window = MyApp(data)
    window.setWindowIcon(QtGui.QIcon('atun1.jpg'))
    window.addmpl_1(data.fig1)
    window.addmpl_2(data.fig2)
    window.addmpl_3(data.fig3)
    window.addmpl_4(data.fig4)
    window.show()

    # Diagnostico de bloqueos: si el hilo de la interfaz no late en 15 s, vuelca la traza a cuelgue_traza.txt
    import faulthandler
    _traza = open("cuelgue_traza.txt", "w")
    def _latido():
        faulthandler.cancel_dump_traceback_later()
        faulthandler.dump_traceback_later(15, repeat=False, file=_traza)
    _timer = QtCore.QTimer()
    _timer.timeout.connect(_latido)
    _timer.start(1000)

    sys.exit(app.exec())
