"""Tests de la reconstrucción de posiciones de Morpho Blue."""

from fractions import Fraction
from typing import Any

import pytest
from ayudas import nodo_falso, palabra, siempre
from hypothesis import given
from hypothesis import strategies as st

from vigia import progreso
from vigia.bd import Conexion
from vigia.indexer import morpho
from vigia.indexer import morpho_posiciones as P
from vigia.indexer.mercados import WAD
from vigia.rpc import Llamada

MERCADO = b"\xfa" * 32
ANA = b"\xa1" * 20
LUIS = b"\xb2" * 20


def test_deuda_del_ejemplo() -> None:
    """Ana tiene 100 de 1.000 participaciones: cuando la deuda sube de 7.000 a 7.100, ella paga 10.

    Van multiplicadas por 10^6, como en Morpho, para que las virtuales casi no se noten.
    """
    deuda = P.DeudaMercado(7_000 * 10**6, 1_000 * 10**12)
    assert deuda.de(100 * 10**12) == 700 * 10**6
    assert deuda.con_interes(100 * 10**6).de(100 * 10**12) == 710 * 10**6


def test_la_deuda_se_redondea_hacia_arriba() -> None:
    assert P.DeudaMercado(0, 0).de(1) == 1
    assert P.DeudaMercado(0, 0).de(0) == 0


@given(st.integers(0, 2**128 - 1), st.integers(1, 2**128 - 1), st.integers(0, 2**128 - 1))
def test_redondeo_exacto(activos: int, total: int, participaciones: int) -> None:
    """Nunca cobra de menos, y como mucho una unidad de más."""
    exacta = Fraction(participaciones * (activos + 1), total + 10**6)
    assert 0 <= P.DeudaMercado(activos, total).de(participaciones) - exacta < 1


def test_interes_compuesto() -> None:
    """Un 100 % anual durante un año: 1 + 1/2 + 1/6 = 166,67 % (e - 1 sería 171,83 %)."""
    anual = WAD // 31_536_000
    assert P.interes_pendiente(10**6, anual, 31_536_000) == 1_666_666
    assert P.interes_pendiente(10**6, anual, 0) == 0
    assert P.interes_pendiente(10**6, 0, 31_536_000) == 0


def test_lee_estados_y_tasas() -> None:
    struct = "".join(map(palabra, (900, 901, 700, 701, 1_700_000_000, 0)))
    irm = b"\x46" * 20
    sin_irm = b"\xfb" * 32
    tasas_pedidas: list[str] = []

    def contratos(contrato: str, datos: str) -> str:
        if contrato == "0x" + irm.hex():
            tasas_pedidas.append(datos)
            return "0x" + palabra(55)
        return "0x" + struct

    pedidas: list[Llamada] = []
    llamar = nodo_falso(contratos, pedidas)
    estados = P.leer_estados(llamar, [MERCADO, sin_irm], 16)
    assert estados[MERCADO] == P.EstadoMercado(P.DeudaMercado(700, 701), 1_700_000_000, struct)
    params = {MERCADO: (irm, "0" * 320), sin_irm: (P.SIN_IRM, "0" * 320)}
    assert P.leer_tasas(llamar, params, estados, 16) == {MERCADO: 55, sin_irm: 0}
    assert len(pedidas) == 2  # una llamada para los estados y otra para las tasas
    assert all(p[1] == "0x10" for _, p in pedidas)
    # Al mercado sin IRM no se le pregunta la tasa.
    assert tasas_pedidas == [P.TASA + "0" * 320 + struct]


def test_oraculo_y_lltv() -> None:
    struct = "".join(palabra(x) for x in (1, 2, "0c" * 20, 4, 86 * WAD // 100))
    assert P.oraculo_y_lltv(struct) == ("0x" + "0c" * 20, 86 * WAD // 100)


def test_lee_posiciones_y_precios() -> None:
    oraculo = "0x" + "0c" * 20

    roto = "0x" + "0d" * 20

    def contratos(contrato: str, datos: str) -> str | None:
        if contrato == roto:
            return None  # el oráculo falla
        if contrato == oraculo:
            assert datos == P.PRECIO
            return "0x" + palabra(10**36)
        assert datos == P.POSICION + MERCADO.hex() + palabra(LUIS.hex())
        # Participaciones de depósito y de deuda, y garantía.
        return "0x" + "".join(map(palabra, (7, 30, 50)))

    llamar = nodo_falso(contratos)
    assert P.leer_posiciones(llamar, [(MERCADO, LUIS)], 5) == [(30, 50)]
    otro = b"\xfb" * 32
    precios = P.leer_precios(llamar, {MERCADO: oraculo, otro: roto}, 5)
    assert precios == {MERCADO: 10**36, otro: None}


def test_contrato_que_no_responde_da_error() -> None:
    for respuesta in (None, "0x", "0x" + palabra(1)):
        with pytest.raises(RuntimeError, match="no respondió"):
            P.leer_estados(nodo_falso(siempre(respuesta)), [MERCADO], 1)


def insertar(con: Conexion, nombre: str, bloque: int, **valores: Any) -> None:
    """Mete en events_raw un evento inventado del mercado de prueba."""
    comunes: dict[str, Any] = {"id": MERCADO, "caller": LUIS, "receiver": LUIS, "prevBorrowRate": 0}
    valores = comunes | valores
    topics: list[bytes | None] = []
    data = b""
    for p in morpho.ABI[nombre].parametros:
        v = valores[p.nombre]
        palabra = v.to_bytes(32, "big") if isinstance(v, int) else v.rjust(32, b"\x00")
        if p.indexed:
            topics.append(palabra)
        else:
            data += palabra
    topics += [None] * (3 - len(topics))
    con.execute(
        "INSERT INTO events_raw (block, ts, log_index, tx_hash, address, topic0, topic1, topic2,"
        " topic3, data) VALUES (%s, now(), 0, %s, %s, %s, %s, %s, %s, %s)",
        (
            bloque,
            b"\xee" * 28 + bloque.to_bytes(4, "big"),
            bytes.fromhex(morpho.DIRECCION[2:]),
            bytes.fromhex(morpho.ABI[nombre].topic0[2:]),
            *topics,
            data,
        ),
    )


def historia(con: Conexion) -> None:
    insertar(con, "SupplyCollateral", 1, onBehalf=ANA, assets=1_000)
    insertar(con, "Borrow", 2, onBehalf=ANA, assets=700, shares=100)
    insertar(con, "AccrueInterest", 3, interest=10, feeShares=0)
    insertar(con, "Repay", 4, onBehalf=ANA, assets=213, shares=30)  # lo paga Luis, en su nombre
    insertar(con, "WithdrawCollateral", 5, onBehalf=ANA, assets=100)
    insertar(
        con, "Liquidate", 6, borrower=ANA, repaidAssets=142, repaidShares=20, seizedAssets=300,
        badDebtAssets=0, badDebtShares=0,
    )  # fmt: skip


def test_posicion_paso_a_paso(con: Conexion) -> None:
    historia(con)
    esperado = {1: (0, 1_000), 2: (100, 1_000), 4: (70, 1_000), 5: (70, 900), 6: (50, 600)}
    for bloque, saldo in esperado.items():
        [p] = P.posiciones(con, bloque)
        assert (p.mercado, p.direccion) == (MERCADO, ANA)  # y no Luis, que solo paga
        assert (p.participaciones, p.garantia) == saldo
    assert P.deudas(con, 6)[MERCADO] == P.DeudaMercado(700 + 10 - 213 - 142, 50)


def test_deuda_incobrable_cierra_la_posicion(con: Conexion) -> None:
    historia(con)
    insertar(
        con, "Liquidate", 7, borrower=ANA, repaidAssets=200, repaidShares=30, seizedAssets=600,
        badDebtAssets=155, badDebtShares=20,
    )  # fmt: skip
    assert P.posiciones(con, 7) == []
    assert P.deudas(con, 7)[MERCADO] == P.DeudaMercado(0, 0)


def test_el_redondeo_no_deja_el_mercado_en_negativo(con: Conexion) -> None:
    """Ana debe 700 y al devolverlo el redondeo le cobra 701: el contrato deja 0, no -1."""
    insertar(con, "Borrow", 1, onBehalf=ANA, assets=700, shares=100)
    insertar(con, "Repay", 2, onBehalf=ANA, assets=701, shares=100)
    insertar(con, "Borrow", 3, onBehalf=ANA, assets=50, shares=7)
    assert P.deudas(con, 2)[MERCADO].activos == 0
    assert P.deudas(con, 3)[MERCADO].activos == 50


def test_saldo_negativo_da_error(con: Conexion) -> None:
    insertar(con, "Repay", 1, onBehalf=ANA, assets=1, shares=1)
    with pytest.raises(ValueError, match="faltan eventos"):
        P.posiciones(con, 1)


# -------------------------------------------------------------------- tablas de estado e historia


def todo(con: Conexion, bloque: int) -> tuple[set[P.Posicion], dict[bytes, P.DeudaMercado]]:
    return set(P.posiciones(con, bloque)), P.deudas(con, bloque)


def historia_larga(con: Conexion) -> None:
    """Con un redondeo que deja el total en -1 (bloque 8) y una posición que se cierra (9)."""
    historia(con)
    insertar(con, "Borrow", 7, onBehalf=LUIS, assets=100, shares=14)
    insertar(con, "Repay", 8, onBehalf=ANA, assets=456, shares=50)  # debía 355 y Luis 100
    insertar(con, "WithdrawCollateral", 9, onBehalf=ANA, assets=600)
    insertar(con, "AccrueInterest", 10, interest=3, feeShares=0)
    insertar(con, "Repay", 11, onBehalf=LUIS, assets=4, shares=14)  # total: 3 - 4 → 0, no -1
    insertar(con, "Borrow", 12, onBehalf=LUIS, assets=20, shares=2)


@pytest.mark.parametrize("estado", range(13))
def test_con_estado_o_sin_el_sale_lo_mismo(con: Conexion, estado: int) -> None:
    historia_larga(con)
    esperado = [todo(con, b) for b in range(14)]  # sumando todos los eventos
    P.avanzar(con, estado // 2)  # en dos veces, para probar que se acumula
    P.avanzar(con, estado)
    assert progreso.leer(con, P.ESTADO) == estado
    assert [todo(con, b) for b in range(14)] == esperado


def test_el_estado_parte_del_total_ya_corregido(con: Conexion) -> None:
    """Si el redondeo deja el total en 0, lo que venga después se suma a 0 y no a -1."""
    historia_larga(con)
    P.avanzar(con, 11)
    assert P.deudas(con, 11)[MERCADO] == P.DeudaMercado(0, 0)
    assert P.deudas(con, 12)[MERCADO] == P.DeudaMercado(20, 2)


def test_el_estado_solo_guarda_posiciones_abiertas_y_no_retrocede(con: Conexion) -> None:
    historia_larga(con)
    P.avanzar(con, 12)
    assert con.execute("SELECT address FROM morpho.position_state").fetchall() == [(LUIS,)]
    P.avanzar(con, 5)
    assert progreso.leer(con, P.ESTADO) == 12
    P.reiniciar(con)
    assert progreso.leer(con, P.ESTADO) == progreso.SIN_EMPEZAR
    assert con.execute("SELECT 1 FROM morpho.market_state").fetchall() == []


def test_si_faltan_eventos_el_estado_no_avanza(con: Conexion) -> None:
    insertar(con, "SupplyCollateral", 1, onBehalf=ANA, assets=10)
    P.avanzar(con, 1)
    insertar(con, "Repay", 2, onBehalf=ANA, assets=1, shares=1)
    with pytest.raises(ValueError, match="faltan eventos"):
        P.avanzar(con, 2)
    assert progreso.leer(con, P.ESTADO) == 1


@pytest.mark.parametrize("cortes", [[12], [0, 4, 8, 11, 12], list(range(14)), []])
def test_historia_en_una_sola_lectura(con: Conexion, cortes: list[int]) -> None:
    historia_larga(con)
    vistos = []
    for corte, saldos, totales in P.historia(con, cortes):
        posiciones, deudas = todo(con, corte)
        assert {P.Posicion(m, d, p, g) for (m, d), (p, g) in saldos.items()} == posiciones
        assert totales == deudas
        vistos.append(corte)
    assert vistos == cortes


def test_historia_con_los_cortes_desordenados_da_error(con: Conexion) -> None:
    with pytest.raises(ValueError, match="en orden"):
        next(P.historia(con, [5, 3]))
