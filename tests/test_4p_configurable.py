import os
import unittest
from unittest.mock import MagicMock, mock_open, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtWidgets import QApplication

from MIOPATIA_data import DATA
from MIOPATIA_visa import VISA
from miopatia import LogicPanel
from panel_secciones import DEFECTO, SeccionesPanel, desempaquetar


def crear_datos():
    with patch.object(DATA, 'config_write'):
        return DATA()


class CompensacionConfigurableTests(unittest.TestCase):
    def setUp(self):
        self.visa = VISA.__new__(VISA)
        self.visa._socket = None
        self.visa._ssh = None
        self.visa.sd = crear_datos()
        self.visa.sd.def_cfg['modelo']['value'] = 2
        self.visa.shunt_4p = [100, 333.3, 666.7, 2000, 2000, 2000]
        self.visa.numero_decimales = [1, 4, 5, 6, 8, 9]

    def test_decadas_y_limites_shunt_fijo_y_automatico(self):
        frecuencias = np.array([50, 100, 100.01, 1000, 1000.01, 10000,
                                10000.01, 100000, 100000.01, 1000000])
        self.visa.frecuencias = np.concatenate((frecuencias, frecuencias[::-1]))
        indices = np.array([5, 5, 4, 4, 3, 3, 2, 2, 1, 1])
        indices = np.concatenate((indices, indices[::-1]))
        # Desplazamiento de 1 muestra por retardo del pipeline de cambio de decada en FPGA
        indices = np.concatenate((indices[1:], indices[-1:]))
        valores = np.arange(1, len(indices) + 1)
        decimales = np.array(self.visa.numero_decimales)[indices]

        for modo in (0, 1):
            with self.subTest(modo=modo):
                self.visa.sd.def_cfg['modo_shunt']['value'] = modo
                shunt = np.array(self.visa.shunt_4p)[indices] if modo == 0 else 500
                esperado = valores * shunt / np.exp2(decimales)
                np.testing.assert_allclose(self.visa._procesar_modulo(valores, len(valores)), esperado)

    def test_tramos_cambian_con_rango_y_numero_de_puntos(self):
        for frecuencias in (np.linspace(75, 12000, 13), np.geomspace(500, 300000, 37)):
            with self.subTest(puntos=len(frecuencias)):
                self.visa.frecuencias = frecuencias
                valores = np.ones(len(frecuencias))
                indices = [
                    5 if frecuencia <= 100 else 4 if frecuencia <= 1000 else (
                        3 if frecuencia <= 10000 else 2 if frecuencia <= 100000 else 1)
                    for frecuencia in frecuencias
                ]
                # Desplazamiento de 1 muestra por retardo del pipeline de cambio de decada en FPGA
                indices = indices[1:] + indices[-1:]
                esperado = [
                    self.visa.shunt_4p[indice] / 2**self.visa.numero_decimales[indice]
                    for indice in indices
                ]
                np.testing.assert_allclose(self.visa._procesar_modulo(valores, len(valores)), esperado)

    def test_rechaza_frecuencias_o_muestras_invalidas(self):
        self.visa.frecuencias = np.array([100, 1000001])
        with self.assertRaises(ValueError):
            self.visa._procesar_modulo(np.ones(2), 2)
        self.visa.frecuencias = np.array([100])
        with self.assertRaises(ValueError):
            self.visa._procesar_modulo(np.ones(2), 2)

    def test_reutiliza_fase_y_configuracion_de_4p(self):
        with patch.object(self.visa, '_procesar_fase_4p', return_value='4p') as fase:
            self.assertEqual(self.visa._procesar_fase(np.ones(1), 1), '4p')
            fase.assert_called_once()
        with patch.object(self.visa, '_configurar_shunt_4p') as configurar:
            self.visa._configurar_shunt()
            configurar.assert_called_once()

    def test_modelos_existentes_conservan_su_procesamiento(self):
        for modelo, metodo in ((0, '_procesar_modulo_2p'), (1, '_procesar_modulo_4p')):
            with self.subTest(modelo=modelo), patch.object(self.visa, metodo, return_value='existente') as procesar:
                self.visa.sd.def_cfg['modelo']['value'] = modelo
                self.assertEqual(self.visa._procesar_modulo(np.ones(1), 1), 'existente')
                procesar.assert_called_once()

    def test_ejecutable_segun_modelo_y_barrido(self):
        ssh = MagicMock()
        ssh.__getitem__.return_value.return_value = 'OK'
        self.visa.dv = MagicMock()
        with patch.object(self.visa, '_get_ssh', return_value=ssh), \
             patch.object(self.visa, 'tx_txt'), patch.object(self.visa, 'rx_txt', return_value='0'):
            for modo, argumento in ((0, 'off'), (1, 'on')):
                for modelo, ejecutable in ((0, 'raf_incr_writer_sweep'),
                                           (1, 'raf_incr_writer_sweep'),
                                           (2, 'raf_incr_writer_sweep.good')):
                    with self.subTest(modelo=modelo, barrido=argumento):
                        self.visa.sd.def_cfg['modo_barrido']['value'] = modo
                        self.visa.sd.def_cfg['modelo']['value'] = modelo
                        ssh.reset_mock()
                        self.visa.config_measurement()
                        comandos = [llamada.args[0] for llamada in ssh.__getitem__.call_args_list]
                        self.assertTrue(any(c.startswith('./' + ejecutable + ' ') and c.endswith(' ' + argumento)
                                            for c in comandos), comandos)

    def test_altas_frecuencias_se_envia_en_ambos_barridos(self):
        ssh = MagicMock()
        ssh.__getitem__.return_value.return_value = 'OK'
        self.visa.dv = MagicMock()
        with patch.object(self.visa, '_get_ssh', return_value=ssh), \
             patch.object(self.visa, 'tx_txt') as enviar, patch.object(self.visa, 'rx_txt', return_value='0'):
            for barrido in (0, 1):
                for estado in (0, 1):
                    with self.subTest(barrido=barrido, estado=estado):
                        self.visa.sd.def_cfg['modo_barrido']['value'] = barrido
                        self.visa.sd.def_cfg['filtro_senales']['value'] = estado
                        enviar.reset_mock()
                        self.visa.config_measurement()
                        enviar.assert_any_call('DIG:PIN LED4,' + str(estado))


class SeccionesCiclosTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_ciclos_reales_y_vectores_conservan_codificacion(self):
        with patch('panel_secciones.cargar_defectos', return_value=list(DEFECTO)):
            panel = SeccionesPanel()
        try:
            for reales, registro in ((1, 1023), (2, 0), (3, 1), (513, 511)):
                with self.subTest(reales=reales):
                    panel.sliders[0][1].setValue(reales)
                    self.assertEqual(panel.etiquetas[0][1].text(), str(reales))
                    self.assertIn(f'C{reales} ', panel.ax.texts[0].get_text())
                    self.assertEqual(panel.valores()[0][1], registro)
                    self.assertEqual(desempaquetar(panel.vectores()[0])[1], registro)
            self.assertEqual(panel.sliders[0][1].minimum(), 1)
            self.assertEqual(panel.sliders[0][1].maximum(), 513)
            panel.cargar_defecto()
            self.assertEqual(panel.etiquetas[0][1].text(), '1')
            self.assertEqual(panel.valores()[0][1], 1023)
        finally:
            panel.close()

    def test_defecto_invalido_avisa_y_conserva_los_demas_parametros(self):
        defectos = list(DEFECTO)
        defectos[0] = (5, 512, 7, 8)
        with patch('panel_secciones.cargar_defectos', return_value=defectos), \
             patch('panel_secciones.QtWidgets.QMessageBox.warning') as aviso:
            panel = SeccionesPanel()
        try:
            aviso.assert_called_once()
            self.assertEqual(panel.valores()[0], [5, 1023, 7, 8])
            self.assertEqual(panel.etiquetas[0][1].text(), '1')
        finally:
            panel.close()

    def test_consolidar_y_enviar_conservan_valor_del_registro(self):
        with patch('panel_secciones.cargar_defectos', return_value=list(DEFECTO)):
            panel = SeccionesPanel()
        try:
            panel.sliders[0][1].setValue(1)
            panel.sliders[1][1].setValue(513)
            with patch('builtins.open', mock_open()), \
                 patch('panel_secciones.json.dump') as guardar, \
                 patch('panel_secciones.QtWidgets.QMessageBox.information'):
                panel.consolidar()
            guardados = guardar.call_args.args[0]
            self.assertEqual([guardados[0][1], guardados[1][1]], [1023, 511])
            enviados = []
            panel.escribir.connect(lambda direcciones, vectores: enviados.extend(vectores))
            panel._enviar()
            self.assertEqual([desempaquetar(v)[1] for v in enviados[:2]], [1023, 511])
            panel.sliders[0][1].setValue(2)
            panel.cargar_defecto()
            self.assertEqual(panel.sliders[0][1].value(), 1)
            self.assertEqual(panel.sliders[1][1].value(), 513)
        finally:
            panel.close()


class SeleccionModeloTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_altas_frecuencias_inicia_off_y_se_sincroniza(self):
        datos = crear_datos()
        datos.def_cfg['filtro_senales']['value'] = 1

        def iniciar_visa(visa, sd, dv):
            visa.sd, visa.dv, visa._socket, visa._ssh = sd, dv, None, None

        with patch.object(VISA, '__init__', iniciar_visa), patch('MIOPATIA_BE.DB') as db:
            db.return_value.chequea_ultimos.return_value = (0, 0)
            panel = LogicPanel(datos)
            self.assertEqual(panel.groupBox_filtro.title(), 'ALTAS FRECUENCIAS')
            self.assertEqual(panel.groupBox_filtro_4p.title(), 'ALTAS FRECUENCIAS')
            self.assertEqual(datos.def_cfg['filtro_senales']['value'], 0)
            self.assertTrue(panel.radioButton_filtro_OFF.isChecked())
            self.assertTrue(panel.radioButton_filtro_OFF_4p.isChecked())

            panel.radioButton_filtro_ON_4p.click()
            self.assertEqual(datos.def_cfg['filtro_senales']['value'], 1)
            self.assertTrue(panel.radioButton_filtro_ON.isChecked())
            panel.radioButton_filtro_OFF.click()
            self.assertEqual(datos.def_cfg['filtro_senales']['value'], 0)
            self.assertTrue(panel.radioButton_filtro_OFF_4p.isChecked())
            panel.close()

    def test_seleccion_y_restauracion_comparten_pestana(self):
        datos = crear_datos()
        datos.def_cfg['modelo']['value'] = 2

        def iniciar_visa(visa, sd, dv):
            visa.sd, visa.dv, visa._socket, visa._ssh = sd, dv, None, None

        with patch.object(VISA, '__init__', iniciar_visa), patch('MIOPATIA_BE.DB') as db:
            db.return_value.chequea_ultimos.return_value = (0, 0)
            panel = LogicPanel(datos)
            self.assertTrue(panel.radioButton_modelo_4p_configurable.isChecked())
            self.assertEqual(panel.tab_config.currentIndex(), 1)
            self.assertEqual(datos.def_cfg['modelo']['value'], 2)

            panel.n_puntos_4p.setText('25')
            panel.be.store_data()
            self.assertEqual(datos.def_cfg['n_puntos']['value'], 25)
            panel.f_inicial_4p.setText('100')
            panel.be.store_data()
            self.assertEqual(datos.def_cfg['f_inicial']['value'], 100)
            panel.f_final_4p.setText('500000')
            panel.be.store_data()
            self.assertEqual(datos.def_cfg['f_final']['value'], 500000)

            panel.radioButton_modelo_2p.click()
            self.assertEqual(datos.def_cfg['modelo']['value'], 0)
            panel.radioButton_modelo_4p_configurable.click()
            self.assertEqual(datos.def_cfg['modelo']['value'], 2)
            self.assertEqual(panel.tab_config.currentIndex(), 1)
            panel.radioButton_modelo_4p.click()
            self.assertEqual(datos.def_cfg['modelo']['value'], 1)
            panel.close()


if __name__ == '__main__':
    unittest.main()
