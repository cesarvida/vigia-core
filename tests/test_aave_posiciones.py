"""Tests de la reconstrucción de posiciones de Aave V3."""

from itertools import count
from typing import Any

import pytest
from ayudas import nodo_falso, palabra, siempre
from psycopg import errors

from vigia import progreso
from vigia.bd import Conexion
from vigia.indexer import aave
from vigia.indexer import aave_posiciones as P
from vigia.indexer.aave_reservas import EMode, Reserva

RAY = P.RAY
ACTIVO = b"\xaa" * 20
A_TOKEN = b"\xab" * 20
DEUDA_TOKEN = b"\xac" * 20
ANA = b"\xa1" * 20
LUIS = b"\xb2" * 20
TESORERIA = bytes.fromhex(P.TESORERIA[2:])
INICIO = 1_700_000_000
"""Hora Unix del bloque 0 en los tests: cada bloque, 2 segundos después."""


# ------------------------------------------------------------------------------------- redondeos


def test_a_importe_redondea_como_el_contrato() -> None:
    """Con un índice de 1,5: 1 escalado vale 1,5. Hasta la v3.5, a la mitad (2); después, según."""
    indice = 3 * RAY // 2
    assert P.a_importe(1, indice, P.V3_5 - 1, False) == 2
    assert P.a_importe(1, indice, P.V3_5 - 1, True) == 2
    assert P.a_importe(1, indice, P.V3_5, False) == 1  # lo depositado, hacia abajo
    assert P.a_importe(1, indice, P.V3_5, True) == 2  # la deuda, hacia arriba
    assert P.a_importe(10, RAY, P.V3_5, True) == 10


@pytest.mark.parametrize(
    ("importe", "bloque", "arriba", "esperado"),
    [
        (1, P.V3_5 - 1, True, 0),  # 1/3 → 0 a la mitad
        (2, P.V3_5 - 1, False, 1),  # 2/3 → 1 a la mitad
        (1, P.V3_5, True, 1),  # hacia arriba
        (2, P.V3_5, False, 0),  # hacia abajo
        (3, P.V3_5, True, 1),  # exacto: no redondea
    ],
)
def test_escalar_en_sql(
    con: Conexion, importe: int, bloque: int, arriba: bool, esperado: int
) -> None:
    """Importe → escalado con un índice de 3. La v3.5 empieza en el mismo bloque en SQL y Python."""
    fila = con.execute(
        "SELECT aave.escalar(%s, %s, %s, %s)", (importe, 3 * RAY, bloque, arriba)
    ).fetchone()
    assert fila == (esperado,)


def test_escalar_sin_indice_da_error(con: Conexion) -> None:
    with pytest.raises(errors.DivisionByZero):
        con.execute("SELECT aave.escalar(1, NULL, 1, true)")


# ------------------------------------------------------------------------------ eventos de prueba


_posicion = count()


def insertar(
    con: Conexion,
    nombre: str,
    bloque: int,
    contrato: bytes | None = None,
    **valores: Any,
) -> None:
    """Mete en events_raw un evento inventado de Aave. Cada bloque es una sola transacción."""
    topics: list[bytes | None] = []
    data = b""
    for p in aave.ABI[nombre].parametros:
        v = valores.get(p.nombre, 0)
        dato = v.to_bytes(32, "big") if isinstance(v, int) else v.rjust(32, b"\x00")
        if p.indexed:
            topics.append(dato)
        else:
            data += dato
    topics += [None] * (3 - len(topics))
    con.execute(
        "INSERT INTO events_raw (block, ts, log_index, tx_hash, address, topic0, topic1, topic2,"
        " topic3, data) VALUES (%s, to_timestamp(%s), %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            bloque,
            INICIO + 2 * bloque,
            next(_posicion),  # en orden de llegada
            b"\xee" * 28 + bloque.to_bytes(4, "big"),
            contrato or bytes.fromhex(aave.POOL[2:]),
            bytes.fromhex(aave.ABI[nombre].topic0[2:]),
            *topics,
            data,
        ),
    )


def indices(con: Conexion, bloque: int, liquidez: float, deuda: float, tasa: float = 0) -> None:
    """ReserveDataUpdated del activo de prueba. ``tasa``: interés anual de los depósitos."""
    insertar(
        con, "ReserveDataUpdated", bloque, reserve=ACTIVO, liquidityRate=int(tasa * RAY),
        liquidityIndex=int(liquidez * RAY), variableBorrowIndex=int(deuda * RAY),
    )  # fmt: skip


def con_reserva(con: Conexion) -> None:
    """El activo de prueba en aave.reserves: así se sabe de qué activo es cada aToken."""
    con.execute(
        "INSERT INTO aave.reserves (asset, block, ts, reserve_id, symbol, a_token, debt_token,"
        " decimals, ltv, liquidation_threshold, liquidation_bonus, liquidation_protocol_fee,"
        " reserve_factor, borrow_cap, supply_cap, active, frozen, paused, borrowing_enabled,"
        " flashloan_enabled) VALUES (%s, 0, now(), 0, 'PRU', %s, %s, 18, 0, 0, 0, 0, 0, 0, 0,"
        " true, false, false, true, true)",
        ("0x" + ACTIVO.hex(), "0x" + A_TOKEN.hex(), "0x" + DEUDA_TOKEN.hex()),
    )


def garantia(con: Conexion, bloque: int, usuario: bytes, si: bool) -> None:
    nombre = "ReserveUsedAsCollateralEnabled" if si else "ReserveUsedAsCollateralDisabled"
    insertar(con, nombre, bloque, reserve=ACTIVO, user=usuario)


def historia(con: Conexion) -> None:
    """Ana deposita, pide prestado, la liquidan y le queda deuda incobrable. Luis la ayuda."""
    con_reserva(con)
    indices(con, 1, 1, 1)
    insertar(con, "Supply", 1, reserve=ACTIVO, user=ANA, onBehalfOf=ANA, amount=1_000)
    garantia(con, 1, ANA, True)
    indices(con, 2, 2, 1)
    insertar(con, "UserEModeSet", 2, user=ANA, categoryId=3)
    insertar(con, "Borrow", 2, reserve=ACTIVO, user=ANA, onBehalfOf=ANA, amount=300)
    indices(con, 3, 2, 1.5)
    insertar(con, "Repay", 3, reserve=ACTIVO, user=ANA, repayer=LUIS, amount=150)  # 100 escalados
    indices(con, 4, 2.5, 1.5)
    garantia(con, 4, ANA, False)  # la quita y la vuelve a poner en la misma transacción
    garantia(con, 4, ANA, True)
    insertar(con, "Withdraw", 4, reserve=ACTIVO, user=ANA, to=ANA, amount=500)  # 200 escalados
    # Liquidación: 100 de deuda y 100 de garantía, más 10 de comisión para la tesorería.
    indices(con, 5, 2.5, 1.5, tasa=1)
    insertar(
        con, "BalanceTransfer", 5, contrato=A_TOKEN, **{"from": ANA, "to": TESORERIA}, value=10,
    )  # fmt: skip
    insertar(
        con, "LiquidationCall", 5, collateralAsset=ACTIVO, debtAsset=ACTIVO, user=ANA,
        debtToCover=150, liquidatedCollateralAmount=250, liquidator=LUIS, receiveAToken=0,
    )  # fmt: skip
    # Aave cobra su parte sin publicar el índice: 0,1 años después al 100 % → 2,5 · 1,1 = 2,75.
    insertar(con, "MintedToTreasury", 5 + 31_536_000 // 20, reserve=ACTIVO, amountMinted=275)
    # Deuda incobrable: el ReserveDataUpdated de esa transacción sale después.
    insertar(con, "DeficitCreated", 2_000_000, user=ANA, debtAsset=ACTIVO, amountCreated=200)
    indices(con, 2_000_000, 3, 2)
    insertar(con, "UserEModeSet", 2_000_000, user=ANA, categoryId=0)
    garantia(con, 2_000_000, ANA, False)


def saldos(con: Conexion, bloque: int) -> dict[bytes, tuple[int, int]]:
    return {p.direccion: (p.depositado, p.deuda) for p in P.posiciones(con, bloque)}


def test_posicion_paso_a_paso(con: Conexion) -> None:
    historia(con)
    esperado = {
        1: {ANA: (1_000, 0)},
        2: {ANA: (1_000, 300)},
        3: {ANA: (1_000, 200)},  # y nada para Luis, que solo paga
        4: {ANA: (800, 200)},
        5: {ANA: (690, 100), TESORERIA: (10, 0)},
        1_576_805: {ANA: (690, 100), TESORERIA: (110, 0)},
        2_000_000: {ANA: (690, 0), TESORERIA: (110, 0)},
    }
    for bloque, saldo in esperado.items():
        assert saldos(con, bloque) == saldo, bloque
    assert {p.activo for p in P.posiciones(con, 2_000_000)} == {ACTIVO}


def test_garantia_y_emode_paso_a_paso(con: Conexion) -> None:
    """Vale el último cambio. La tesorería nunca pide usar lo suyo como garantía."""
    historia(con)
    esperado = {
        1: {ANA: (True, 0)},
        2: {ANA: (True, 3)},
        4: {ANA: (True, 3)},  # la quitó y la volvió a poner: cuenta lo último
        5: {ANA: (True, 3), TESORERIA: (False, 0)},
        2_000_000: {ANA: (False, 0), TESORERIA: (False, 0)},
    }
    for bloque, banderas in esperado.items():
        obtenido = {p.direccion: (p.garantia, p.emode) for p in P.posiciones(con, bloque)}
        assert obtenido == banderas, bloque


def test_traspasos_de_un_atoken_desconocido_dan_error(con: Conexion) -> None:
    """Sin el activo en aave.reserves, el traspaso no se contaría y no se notaría en los totales."""
    indices(con, 1, 1, 1)
    insertar(con, "Supply", 1, reserve=ACTIVO, user=ANA, onBehalfOf=ANA, amount=100)
    insertar(con, "BalanceTransfer", 1, contrato=A_TOKEN, **{"from": ANA, "to": LUIS}, value=40)
    with pytest.raises(ValueError, match=r"aave\.reserves"):
        P.posiciones(con, 1)
    with pytest.raises(ValueError, match=r"aave\.reserves"):
        P.avanzar(con, 1)
    assert progreso.leer(con, P.ESTADO) == progreso.SIN_EMPEZAR
    con_reserva(con)  # en cuanto se leen las reglas, ya se puede
    assert saldos(con, 1) == {ANA: (60, 0), LUIS: (40, 0)}


def test_si_el_liquidador_se_queda_los_atokens_no_se_queman(con: Conexion) -> None:
    con_reserva(con)
    indices(con, 1, 1, 1)
    insertar(con, "Supply", 1, reserve=ACTIVO, user=ANA, onBehalfOf=ANA, amount=100)
    indices(con, 2, 1, 1)
    insertar(con, "BalanceTransfer", 2, contrato=A_TOKEN, **{"from": ANA, "to": LUIS}, value=40)
    insertar(
        con, "LiquidationCall", 2, collateralAsset=ACTIVO, debtAsset=ACTIVO, user=ANA,
        debtToCover=0, liquidatedCollateralAmount=40, liquidator=LUIS, receiveAToken=1,
    )  # fmt: skip
    assert saldos(con, 2) == {ANA: (60, 0), LUIS: (40, 0)}


def test_liquidacion_con_deuda_incobrable_redondea_una_vez(con: Conexion) -> None:
    """Debe 6 con un índice de 2 (3 escalados). Cubren 3 y 3 son incobrables: 1,5 + 1,5.

    Redondeando cada mitad saldría 2 + 2 = 4 y la deuda quedaría en -1. El contrato quema 6 / 2 = 3.
    """
    indices(con, 1, 1, 2)
    insertar(con, "Borrow", 1, reserve=ACTIVO, user=ANA, onBehalfOf=ANA, amount=6)
    indices(con, 2, 1, 2)
    insertar(con, "DeficitCreated", 2, user=ANA, debtAsset=ACTIVO, amountCreated=3)
    insertar(
        con, "LiquidationCall", 2, collateralAsset=ACTIVO, debtAsset=ACTIVO, user=ANA,
        debtToCover=3, liquidatedCollateralAmount=0, liquidator=LUIS, receiveAToken=1,
    )  # fmt: skip
    assert saldos(con, 2) == {}


def test_la_deuda_incobrable_va_con_la_liquidacion_siguiente(con: Conexion) -> None:
    """Dos liquidaciones en una transacción: la incobrable solo cuenta en la segunda, una vez."""
    indices(con, 1, 1, 2)
    insertar(con, "Borrow", 1, reserve=ACTIVO, user=ANA, onBehalfOf=ANA, amount=10)  # 5 escalados
    indices(con, 2, 1, 2)
    liquidacion: dict[str, Any] = {
        "collateralAsset": ACTIVO, "debtAsset": ACTIVO, "user": ANA,
        "liquidatedCollateralAmount": 0, "liquidator": LUIS, "receiveAToken": 1,
    }  # fmt: skip
    insertar(con, "LiquidationCall", 2, debtToCover=2, **liquidacion)  # 1 escalado
    insertar(con, "DeficitCreated", 2, user=ANA, debtAsset=ACTIVO, amountCreated=3)
    insertar(con, "LiquidationCall", 2, debtToCover=5, **liquidacion)  # (5 + 3) / 2 = 4
    assert saldos(con, 2) == {}


def test_devolver_con_atokens(con: Conexion) -> None:
    indices(con, 1, 1, 1)
    insertar(con, "Supply", 1, reserve=ACTIVO, user=ANA, onBehalfOf=ANA, amount=100)
    insertar(con, "Borrow", 1, reserve=ACTIVO, user=ANA, onBehalfOf=ANA, amount=50)
    indices(con, 2, 1, 1)
    insertar(
        con, "Repay", 2, reserve=ACTIVO, user=ANA, repayer=ANA, amount=30, useATokens=1,
    )  # fmt: skip
    assert saldos(con, 2) == {ANA: (70, 20)}


def test_desde_la_v3_5_redondea_a_favor_de_aave(con: Conexion) -> None:
    """Con un índice de 3: depositar 5 da 1 (hacia abajo) y pedir 1 cuesta 1 (hacia arriba)."""
    bloque = P.V3_5
    indices(con, bloque, 3, 3)
    insertar(con, "Supply", bloque, reserve=ACTIVO, user=ANA, onBehalfOf=ANA, amount=5)
    insertar(con, "Borrow", bloque, reserve=ACTIVO, user=ANA, onBehalfOf=ANA, amount=1)
    assert saldos(con, bloque) == {ANA: (1, 1)}


def test_sin_indice_da_error(con: Conexion) -> None:
    """Un evento sin ReserveDataUpdated en su bloque: falta algo, mejor no inventar el índice."""
    indices(con, 1, 1, 1)
    insertar(con, "Supply", 2, reserve=ACTIVO, user=ANA, onBehalfOf=ANA, amount=100)
    with pytest.raises(errors.DivisionByZero):
        P.posiciones(con, 2)


def test_saldo_negativo_da_error(con: Conexion) -> None:
    indices(con, 1, 1, 1)
    insertar(con, "Withdraw", 1, reserve=ACTIVO, user=ANA, to=ANA, amount=1)
    with pytest.raises(ValueError, match="faltan eventos"):
        P.posiciones(con, 1)


# --------------------------------------------------------------------------------- tabla de estado


BLOQUES = [0, 1, 2, 3, 4, 5, 1_576_805, 2_000_000]


@pytest.mark.parametrize("estado", BLOQUES)
def test_con_estado_o_sin_el_sale_lo_mismo(con: Conexion, estado: int) -> None:
    historia(con)
    esperado = [set(P.posiciones(con, b)) for b in BLOQUES]  # sumando todos los eventos
    P.avanzar(con, estado // 2)  # en dos veces, para probar que se acumula
    P.avanzar(con, estado)
    assert progreso.leer(con, P.ESTADO) == estado
    assert [set(P.posiciones(con, b)) for b in BLOQUES] == esperado


def test_el_estado_solo_guarda_posiciones_abiertas_y_no_retrocede(con: Conexion) -> None:
    indices(con, 1, 1, 1)
    insertar(con, "Supply", 1, reserve=ACTIVO, user=ANA, onBehalfOf=ANA, amount=100)
    insertar(con, "Supply", 1, reserve=ACTIVO, user=LUIS, onBehalfOf=LUIS, amount=100)
    indices(con, 2, 1, 1)
    insertar(con, "Withdraw", 2, reserve=ACTIVO, user=ANA, to=ANA, amount=100)
    P.avanzar(con, 2)
    assert con.execute("SELECT address FROM aave.position_state").fetchall() == [(LUIS,)]
    P.avanzar(con, 1)
    assert progreso.leer(con, P.ESTADO) == 2
    P.reiniciar(con)
    assert progreso.leer(con, P.ESTADO) == progreso.SIN_EMPEZAR
    assert con.execute("SELECT 1 FROM aave.position_state").fetchall() == []


def test_el_estado_solo_guarda_garantias_puestas_y_emodes_elegidos(con: Conexion) -> None:
    indices(con, 1, 1, 1)
    insertar(con, "Supply", 1, reserve=ACTIVO, user=ANA, onBehalfOf=ANA, amount=100)
    insertar(con, "Supply", 1, reserve=ACTIVO, user=LUIS, onBehalfOf=LUIS, amount=100)
    garantia(con, 1, ANA, True)
    garantia(con, 1, LUIS, True)
    insertar(con, "UserEModeSet", 1, user=ANA, categoryId=1)
    insertar(con, "UserEModeSet", 1, user=LUIS, categoryId=2)
    P.avanzar(con, 1)
    garantia(con, 2, ANA, False)
    insertar(con, "UserEModeSet", 2, user=ANA, categoryId=0)
    insertar(con, "UserEModeSet", 2, user=LUIS, categoryId=5)
    P.avanzar(con, 2)
    assert con.execute("SELECT address FROM aave.collateral_state").fetchall() == [(LUIS,)]
    assert con.execute("SELECT address, category FROM aave.emode_state").fetchall() == [(LUIS, 5)]
    P.reiniciar(con)
    assert con.execute("SELECT 1 FROM aave.collateral_state").fetchall() == []
    assert con.execute("SELECT 1 FROM aave.emode_state").fetchall() == []


def test_si_faltan_eventos_el_estado_no_avanza(con: Conexion) -> None:
    indices(con, 1, 1, 1)
    insertar(con, "Supply", 1, reserve=ACTIVO, user=ANA, onBehalfOf=ANA, amount=10)
    P.avanzar(con, 1)
    indices(con, 2, 1, 1)
    insertar(con, "Withdraw", 2, reserve=ACTIVO, user=ANA, to=ANA, amount=11)
    with pytest.raises(ValueError, match="faltan eventos"):
        P.avanzar(con, 2)
    assert progreso.leer(con, P.ESTADO) == 1


def test_fichas_toma_la_ultima_lectura(con: Conexion) -> None:
    con_reserva(con)
    assert P.fichas(con) == {ACTIVO: P.Fichas("0x" + A_TOKEN.hex(), "0x" + DEUDA_TOKEN.hex(), 0)}


def emode(con: Conexion, categoria: int, umbral: int, retirada: bool = False) -> None:
    con.execute(
        "INSERT INTO aave.emodes (category, block, ts, label, ltv, liquidation_threshold,"
        " liquidation_bonus, isolated, collateral, borrowable, ltvzero, retired)"
        " VALUES (%s, 0, now(), 'PRU', 0, %s, 0, false, %s, '{}', '{}', %s)",
        (categoria, umbral, ["0x" + ACTIVO.hex()], retirada),
    )


def test_reglas_y_umbral_con_emode(con: Conexion) -> None:
    con_reserva(con)  # umbral propio: 0
    emode(con, 1, 9_000)
    emode(con, 2, 9_500, retirada=True)
    reglas = P.reglas(con, 5)
    assert reglas is not None
    assert reglas.decimales == {ACTIVO: 18}
    assert reglas.umbral(ACTIVO, 0) == 0
    assert reglas.umbral(ACTIVO, 1) == 9_000  # es garantía de la categoría 1
    assert reglas.umbral(ACTIVO, 2) == 0  # retirada
    assert reglas.umbral(ACTIVO, 7) == 0  # no existe


def test_sin_reglas_tan_antiguas(con: Conexion) -> None:
    """Las reglas guardadas valen desde su bloque: antes, no se sabe (las da el contrato)."""
    con.execute(
        "INSERT INTO aave.reserves (asset, block, ts, reserve_id, symbol, a_token, debt_token,"
        " decimals, ltv, liquidation_threshold, liquidation_bonus, liquidation_protocol_fee,"
        " reserve_factor, borrow_cap, supply_cap, active, frozen, paused, borrowing_enabled,"
        " flashloan_enabled) VALUES (%s, 100, now(), 0, 'PRU', '0x', '0x', 6, 0, 8000, 0, 0, 0,"
        " 0, 0, true, false, false, true, true)",
        ("0x" + ACTIVO.hex(),),
    )
    assert P.reglas(con, 99) is None
    reglas = P.reglas(con, 100)
    assert reglas is not None
    assert reglas.umbral(ACTIVO, 0) == 8_000


def test_reglas_leidas_del_contrato() -> None:
    reserva = Reserva(
        "0x" + ACTIVO.hex(), 0, "PRU", "0x", "0x", 6, 0, 8_000, 0, 0, 0, 0, 0,
        True, False, False, True, True,
    )  # fmt: skip
    categoria = EMode(1, "PRU", 0, 9_000, 0, False, ("0x" + ACTIVO.hex(),), (), ())
    reglas = P.reglas_de([reserva], [categoria])
    assert reglas.decimales == {ACTIVO: 6}
    assert (reglas.umbral(ACTIVO, 0), reglas.umbral(ACTIVO, 1)) == (8_000, 9_000)


# ------------------------------------------------------------------------------------ el contrato


PROVEEDOR = "0x" + "a0" * 20
ORACULO = "0x" + "0c" * 20
FICHAS = {ACTIVO: P.Fichas("0x" + A_TOKEN.hex(), "0x" + DEUDA_TOKEN.hex(), 0)}


def test_lee_totales_saldos_indices_y_tesorerias() -> None:
    def contratos(contrato: str, datos: str) -> str:
        respuestas = {
            ("0x" + A_TOKEN.hex(), P.TOTAL): 1_000,
            ("0x" + DEUDA_TOKEN.hex(), P.TOTAL): 300,
            ("0x" + A_TOKEN.hex(), P.SALDO + palabra(ANA.hex())): 7,
            ("0x" + DEUDA_TOKEN.hex(), P.SALDO + palabra(ANA.hex())): 3,
            (aave.POOL.lower(), P.INDICE_LIQUIDEZ + palabra(ACTIVO.hex())): 2 * RAY,
            (aave.POOL.lower(), P.INDICE_DEUDA + palabra(ACTIVO.hex())): 3 * RAY,
            ("0x" + A_TOKEN.hex(), P.DESTINO): int(P.TESORERIA, 16),
            (aave.POOL.lower(), P.CONFIGURACION + palabra(ANA.hex())): 0b1001,
            (aave.POOL.lower(), P.EMODE + palabra(ANA.hex())): 3,
            (aave.POOL.lower(), P.PROVEEDOR): int(PROVEEDOR, 16),
            (PROVEEDOR, P.ORACULO): int(ORACULO, 16),
            (ORACULO, P.PRECIO + palabra(ACTIVO.hex())): 2_000 * 10**8,
        }
        if (contrato.lower(), datos) == (aave.POOL.lower(), P.CUENTA + palabra(ANA.hex())):
            return "0x" + "".join(palabra(x) for x in (1, 2, 3, 4, 5, 16 * 10**17))
        return "0x" + palabra(respuestas[contrato.lower(), datos])

    llamar = nodo_falso(contratos)
    assert P.leer_totales(llamar, FICHAS, 9) == {ACTIVO: (1_000, 300)}
    assert P.leer_saldos(llamar, FICHAS, [(ACTIVO, ANA)], 9) == [(7, 3)]
    assert P.leer_indices(llamar, [ACTIVO], 9) == {ACTIVO: (2 * RAY, 3 * RAY)}
    assert P.leer_tesorerias(llamar, FICHAS, 9) == {P.TESORERIA}
    assert P.leer_usuarios(llamar, [ANA], 9) == [(0b1001, 3)]
    assert P.leer_precios(llamar, [ACTIVO], 9) == {ACTIVO: 2_000 * 10**8}
    assert P.leer_salud(llamar, [ANA], 9) == [16 * 10**17]  # la sexta palabra


def test_mapa_de_configuracion() -> None:
    """0b1001: el activo 0 no es garantía y se debe; el activo 1 es garantía y no se debe."""
    assert not P.es_garantia(0b1001, 0)
    assert P.es_garantia(0b1001, 1)
    assert not P.es_garantia(0b1001, 2)


def test_contrato_que_no_responde_da_error() -> None:
    with pytest.raises(RuntimeError, match="no respondió"):
        P.leer_totales(nodo_falso(siempre(None)), FICHAS, 1)
