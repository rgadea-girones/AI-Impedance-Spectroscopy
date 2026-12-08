import csv
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtWidgets import QApplication

from MIOPATIA_data import DATA
from MIOPATIA_visa import VISA
from calibracion_analitica import (
    BANCO_SHUNT_HARDWARE,
    BANCO_SHUNT_SIMULACION_V4,
    ParametrosAFE,
    calcular_shunt_nominal,
    calcular_shunt_real,
    extraer_r_contact_flash,
    invertir_espectro_analitico,
    normalizar_fase_deg,
    recalcular_derivadas_impedancia,
)
from panel_calibracion import CalibracionPanel


CSV_SYMPHONY_V4 = os.path.normpath(
    os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "..",
        "..",
        "concepto_correlacion_sympony_altas_frecuencias2_dispersiones",
        "sim",
        "resultados",
        "20261022_061553_v4_150K_con_autoshunt_symphony_k_extremos",
        "datos_simulacion_150K_con_autoshunt_symphony_k_extremos.csv",
    )
)


def crear_datos():
    with patch.object(DATA, "config_write"):
        return DATA()


class CalibracionAnaliticaCoreTests(unittest.TestCase):
    def test_shunt_nominal_y_real_hardware(self):
        # bits 0..3 = 100, 500, 1k, 2k
        self.assertAlmostEqual(calcular_shunt_nominal(0b1000, BANCO_SHUNT_HARDWARE), 2000.0)
        self.assertAlmostEqual(calcular_shunt_nominal(0b1100, BANCO_SHUNT_HARDWARE), 2000.0 / 3.0)
        self.assertAlmostEqual(calcular_shunt_nominal(0b0110, BANCO_SHUNT_HARDWARE), 1000.0 / 3.0)

        r_real, n_sw = calcular_shunt_real(0b0110, BANCO_SHUNT_HARDWARE, r_sw_on=4.5, r_in_adc=1.0e6)
        esperado = 1.0 / (1.0 / 1.0e6 + 1.0 / 504.5 + 1.0 / 1004.5)
        self.assertEqual(n_sw, 2)
        self.assertAlmostEqual(r_real, esperado, places=9)

    def test_recalcular_derivadas_corrige_radianes(self):
        freq = np.array([1000.0, 10000.0])
        z_mod = np.array([1000.0, 1000.0])
        fase_rad = np.deg2rad(np.array([-45.0, -60.0]))
        out = recalcular_derivadas_impedancia(freq, z_mod, fase_rad, co=1e-12)
        np.testing.assert_allclose(out["R_data"], [1000.0 * np.cos(-np.pi / 4), 500.0], rtol=1e-12)
        np.testing.assert_allclose(out["X_data"], [1000.0 * np.sin(-np.pi / 4), -500.0 * np.sqrt(3)], rtol=1e-12)

    def test_normalizar_fase(self):
        self.assertAlmostEqual(normalizar_fase_deg(185.0), -175.0)
        self.assertAlmostEqual(normalizar_fase_deg(-185.0), 175.0)
        self.assertAlmostEqual(normalizar_fase_deg(-180.0), 180.0)

    def test_json_roundtrip(self):
        params = ParametrosAFE(
            activa=True,
            r_contact_manual=125000.0,
            c_p=1.25e-12,
            delay_ns=12.0,
            usar_flash_r_contact=False,
        )
        with tempfile.TemporaryDirectory() as tmp:
            ruta = os.path.join(tmp, "perfil_test.json")
            params.guardar_json(ruta)
            cargado = ParametrosAFE.cargar_json(ruta)
        self.assertEqual(cargado, params)

    def test_validacion_cruzada_contra_symphony_v4(self):
        if not os.path.isfile(CSV_SYMPHONY_V4):
            self.skipTest(f"CSV de referencia v4 no encontrado: {CSV_SYMPHONY_V4}")

        filas_s0, filas_s1 = [], []
        with open(CSV_SYMPHONY_V4, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if int(row["medida"]) != 0:
                    continue
                if int(row["sujeto"]) == 0:
                    filas_s0.append(row)
                elif int(row["sujeto"]) == 1:
                    filas_s1.append(row)

        self.assertEqual(len(filas_s0), len(filas_s1))
        self.assertGreater(len(filas_s0), 30)

        freq = np.array([float(r["frecuencia"]) for r in filas_s0])
        z0 = np.array([float(r["modulo"]) for r in filas_s0])
        fase0_deg = np.array([float(r["fase"]) for r in filas_s0])
        mv0 = np.array([float(r["modulo_a"]) for r in filas_s0])
        mi0 = np.array([float(r["modulo_b"]) for r in filas_s0])

        z1_sv = np.array([float(r["modulo"]) for r in filas_s1])
        fase1_sv_deg = np.array([float(r["fase"]) for r in filas_s1])

        # Asignación exacta de switches y shunt nominal del testbench v4 (tb_..._v4.sv:588-613)
        estados_sw = np.where(freq < 10000.0, 0b0001, np.where(freq < 100000.0, 0b0011, 0b0110))
        shunt_eff = np.where(freq < 10000.0, 2000.0, np.where(freq < 100000.0, 667.67, 333.33))

        # En tb_..._v4.sv, cp_base_medida = 1.0 pF + random(0..0.5 pF) (~1.03 pF en medida=0)
        params_v4 = ParametrosAFE(
            activa=True,
            r_in_ina=1.0e12,
            r_bias_ina=100.0e6,
            c_in_ina=3.0e-12,
            r_in_adc=1.0e6,
            c_in_adc=10.0e-12,
            c_f=2.0e-12,
            c_leak=1.0e-12,
            r_sw_on=4.5,
            c_sw=10.0e-12,
            r_in_tia_inv=50.0,
            delay_ns=8.0,
            c_p=1.03e-12,
            usar_flash_r_contact=True,
            r_banco=BANCO_SHUNT_SIMULACION_V4,
        )

        r_flash = extraer_r_contact_flash(freq, z0, mi0, params_v4)
        self.assertIsNotNone(r_flash)
        self.assertGreater(r_flash, 100000.0)
        self.assertLess(r_flash, 220000.0)

        res = invertir_espectro_analitico(
            freq_hz=freq,
            z_mod_raw=z0,
            z_fase_rad_raw=np.deg2rad(fase0_deg),
            estados_shunt=estados_sw,
            params=params_v4,
            shunt_nominal_override=shunt_eff,
            mag_v_raw=mv0,
            mag_i_raw=mi0,
        )

        self.assertEqual(res.origen_r_contact, "flash")
        # Tolerancia mínima solo por la micro-deriva sinusoidal de presión (6% en cp_val)
        err_rel_mag = np.max(np.abs(res.z_mod_inv - z1_sv) / np.maximum(z1_sv, 1.0))
        err_abs_fase = np.max(np.abs(res.z_fase_deg_inv - fase1_sv_deg))
        self.assertLess(err_rel_mag, 0.005, f"Error relativo max en modulo: {err_rel_mag:.4%}")
        self.assertLess(err_abs_fase, 0.15, f"Error absoluto max en fase: {err_abs_fase:.3f} deg")


class CalibracionIntegracionYUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.sd = crear_datos()
        self.sd.def_cfg["modelo"]["value"] = 3
        self.sd.def_cfg["modo_shunt"]["value"] = 0
        self.visa = VISA.__new__(VISA)
        self.visa._socket = None
        self.visa._ssh = None
        self.visa.sd = self.sd
        self.visa.shunt_4p = [100, 333.3, 666.7, 2000, 2000, 2000]
        self.visa.numero_decimales = [1, 4, 5, 6, 8, 9]
        self.visa.vectores_secciones = None

    def test_panel_activa_desactiva_sin_perder_crudos(self):
        freq = np.geomspace(100.0, 1.0e6, 20)
        z_raw = np.full_like(freq, 2000.0)
        fase_raw = np.deg2rad(np.full_like(freq, -30.0))

        self.sd.freq = freq
        self.sd.Z_mod_raw = z_raw.copy()
        self.sd.Z_fase_raw = fase_raw.copy()
        self.sd.Z_mod_data = z_raw.copy()
        self.sd.Z_fase_data = fase_raw.copy()
        self.sd.estados_shunt_medida = self.visa._estados_shunt_por_frecuencia(freq)
        self.sd.calibracion_params = ParametrosAFE(activa=False, r_contact_manual=100000.0)

        panel = CalibracionPanel(self.sd, visa=self.visa, backend=None)
        self.assertFalse(panel.chk_activa.isChecked())

        # Activar autocalibración -> a 1 MHz con R_contact = 100 kOhm debe corregir |Z| y fase
        panel.chk_activa.setChecked(True)
        self.assertTrue(self.sd.calibracion_params.activa)
        self.assertIsNotNone(self.sd.ultimo_resultado_cal)
        self.assertNotAlmostEqual(float(self.sd.Z_mod_data[-1]), 2000.0, places=1)
        self.assertNotAlmostEqual(float(self.sd.Z_fase_data[-1]), float(fase_raw[-1]), places=2)
        # Los datos crudos permanecen intactos
        np.testing.assert_allclose(self.sd.Z_mod_raw, z_raw)
        np.testing.assert_allclose(self.sd.Z_fase_raw, fase_raw)

        # Desactivar -> restaura exactamente los datos crudos y R/X coherentes en radianes
        panel.chk_activa.setChecked(False)
        np.testing.assert_allclose(self.sd.Z_mod_data, z_raw)
        np.testing.assert_allclose(self.sd.Z_fase_data, fase_raw)
        np.testing.assert_allclose(self.sd.R_data, z_raw * np.cos(fase_raw))
        np.testing.assert_allclose(self.sd.X_data, z_raw * np.sin(fase_raw))


if __name__ == "__main__":
    unittest.main()
