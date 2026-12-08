"""Tests de la reconstrucción de posiciones de Morpho Blue."""

import os
from collections.abc import Iterator, Sequence
from fractions import Fraction
from typing import Any
from unittest.mock import Mock

import pytest
from hypothesis import given
from hypothesis import strategies as st

from vigia.indexer import carga, morpho
from vigia.indexer import morpho_posiciones as P
from vigia.indexer.mercados import WAD
from vigia.rpc import Llamada, Respuesta

URL = os.environ.get("DATABASE_URL", "")
con_bd = pytest.mark.skipif(not URL, reason="sin DATABASE_URL: no hay base de datos")

MERCADO = b"\xfa" * 32  # no existe en la realidad: los tests no tocan los mercados de verdad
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
    struct = "".join(f"{v:064x}" for v in (900, 901, 700, 701, 1_700_000_000, 0))
    irm = b"\x46" * 20
    sin_irm = b"\xfb" * 32
    pedidas: list[Llamada] = []

    def llamar(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        pedidas.extend(llamadas)
        return [
            {"result": "0x" + (f"{55:064x}" if p[0]["to"] == "0x" + irm.hex() else struct)}
            for _, p in llamadas
        ]

    estados = P.leer_estados(llamar, [MERCADO, sin_irm], 16)
    assert estados[MERCADO] == P.EstadoMercado(P.DeudaMercado(700, 701), 1_700_000_000, struct)
    params = {MERCADO: (irm, "0" * 320), sin_irm: (P.SIN_IRM, "0" * 320)}
    assert P.leer_tasas(llamar, params, estados, 16) == {MERCADO: 55, sin_irm: 0}
    assert all(p[1] == "0x10" for _, p in pedidas)
    assert len(pedidas) == 3  # al mercado sin IRM no se le pregunta la tasa
    assert pedidas[2][1][0]["data"] == P.TASA + "0" * 320 + struct


def test_contrato_que_no_responde_da_error() -> None:
    respuestas: list[Respuesta] = [{"result": "0x"}, {"error": {"code": 3}}]
    for respuesta in respuestas:
        with pytest.raises(RuntimeError, match="no respondió"):
            P.leer_estados(Mock(return_value=[respuesta]), [MERCADO], 1)


@pytest.fixture
def con() -> Iterator[carga.Conexion]:
    with carga.conectar(URL) as c, c.transaction(force_rollback=True):
        yield c


def insertar(con: carga.Conexion, nombre: str, bloque: int, **valores: Any) -> None:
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


def historia(con: carga.Conexion) -> None:
    insertar(con, "SupplyCollateral", 1, onBehalf=ANA, assets=1_000)
    insertar(con, "Borrow", 2, onBehalf=ANA, assets=700, shares=100)
    insertar(con, "AccrueInterest", 3, interest=10, feeShares=0)
    insertar(con, "Repay", 4, onBehalf=ANA, assets=213, shares=30)  # lo paga Luis, en su nombre
    insertar(con, "WithdrawCollateral", 5, onBehalf=ANA, assets=100)
    insertar(
        con, "Liquidate", 6, borrower=ANA, repaidAssets=142, repaidShares=20, seizedAssets=300,
        badDebtAssets=0, badDebtShares=0,
    )  # fmt: skip


@con_bd
def test_posicion_paso_a_paso(con: carga.Conexion) -> None:
    historia(con)
    esperado = {1: (0, 1_000), 2: (100, 1_000), 4: (70, 1_000), 5: (70, 900), 6: (50, 600)}
    for bloque, saldo in esperado.items():
        [p] = P.posiciones(con, bloque)
        assert (p.mercado, p.direccion) == (MERCADO, ANA)  # y no Luis, que solo paga
        assert (p.participaciones, p.garantia) == saldo
    assert P.deudas(con, 6)[MERCADO] == P.DeudaMercado(700 + 10 - 213 - 142, 50)


@con_bd
def test_deuda_incobrable_cierra_la_posicion(con: carga.Conexion) -> None:
    historia(con)
    insertar(
        con, "Liquidate", 7, borrower=ANA, repaidAssets=200, repaidShares=30, seizedAssets=600,
        badDebtAssets=155, badDebtShares=20,
    )  # fmt: skip
    assert P.posiciones(con, 7) == []
    assert P.deudas(con, 7)[MERCADO] == P.DeudaMercado(0, 0)


@con_bd
def test_el_redondeo_no_deja_el_mercado_en_negativo(con: carga.Conexion) -> None:
    """Ana debe 700 y al devolverlo el redondeo le cobra 701: el contrato deja 0, no -1."""
    insertar(con, "Borrow", 1, onBehalf=ANA, assets=700, shares=100)
    insertar(con, "Repay", 2, onBehalf=ANA, assets=701, shares=100)
    insertar(con, "Borrow", 3, onBehalf=ANA, assets=50, shares=7)
    assert P.deudas(con, 2)[MERCADO].activos == 0
    assert P.deudas(con, 3)[MERCADO].activos == 50


@con_bd
def test_saldo_negativo_da_error(con: carga.Conexion) -> None:
    insertar(con, "Repay", 1, onBehalf=ANA, assets=1, shares=1)
    with pytest.raises(ValueError, match="faltan eventos"):
        P.posiciones(con, 1)
