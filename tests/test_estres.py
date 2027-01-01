"""La prueba de estrés. Primero, Morpho: la tabla del plan (sección 9.5), los límites y redondeos.

Después, carteras **sintéticas**: inventadas, con un resultado que se sabe de antemano. Dicen si el
motor calcula bien, no lo que pasará en un mercado. Y lo que tiene que cumplirse siempre. Al final,
una caída por activo y las cuentas de Aave.
"""

from collections.abc import Mapping, Sequence
from fractions import Fraction

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vigia.indexer.aave_posiciones import RAY, V3_5, Posicion, Reglas
from vigia.indexer.mercados import lif_wad
from vigia.indexer.morpho_posiciones import DeudaMercado
from vigia.risk import estres, fotos, salud
from vigia.risk.salud import ESCALA_ORACULO_MORPHO, WAD, SaldoAave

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


# ------------------------------------------------------------------------ Una caída por activo


def test_si_la_garantia_y_la_deuda_caen_lo_mismo_el_precio_no_cambia() -> None:
    """El de Morpho es el de una frente a la otra: 20 WETH por cbBTC."""
    precio = 20 * 10**18 * ESCALA_ORACULO_MORPHO // CBBTC
    assert estres.precio_relativo(precio, -2_000, -2_000) == precio
    assert estres.precio_relativo(precio, -2_000, 0) == estres.precio_tras(precio, -2_000)
    assert estres.precio_relativo(precio, 0, 2_500) == precio * 4 // 5  # lo que se debe sube
    assert estres.precio_relativo(precio, -1_000, -4_000) == precio * 3 // 2
    assert estres.precio_relativo(10, -5_000, 5_000) == 3  # 10 · 0,5 / 1,5, hacia abajo
    assert estres.precio_relativo(5, -5_000, -5_000) == 5  # redondeando dos veces daría 4
    with pytest.raises(ValueError, match="100 %"):
        estres.precio_relativo(precio, 0, -10_000)


WETH, WSTETH, LBTC, DOLAR, SYRUP = (bytes([i]) * 20 for i in range(1, 6))
PRECIOS = {
    WETH: 2_100 * 10**8, WSTETH: 2_020 * 10**8, LBTC: 100_000 * 10**8, DOLAR: 10**8, SYRUP: 10**8,
}  # fmt: skip
REGLAS = Reglas(
    liquidacion={
        WETH: (8_400, 10_500), WSTETH: (7_900, 10_600), LBTC: (7_300, 10_850),
        DOLAR: (7_800, 10_500), SYRUP: (0, 0),
    },
    decimales={WETH: 18, WSTETH: 18, LBTC: 8, DOLAR: 6, SYRUP: 6},
    emodes={8: (9_500, 10_100, frozenset({WSTETH})), 11: (9_200, 10_400, frozenset({SYRUP}))},
)  # fmt: skip
"""Como las de Base el 1-ene-2027. SYRUP solo es garantía dentro de su e-Mode."""


def cuenta(
    cambios: Mapping[bytes, int], *saldos: tuple[bytes, int, int], emode: int = 0, usa: bool = True
) -> Sequence[SaldoAave]:
    """Saldos (activo, depositado, deuda) tras el salto de precios, como los calcula una foto."""
    posiciones = [Posicion(a, b"", dep, deuda, usa, emode) for a, dep, deuda in saldos]
    indices = dict.fromkeys(PRECIOS, (RAY, RAY))
    return fotos.saldos_aave(
        posiciones, indices, estres.precios_tras(PRECIOS, cambios), REGLAS, V3_5
    )


@pytest.mark.parametrize(
    ("cambios", "hf", "incobrable"),
    [
        ({}, 1.014576, None),
        ({WETH: -1_000}, 0.961121, 0),  # se recuperan 1.800 + 2.000
        ({LBTC: -1_000}, 0.966573, 0),
        ({WETH: -5_000}, 0.747303, 300),  # 1.000 + 2.000
        ({WETH: -5_000, LBTC: -5_000}, 0.507288, 1_300),  # 1.000 + 1.000
        ({DOLAR: 2_500}, 0.811661, 125),  # sube lo que se debe: 4.125 frente a 4.000
    ],
)
def test_en_aave_cada_garantia_se_vende_con_su_premio(
    cambios: Mapping[bytes, int], hf: float, incobrable: int | None
) -> None:
    """2.100 $ de WETH y 2.170 de LBTC: con premios del 5 y del 8,5 %, 2.000 cada una.

    Se deben 3.300 $. ``None``: la cuenta está sana.
    """
    saldos = cuenta(cambios, (WETH, 10**18, 0), (LBTC, 2_170_000, 0), (DOLAR, 0, 3_300 * USDC))
    debe = 3_300 * estres.precios_tras(PRECIOS, cambios)[DOLAR]
    assert salud.aave(saldos) / WAD == pytest.approx(hf, abs=1e-6)
    assert estres.deuda_en_riesgo_aave([saldos]) == (0 if incobrable is None else debe)
    assert estres.deuda_incobrable_aave([saldos]) == (incobrable or 0) * 10**8


def test_con_garantia_y_deuda_parecidas_importa_la_una_frente_a_la_otra() -> None:
    """10 wstETH (20.200 $) contra 19.000 $ en WETH, en e-Mode: premio del 1 %, HF 1,01."""
    saldos = ((WSTETH, 10 * 10**18, 0), (WETH, 0, 19 * 10**18 * 10 // 21))
    juntos = cuenta({WSTETH: -3_000, WETH: -3_000}, *saldos, emode=8)
    assert salud.aave(juntos) / WAD == pytest.approx(1.01, abs=1e-9)
    assert estres.deuda_en_riesgo_aave([juntos]) == 0
    sola = cuenta({WSTETH: -1_000}, *saldos, emode=8)
    assert estres.incobrable_aave(sola) == 1_000 * 10**8  # se recuperan 18.000
    # Fuera del e-Mode, el premio es del 6 %: 18.180 / 1,06 = 17.150,94
    fuera = cuenta({WSTETH: -1_000}, *saldos)
    assert estres.incobrable_aave(fuera) / 10**8 == pytest.approx(1_849.06, abs=0.01)


def test_solo_cuenta_lo_que_sirve_de_garantia() -> None:
    """SYRUP vale en su e-Mode (1.040 $ / 1,04 = 1.000). Lo no activado no se puede quitar."""
    saldos = ((SYRUP, 1_040 * USDC, 0), (DOLAR, 0, 1_010 * USDC))
    assert estres.incobrable_aave(cuenta({}, *saldos, emode=11)) == 10 * 10**8
    assert estres.incobrable_aave(cuenta({}, *saldos)) == 1_010 * 10**8
    assert estres.incobrable_aave(cuenta({}, *saldos, emode=11, usa=False)) == 1_010 * 10**8


def test_el_mismo_activo_puede_ser_garantia_y_deuda() -> None:
    """10 WETH de garantía; se deben 1 WETH y 12.000 $. A mitad de precio: 13.050 - 10.000."""
    saldos = cuenta({WETH: -5_000}, (WETH, 10**19, 10**18), (DOLAR, 0, 12_000 * USDC))
    assert estres.deuda_en_riesgo_aave([saldos]) == 13_050 * 10**8
    assert estres.deuda_incobrable_aave([saldos]) == 3_050 * 10**8


def test_lo_que_sobra_en_una_cuenta_no_paga_lo_que_falta_en_otra() -> None:
    rica = cuenta({}, (WETH, 10**21, 0), (DOLAR, 0, USDC))
    rota = cuenta({}, (WETH, 10**18, 0), (DOLAR, 0, 2_100 * USDC))
    sin_deuda = cuenta({}, (WETH, 10**18, 0))
    cuentas = [rica, rota, sin_deuda, rota]
    assert estres.deuda_en_riesgo_aave(cuentas) == 2 * 2_100 * 10**8
    assert estres.deuda_incobrable_aave(cuentas) == 2 * 100 * 10**8


def test_en_aave_justo_en_1_tampoco_es_liquidable() -> None:
    """100 $ con un umbral del 80 %: se pueden deber 80."""
    garantia = SaldoAave(100, 0, True, 10**8, 0, 8_000, 10_500)
    al_limite, pasada = (SaldoAave(0, d, False, 10**8, 0, 0) for d in (80, 81))
    assert estres.deuda_en_riesgo_aave([[garantia, al_limite]]) == 0
    assert estres.deuda_en_riesgo_aave([[garantia, pasada]]) == 81 * 10**8


def test_sin_el_premio_no_se_inventa_la_perdida() -> None:
    """Un 0 sin avisar diría que no se recupera nada, o que se recupera todo."""
    garantia = SaldoAave(100, 0, True, 10**8, 0, 8_000)
    deuda = SaldoAave(0, 200, True, 10**8, 0, 0)
    with pytest.raises(ValueError, match="premio"):
        estres.incobrable_aave([garantia, deuda])


REALES = [  # umbral y premio: los activos de Base y sus e-Modes, el 1-ene-2027
    (8_400, 10_500), (7_900, 10_750), (7_900, 10_600), (7_700, 10_750), (8_400, 10_600),
    (10, 10_750), (7_300, 10_850), (6_500, 11_000), (9_300, 10_200), (9_500, 10_100),
    (8_500, 10_400), (9_500, 10_200),
]  # fmt: skip


@settings(max_examples=1000)
@given(
    garantias=st.lists(st.tuples(st.sampled_from(REALES), st.integers(1, 10**12)), max_size=6),
    falta=st.integers(-(10**15), 10**15),
    trozos=st.integers(1, 3),
)
def test_una_cuenta_hecha_al_reves_pierde_lo_que_se_eligio(
    garantias: list[tuple[tuple[int, int], int]], falta: int, trozos: int
) -> None:
    """Se elige cuánto se recupera de cada garantía y cuánto falta, y de ahí sale lo demás."""
    saldos = [SaldoAave(k * premio, 0, True, 10**8, 8, lt, premio) for (lt, premio), k in garantias]
    deuda = max(0, sum(k for _, k in garantias) * 10_000 + falta)
    partes = [deuda // trozos] * (trozos - 1)
    for parte in (*partes, deuda - sum(partes)):  # da igual en cuántos activos se deba
        saldos.append(SaldoAave(0, parte, False, 10**8, 8, 8_000, 10_500))
    assert estres.incobrable_aave(saldos) == max(0, falta)
    if falta > 0:
        assert estres.deuda_en_riesgo_aave([saldos]) == deuda
