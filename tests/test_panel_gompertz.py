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


class PanelGompertzLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        with patch.object(DATA, "config_write"):
            self.data = DATA(read=False)
        self.panel = LogicPanel(self.data)
        self.panel.addmpl_3(self.data.fig3)
        self.fit = self.panel.fit
        self.fit.setParent(None)
        self.fit.resize(1440, 860)
        self.fit.show()
        self.app.processEvents()

    def tearDown(self):
        self.fit.close()
        self.panel.close()

    def test_sin_desborde_horizontal_ni_solapes(self):
        scrolls = self.fit.findChildren(QScrollArea)
        self.assertGreaterEqual(len(scrolls), 2)
        for idx, s in enumerate(scrolls):
            col = s.widget()
            self.assertLessEqual(
                col.minimumSizeHint().width(),
                s.viewport().width(),
                f"Desborde horizontal en scroll[{idx}] de Gompertz: "
                f"{col.minimumSizeHint().width()} > {s.viewport().width()}",
            )

        for grp in self.fit.findChildren(QGroupBox):
            self.assertEqual(
                _contar_solapes(grp), [],
                f"Solape detectado en {grp.title() or grp.objectName()}",
            )
        self.assertEqual(_contar_solapes(self.panel.frame_5), [])

    def test_controles_y_parametros_gompertz_visibles(self):
        for attr in (
            "AJUSTA", "comboBox_mag_fit", "comboBox_fit_alg", "n_func", "f_low", "f_high",
            "load_path_4", "toolButton_load_4", "spinBox_pollo", "spinBox_medida",
            "LOAD_fit_data_2", "SAVE_fit", "SAVE_fit_2", "last_medida_2", "spinBox_pollo_db_3",
            "load_path_3", "toolButton_load_3", "LOAD_fit_data",
            "param_A1_L", "param_A1", "param_A1_H",
            "param_B1_L", "param_B1", "param_B1_H",
            "param_B2_L", "param_B2", "param_B2_H",
            "param_B3_L", "param_B3", "param_B3_H",
            "textBrowser_3",
        ):
            w = getattr(self.panel, attr)
            self.assertTrue(w.isVisibleTo(self.fit), f"{attr} no visible")
        self.assertFalse(self.panel.label_7.isVisibleTo(self.fit))


if __name__ == "__main__":
    unittest.main()
