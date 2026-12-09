"""Mixin de autocalibración analítica (inversión matemática 4P) para VISA / Red Pitaya Gen 2.

Reemplaza la calibración GPIB legacy del Agilent 4294A por la inversión analítica
portada desde `tb_correlacion_ina_2adcs_configurable_to_fpga_v4.sv`.
"""

from __future__ import annotations

import numpy as np

from calibracion_analitica import (
    ARCHIVO_CALIBRACION_DEFECTO,
    ParametrosAFE,
    calcular_shunt_nominal,
    invertir_espectro_analitico,
    recalcular_derivadas_impedancia,
)
from panel_secciones import DEFECTO, SHUNT_FIJO, ciclos_reales, desempaquetar


# Dirección reservada en sys[2] para futura lectura de MODULOB (cuando el bitstream la exponga)
ADDR_MODULOB_BUF = 0x40230000


class CalibracionMixin(object):
    """Autocalibración por inversión matemática para el AFE 4P de Red Pitaya Gen 2."""

    def _estados_shunt_por_frecuencia(self, frecuencias: np.ndarray) -> np.ndarray:
        """Devuelve el vector de máscaras de 4 bits `estado_shunt` activo en cada muestra."""
        f = np.asarray(frecuencias, dtype=float)
        n = len(f)
        if n == 0:
            return np.array([], dtype=int)

        modo_shunt = int(self.sd.def_cfg.get("modo_shunt", {}).get("value", 0))
        if modo_shunt == 1:
            idx_combo = int(self.sd.def_cfg.get("shunt_fijo_idx", {}).get("value", 4))
            idx_combo = max(0, min(len(SHUNT_FIJO) - 1, idx_combo))
            return np.full(n, int(SHUNT_FIJO[idx_combo]), dtype=int)

        # Modo autoshunt: obtener las 5 máscaras por década desde panel_secciones (o fábrica)
        vectores = getattr(self, "vectores_secciones", None)
        if vectores and len(vectores) == 5:
            shunts_decada = [desempaquetar(v)[0] for v in vectores]
        else:
            shunts_decada = [s[0] for s in DEFECTO]

        decadas = np.searchsorted([100.0, 1000.0, 10000.0, 100000.0], f, side="left")
        decadas = np.clip(decadas, 0, 4)
        # En modelos 2 y 3 (4P configurable / plus) el pipeline desplaza 1 muestra en _compensar_decimales
        modelo = int(self.sd.def_cfg.get("modelo", {}).get("value", 0))
        if modelo in (2, 3) and n > 1:
            decadas = np.concatenate((decadas[1:], decadas[-1:]))
        return np.asarray(shunts_decada, dtype=int)[decadas]

    def leer_modulo_b_opcional(self, num_samples: int, decimation: int = 1, log=None) -> np.ndarray | None:
        """Intenta leer MODULOB desde `0x40230000` si el bitstream Gen 2 lo soporta.

        Si el bitstream actual no expone este buffer (o devuelve todos ceros), devuelve None
        de forma segura sin interrumpir la medida.
        """
        if not hasattr(self, "read_memory_direct_fast"):
            return None
        try:
            buff = self.read_memory_direct_fast(address=ADDR_MODULOB_BUF, num_samples=num_samples)
            raw_int = np.asarray(buff, dtype=np.int32)
            # MODULOB es un entero de 32 bits sin signo en FPGA
            arr = raw_int.view(np.uint32).astype(float)
            if decimation > 1:
                arr = arr[:-decimation:decimation]
            if arr.size == 0 or not np.any(arr > 0.0):
                print("[MODULOB] 0x40230000 sin datos (>0): se usara R_contact manual")
                if log is not None:
                    log("MODULOB (0x40230000) vacío -> usando R_contact manual")
                return None
            print(f"[MODULOB] 0x40230000 OK: {arr.size} muestras, primeros 3={arr[:3].tolist()}")
            return arr
        except Exception as exc:
            print(f"[MODULOB] Error leyendo 0x40230000: {exc}")
            return None

    def _procesar_modulo_b(
        self,
        buff_modb: np.ndarray | None,
        frecuencias: np.ndarray,
        estados_shunt: np.ndarray,
        params: ParametrosAFE,
    ) -> np.ndarray | None:
        """Convierte MODULOB crudo de FPGA a `mag_I_raw = MODULOB / (shunt * n_ciclos_acum)`."""
        if buff_modb is None:
            return None
        f = np.asarray(frecuencias, dtype=float)
        n = len(f)
        raw_b = np.asarray(buff_modb[:n], dtype=float)
        if len(raw_b) != n:
            return None

        vectores = getattr(self, "vectores_secciones", None)
        if vectores and len(vectores) == 5:
            secciones = [desempaquetar(v) for v in vectores]
        else:
            secciones = list(DEFECTO)

        decadas = np.clip(np.searchsorted([100.0, 1000.0, 10000.0, 100000.0], f, side="left"), 0, 4)
        n_ciclos_acum = np.empty(n, dtype=float)
        shunt_nom = np.empty(n, dtype=float)
        for i in range(n):
            _, reg_ciclos, anchura, _ = secciones[decadas[i]]
            # En Control_path: ciclos efectivos = (ciclos_reales - anchura), mínimo 1
            n_acum = max(1, ciclos_reales(reg_ciclos) - int(anchura))
            n_ciclos_acum[i] = float(n_acum)
            shunt_nom[i] = calcular_shunt_nominal(int(estados_shunt[i]), r_banco=params.r_banco)

        return raw_b / (shunt_nom * n_ciclos_acum)

    def _finalizar_medida_y_autocalibrar(
        self,
        my_array,
        my_array2,
        muestras: int,
        buff_modb: np.ndarray | None = None,
        log=None,
    ):
        """Comprime los puntos válidos, guarda datos crudos y aplica autocalibración + derivadas."""
        Z_sin_comprimir = self._procesar_modulo(my_array, muestras)
        PHASE_sin_comprimir = self._procesar_fase(my_array2, muestras)
        frec_base = np.asarray(self.frecuencias[:muestras], dtype=float)
        estados_base = self._estados_shunt_por_frecuencia(frec_base)

        params = getattr(self.sd, "calibracion_params", None) or ParametrosAFE.cargar_json()
        self.sd.calibracion_params = params
        mag_i_base = self._procesar_modulo_b(buff_modb, frec_base, estados_base, params)

        mascara_valida = Z_sin_comprimir != 0.0
        self.sd.freq = frec_base[mascara_valida]
        self.sd.Z_mod_raw = np.asarray(Z_sin_comprimir, dtype=float)[mascara_valida]
        self.sd.Z_fase_raw = np.asarray(PHASE_sin_comprimir, dtype=float)[mascara_valida]
        self.sd.estados_shunt_medida = estados_base[mascara_valida]
        self.sd.mag_i_raw = None if mag_i_base is None else mag_i_base[mascara_valida]
        self.sd.shunt_nominal_override = None
        self.sd.Z_mod_golden = None
        self.sd.Z_fase_golden = None

        # Sincronizar V_gen con la amplitud configurada en GUI para extracción Flash
        vosc = float(self.sd.def_cfg.get("vosc", {}).get("value", 0.5))
        params.v_gen_amp_v = vosc

        return self.aplicar_autocalibracion(params=params, log=log)

    def aplicar_autocalibracion(self, params: ParametrosAFE | None = None, log=None):
        """Aplica la inversión matemática sobre los datos crudos almacenados en `self.sd`.

        Si `params.activa` es False, restaura los valores crudos y recalcula las
        magnitudes derivadas (`R_data`, `X_data`, `Err_data`, `Eri_data`, etc.) con
        la fase correctamente interpretada en radianes.
        """
        if params is None:
            params = getattr(self.sd, "calibracion_params", None) or ParametrosAFE.cargar_json()
            self.sd.calibracion_params = params

        freq = np.asarray(getattr(self.sd, "freq", []), dtype=float)
        z_raw = np.asarray(getattr(self.sd, "Z_mod_raw", []), dtype=float)
        fase_raw = np.asarray(getattr(self.sd, "Z_fase_raw", []), dtype=float)

        if len(freq) == 0 or len(z_raw) != len(freq) or len(fase_raw) != len(freq):
            return None

        if params.activa:
            estados_sw = getattr(self.sd, "estados_shunt_medida", None)
            if estados_sw is None or len(estados_sw) != len(freq):
                estados_sw = self._estados_shunt_por_frecuencia(freq)
                self.sd.estados_shunt_medida = estados_sw

            mag_i_raw = getattr(self.sd, "mag_i_raw", None)
            if mag_i_raw is not None and len(mag_i_raw) != len(freq):
                mag_i_raw = None

            shunt_override = getattr(self.sd, "shunt_nominal_override", None)
            if shunt_override is not None and len(shunt_override) != len(freq):
                shunt_override = None

            res = invertir_espectro_analitico(
                freq_hz=freq,
                z_mod_raw=z_raw,
                z_fase_rad_raw=fase_raw,
                estados_shunt=estados_sw,
                params=params,
                shunt_nominal_override=shunt_override,
                mag_i_raw=mag_i_raw,
            )
            self.sd.ultimo_resultado_cal = res
            z_final = res.z_mod_inv
            fase_final = res.z_fase_rad_inv
            if log is not None:
                log(
                    f"Autocalibración analítica aplicada (R_contact={res.r_contact_usado/1e3:.2f} kΩ, "
                    f"origen={res.origen_r_contact})"
                )
        else:
            self.sd.ultimo_resultado_cal = None
            z_final = z_raw
            fase_final = fase_raw

        derivadas = recalcular_derivadas_impedancia(freq, z_final, fase_final, self.sd.Co)
        for clave, valor in derivadas.items():
            setattr(self.sd, clave, valor)
        return self.sd.ultimo_resultado_cal

    # Compatibilidad limpia para llamadas desde BACK_END
    def config_calibration(self):
        if getattr(self.sd, "calibracion_params", None) is None:
            self.sd.calibracion_params = ParametrosAFE.cargar_json()

    def load_calibration_json(self, ruta: str = ARCHIVO_CALIBRACION_DEFECTO) -> ParametrosAFE:
        params = ParametrosAFE.cargar_json(ruta)
        self.sd.calibracion_params = params
        return params

    def save_calibration_json(self, ruta: str = ARCHIVO_CALIBRACION_DEFECTO) -> None:
        params = getattr(self.sd, "calibracion_params", None) or ParametrosAFE()
        params.guardar_json(ruta)
