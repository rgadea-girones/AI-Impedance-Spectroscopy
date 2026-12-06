import json
import os
from PySide6 import QtCore, QtWidgets
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure

NOMBRES = ["< 100 Hz", "100 Hz - 1 kHz", "1 - 10 kHz", "10 - 100 kHz", "100 kHz - 1 MHz"]
ARCHIVO_DEFECTO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "secciones_defecto.json")
# (estado_shunt, numero_ciclos, numero_anchura, numero_decimales)
DEFECTO = [
    (0b1000, 1023, 0, 9),  # ciclos 1023 = -10'sd1
    (0b1000, 1023, 0, 8),
    (0b1000, 4, 2, 6),
    (0b1100, 5, 2, 5),
    (0b0110, 32, 2, 4),
]
# nombre, maximo, bit menos significativo dentro del vector de 32 bits
PARAMS = [
    ("shunt", 15, 24),      # 4 bits  [27:24]
    ("ciclos", 1023, 14),   # 10 bits [23:14]
    ("anchura", 1023, 4),   # 10 bits [13:4]
    ("decimales", 15, 0),   # 4 bits  [3:0]
]
COLORES = ["#4c78a8", "#f58518", "#54a24b", "#e45756", "#b279a2"]
# Índice del combo de shunt fijo 4P -> estado_shunt (DIO0..DIO3 = bits 0..3)
SHUNT_FIJO = [0b0101, 0b0001, 0b1110, 0b0110, 0b0010, 0b1100, 0b0100, 0b1000]
# Registros del generador arbitrario (base 0x40200000), uno por sección
BASE_ASG = 0x40200000
REGISTROS = [BASE_ASG + o for o in (0x40, 0x48, 0x6C, 0x74, 0x7C)]


def ciclos_reales(registro):
    """Convierte el valor del registro al número de ciclos realizado."""
    if registro == 1023:
        return 1
    if 0 <= registro <= 511:
        return registro + 2
    raise ValueError(f"Valor de ciclos no válido: {registro}")


def registro_ciclos(ciclos):
    """Convierte los ciclos reales al valor del registro."""
    if ciclos == 1:
        return 1023
    if 2 <= ciclos <= 513:
        return ciclos - 2
    raise ValueError(f"Número de ciclos no válido: {ciclos}")


def empaquetar(shunt, ciclos, anchura, decimales):
    """Devuelve el vector de 32 bits (28 bits usados) de una sección."""
    v = 0
    for valor, (_, maximo, lsb) in zip((shunt, ciclos, anchura, decimales), PARAMS):
        v |= (int(valor) & maximo) << lsb
    return v


def desempaquetar(vector):
    """Inversa de empaquetar: (shunt, ciclos, anchura, decimales)."""
    return tuple((int(vector) >> lsb) & maximo for _, maximo, lsb in PARAMS)


def resistencia_shunt(estado):
    """Resistencia (ohm) del paralelo de los shunts activos (bits 0..3 = 100, 500, 1k, 2k)."""
    activos = [r for bit, r in enumerate((100.0, 500.0, 1000.0, 2000.0)) if (estado >> bit) & 1]
    return 1.0 / sum(1.0 / r for r in activos) if activos else 2000.0


def cargar_defectos():
    """Defectos consolidados por el usuario si existen; si no, los del case original."""
    try:
        with open(ARCHIVO_DEFECTO, encoding="utf-8") as f:
            datos = [tuple(int(x) for x in v) for v in json.load(f)]
        if len(datos) == len(DEFECTO) and all(len(v) == 4 for v in datos):
            return datos
    except (OSError, ValueError, TypeError):
        pass
    return [tuple(v) for v in DEFECTO]


class SeccionesPanel(QtWidgets.QWidget):
    """Ecualizador de 5 secciones (una por década) para configurar la FPGA."""
    escribir = QtCore.Signal(list, list)  # 5 direcciones, 5 vectores de 32 bits

    def __init__(self, parent=None):
        super().__init__(parent)
        self.defecto = cargar_defectos()
        invalidas = [i for i, valores in enumerate(self.defecto)
                     if valores[1] != 1023 and not 0 <= valores[1] <= 511]
        if invalidas:
            for i in invalidas:
                shunt, _, anchura, decimales = self.defecto[i]
                self.defecto[i] = (shunt, DEFECTO[i][1], anchura, decimales)
            nombres = ", ".join(NOMBRES[i] for i in invalidas)
            QtWidgets.QMessageBox.warning(
                self, "Secciones",
                f"Valores de ciclos no válidos en: {nombres}. "
                "Se usarán los ciclos de fábrica en esas secciones; el archivo guardado no se ha modificado.")
        self.sliders = []
        self.etiquetas = []

        self.fig = Figure(figsize=(4, 1.1))
        self.canvas = FigureCanvas(self.fig)
        self.canvas.setMinimumHeight(110)
        self.ax = self.fig.add_subplot(111)

        rejilla = QtWidgets.QGridLayout()
        rejilla.setSpacing(0)
        rejilla.setContentsMargins(0, 0, 0, 0)
        for c, nombre in enumerate(NOMBRES):
            t = QtWidgets.QLabel(nombre)
            t.setAlignment(QtCore.Qt.AlignCenter)
            t.setStyleSheet(f"color:{COLORES[c]};font-weight:bold;font-size:7pt")
            t.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
            rejilla.addWidget(t, 0, c * 4, 1, 4)
            col_s, col_e = [], []
            for p, (nom, maximo, _) in enumerate(PARAMS):
                s = QtWidgets.QSlider(QtCore.Qt.Vertical)
                if nom == "ciclos":
                    s.setRange(1, 513)
                else:
                    s.setRange(0, maximo)
                s.setValue(ciclos_reales(self.defecto[c][p]) if nom == "ciclos" else self.defecto[c][p])
                s.setMinimumHeight(70)
                s.setToolTip("ciclos reales (1-513)" if nom == "ciclos" else nom)
                s.setFixedWidth(20)
                s.valueChanged.connect(self.actualizar)
                e = QtWidgets.QLabel()
                e.setAlignment(QtCore.Qt.AlignCenter)
                e.setFixedWidth(20)
                e.setStyleSheet("font-size:6pt")
                n = QtWidgets.QLabel(nom[:1].upper())
                n.setAlignment(QtCore.Qt.AlignCenter)
                n.setFixedWidth(20)
                n.setToolTip(nom)
                n.setStyleSheet("font-size:7pt;font-weight:bold")
                rejilla.addWidget(s, 1, c * 4 + p, alignment=QtCore.Qt.AlignHCenter)
                rejilla.addWidget(e, 2, c * 4 + p)
                rejilla.addWidget(n, 3, c * 4 + p)
                col_s.append(s)
                col_e.append(e)
            self.sliders.append(col_s)
            self.etiquetas.append(col_e)

        self.hex_label = QtWidgets.QLabel()
        self.hex_label.setWordWrap(True)
        self.hex_label.setStyleSheet("font-family:Consolas;font-size:7pt")
        leyenda = QtWidgets.QLabel("S = shunt   C = ciclos reales   A = anchura   D = decimales")
        leyenda.setStyleSheet("font-size:7pt;color:gray")
        leyenda.setWordWrap(True)
        btn_def = QtWidgets.QPushButton("Por defecto")
        btn_def.setToolTip("Cargar los valores por defecto (consolidados o de fábrica)")
        btn_def.clicked.connect(self.cargar_defecto)
        btn_cons = QtWidgets.QPushButton("Consolidar")
        btn_cons.setToolTip("Guardar los valores actuales como defecto de futuras conexiones")
        btn_cons.clicked.connect(self.consolidar)
        btn_fab = QtWidgets.QPushButton("De fábrica")
        btn_fab.setToolTip("Restaurar los valores de fábrica")
        btn_fab.clicked.connect(self.restaurar_fabrica)
        btn_env = QtWidgets.QPushButton("Escribir en Red Pitaya")
        btn_env.clicked.connect(self._enviar)
        for b in (btn_def, btn_cons, btn_fab, btn_env):
            b.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)

        fila = QtWidgets.QGridLayout()
        fila.addWidget(btn_def, 0, 0)
        fila.addWidget(btn_cons, 0, 1)
        fila.addWidget(btn_fab, 1, 0)
        fila.addWidget(btn_env, 1, 1)

        cont = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(cont)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.addWidget(self.canvas)
        lay.addLayout(rejilla)
        lay.addWidget(leyenda)
        lay.addWidget(self.hex_label)
        lay.addLayout(fila)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        scroll.setWidget(cont)
        principal = QtWidgets.QVBoxLayout(self)
        principal.setContentsMargins(0, 0, 0, 0)
        principal.addWidget(scroll)
        self.actualizar()

    def valores(self):
        return [[col[0].value(), registro_ciclos(col[1].value()),
                 col[2].value(), col[3].value()] for col in self.sliders]

    def vectores(self):
        return [empaquetar(*v) for v in self.valores()]

    def vectores_defecto(self):
        """Carga los valores por defecto (consolidados) en los sliders y devuelve sus vectores."""
        self.cargar_defecto()
        return self.vectores()

    def consolidar(self):
        """Guarda los valores actuales como defecto de futuras conexiones (el shunt bloqueado no se toca)."""
        nuevos = []
        for col, anterior in zip(self.valores(), self.defecto):
            shunt = col[0] if self.sliders[0][0].isEnabled() else anterior[0]
            nuevos.append((shunt, *col[1:]))
        self.defecto = nuevos
        with open(ARCHIVO_DEFECTO, "w", encoding="utf-8") as f:
            json.dump(nuevos, f)
        QtWidgets.QMessageBox.information(self, "Secciones", "Valores actuales guardados como defecto.")

    def restaurar_fabrica(self):
        self.defecto = [tuple(v) for v in DEFECTO]
        if os.path.exists(ARCHIVO_DEFECTO):
            os.remove(ARCHIVO_DEFECTO)
        self.cargar_defecto()

    def fijar_shunt(self, estado):
        """Con un valor fuerza el shunt de las 5 secciones y bloquea sus sliders; con None los libera."""
        for col in self.sliders:
            s = col[0]
            if estado is not None:
                s.blockSignals(True)
                s.setValue(estado)
                s.blockSignals(False)
            s.setEnabled(estado is None)
        self.actualizar()

    def cargar_defecto(self):
        for col, vals in zip(self.sliders, self.defecto):
            for p, (s, v) in enumerate(zip(col, vals)):
                if s.isEnabled() or s is not col[0]:
                    s.blockSignals(True)
                    s.setValue(ciclos_reales(v) if p == 1 else v)
                    s.blockSignals(False)
        self.actualizar()

    def actualizar(self, *_):
        vals = self.valores()
        for c, v in enumerate(vals):
            self.etiquetas[c][0].setText(f"{v[0]:04b}")
            self.etiquetas[c][1].setText(str(ciclos_reales(v[1])))
            for p in (2, 3):
                self.etiquetas[c][p].setText(str(v[p]))
        self.hex_label.setText("  ".join(f"S{i}[0x{REGISTROS[i]:08X}]=0x{x:08X}" for i, x in enumerate(self.vectores())))
        self._dibujar(vals)

    def _dibujar(self, vals):
        ax = self.ax
        ax.clear()
        for c, v in enumerate(vals):
            ax.axvspan(c, c + 1, color=COLORES[c], alpha=0.35)
            ax.text(c + 0.5, 0.5, f"{v[0]:04b}\nC{ciclos_reales(v[1])} A{v[2]}\nD{v[3]}",
                    ha="center", va="center", fontsize=6)
        ax.set_xlim(0, 5)
        ax.set_ylim(0, 1)
        ax.set_yticks([])
        ax.set_xticks([0, 1, 2, 3, 4, 5])
        ax.set_xticklabels(["10", "100", "1k", "10k", "100k", "1M"], fontsize=6)
        ax.set_xlabel("Frecuencia (Hz)", fontsize=6)
        self.fig.subplots_adjust(left=0.01, right=0.99, top=0.98, bottom=0.25)
        self.canvas.draw_idle()

    def _enviar(self):
        self.escribir.emit(REGISTROS, self.vectores())
