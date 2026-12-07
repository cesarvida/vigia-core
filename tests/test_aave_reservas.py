"""Tests de las reglas de riesgo de Aave. Los que usan la base de datos deshacen lo hecho."""

import os
from collections.abc import Iterator, Sequence
from dataclasses import replace

import pytest

from vigia import tokens
from vigia.indexer import aave_reservas as R
from vigia.indexer import abi, carga
from vigia.rpc import Llamada, LlamarLote, Respuesta

URL = os.environ.get("DATABASE_URL", "")
con_bd = pytest.mark.skipif(not URL, reason="sin DATABASE_URL: no hay base de datos")

# Mapas de bits reales del Pool de Aave V3 en Base, bloque 67.333.505.
CBBTC = 0x100000000000000000000003E8000000FA000000009613888508296820D01FA4
WRSETH = 0x100000000000000000000003E800000000100000000107D0831229FE000A0000


def test_mapa_real_de_cbbtc() -> None:
    assert R.decodificar_mapa(CBBTC) == {
        "ltv": 8100,
        "liquidation_threshold": 8400,
        "liquidation_bonus": 10600,
        "decimals": 8,
        "active": True,
        "frozen": False,
        "borrowing_enabled": True,
        "paused": False,
        "flashloan_enabled": True,
        "reserve_factor": 5000,
        "borrow_cap": 150,
        "supply_cap": 4000,
        "liquidation_protocol_fee": 1000,
    }


def test_mapa_real_de_un_activo_congelado() -> None:
    datos = R.decodificar_mapa(WRSETH)
    assert (datos["frozen"], datos["borrowing_enabled"]) == (True, False)
    assert (datos["ltv"], datos["liquidation_threshold"], datos["decimals"]) == (0, 10, 18)


@pytest.mark.parametrize("campo", R.CAMPOS)
def test_cada_campo_usa_solo_sus_bits(campo: str) -> None:
    """Con un solo campo al máximo, los demás deben quedar a cero: ninguno se solapa."""
    inicio, ancho = R.CAMPOS[campo]
    maximo = (1 << ancho) - 1
    datos = R.decodificar_mapa(maximo << inicio)
    assert datos.pop(campo) == maximo
    assert not any(datos.values())


def test_activos_de_un_emode() -> None:
    por_id = {0: "0xa", 1: "0xb", 3: "0xd"}  # el 2 se retiró
    assert R.activos_del_mapa(0b1001, por_id) == ("0xa", "0xd")
    assert R.activos_del_mapa(0b0100, por_id) == ()


ACTIVO = "0x" + "11" * 20
ATOKEN = "0x" + "a1" * 20
DEUDA = "0x" + "d1" * 20


def rpc_falso(decimales_token: int) -> LlamarLote:
    """Aave con un activo (cbBTC), otro retirado y un e-Mode; responde según la función."""

    def palabra(valor: int | str) -> str:
        return (f"{valor:x}" if isinstance(valor, int) else valor[2:]).rjust(64, "0")

    texto = palabra(32) + palabra(5) + b"cbBTC".hex().ljust(64, "0")
    fijas = {
        "getReservesCount()": palabra(2),
        "getConfiguration(address)": palabra(CBBTC),
        "getReserveAToken(address)": palabra(ATOKEN),
        "getReserveVariableDebtToken(address)": palabra(DEUDA),
        "getEModeCategoryLabel(uint8)": texto,
        "getIsEModeCategoryIsolated(uint8)": palabra(1),
        "getEModeCategoryCollateralBitmap(uint8)": palabra(1),
        "getEModeCategoryBorrowableBitmap(uint8)": palabra(0),
        "getEModeCategoryLtvzeroBitmap(uint8)": palabra(0),
    }
    por_selector = {abi.selector(f): r for f, r in fijas.items()}
    por_selector[tokens.SELECTOR_DECIMALS] = palabra(decimales_token)
    por_selector[tokens.SELECTOR_SYMBOL] = texto

    def llamar(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        respuestas: list[Respuesta] = []
        for _, params in llamadas:
            datos: str = params[0]["data"]
            funcion, argumento = datos[:10], int(datos[10:] or "0", 16)
            if funcion == abi.selector("getReserveAddressById(uint16)"):
                r = palabra(ACTIVO if argumento == 0 else 0)
            elif funcion == abi.selector("getEModeCategoryCollateralConfig(uint8)"):
                r = "".join(map(palabra, (8200, 8500, 10400) if argumento == 7 else (0, 0, 0)))
            else:
                r = por_selector[funcion]
            respuestas.append({"result": "0x" + r})
        return respuestas

    return llamar


def test_leer_reservas_y_emodes() -> None:
    llamar = rpc_falso(decimales_token=8)
    [reserva] = R.leer_reservas(llamar, 1)
    assert (reserva.asset, reserva.symbol, reserva.decimals) == (ACTIVO, "cbBTC", 8)
    assert (reserva.a_token, reserva.debt_token) == (ATOKEN, DEUDA)
    [emode] = R.leer_emodes(llamar, 1)
    assert (emode.category, emode.liquidation_threshold, emode.isolated) == (7, 8500, True)
    assert (emode.collateral, emode.borrowable) == ((ACTIVO,), ())


def test_decimales_distintos_dan_error() -> None:
    """Con los decimales mal, todos los importes saldrían multiplicados o divididos por 10^n."""
    with pytest.raises(RuntimeError, match="Decimales"):
        R.leer_reservas(rpc_falso(decimales_token=18), 1)


@pytest.fixture
def con() -> Iterator[carga.Conexion]:
    with carga.conectar(URL) as c, c.transaction(force_rollback=True):
        yield c


@con_bd
def test_guardar_solo_lo_que_cambia(con: carga.Conexion) -> None:
    llamar = rpc_falso(decimales_token=8)
    [reserva] = R.leer_reservas(llamar, 1)
    assert R.guardar(con, [reserva], 100, 1_700_000_000) == 1
    assert R.guardar(con, [reserva], 101, 1_700_000_001) == 0  # igual: no se repite
    cambiada = replace(reserva, liquidation_threshold=8300)
    assert R.guardar(con, [cambiada], 102, 1_700_000_002) == 1
    filas = con.execute(
        "SELECT block, liquidation_threshold FROM aave.reserves WHERE asset = %s ORDER BY block",
        (ACTIVO,),
    ).fetchall()
    assert filas == [(100, 8400), (102, 8300)]  # queda el historial


@con_bd
def test_guardar_emode(con: carga.Conexion) -> None:
    emode = R.EMode(250, "prueba", 1, 2, 3, False, (ACTIVO, ATOKEN), (), (DEUDA,))
    assert R.guardar(con, [emode], 100, 1_700_000_000) == 1
    assert R.guardar(con, [emode], 101, 1_700_000_001) == 0
    assert R.guardar(con, [replace(emode, collateral=(ACTIVO,))], 102, 1_700_000_002) == 1
