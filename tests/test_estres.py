"""La prueba de estrés de Morpho: la tabla del plan (sección 9.5), los límites y los redondeos.

Después, carteras **sintéticas**: inventadas, con un resultado que se sabe de antemano. Dicen si el
motor calcula bien, no lo que pasará en un mercado. Y, al final, lo que tiene que cumplirse siempre.
"""

from fractions import Fraction

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vigia.indexer.mercados import lif_wad
from vigia.indexer.morpho_posiciones import DeudaMercado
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


# ----------------------------------------------------------------------- Carteras sintéticas

SINTETICA = [  # cuántas, garantía y deuda de cada una
    (40, CBBTC, 0),  # no debe nada
    (30, CBBTC, 10_000 * USDC),  # aguanta hasta un -88 %
    (20, CBBTC, 68_800 * USDC),  # con un -20 %, justo en HF = 1
    (10, CBBTC, 68_800 * USDC + 1),  # y esta, una unidad por encima
    (5, CBBTC, 76_641 * USDC),  # con un -20 %, le falta 1 USDC
    (2, 10 * CBBTC, 900_000 * USDC),  # ya se puede liquidar hoy, y aún cubre la deuda
]


@pytest.mark.parametrize(
    ("cambio", "en_riesgo", "incobrable"),
    [
        # Hoy: las 2 grandes. Con 1 M$ de garantía se pagan hasta 958.000
        (0, 1_800_000 * USDC, 0),
        # -10 %: las mismas. Las de 76.641 aguantan hasta 77.400. Las grandes pagan 862.200
        (-1_000, 1_800_000 * USDC, 2 * (37_800 * USDC - 1)),
        # -20 %: entran 10 de 68.800 y las 5 de 76.641. Las grandes pagan 766.400
        (
            -2_000,
            (1_800_000 + 688_000 + 383_205) * USDC + 10,
            5 * (1 * USDC - 1) + 2 * (133_600 * USDC - 1),
        ),
        # -30 %: también las otras 20. Por cada cbBTC se pagan 67.060
        (
            -3_000,
            (1_800_000 + 3 * 688_000 + 383_205) * USDC + 10,
            20 * (1_740 * USDC - 1)
            + 10 * (1_740 * USDC)
            + 5 * (9_581 * USDC - 1)
            + 2 * (229_400 * USDC - 1),
        ),
        # -100 %: se pierde todo
        (-10_000, 4_547_205 * USDC + 10, 4_547_205 * USDC + 10),
    ],
)
def test_una_cartera_inventada_da_lo_calculado_a_mano(
    cambio: int, en_riesgo: int, incobrable: int
) -> None:
    """107 posiciones y 4,5 M$ de deuda.

    El LIF redondeado quita una unidad a cada pérdida, salvo si la garantía no vale nada.
    """
    cartera = [(garantia, deuda) for n, garantia, deuda in SINTETICA for _ in range(n)]
    precio = estres.precio_tras(PRECIO, cambio)
    assert estres.deuda_en_riesgo(cartera, precio, LLTV) == en_riesgo
    assert estres.deuda_incobrable(cartera, precio, LLTV) == incobrable


LLTVS = st.sampled_from([385, 625, 770, 860, 915, 945, 965, 980])
"""En tantos por mil: los LLTV que admite Morpho, sin el 0."""
CAIDAS = st.integers(0, 10_000)
"""En puntos básicos."""


@settings(max_examples=1000)
@given(
    lltv=LLTVS,
    caida=CAIDAS,
    posiciones=st.lists(st.tuples(st.integers(1, 10**6), CAIDAS), max_size=20),
)
def test_una_cartera_hecha_al_reves_da_lo_que_se_eligio(
    lltv: int, caida: int, posiciones: list[tuple[int, int]]
) -> None:
    """Se elige con qué caída llega cada posición a HF = 1, y de ahí sale su deuda.

    Así se sabe cuáles se pueden liquidar sin calcular ningún HF. La pérdida se calcula aparte, con
    fracciones.
    """
    cartera, en_riesgo, incobrable = [], 0, 0
    premio = min(Fraction(115, 100), 1 / (Fraction(3 * lltv, 10_000) + Fraction(7, 10)))
    for tamano, aguanta in posiciones:
        garantia = tamano * 10**7  # a precio 1, todas las cuentas salen exactas
        deuda = tamano * (10_000 - aguanta) * lltv
        cartera.append((garantia, deuda))
        if caida > aguanta:
            en_riesgo += deuda
            pagado = tamano * 1_000 * (10_000 - caida) / premio
            # Hacia arriba. El LIF de 1,15 es exacto; los demás van redondeados a la baja, y eso
            # sube lo pagado un pelo: de un entero justo pasa al siguiente
            entero = -(-pagado // 1) if lltv == 385 or not pagado else pagado // 1 + 1
            incobrable += max(0, deuda - entero)
    precio = estres.precio_tras(ESCALA_ORACULO_MORPHO, -caida)
    assert estres.deuda_en_riesgo(cartera, precio, lltv * WAD // 1_000) == en_riesgo
    assert estres.deuda_incobrable(cartera, precio, lltv * WAD // 1_000) == incobrable


# --------------------------------------------------------- Lo que se cumple con cualquier número

MERCADOS = st.tuples(
    st.lists(st.tuples(st.integers(0, 10**12), st.integers(0, 10**12)), max_size=20),
    st.integers(ESCALA_ORACULO_MORPHO // 10, 10 * ESCALA_ORACULO_MORPHO),
    LLTVS.map(lambda milesimas: milesimas * WAD // 1_000),
)
"""Posiciones, precio y LLTV."""

type Mercado = tuple[list[tuple[int, int]], int, int]


@settings(max_examples=1000)
@given(mercado=MERCADOS, caidas=st.tuples(CAIDAS, CAIDAS).map(sorted))
def test_con_mas_caida_nunca_hay_menos_riesgo_ni_menos_perdida(
    mercado: Mercado, caidas: list[int]
) -> None:
    posiciones, precio, lltv = mercado
    poca, mucha = (estres.precio_tras(precio, -caida) for caida in caidas)
    for medida in (estres.deuda_en_riesgo, estres.deuda_incobrable):
        assert medida(posiciones, mucha, lltv) >= medida(posiciones, poca, lltv)


@settings(max_examples=1000)
@given(mercado=MERCADOS)
def test_no_se_pierde_mas_de_lo_que_esta_en_riesgo_ni_de_lo_que_se_debe(mercado: Mercado) -> None:
    en_riesgo, incobrable = estres.deuda_en_riesgo(*mercado), estres.deuda_incobrable(*mercado)
    assert 0 <= incobrable <= en_riesgo <= sum(deuda for _, deuda in mercado[0])


@settings(max_examples=1000)
@given(mercado=MERCADOS, corte=st.integers(0, 20))
def test_partir_el_mercado_en_dos_no_cambia_la_suma(mercado: Mercado, corte: int) -> None:
    posiciones, precio, lltv = mercado
    for medida in (estres.deuda_en_riesgo, estres.deuda_incobrable):
        partes = (posiciones[corte:], posiciones[:corte])
        assert medida(posiciones, precio, lltv) == sum(medida(p, precio, lltv) for p in partes)


@settings(max_examples=1000)
@given(
    garantia=st.integers(1, 10**20),
    hf=st.integers(1, 1_500),
    lltv=LLTVS.map(lambda milesimas: milesimas * WAD // 1_000),
)
def test_solo_se_pierde_si_el_hf_baja_de_lltv_por_lif(garantia: int, hf: int, lltv: int) -> None:
    """Entre 1 y LLTV · LIF (0,898 con un 86 %) se puede liquidar y la garantía lo cubre todo."""
    deuda = garantia * lltv * 1_000 // (hf * WAD) + 1
    hf_real = salud.morpho(garantia, deuda, ESCALA_ORACULO_MORPHO, lltv)
    umbral = lltv * lif_wad(lltv) // WAD
    assert umbral < WAD
    perdida = estres.incobrable(garantia, deuda, ESCALA_ORACULO_MORPHO, lltv)
    if perdida:
        assert hf_real <= umbral
    elif deuda > 10**6:  # con importes de unas pocas unidades mandan los redondeos
        assert hf_real >= umbral * (1 - 1e-5)


def _liquidar(garantia: int, participaciones: int, precio: int, lltv: int, m: DeudaMercado) -> int:
    """Lo que ``Morpho.liquidate`` apunta como incobrable si se lleva toda la garantía.

    Copia del contrato, que cuenta en participaciones. 0 si lo rechaza: la posición está sana, o
    pagaría más de lo que se debe.
    """
    if salud.morpho(garantia, m.de(participaciones), precio, lltv) >= WAD:
        return 0
    valor = -(-garantia * precio // ESCALA_ORACULO_MORPHO)
    activos = -(-valor * WAD // lif_wad(lltv))
    pagadas = -(-activos * (m.participaciones + 10**6) // (m.activos + 1))
    if pagadas > participaciones:
        return 0
    queda = DeudaMercado(max(0, m.activos - m.de(pagadas)), m.participaciones - pagadas)
    return min(queda.activos, queda.de(participaciones - pagadas))


@settings(max_examples=2000)
@given(
    activos=st.integers(10**6, 10**15),
    interes=st.integers(1_000, 1_500),
    parte=st.integers(1, 10**6),
    garantia=st.integers(1, 10**20),
    cubre=st.integers(0, 1_500),
    lltv=LLTVS.map(lambda milesimas: milesimas * WAD // 1_000),
)
def test_es_lo_que_apuntaria_el_contrato_o_una_unidad_mas(
    activos: int, interes: int, parte: int, garantia: int, cubre: int, lltv: int
) -> None:
    """``interes`` y ``cubre`` (la garantía frente a la deuda), en tantos por mil."""
    mercado = DeudaMercado(activos, activos * 10**6 * 1_000 // interes)
    participaciones = max(1, mercado.participaciones * parte // 10**6)
    deuda = mercado.de(participaciones)
    precio = deuda * cubre * ESCALA_ORACULO_MORPHO // (1_000 * garantia)
    contrato = _liquidar(garantia, participaciones, precio, lltv, mercado)
    assert estres.incobrable(garantia, deuda, precio, lltv) - contrato in (0, 1)
