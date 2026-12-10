import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and os.path.isdir(r"C:\Windows\Fonts"):
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

from PySide6.QtWidgets import QApplication, QScrollArea, QWidget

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


class PanelMedidaLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        with patch.object(DATA, "config_write"):
            self.data = DATA(read=False)
        self.panel = LogicPanel(self.data)
        self.panel.addmpl_1(self.data.fig1)
        self.panel.addmpl_2(self.data.fig2)
        self.datos = self.panel.datos
        self.datos.setParent(None)
        self.datos.resize(1440, 860)
        self.datos.show()
        self.app.processEvents()

    def tearDown(self):
        self.datos.close()
        self.panel.close()

    def test_tab_config_sin_botones_cerrar_y_sin_desborde_horizontal(self):
        self.assertFalse(self.panel.tab_config.tabsClosable())
        scrolls = self.datos.findChildren(QScrollArea)
        self.assertGreaterEqual(len(scrolls), 1)
        scroll_izq = scrolls[0]
        col = scroll_izq.widget()
        self.assertLessEqual(
            col.minimumSizeHint().width(),
            scroll_izq.viewport().width(),
            f"Desborde horizontal en columna de controles: {col.minimumSizeHint().width()} > {scroll_izq.viewport().width()}",
        )

    def test_sin_solapes_en_subpestanas_2p_4p_y_tarjetas(self):
        self.panel.radioButton_modelo_4p_plus.click()
        self.app.processEvents()

        self.panel.tab_config.setCurrentIndex(1)
        self.app.processEvents()
        for contenedor in (
            self.panel.tab_4p,
            self.panel.groupBox_shunt_4p,
            self.panel.groupBox_barrido_tipo_4p,
            self.panel.groupBox_barrido_modo_4p,
            self.panel.groupBox_filtro_4p,
            self.panel.groupBox_61,
            self.panel.groupBox_2,
            self.panel.groupBox_18,
        ):
            self.assertEqual(
                _contar_solapes(contenedor), [],
                f"Solape detectado en {contenedor.objectName()}",
            )

        self.panel.tab_config.setCurrentIndex(0)
        self.app.processEvents()
        for contenedor in (
            self.panel.tab_2p,
            self.panel.groupBox_shunt,
            self.panel.groupBox,
            self.panel.groupBox_4,
            self.panel.groupBox_filtro,
        ):
            self.assertEqual(
                _contar_solapes(contenedor), [],
                f"Solape detectado en {contenedor.objectName()}",
            )


if __name__ == "__main__":
    unittest.main()
