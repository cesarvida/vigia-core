"""La prueba de estrés de Morpho: la tabla del plan (sección 9.5), los límites y los redondeos."""

import pytest

from vigia.risk import estres, salud
from vigia.risk.salud import ESCALA_ORACULO_MORPHO, WAD

CBBTC = 10**8
USDC = 10**6
LLTV = 86 * WAD // 100
PRECIO = 100_000 * USDC * ESCALA_ORACULO_MORPHO // CBBTC
POSICION = (CBBTC, 80_000 * USDC)
"""La del plan: 1 cbBTC a 100.000 $ y 80.000 USDC de deuda."""


@pytest.mark.parametrize(
    ("cambio", "hf", "liquidable", "incobrable"),
    [
        (0, 1.075, False, 0),
        (-500, 1.02125, False, 0),
        (-1000, 0.9675, True, 0),  # liquidable, pero la garantía aún cubre la deuda
        (-2000, 0.860, True, 3_360),
        (-3000, 0.7525, True, 12_940),
        (-4000, 0.645, True, 22_520),
    ],
)
def test_da_la_tabla_del_plan(cambio: int, hf: float, liquidable: bool, incobrable: int) -> None:
    precio = estres.precio_tras(PRECIO, cambio)
    assert salud.morpho(*POSICION, precio, LLTV) / WAD == pytest.approx(hf, abs=1e-9)
    assert estres.deuda_en_riesgo([POSICION], precio, LLTV) == (POSICION[1] if liquidable else 0)
    assert estres.deuda_incobrable([POSICION], precio, LLTV) / USDC == pytest.approx(
        incobrable, abs=0.5
    )


def test_el_incobrable_es_exacto_a_la_unidad() -> None:
    """LIF = 1/0,958. Con la garantía en 80.000 USDC se pagan 80.000 · 0,958 = 76.640."""
    precio = estres.precio_tras(PRECIO, -2000)
    # El LIF en WAD va redondeado a la baja, así que lo pagado sube una unidad mínima
    assert estres.incobrable(*POSICION, precio, LLTV) == 3_360 * USDC - 1


def test_un_mercado_suma_cada_posicion_por_su_cuenta() -> None:
    """A -20 %: una sana, una liquidable y cubierta, y una que deja 3.360 USDC sin pagar.

    A la sana le sobra garantía, pero no paga lo que falta en otra.
    """
    sana, cubierta = (CBBTC, 10_000 * USDC), (CBBTC, 70_000 * USDC)
    mercado, precio = [sana, cubierta, POSICION], estres.precio_tras(PRECIO, -2000)
    assert estres.deuda_en_riesgo(mercado, precio, LLTV) == 150_000 * USDC
    assert estres.deuda_incobrable(mercado, precio, LLTV) == 3_360 * USDC - 1
    # Dos posiciones iguales son dos pérdidas
    assert estres.deuda_en_riesgo([POSICION] * 2, precio, LLTV) == 160_000 * USDC
    assert estres.deuda_incobrable([POSICION] * 2, precio, LLTV) == 2 * (3_360 * USDC - 1)
    assert (
        estres.deuda_en_riesgo([], precio, LLTV) == estres.deuda_incobrable([], precio, LLTV) == 0
    )


def test_justo_en_1_no_es_liquidable_y_con_una_unidad_mas_de_deuda_si() -> None:
    limite = 86_000 * USDC
    assert estres.deuda_en_riesgo([(CBBTC, limite)], PRECIO, LLTV) == 0
    assert estres.deuda_en_riesgo([(CBBTC, limite + 1)], PRECIO, LLTV) == limite + 1


def test_el_limite_se_decide_con_enteros_y_los_redondeos_del_contrato() -> None:
    k = 10**20 + 1  # en coma flotante, este HF = 1 saldría por debajo
    assert not estres.es_liquidable(100 * k, 86 * k, ESCALA_ORACULO_MORPHO, LLTV)
    # 3 a 1/2 valen 1 (no 1,5), y el 86 % de 1 es 0: no se puede deber ni una unidad
    assert estres.es_liquidable(3, 1, ESCALA_ORACULO_MORPHO // 2, LLTV)


def test_si_la_garantia_no_vale_nada_se_pierde_toda_la_deuda() -> None:
    """El caso RSS (sección 4.6 del plan). Sin deuda no hay nada que perder."""
    precio = estres.precio_tras(PRECIO, -10_000)
    assert precio == 0
    assert estres.incobrable(*POSICION, precio, LLTV) == POSICION[1]
    assert estres.incobrable(0, 5, PRECIO, LLTV) == 5
    assert estres.incobrable(CBBTC, 0, precio, LLTV) == 0


def test_los_dos_redondeos_van_hacia_arriba() -> None:
    """3 de garantía a 1/2 valen 2 (no 1,5) y se pagan 2/1,15 = 1,7 → 2. De 10, faltan 8."""
    lltv = WAD // 2  # LIF, el máximo: 1,15
    assert estres.incobrable(3, 10, ESCALA_ORACULO_MORPHO // 2, lltv) == 8
    # Primero uno y luego el otro: 1,1 → 2, y 2/1,15 → 2. De una vez, 1,1/1,15 → 1 y faltarían 9
    assert estres.incobrable(11, 10, ESCALA_ORACULO_MORPHO // 10, lltv) == 8


def test_el_cambio_de_precio() -> None:
    assert estres.precio_tras(1_000, -2_500) == 750
    assert estres.precio_tras(1_000, 500) == 1_050
    assert estres.precio_tras(3, -5_000) == 1  # hacia abajo: el lado prudente
    assert estres.precio_tras(10**36 + 5, -5_000) == 5 * 10**35 + 2  # sin perder cifras
    with pytest.raises(ValueError, match="100 %"):
        estres.precio_tras(1_000, -10_001)
