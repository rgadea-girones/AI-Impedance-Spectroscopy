import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and os.path.isdir(r"C:\Windows\Fonts"):
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

from PySide6.QtWidgets import QApplication, QGroupBox, QScrollArea, QWidget

from MIOPATIA_data import DATA
from miopatia import LogicPanel


def _contar_solapes(contenedor: QWidget) -> list:
    hijos = [
        c for c in contenedor.children()
        if isinstance(c, QWidget) and c.isVisibleTo(contenedor) and c.width() > 0 and c.height() > 0
    ]
    solapes = []
    for i in range(len(hijos)):
        for j in range(i + 1, len(hijos)):
            inter = hijos[i].geometry().intersected(hijos[j].geometry())
            if not inter.isEmpty() and inter.width() > 2 and inter.height() > 2:
                solapes.append((
                    hijos[i].objectName() or type(hijos[i]).__name__,
                    hijos[j].objectName() or type(hijos[j]).__name__,
                ))
    return solapes


class PanelAnalisisLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        with patch.object(DATA, "config_write"):
            self.data = DATA(read=False)
        self.panel = LogicPanel(self.data)
        self.panel.addmpl_4(self.data.fig4)
        self.analisis = self.panel.analisis
        self.analisis.setParent(None)
        self.analisis.resize(1440, 860)
        self.analisis.show()
        self.app.processEvents()

    def tearDown(self):
        self.analisis.close()
        self.panel.close()

    def test_sin_desborde_horizontal_ni_solapes(self):
        scrolls = self.analisis.findChildren(QScrollArea)
        self.assertGreaterEqual(len(scrolls), 1)
        scroll_izq = scrolls[0]
        col = scroll_izq.widget()
        self.assertLessEqual(
            col.minimumSizeHint().width(),
            scroll_izq.viewport().width(),
            f"Desborde horizontal en columna de controles de Análisis: "
            f"{col.minimumSizeHint().width()} > {scroll_izq.viewport().width()}",
        )

        for grp in self.analisis.findChildren(QGroupBox):
            self.assertEqual(
                _contar_solapes(grp), [],
                f"Solape detectado en {grp.title() or grp.objectName()}",
            )
        self.assertEqual(_contar_solapes(self.panel.frame_14), [])

    def test_controles_principales_visibles_y_conectados(self):
        for attr in (
            "load_path_17", "toolButton_load_17",
            "spinBox_pollo_6", "spinBox_medida_6",
            "comboBox_trazaA_4", "load_path_19",
            "RANGO_OBJETO", "RANGO_MEDIDA",
            "radioButton_tipoanalisis_3", "radioButton_tipoanalisis_4",
            "SMOOTH_ON_2", "SMOOTH_OFF_2", "k_factor_2",
            "VER_ANALISIS", "save_path_19", "toolButton_load_18",
            "GUARDAR_EXCEL", "progressBar_2", "textBrowser_4",
        ):
            w = getattr(self.panel, attr)
            self.assertTrue(w.isVisibleTo(self.analisis), f"{attr} no visible")


if __name__ == "__main__":
    unittest.main()
