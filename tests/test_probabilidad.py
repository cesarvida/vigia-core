"""La probabilidad de tocar HF = 1: la tabla del plan (sección 9.3), los casos límite y lo que tiene
que cumplirse con cualquier número. Y las dos formas de medir lo lejos que está: distancia y z."""

import time

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vigia.risk import salud
from vigia.risk.probabilidad import distancia, p_liq, z

INF = float("inf")
NAN = float("nan")

# Posiciones con un riesgo que no es ni 0 ni 1, donde una propiedad tiene algo que comprobar: con
# rangos más anchos se cumple sola en casi todos los ejemplos. Los extremos van en sus propios tests
HF = st.floats(0.99, 1.3)
SIGMA = st.floats(0.02, 0.2)
HORAS = st.floats(6, 24 * 7)
RUIDO = 1e-12
"""Lo que se perdona al comparar: el redondeo puede mover la última cifra."""

SIGMAS = (0.02, 0.04, 0.06)
TABLA = {  # HF: % a 24 h y % a 72 h, con cada sigma
    1.02: ((32.5, 62.7, 74.9), (57.3, 78.3, 85.7)),
    1.05: ((1.5, 22.8, 42.6), (16.3, 49.3, 65.4)),
    1.10: ((0.0, 1.8, 11.8), (0.6, 17.7, 37.6)),
    1.15: ((0.0, 0.1, 2.1), (0.0, 4.7, 19.1)),
    1.20: ((0.0, 0.0, 0.3), (0.0, 0.9, 8.7)),
    1.30: ((0.0, 0.0, 0.0), (0.0, 0.0, 1.3)),
}


@pytest.mark.parametrize(("sigma_d", "esperada"), [(0.06, 0.426), (0.02, 0.015)])
def test_el_mismo_hf_con_mas_volatilidad_tiene_mucho_mas_riesgo(
    sigma_d: float, esperada: float
) -> None:
    assert p_liq(1.05, sigma_d, 24) == pytest.approx(esperada, abs=0.0005)


def test_da_las_36_celdas_de_la_tabla_del_plan() -> None:
    """De una sola llamada: un eje para el HF, otro para las horas y otro para la volatilidad."""
    hf = np.array(list(TABLA)).reshape(-1, 1, 1)
    horas = np.array([24, 72]).reshape(-1, 1)
    calculada = p_liq(hf, np.array(SIGMAS), horas)
    assert calculada.shape == (6, 2, 3)
    # La tabla va redondeada a un decimal: como mucho, media décima de diferencia
    np.testing.assert_allclose(100 * calculada, np.array(list(TABLA.values())), rtol=0, atol=0.0501)


def test_las_horas_que_no_son_dias_enteros_tambien_cuentan() -> None:
    """Redondear a días daría un 0 % a 12 horas, un riesgo que nadie avisaría."""
    assert p_liq(1.05, 0.06, 12) == pytest.approx(0.25629, abs=1e-5)


def test_una_columna_da_lo_mismo_que_fila_a_fila() -> None:
    hf, sigma = np.array([1.02, 1.1, 1.5]), np.array([0.06, 0.03, 0.08])
    una_a_una = [float(p_liq(h, s, 72)) for h, s in zip(hf, sigma, strict=True)]
    np.testing.assert_allclose(p_liq(hf, sigma, 72), una_a_una, rtol=1e-12)


@pytest.mark.filterwarnings("error")
@pytest.mark.parametrize(
    ("hf", "sigma_d", "horas", "esperada"),
    [
        (0.9, 0.06, 24, 1),  # ya es liquidable: la fórmula daría 1,82
        (0.0, 0.06, 24, 1),  # deuda sin garantía
        (1.0, 0.06, 24, 1),
        (1.0, 0.0, 24, 1),  # en la barrera, aunque nada se mueva
        (0.9, NAN, 24, 1),  # lo es sea cual sea la volatilidad
        (1.05, 0.0, 24, 0),  # si el precio no se mueve, no llega
        (1.0005, 0.0, 24, 0),  # por poco que falte
        (1.05, 0.06, 0, 0),
        (1.05, -0.0, 24, 0),  # un cero con signo sigue siendo cero
        (1.05, 0.06, -0.0, 0),
        (1.05, 1e-320, 24, 0),  # tan poca volatilidad que la división se desborda
        (INF, 0.06, 24, 0),  # sin deuda no hay liquidación
        (INF, 0.0, 24, 0),
        (salud.SIN_DEUDA / salud.WAD, 0.06, 24, 0),  # así sale de ``salud``
    ],
)
def test_los_casos_limite_dan_0_o_1_sin_avisos(
    hf: float, sigma_d: float, horas: float, esperada: float
) -> None:
    assert p_liq(hf, sigma_d, horas) == esperada


@pytest.mark.filterwarnings("error")
def test_los_casos_limite_no_estropean_las_demas_filas() -> None:
    p = p_liq(np.array([0.9, 1.05, INF, 1.05]), np.array([0.06, 0.06, 0.06, 0.0]), 24)
    np.testing.assert_allclose(p, [1, 0.426, 0, 0], atol=0.0005)


@pytest.mark.filterwarnings("error")
def test_si_falta_un_dato_no_se_inventa_la_probabilidad() -> None:
    """Un 0 diría «sin riesgo» de una posición de la que no se sabe nada."""
    assert np.isnan(p_liq(np.array([NAN, 1.05]), np.array([0.06, NAN]), 24)).all()
    assert np.isnan(p_liq(1.05, -0.06, 24))  # una volatilidad negativa es un error de quien llama


def test_el_redondeo_no_la_deja_por_encima_de_1() -> None:
    """Pegada a la barrera, la suma de los dos términos da 1,0000000000000002."""
    assert p_liq(1.0000000000000002, 1.756997490148558, 24) == 1


@pytest.mark.filterwarnings("error")
def test_un_millon_de_posiciones_en_menos_de_un_segundo() -> None:
    azar = np.random.default_rng(1)
    hf, sigma = azar.uniform(0.9, 3, 1_000_000), azar.uniform(0, 0.2, 1_000_000)
    inicio = time.perf_counter()
    p = p_liq(hf, sigma, 24)
    assert time.perf_counter() - inicio < 1
    assert p.shape == hf.shape and ((p >= 0) & (p <= 1)).all()


@settings(max_examples=1000)
@given(hf=st.tuples(HF, HF).map(sorted), sigma=SIGMA, horas=HORAS)
def test_con_mas_hf_nunca_hay_mas_riesgo(hf: list[float], sigma: float, horas: float) -> None:
    menor, mayor = p_liq(hf, sigma, horas)
    assert mayor <= menor + RUIDO


@settings(max_examples=1000)
@given(hf=HF, sigma=st.tuples(SIGMA, SIGMA).map(sorted), horas=st.tuples(HORAS, HORAS).map(sorted))
def test_con_mas_volatilidad_o_mas_horas_nunca_hay_menos_riesgo(
    hf: float, sigma: list[float], horas: list[float]
) -> None:
    poca, mucha = p_liq(hf, sigma, horas[0])
    assert mucha >= poca - RUIDO
    pronto, tarde = p_liq(hf, sigma[0], horas)
    assert tarde >= pronto - RUIDO


@settings(max_examples=1000)
@given(hf=HF, sigma=SIGMA, horas=HORAS)
def test_el_doble_de_volatilidad_es_como_cuatro_veces_mas_tiempo(
    hf: float, sigma: float, horas: float
) -> None:
    """Solo importa sigma·√tiempo: lo que se demuestra en papel, con números."""
    assert p_liq(hf, 2 * sigma, horas / 4) == pytest.approx(
        float(p_liq(hf, sigma, horas)), abs=RUIDO
    )


@settings(max_examples=1000)
@given(hf=st.floats(1.01, 1.3), sigma=SIGMA, horas=HORAS)
def test_es_la_suma_de_tocar_la_barrera_en_cada_instante(
    hf: float, sigma: float, horas: float
) -> None:
    """La misma probabilidad por otro camino, para cualquier número y no solo los de la tabla.

    Se suma, instante a instante, la probabilidad de tocar la barrera por primera vez justo
    entonces. Las otras propiedades dicen cómo cambia el riesgo; esta, cuánto vale.
    """
    dias = np.geomspace(1e-6, 1, 5000) * horas / 24
    barrera, deriva = -np.log(hf), -(sigma**2) / 2
    densidad = (
        -barrera
        / (sigma * np.sqrt(2 * np.pi * dias**3))
        * np.exp(-((barrera - deriva * dias) ** 2) / (2 * sigma**2 * dias))
    )
    assert p_liq(hf, sigma, horas) == pytest.approx(np.trapezoid(densidad, dias), abs=1e-5)


def test_un_plazo_negativo_avisa_y_no_da_una_cifra() -> None:
    for medida in (p_liq, z):
        with pytest.warns(RuntimeWarning):
            assert np.isnan(medida(1.05, 0.06, -24))


def test_la_distancia_es_la_de_la_tabla_del_plan() -> None:
    """Sección 9.2: la caída del precio que lleva a la liquidación, en %."""
    hf = np.array([1.02, 1.05, 1.10, 1.15, 1.20, 1.30, 1.50])
    esperada = [1.96, 4.76, 9.09, 13.04, 16.67, 23.08, 33.33]
    np.testing.assert_allclose(100 * distancia(hf), esperada, rtol=0, atol=0.005)


@given(hf=st.floats(0.5, 5))
def test_si_el_precio_cae_la_distancia_el_hf_queda_en_1(hf: float) -> None:
    """Con el HF de verdad, el de ``salud``. Si ya está por debajo de 1, el precio sube."""
    lltv, garantia = 86 * salud.WAD // 100, 10**24
    precio = salud.ESCALA_ORACULO_MORPHO
    deuda = int(garantia * 0.86 / hf)
    despues = int(precio * (1 - float(distancia(hf))))
    assert salud.morpho(garantia, deuda, despues, lltv) / salud.WAD == pytest.approx(1, abs=1e-9)


@pytest.mark.filterwarnings("error")
def test_la_distancia_en_los_casos_limite() -> None:
    hf = np.array([0.0, 1.0, INF, NAN])
    np.testing.assert_array_equal(distancia(hf), [-INF, 0, 1, NAN])


def test_z_cuenta_los_movimientos_normales_que_faltan() -> None:
    """ln 1,05 = 0,04879: con un 6 % diario, 0,81 movimientos; en 4 días, la mitad."""
    assert z(1.05, 0.06, 24) == pytest.approx(0.8132, abs=5e-5)
    assert z(1.05, 0.06, 96) == pytest.approx(0.4066, abs=5e-5)
    assert z(0.9, 0.06, 24) == pytest.approx(-1.756, abs=5e-4)  # ya la ha pasado


@pytest.mark.filterwarnings("error")
@pytest.mark.parametrize(
    ("hf", "sigma_d", "esperada"),
    [
        (1.0, 0.06, 0),
        (1.0, 0.0, 0),  # ya está en la barrera, aunque nada se mueva
        (0.0, 0.06, -INF),
        (0.9, 0.0, -INF),
        (1.05, 0.0, INF),
        (1.05, -0.0, INF),
        (INF, 0.06, INF),
        (INF, NAN, INF),  # sin deuda, da igual la volatilidad
        (NAN, 0.06, NAN),
        (1.05, NAN, NAN),
    ],
)
def test_z_en_los_casos_limite(hf: float, sigma_d: float, esperada: float) -> None:
    np.testing.assert_array_equal(z(hf, sigma_d, 24), esperada)
