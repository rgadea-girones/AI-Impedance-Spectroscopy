"""Autocalibración por inversión matemática para AFE 4 puntas Kelvin (Red Pitaya Gen 2).

Porta a Python (NumPy vectorizado) el Método 1 (Inversión Analítica Pura) validado en
`tb_correlacion_ina_2adcs_configurable_to_fpga_v4.sv` del repositorio de simulación:
  - Compensación de la etapa de corriente (TIA AD844 + switches ADG4612 + ADC):
    resistencia ON real (R_sw_on), capacitancias parásitas (C_f, C_in_adc, C_leak, n_sw*C_sw)
    e impedancia de entrada del ADC (R_in_adc).
  - Compensación de la etapa de tensión (INA AD8421) frente a resistencias de contacto
    elevadas y dispersas (R_contact || C_p), con extracción Flash opcional en baja
    frecuencia (f < 80 Hz) cuando se dispone de la magnitud absoluta de corriente (MODULOB).
  - Compensación de retardo de tubería/latencia (delay_ns).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from typing import Iterable, Optional, Tuple

import numpy as np


ARCHIVO_CALIBRACION_DEFECTO = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "calibracion_analitica.json",
)

# Banco real de 4 resistencias shunt en AFE_ver05.kicad_sch y panel_secciones.py:
# bits 0..3 -> (100, 500, 1000, 2000) ohm
BANCO_SHUNT_HARDWARE: Tuple[float, float, float, float] = (100.0, 500.0, 1000.0, 2000.0)

# Banco usado en el testbench v4 del repositorio de simulación:
# bits 0..3 -> (2000, 1000, 500, 200) ohm
BANCO_SHUNT_SIMULACION_V4: Tuple[float, float, float, float] = (2000.0, 1000.0, 500.0, 200.0)


@dataclass
class ParametrosAFE:
    """Parámetros físicos del AFE 4P Kelvin y de la autocalibración analítica."""

    activa: bool = False

    # Etapa de tensión (INA AD8421)
    r_in_ina: float = 1.0e12      # Ohm (resistencia diferencial AD8421)
    r_bias_ina: float = 100.0e6   # Ohm (resistencias de retorno DC a masa)
    c_in_ina: float = 3.0e-12     # F (capacitancia de entrada AD8421)

    # Etapa de corriente (TIA AD844 Nodo TZ + ADG4612 + ADC Red Pitaya)
    r_in_adc: float = 1.0e6       # Ohm (resistencia de entrada ADC Red Pitaya)
    c_in_adc: float = 10.0e-12    # F (capacitancia de entrada ADC)
    c_f: float = 2.0e-12          # F (capacitancia en nodo TZ AD844)
    c_leak: float = 1.0e-12       # F (fuga capacitiva PCB/cable en shunt)
    r_sw_on: float = 4.5          # Ohm (R_ON típica del ADG4612)
    c_sw: float = 10.0e-12        # F (capacitancia parásita por switch activo ADG4612)
    r_in_tia_inv: float = 50.0    # Ohm (impedancia entrada pin inversor AD844)

    # Retardo sistemático de fase (1 ciclo a 125 MHz = 8 ns en v4)
    delay_ns: float = 8.0

    # Contacto electrodo-tejido
    c_p: float = 1.0e-12                  # F (capacitancia parásita estimada de contacto)
    r_contact_manual: float = 0.0         # Ohm (usado en modo manual o fallback sin MODULOB)
    usar_flash_r_contact: bool = True     # True: intenta extracción Flash < 80 Hz si hay MODULOB
    f_max_flash_hz: float = 80.0          # Hz (umbral de baja frecuencia para extracción Flash)
    k_adc_flash: float = 5.234e-10        # Factor escala correlador FPGA -> A (v4)
    v_gen_amp_v: float = 0.5              # V pico efectivo de excitación para Flash

    # Banco de resistencias shunt asociado a bits 0..3 de estado_shunt
    r_banco: Tuple[float, float, float, float] = field(default_factory=lambda: BANCO_SHUNT_HARDWARE)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["r_banco"] = list(self.r_banco)
        return d

    @classmethod
    def from_dict(cls, data: dict) -> "ParametrosAFE":
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        if "r_banco" in valid:
            banco = tuple(float(x) for x in valid["r_banco"])
            if len(banco) == 4:
                valid["r_banco"] = banco
            else:
                valid.pop("r_banco")
        return cls(**valid)

    def guardar_json(self, ruta: str = ARCHIVO_CALIBRACION_DEFECTO) -> None:
        with open(ruta, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=2)

    @classmethod
    def cargar_json(cls, ruta: str = ARCHIVO_CALIBRACION_DEFECTO) -> "ParametrosAFE":
        try:
            with open(ruta, "r", encoding="utf-8") as f:
                return cls.from_dict(json.load(f))
        except (OSError, ValueError, TypeError):
            return cls()


def normalizar_fase_deg(fase_deg: np.ndarray | float) -> np.ndarray | float:
    """Normaliza ángulos en grados al intervalo (-180, 180]."""
    arr = np.asarray(fase_deg, dtype=float)
    res = (arr + 180.0) % 360.0 - 180.0
    res = np.where(res <= -180.0, res + 360.0, res)
    if np.ndim(fase_deg) == 0:
        return float(res)
    return res


def calcular_shunt_nominal(
    estado_sw: int,
    r_banco: Tuple[float, float, float, float] = BANCO_SHUNT_HARDWARE,
) -> float:
    """Resistencia nominal en paralelo (ohm) de los bits activos en `estado_sw` (sin R_sw_on)."""
    g_tot = 0.0
    for bit, r_nom in enumerate(r_banco):
        if (int(estado_sw) >> bit) & 1:
            g_tot += 1.0 / float(r_nom)
    return (1.0 / g_tot) if g_tot > 0.0 else float(max(r_banco))


def calcular_shunt_real(
    estado_sw: int,
    r_banco: Tuple[float, float, float, float] = BANCO_SHUNT_HARDWARE,
    r_sw_on: float = 4.5,
    r_in_adc: float = 1.0e6,
) -> Tuple[float, int]:
    """Calcula (R_shunt_real, n_sw_on) incluyendo R_sw_on en serie con cada rama y R_in_adc en paralelo.

    Replica `calcular_shunt_real` de `tb_correlacion_ina_2adcs_configurable_to_fpga_v4.sv`.
    """
    g_tot = 1.0 / float(r_in_adc)
    n_sw_on = 0
    for bit, r_nom in enumerate(r_banco):
        if (int(estado_sw) >> bit) & 1:
            g_tot += 1.0 / (float(r_nom) + float(r_sw_on))
            n_sw_on += 1
    if n_sw_on == 0:
        return float(max(r_banco)), 0
    return 1.0 / g_tot, n_sw_on


def extraer_r_contact_flash(
    freq_hz: np.ndarray,
    z_mod_raw: np.ndarray,
    mag_i_raw: Optional[np.ndarray],
    params: ParametrosAFE,
) -> Optional[float]:
    """Extrae R_contact dinámica en baja frecuencia (f < f_max_flash_hz) desde mag_I_raw.

    Replica líneas 775-782 de `tb_correlacion_ina_2adcs_configurable_to_fpga_v4.sv`:
        i_shunt_amp_real = mag_I_raw * (k_adc_flash * freq)
        z_bucle_total    = v_gen_amp_v / i_shunt_amp_real
        r_contact_flash  = (z_bucle_total - modulo_4p_corr - r_in_tia_inv) / 2.0

    En el testbench v4, `r_contact_flash` se actualiza en cada frecuencia < 80 Hz;
    por tanto, al barrer en orden ascendente, el último punto válido < 80 Hz es el
    valor consolidado para el resto del barrido (y si se pasa punto a punto también
    se soporta el modo secuencial).
    """
    if mag_i_raw is None:
        return None
    f = np.asarray(freq_hz, dtype=float)
    z = np.asarray(z_mod_raw, dtype=float)
    mi = np.asarray(mag_i_raw, dtype=float)
    mask = (f > 0.0) & (f < params.f_max_flash_hz) & (mi > 0.0) & np.isfinite(z) & np.isfinite(mi)
    if not np.any(mask):
        return None
    idx = np.flatnonzero(mask)[-1]
    i_shunt_amp = mi[idx] * (params.k_adc_flash * f[idx])
    if i_shunt_amp <= 0.0:
        return None
    z_bucle = params.v_gen_amp_v / i_shunt_amp
    return max(0.0, (z_bucle - z[idx] - params.r_in_tia_inv) / 2.0)


@dataclass
class ResultadoCalibracionFlash:
    """Resultado de calibrar `k_adc_flash` usando una resistencia patrón conocida (p. ej. R11 = 1 kΩ)."""

    k_adc_flash: float
    n_puntos: int
    r_patron_ohm: float
    r_contact_residual_ohm: float


def calibrar_k_adc_flash(
    freq_hz: Iterable[float],
    z_mod_raw: Iterable[float],
    mag_i_raw: Optional[Iterable[float]],
    r_patron_ohm: float,
    params: ParametrosAFE,
) -> ResultadoCalibracionFlash:
    """Calcula `k_adc_flash` midiendo una resistencia patrón conocida (R_contact ≈ 0).

    En baja frecuencia (0 < f < params.f_max_flash_hz), la corriente esperada por el lazo es:
        I_esp = V_gen / (R_patron + R_in_tia_inv)
    y como I_shunt = mag_I_raw * k_adc_flash * f, se obtiene la mediana robusta:
        k_adc_flash = median(I_esp / (mag_I_raw * f))
    """
    if r_patron_ohm <= 0.0:
        raise ValueError("La resistencia patrón debe ser positiva (> 0 ohm)")
    if mag_i_raw is None:
        raise ValueError(
            "La medida actual no contiene MODULOB (0x40230000). "
            "Se necesita un bitstream con soporte de MODULOB para calibrar k_adc_flash."
        )

    f = np.asarray(freq_hz, dtype=float)
    z = np.asarray(z_mod_raw, dtype=float)
    mi = np.asarray(mag_i_raw, dtype=float)
    mask = (f > 0.0) & (f < params.f_max_flash_hz) & (mi > 0.0) & np.isfinite(z) & np.isfinite(mi)
    if not np.any(mask):
        raise ValueError(
            f"No hay puntos válidos por debajo de {params.f_max_flash_hz:.1f} Hz con MODULOB > 0."
        )

    z_bucle_esp = float(r_patron_ohm) + float(params.r_in_tia_inv)
    i_esp = float(params.v_gen_amp_v) / z_bucle_esp
    k_por_punto = i_esp / (mi[mask] * f[mask])
    k_calibrado = float(np.median(k_por_punto))

    params_tmp = ParametrosAFE.from_dict({**params.to_dict(), "k_adc_flash": k_calibrado})
    r_res = extraer_r_contact_flash(f, z, mi, params_tmp)
    return ResultadoCalibracionFlash(
        k_adc_flash=k_calibrado,
        n_puntos=int(np.sum(mask)),
        r_patron_ohm=float(r_patron_ohm),
        r_contact_residual_ohm=0.0 if r_res is None else float(r_res),
    )


def _r_contact_por_punto(
    freq_hz: np.ndarray,
    z_mod_raw: np.ndarray,
    mag_i_raw: Optional[np.ndarray],
    params: ParametrosAFE,
) -> Tuple[np.ndarray, float, str]:
    """Devuelve (vector R_contact por muestra, R_contact representativo, origen)."""
    n = len(freq_hz)
    if params.usar_flash_r_contact and mag_i_raw is not None:
        f = np.asarray(freq_hz, dtype=float)
        z = np.asarray(z_mod_raw, dtype=float)
        mi = np.asarray(mag_i_raw, dtype=float)
        r_vec = np.empty(n, dtype=float)
        r_actual = max(0.0, float(params.r_contact_manual))
        encontrado = False
        for i in range(n):
            if 0.0 < f[i] < params.f_max_flash_hz and mi[i] > 0.0 and np.isfinite(z[i]):
                i_shunt = mi[i] * (params.k_adc_flash * f[i])
                if i_shunt > 0.0:
                    r_actual = max(0.0, (params.v_gen_amp_v / i_shunt - z[i] - params.r_in_tia_inv) / 2.0)
                    encontrado = True
            r_vec[i] = r_actual
        if encontrado:
            return r_vec, float(r_actual), "flash"

    r_man = max(0.0, float(params.r_contact_manual))
    return np.full(n, r_man, dtype=float), r_man, "manual"


@dataclass
class ResultadoAutocalibracion:
    """Salida completa de la inversión analítica sobre un barrido de impedancia."""

    freq_hz: np.ndarray
    z_mod_inv: np.ndarray
    z_fase_rad_inv: np.ndarray
    z_fase_deg_inv: np.ndarray
    r_contact_usado: float
    origen_r_contact: str
    fv_mag: np.ndarray
    fi_mag: np.ndarray
    theta_ina_deg: np.ndarray
    theta_tia_deg: np.ndarray
    delay_comp_deg: np.ndarray


def invertir_espectro_analitico(
    freq_hz: Iterable[float],
    z_mod_raw: Iterable[float],
    z_fase_rad_raw: Iterable[float],
    estados_shunt: Iterable[int],
    params: ParametrosAFE,
    shunt_nominal_override: Optional[Iterable[float]] = None,
    mag_v_raw: Optional[Iterable[float]] = None,
    mag_i_raw: Optional[Iterable[float]] = None,
    c_p_por_punto: Optional[Iterable[float]] = None,
) -> ResultadoAutocalibracion:
    """Aplica la inversión analítica completa (Método 1 de v4) a un espectro 4P Kelvin.

    Args:
        freq_hz: Frecuencias del barrido en Hz.
        z_mod_raw: Módulo de impedancia medido en ohmios (ya escalado por shunt nominal).
        z_fase_rad_raw: Fase medida en **radianes**.
        estados_shunt: Máscara de 4 bits (`estado_shunt`) activa en cada punto de frecuencia.
        params: Parámetros físicos del AFE (`ParametrosAFE`).
        shunt_nominal_override: Opcional; si el escalado previo usó un shunt nominal distinto
            al paralelo exacto de `params.r_banco` (p. ej. redondeo en el testbench v4), se
            pasa aquí para replicar exactamente `k_shunt_corr = shunt_real / shunt_efectivo`.
        mag_v_raw: Opcional; magnitud cruda del canal V (`MODULOA / n_ciclos`) si se dispone.
        mag_i_raw: Opcional; magnitud cruda del canal I (`MODULOB / (shunt*n_ciclos)`) para
            extracción Flash automática de R_contact en baja frecuencia.
        c_p_por_punto: Opcional; capacitancia de contacto por punto (si None, usa `params.c_p`).
    """
    f = np.asarray(freq_hz, dtype=float)
    z_raw = np.asarray(z_mod_raw, dtype=float)
    fase_deg_raw = np.rad2deg(np.asarray(z_fase_rad_raw, dtype=float))
    sw_arr = np.asarray(estados_shunt, dtype=int)
    n = len(f)

    if not (len(z_raw) == n and len(fase_deg_raw) == n and len(sw_arr) == n):
        raise ValueError("freq_hz, z_mod_raw, z_fase_rad_raw y estados_shunt deben tener la misma longitud")

    if n == 0:
        vacio = np.array([], dtype=float)
        return ResultadoAutocalibracion(
            freq_hz=vacio,
            z_mod_inv=vacio,
            z_fase_rad_inv=vacio,
            z_fase_deg_inv=vacio,
            r_contact_usado=float(params.r_contact_manual),
            origen_r_contact="manual",
            fv_mag=vacio,
            fi_mag=vacio,
            theta_ina_deg=vacio,
            theta_tia_deg=vacio,
            delay_comp_deg=vacio,
        )

    mi_arr = None if mag_i_raw is None else np.asarray(mag_i_raw, dtype=float)
    mv_arr = None if mag_v_raw is None else np.asarray(mag_v_raw, dtype=float)

    r_contact_vec, r_contact_rep, origen_rc = _r_contact_por_punto(f, z_raw, mi_arr, params)
    cp_vec = (
        np.full(n, float(params.c_p), dtype=float)
        if c_p_por_punto is None
        else np.asarray(c_p_por_punto, dtype=float)
    )

    shunt_real_vec = np.empty(n, dtype=float)
    n_sw_on_vec = np.empty(n, dtype=float)
    shunt_nom_vec = np.empty(n, dtype=float)
    for i in range(n):
        sr, nsw = calcular_shunt_real(
            int(sw_arr[i]),
            r_banco=params.r_banco,
            r_sw_on=params.r_sw_on,
            r_in_adc=params.r_in_adc,
        )
        shunt_real_vec[i] = sr
        n_sw_on_vec[i] = float(nsw)
        shunt_nom_vec[i] = calcular_shunt_nominal(int(sw_arr[i]), r_banco=params.r_banco)

    if shunt_nominal_override is not None:
        shunt_nom_vec = np.asarray(shunt_nominal_override, dtype=float)

    w = 2.0 * np.pi * f

    # 1. Impedancia de contacto de sensado Zs = R_contact || C_p
    w_rc_s = w * r_contact_vec * cp_vec
    den_s = 1.0 + w_rc_s * w_rc_s
    zs = (r_contact_vec - 1j * w * (r_contact_vec ** 2) * cp_vec) / den_s

    # 2. Impedancia de entrada del INA AD8421: (R_in_ina || R_bias_ina) || C_in_ina
    r_ina_eff = (params.r_in_ina * params.r_bias_ina) / (params.r_in_ina + params.r_bias_ina)
    w_rc_ina = w * r_ina_eff * params.c_in_ina
    den_ina = 1.0 + w_rc_ina * w_rc_ina
    zin_ina = (r_ina_eff - 1j * w * (r_ina_eff ** 2) * params.c_in_ina) / den_ina

    # Factor de tensión Fv = 1 + Zs / Zin_ina
    fv = 1.0 + (zs / zin_ina)
    fv_mag = np.abs(fv)

    # 3. Factor de corriente Fi (TIA AD844 + ADG4612 + ADC)
    c_eff = params.c_f + params.c_in_adc + params.c_leak + (n_sw_on_vec * params.c_sw)
    fi = (1.0 + (shunt_real_vec / params.r_in_adc)) + 1j * (w * shunt_real_vec * c_eff)
    fi_mag = np.abs(fi)

    # 4. Compensación de módulo (exacta respecto a v4 líneas 898-904)
    k_shunt_corr = shunt_real_vec / shunt_nom_vec
    if mv_arr is not None and mi_arr is not None:
        mag_v_corr = mv_arr * fv_mag
        mag_i_corr = mi_arr * fi_mag
        z_mod_inv = np.where(
            mag_i_corr > 1e-15,
            (mag_v_corr / np.where(mag_i_corr > 1e-15, mag_i_corr, 1.0)) * k_shunt_corr,
            z_raw * k_shunt_corr,
        )
    else:
        z_mod_inv = z_raw * (fv_mag / fi_mag) * k_shunt_corr

    # 5. Compensación de fase (exacta respecto a v4 líneas 880-896)
    theta_tia_deg = np.rad2deg(np.arctan(w * shunt_real_vec * c_eff))
    theta_ina_deg = np.rad2deg(np.arctan(w * r_contact_vec * (params.c_in_ina + cp_vec)))
    delay_comp_deg = 360.0 * f * (params.delay_ns * 1e-9)

    z_fase_deg_inv = normalizar_fase_deg(
        fase_deg_raw + theta_ina_deg - theta_tia_deg + delay_comp_deg
    )
    z_fase_rad_inv = np.deg2rad(z_fase_deg_inv)

    return ResultadoAutocalibracion(
        freq_hz=f,
        z_mod_inv=z_mod_inv,
        z_fase_rad_inv=z_fase_rad_inv,
        z_fase_deg_inv=z_fase_deg_inv,
        r_contact_usado=r_contact_rep,
        origen_r_contact=origen_rc,
        fv_mag=fv_mag,
        fi_mag=fi_mag,
        theta_ina_deg=theta_ina_deg,
        theta_tia_deg=theta_tia_deg,
        delay_comp_deg=delay_comp_deg,
    )


def recalcular_derivadas_impedancia(
    freq_hz: np.ndarray,
    z_mod: np.ndarray,
    z_fase_rad: np.ndarray,
    co: float,
) -> dict:
    """Calcula R, X, Err, Eri, Er_mod y Er_fase a partir de (|Z|, fase en radianes).

    Corrige el bug histórico de multiplicar dos veces por pi/180 sobre `PHASE`.
    """
    f = np.asarray(freq_hz, dtype=float)
    z = np.asarray(z_mod, dtype=float)
    phi = np.asarray(z_fase_rad, dtype=float)

    r_data = z * np.cos(phi)
    x_data = z * np.sin(phi)
    z_complex = r_data + 1j * x_data

    # Evitar división por cero en puntos degenerados
    z_safe = np.where(np.abs(z_complex) > 0.0, z_complex, np.nan)
    admitance = 1.0 / z_safe
    g_data = np.real(admitance)
    w = 2.0 * np.pi * f
    cp_data = np.imag(admitance) / w
    err_data = cp_data / co
    eri_data = g_data / (co * w)
    e_data = err_data - 1j * eri_data

    return {
        "R_data": r_data,
        "X_data": x_data,
        "Z_mod_data": z,
        "Z_fase_data": phi,
        "Err_data": err_data,
        "Eri_data": eri_data,
        "Er_mod_data": np.abs(e_data),
        "Er_fase_data": np.angle(e_data),
    }
