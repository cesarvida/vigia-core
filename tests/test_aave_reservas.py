"""Tests de las reglas de riesgo de Aave."""

from collections.abc import Sequence
from dataclasses import replace

import pytest
from ayudas import nodo_falso, palabra, texto_abi

from vigia import tokens
from vigia.bd import Conexion
from vigia.indexer import aave_reservas as R
from vigia.indexer import abi
from vigia.rpc import Llamada, LlamarLote, Respuesta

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


def pool(decimales_token: int, v3_5: bool = False) -> LlamarLote:
    """Aave con un activo (cbBTC), otro retirado y un e-Mode; responde según la función.

    Con ``v3_5``, como el Pool de esa versión: sin las dos funciones de e-Mode que llegaron después.
    """
    fijas = {
        "getReservesCount()": palabra(2),
        "getConfiguration(address)": palabra(CBBTC),
        "getReserveAToken(address)": palabra(ATOKEN),
        "getReserveVariableDebtToken(address)": palabra(DEUDA),
        "getIsEModeCategoryIsolated(uint8)": palabra(1),
        "getEModeCategoryCollateralBitmap(uint8)": palabra(1),
        "getEModeCategoryBorrowableBitmap(uint8)": palabra(0),
        "getEModeCategoryLtvzeroBitmap(uint8)": palabra(0),
    }
    por_selector = {abi.selector(f): "0x" + r for f, r in fijas.items()}
    por_selector[abi.selector("getEModeCategoryLabel(uint8)")] = texto_abi("cbBTC")
    por_selector[tokens.SELECTOR_SYMBOL] = texto_abi("cbBTC")
    por_selector[tokens.SELECTOR_DECIMALS] = "0x" + palabra(decimales_token)
    por_selector[tokens.SELECTOR_TOTAL_SUPPLY] = "0x" + palabra(10**15)
    if v3_5:
        del por_selector[abi.selector("getIsEModeCategoryIsolated(uint8)")]
        del por_selector[abi.selector("getEModeCategoryLtvzeroBitmap(uint8)")]

    def responder(_contrato: str, datos: str) -> str | None:
        funcion, argumento = datos[:10], int(datos[10:] or "0", 16)
        if funcion == abi.selector("getReserveAddressById(uint16)"):
            return "0x" + palabra(ACTIVO if argumento == 0 else 0)
        if funcion == abi.selector("getEModeCategoryCollateralConfig(uint8)"):
            return "0x" + "".join(
                map(palabra, (8200, 8500, 10400) if argumento == 7 else (0, 0, 0))
            )
        return por_selector.get(funcion)  # una función que no existe: el contrato falla

    return nodo_falso(responder)


def test_leer_reservas_y_emodes() -> None:
    llamar = pool(decimales_token=8)
    [reserva] = R.leer_reservas(llamar, 1)
    assert (reserva.asset, reserva.symbol, reserva.decimals) == (ACTIVO, "cbBTC", 8)
    assert (reserva.a_token, reserva.debt_token) == (ATOKEN, DEUDA)
    [emode] = R.leer_emodes(llamar, 1)
    assert (emode.category, emode.liquidation_threshold, emode.isolated) == (7, 8500, True)
    assert (emode.collateral, emode.borrowable) == ((ACTIVO,), ())


def test_emodes_de_la_v3_5() -> None:
    """Sin las funciones de categoría aislada y de LTV cero: ni aislada ni activos con LTV cero."""
    [emode] = R.leer_emodes(pool(decimales_token=8, v3_5=True), 1)
    assert (emode.liquidation_threshold, emode.isolated, emode.ltvzero) == (8500, False, ())
    assert emode.collateral == (ACTIVO,)


def test_cada_emode_se_lleva_lo_suyo_y_se_piden_todos_juntos() -> None:
    """Pidiendo una categoría cada vez, con un nodo lento no se acabaría antes del plazo de la
    ingesta. Yendo juntas, cada respuesta tiene que volver a su categoría."""
    # La 3 no deja pedir prestado (LTV 0) pero sigue liquidando: existe porque tiene umbral
    reglas = {3: (0, 7500, 10500), 7: (8200, 8500, 10400)}
    mapas = {  # categoría: (aislada, garantías, prestables, con LTV cero)
        3: (0, 1, 0, 1),
        7: (1, 0, 1, 0),
    }
    funciones = (
        "getIsEModeCategoryIsolated(uint8)",
        "getEModeCategoryCollateralBitmap(uint8)",
        "getEModeCategoryBorrowableBitmap(uint8)",
        "getEModeCategoryLtvzeroBitmap(uint8)",
    )

    def responder(_contrato: str, datos: str) -> str:
        funcion, argumento = datos[:10], int(datos[10:] or "0", 16)
        if funcion == abi.selector("getReservesCount()"):
            return "0x" + palabra(1)
        if funcion == abi.selector("getReserveAddressById(uint16)"):
            return "0x" + palabra(ACTIVO)
        if funcion == abi.selector("getEModeCategoryCollateralConfig(uint8)"):
            return "0x" + "".join(map(palabra, reglas.get(argumento, (0, 0, 0))))
        if funcion == abi.selector("getEModeCategoryLabel(uint8)"):
            return texto_abi(f"modo {argumento}")
        [i] = [i for i, f in enumerate(funciones) if abi.selector(f) == funcion]
        return "0x" + palabra(mapas[argumento][i])

    peticiones: list[int] = []
    nodo = nodo_falso(responder)

    def contando(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        peticiones.append(len(llamadas))
        return nodo(llamadas)

    tres, siete = R.leer_emodes(contando, 1)
    assert tres == R.EMode(3, "modo 3", 0, 7500, 10500, False, (ACTIVO,), (), (ACTIVO,))
    assert siete == R.EMode(7, "modo 7", 8200, 8500, 10400, True, (), (ACTIVO,), ())
    assert len(peticiones) == 5  # las que sean categorías: ids (2), reglas, textos y el resto


def test_contrastar_con_aave() -> None:
    proveedor, datos = "0x" + "e1" * 20, "0x" + "e2" * 20
    bonus = 10600

    def responder(contrato: str, llamada: str) -> str:
        if contrato == datos:
            assert llamada == abi.selector("getReserveConfigurationData(address)") + palabra(ACTIVO)
            return "0x" + "".join(map(palabra, (8, 8100, 8400, bonus, 5000, 1, 1, 0, 1, 0)))
        return "0x" + palabra(proveedor if contrato != proveedor else datos)

    reservas = R.leer_reservas(pool(decimales_token=8), 1)
    assert R.contrastar(nodo_falso(responder), reservas, 1) == []
    bonus = 10500
    [error] = R.contrastar(nodo_falso(responder), reservas, 1)
    assert error.startswith("cbBTC: ")


def test_decimales_distintos_dan_error() -> None:
    """Con los decimales mal, todos los importes saldrían multiplicados o divididos por 10^n."""
    with pytest.raises(RuntimeError, match="Decimales"):
        R.leer_reservas(pool(decimales_token=18), 1)


def test_guardar_solo_lo_que_cambia(con: Conexion) -> None:
    llamar = pool(decimales_token=8)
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


def test_guardar_emode(con: Conexion) -> None:
    emode = R.EMode(250, "prueba", 1, 2, 3, False, (ACTIVO, ATOKEN), (), (DEUDA,))
    assert R.guardar(con, [emode], 100, 1_700_000_000) == 1
    assert R.guardar(con, [emode], 101, 1_700_000_001) == 0
    assert R.guardar(con, [replace(emode, collateral=(ACTIVO,))], 102, 1_700_000_002) == 1


def test_detecta_lo_que_se_retira_y_lo_que_vuelve(con: Conexion) -> None:
    uno = R.EMode(1, "uno", 1, 2, 3, False, (ACTIVO,), (), ())
    dos = R.EMode(2, "dos", 1, 2, 3, False, (ACTIVO,), (), ())

    def historial() -> list[tuple[int, bool]]:
        sql = "SELECT block, retired FROM aave.emodes WHERE category = 2 ORDER BY block"
        return [(b, r) for b, r in con.execute(sql)]

    assert R.guardar(con, [uno, dos], 100, 1_700_000_000) == 2
    assert R.guardar(con, [uno], 101, 1_700_000_001) == 1
    assert historial() == [(100, False), (101, True)]
    assert R.guardar(con, [uno], 102, 1_700_000_002) == 0  # ya estaba apuntado
    assert R.guardar(con, [uno, dos], 103, 1_700_000_003) == 1  # aunque vuelva igual que antes
    assert historial()[-1] == (103, False)


def test_una_lectura_vacia_da_error(con: Conexion) -> None:
    """Sin esto, un fallo al leer marcaría todo como retirado."""
    with pytest.raises(ValueError, match="ha fallado"):
        R.guardar(con, [], 100, 1_700_000_000)
