"""Las fotos del HF, de principio a fin: base de datos de prueba, nodo falso y DefiLlama falso.

Los dos protocolos van en bloques distintos (Morpho en el 1.000 y Aave en el 900), como cuando la
ingesta ha sumado uno y aún no el otro.
"""

import json
import logging
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest
from ayudas import Contratos, lecturas_de, nodo_falso, palabra, texto_abi
from psycopg import errors

from vigia import bd, progreso, tokens
from vigia.bd import Conexion
from vigia.indexer import aave, abi, directo, fotografiar, getlogs, morpho
from vigia.indexer import aave_posiciones as AP
from vigia.indexer import morpho_posiciones as MP
from vigia.precios import ClienteDefiLlama
from vigia.risk import fotos
from vigia.rpc import Llamada, LlamarLote, Respuesta

USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
WETH = "0x4200000000000000000000000000000000000006"
RARO = "0x" + "ba" * 20  # no está en la tabla tokens: no se saben sus decimales

IRM = "0x" + "11" * 20
ORACULO = "0x" + "22" * 20
ROTO = "0x" + "33" * 20  # un oráculo que falla
PROVEEDOR = "0x" + "a0" * 20
ORACULO_AAVE = "0x" + "0c" * 20
POOL = aave.POOL.lower()
RESERVAS = {WETH: (8_000, 18), USDC: (7_800, 6)}
"""Según el contrato de Aave: activo → (umbral de liquidación, decimales)."""

M_OK, M_ROTO, M_RARO, M_NO_FIAR = (bytes([n]) * 32 for n in (1, 2, 3, 4))
ANA, LUIS, EVA = b"\xa1" * 20, b"\xb2" * 20, b"\xc3" * 20

BLOQUE_MORPHO, BLOQUE_AAVE = 1_000, 900
T = 1_790_000_000
HORAS = {BLOQUE_MORPHO: T + 2_000, BLOQUE_AAVE: T + 1_800}

LLTV = 86 * 10**16
PRECIO_WETH = 2_000 * 10**24  # 1 WETH = 2.000 USDC, en la escala del oráculo de Morpho
ACTIVOS = 2_000 * 10**6 - 1
PARTICIPACIONES = 2 * 10**15 - 10**6
MIAS = 10**15  # con esos totales: 1.000 USDC exactos


# ------------------------------------------------------------------------------- la base de datos


def mercado(
    con: Conexion, m: bytes, garantia: str, oraculo: str, irm: str, estado: str = "ok"
) -> None:
    """Un mercado que presta USDC, con su evento CreateMarket y su deuda total."""
    con.execute(
        "INSERT INTO markets (protocol, market_id, loan_token, collateral_token, oracle, irm, lltv,"
        " status) VALUES ('morpho', %s, %s, %s, %s, %s, %s, %s)",
        ("0x" + m.hex(), USDC, garantia, oraculo, irm, LLTV, estado),
    )
    datos = "".join(palabra(x) for x in (USDC, garantia, oraculo, irm, LLTV))
    con.execute(
        "INSERT INTO events_raw (block, ts, log_index, tx_hash, address, topic0, topic1, data)"
        " VALUES (1, now(), 0, %s, %s, %s, %s, %s)",
        (
            m,
            bytes.fromhex(morpho.DIRECCION[2:]),
            bytes.fromhex(morpho.ABI["CreateMarket"].topic0[2:]),
            m,
            bytes.fromhex(datos),
        ),
    )
    con.execute(
        "INSERT INTO morpho.market_state (id, borrow_assets, borrow_shares) VALUES (%s, %s, %s)",
        (m, ACTIVOS, PARTICIPACIONES),
    )


def posicion(con: Conexion, m: bytes, quien: bytes, participaciones: int, garantia: int) -> None:
    con.execute(
        "INSERT INTO morpho.position_state (id, address, borrow_shares, collateral)"
        " VALUES (%s, %s, %s, %s)",
        (m, quien, participaciones, garantia),
    )


def reserva(con: Conexion, activo: str) -> None:
    """Las reglas guardadas, leídas después que los saldos y con un umbral distinto.

    La foto no las usa (lee las del contrato); la base de datos solo dice qué aToken es cada cual.
    """
    con.execute(
        "INSERT INTO aave.reserves (asset, block, ts, reserve_id, symbol, a_token, debt_token,"
        " decimals, ltv, liquidation_threshold, liquidation_bonus, liquidation_protocol_fee,"
        " reserve_factor, borrow_cap, supply_cap, active, frozen, paused, borrowing_enabled,"
        " flashloan_enabled) VALUES (%s, %s, now(), 0, 'PRU', %s, %s, %s, 0, 1, 0, 0, 0, 0, 0,"
        " true, false, false, true, true)",
        (activo, BLOQUE_AAVE + 50, activo[:-2] + "aa", activo[:-2] + "dd", RESERVAS[activo][1]),
    )


def saldo(con: Conexion, activo: str, quien: bytes, depositado: int, deuda: int) -> None:
    con.execute(
        "INSERT INTO aave.position_state (reserve, address, scaled_balance, scaled_debt)"
        " VALUES (%s, %s, %s, %s)",
        (bytes.fromhex(activo[2:]), quien, depositado, deuda),
    )


def historia(con: Conexion) -> None:
    """Morpho: Ana debe 1.000 USDC contra 1 WETH; el resto son casos que no llevan foto.

    Aave: Luis tiene 1 WETH y debe 1.000 USDC. Ana solo tiene depósito.
    """
    con.execute("INSERT INTO tokens (address, decimals) VALUES (%s, 6), (%s, 18)", (USDC, WETH))
    mercado(con, M_OK, WETH, ORACULO, IRM)
    mercado(con, M_ROTO, WETH, ROTO, "0x" + "00" * 20)
    mercado(con, M_RARO, RARO, ORACULO, "0x" + "00" * 20)
    mercado(con, M_NO_FIAR, WETH, ORACULO, "0x" + "00" * 20, estado="sin precio")
    posicion(con, M_OK, ANA, MIAS, 10**18)
    posicion(con, M_OK, LUIS, 0, 5)  # solo garantía: no debe nada
    posicion(con, M_ROTO, LUIS, MIAS, 10**18)
    posicion(con, M_RARO, ANA, MIAS, 10**18)
    posicion(con, M_NO_FIAR, ANA, MIAS, 10**18)
    reserva(con, WETH)
    reserva(con, USDC)
    saldo(con, WETH, LUIS, 10**18, 0)
    saldo(con, USDC, LUIS, 0, 1_000 * 10**6)
    saldo(con, WETH, ANA, 10**18, 0)
    con.execute(
        "INSERT INTO aave.collateral_state (reserve, address) VALUES (%s, %s)",
        (bytes.fromhex(WETH[2:]), LUIS),
    )
    progreso.anotar(con, MP.ESTADO, BLOQUE_MORPHO)
    progreso.anotar(con, AP.ESTADO, BLOQUE_AAVE)


def evento(
    con: Conexion, bloque: int, contrato: str, nombre: str, topics: list[bytes], datos: str
) -> None:
    abi_de = morpho.ABI if contrato == morpho.DIRECCION else aave.ABI
    indexados = [t.rjust(32, b"\0") for t in topics] + [None] * (3 - len(topics))
    con.execute(
        "INSERT INTO events_raw (block, ts, log_index, tx_hash, address, topic0, topic1, topic2,"
        " topic3, data) VALUES (%s, now(), 0, %s, %s, %s, %s, %s, %s, %s)",
        (
            bloque,
            abi_de[nombre].nombre.encode().ljust(32, b"\0"),
            bytes.fromhex(contrato[2:]),
            bytes.fromhex(abi_de[nombre].topic0[2:]),
            *indexados,
            bytes.fromhex(datos),
        ),
    )


# --------------------------------------------------------------------------- el nodo y DefiLlama


def reglas_del_contrato(contrato: str, datos: str) -> str:
    """Lo que piden ``leer_reservas`` y ``leer_emodes``: dos activos y ningún e-Mode."""
    funcion, argumento = datos[:10], datos[10:]
    if contrato in RESERVAS:  # el propio token
        if funcion == tokens.SELECTOR_SYMBOL:
            return texto_abi("PRU")
        pide_decimales = funcion == tokens.SELECTOR_DECIMALS
        return "0x" + palabra(RESERVAS[contrato][1] if pide_decimales else 10**30)
    assert contrato == POOL
    if funcion == abi.selector("getReservesCount()"):
        return "0x" + palabra(len(RESERVAS))
    if funcion == abi.selector("getReserveAddressById(uint16)"):
        return "0x" + palabra(list(RESERVAS)[int(argumento, 16)])
    if funcion == abi.selector("getEModeCategoryCollateralConfig(uint8)"):
        return "0x" + palabra(0) * 3
    activo = "0x" + argumento[24:]
    if funcion == abi.selector("getConfiguration(address)"):
        umbral, decimales = RESERVAS[activo]
        return "0x" + palabra(umbral << 16 | decimales << 48)
    return "0x" + palabra(activo[:-2] + "aa")  # el aToken y el token de deuda: aquí dan igual


def contratos(
    activos_del_contrato: int = ACTIVOS,
    tasa: int = 0,
    actualizado: int = HORAS[BLOQUE_MORPHO],
    participaciones: int = PARTICIPACIONES,
) -> Contratos:
    """Lo que responden Morpho, su IRM, los oráculos, el Pool de Aave y sus tokens."""
    de_aave = {
        (POOL, AP.PROVEEDOR): int(PROVEEDOR, 16),
        (PROVEEDOR, AP.ORACULO): int(ORACULO_AAVE, 16),
        (ORACULO_AAVE, AP.PRECIO + palabra(WETH)): 2_000 * 10**8,
        (ORACULO_AAVE, AP.PRECIO + palabra(USDC)): 10**8,
    }
    for activo in RESERVAS:
        de_aave[POOL, AP.INDICE_LIQUIDEZ + palabra(activo)] = AP.RAY
        de_aave[POOL, AP.INDICE_DEUDA + palabra(activo)] = AP.RAY

    def responder(contrato: str, datos: str) -> str | None:
        if contrato == morpho.DIRECCION.lower():
            es_ok = datos == MP.MERCADO + M_OK.hex()
            activos = activos_del_contrato if es_ok else ACTIVOS
            partes = participaciones if es_ok else PARTICIPACIONES
            estado = (0, 0, activos, partes, actualizado, 0)
            return "0x" + "".join(palabra(x) for x in estado)
        if contrato == ROTO:
            return None
        if contrato in (IRM, ORACULO):
            return "0x" + palabra(tasa if contrato == IRM else PRECIO_WETH)
        if (contrato, datos) in de_aave:
            return "0x" + palabra(de_aave[contrato, datos])
        return reglas_del_contrato(contrato, datos)

    return responder


def nodo(responder: Contratos, pedidas: list[Llamada] | None = None) -> LlamarLote:
    """El nodo de ``ayudas``, que además sabe la hora de cada bloque."""
    multicall = nodo_falso(responder, pedidas)

    def llamar(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        if llamadas[0][0] != "eth_getBlockByNumber":
            return multicall(llamadas)
        return [{"result": {"timestamp": hex(HORAS[int(p[0], 16)])}} for _, p in llamadas]

    return llamar


def defillama(
    confianza: float = 0.99, pedidas: list[httpx.URL] | None = None, vacio: bool = False
) -> ClienteDefiLlama:
    """El USDC, a 0,999 $ diez minutos antes del bloque de Morpho."""
    punto = {"timestamp": HORAS[BLOQUE_MORPHO] - 600, "price": 0.999, "confidence": confianza}
    monedas = {} if vacio else {f"base:{USDC}": {"prices": [punto]}}

    def responder(r: httpx.Request) -> httpx.Response:
        if pedidas is not None:
            pedidas.append(r.url)
        return httpx.Response(200, json={"coins": monedas})

    return ClienteDefiLlama(transport=httpx.MockTransport(responder))


def calcular(con: Conexion, responder: Contratos, cliente: ClienteDefiLlama) -> fotografiar.Tanda:
    return fotografiar.calcular(*fotografiar.leer(con), nodo(responder), cliente)


# ----------------------------------------------------------------------------------------- leer


def test_lee_solo_lo_que_hay_que_fotografiar(con: Conexion) -> None:
    historia(con)
    de_morpho, de_aave = fotografiar.leer(con)
    assert (de_morpho.bloque, de_aave.bloque) == (BLOQUE_MORPHO, BLOQUE_AAVE)
    assert {(p.mercado, p.direccion) for p in de_morpho.posiciones} == {
        (M_OK, ANA),
        (M_ROTO, LUIS),
        (M_RARO, ANA),
    }  # ni quien no debe ni el mercado que no es de fiar
    assert de_morpho.decimales[M_OK] == (18, 6)
    assert de_morpho.decimales[M_RARO] == (None, 6)
    assert set(de_aave.cuentas) == {LUIS}  # Ana no debe nada en Aave
    assert len(de_aave.cuentas[LUIS]) == 2


def test_no_cuenta_lo_posterior_al_bloque_de_cada_protocolo(con: Conexion) -> None:
    historia(con)
    antes_m, antes_a = fotografiar.leer(con)
    pide_mas = palabra("0x" + ANA.hex()) + palabra(5_000_000) + palabra(5 * 10**12)
    evento(con, BLOQUE_MORPHO + 1, morpho.DIRECCION, "Borrow", [M_OK, ANA, ANA], pide_mas)
    manda = palabra(10**17) + palabra(AP.RAY)
    evento(con, BLOQUE_AAVE + 1, WETH[:-2] + "aa", "BalanceTransfer", [LUIS, ANA], manda)
    despues_m, despues_a = fotografiar.leer(con)
    assert (despues_m.posiciones, despues_m.deudas) == (antes_m.posiciones, antes_m.deudas)
    assert despues_a.cuentas == antes_a.cuentas


def test_lee_en_un_solo_instante(
    con_confirmada: Conexion, url_bd: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La ingesta avanza a mitad de la lectura: la foto no se entera."""
    historia(con_confirmada)
    original = MP.posiciones

    def mientras_avanza(con: Conexion, bloque: int) -> list[MP.Posicion]:
        with bd.conectar(url_bd) as otra:
            progreso.anotar(otra, MP.ESTADO, bloque + 100)
        return original(con, bloque)

    monkeypatch.setattr(MP, "posiciones", mientras_avanza)
    assert len(fotografiar.leer(con_confirmada)[0].posiciones) == 3


def test_sin_ingesta_no_hay_fotos(con: Conexion) -> None:
    with pytest.raises(RuntimeError, match=r"estado\.morpho"):
        fotografiar.leer(con)
    progreso.anotar(con, MP.ESTADO, BLOQUE_MORPHO)
    with pytest.raises(RuntimeError, match=r"estado\.aave"):
        fotografiar.leer(con)


# ------------------------------------------------------------------------------------- calcular


def test_cada_protocolo_con_su_bloque(con: Conexion) -> None:
    historia(con)
    pedidas: list[Llamada] = []
    urls: list[httpx.URL] = []
    tanda = fotografiar.calcular(
        *fotografiar.leer(con), nodo(contratos(), pedidas), defillama(pedidas=urls)
    )
    de_morpho, de_aave = tanda.fotos

    assert (de_morpho.protocolo, de_morpho.mercado) == ("morpho", "0x" + M_OK.hex())
    assert (de_morpho.direccion, de_morpho.bloque) == ("0x" + ANA.hex(), BLOQUE_MORPHO)
    c = de_morpho.cifras
    assert (c.garantia, c.deuda) == (1.0, 1_000.0)
    assert c.hf == pytest.approx(1.72)  # 2.000 x 0,86 / 1.000
    assert (c.garantia_usd, c.deuda_usd) == pytest.approx((1_998.0, 999.0))

    assert (de_aave.protocolo, de_aave.mercado) == ("aave", POOL)
    assert (de_aave.direccion, de_aave.bloque) == ("0x" + LUIS.hex(), BLOQUE_AAVE)
    c = de_aave.cifras
    assert (c.garantia, c.deuda) == (None, None)
    assert c.hf == pytest.approx(1.6)  # 2.000 x 0,8 / 1.000: el umbral del contrato
    assert (c.garantia_usd, c.deuda_usd) == pytest.approx((2_000.0, 1_000.0))

    assert (tanda.sin_oraculo, tanda.sin_decimales, tanda.desajustes) == (1, 1, 0)
    assert (de_morpho.ts, de_aave.ts) == (HORAS[BLOQUE_MORPHO], HORAS[BLOQUE_AAVE])
    assert tanda.ts == HORAS[BLOQUE_AAVE]
    (url,) = urls
    preguntado = json.loads(url.params["coins"])
    assert url.path == "/batchHistorical" and list(preguntado) == [f"base:{USDC}"]
    assert preguntado[f"base:{USDC}"][-1] == HORAS[BLOQUE_MORPHO]  # hasta la hora de Morpho
    de_los_de_aave = {POOL, PROVEEDOR, ORACULO_AAVE, *RESERVAS}
    for _, params in pedidas:
        for contrato, _ in lecturas_de(params[0]["data"]):
            bloque = BLOQUE_AAVE if contrato in de_los_de_aave else BLOQUE_MORPHO
            assert params[1] == hex(bloque), contrato


def test_suma_los_intereses_pendientes(con: Conexion) -> None:
    """1.000 s al 0,0001 % por segundo: la deuda sube un 0,1 % sin que nadie toque el mercado."""
    historia(con)
    responder = contratos(tasa=10**12, actualizado=HORAS[BLOQUE_MORPHO] - 1_000)
    tanda = calcular(con, responder, defillama())
    c = tanda.fotos[0].cifras
    assert c.deuda == 1_001.0005
    assert c.hf == pytest.approx(1_720 / 1_001.0005)
    assert tanda.desajustes == 0  # los intereses pendientes no son un desajuste


def test_si_la_deuda_no_cuadra_manda_el_contrato(con: Conexion) -> None:
    historia(con)
    posicion(con, M_OK, EVA, MIAS, 10**18)  # el mismo mercado: un solo desajuste
    tanda = calcular(con, contratos(activos_del_contrato=2_200 * 10**6 - 1), defillama())
    assert tanda.desajustes == 1
    assert [f.cifras.deuda for f in tanda.fotos[:2]] == [1_100.0, 1_100.0]


def test_tambien_es_desajuste_si_solo_cambian_las_participaciones(con: Conexion) -> None:
    historia(con)
    responder = contratos(participaciones=PARTICIPACIONES + 1)
    assert calcular(con, responder, defillama()).desajustes == 1


def test_cuenta_por_separado_lo_que_se_queda_fuera(con: Conexion) -> None:
    historia(con)
    posicion(con, M_ROTO, ANA, MIAS, 10**18)  # otra con el oráculo roto
    tanda = calcular(con, contratos(), defillama())
    assert (tanda.sin_oraculo, tanda.sin_decimales) == (2, 1)


def test_sin_decimales_del_token_prestado_tambien_se_cuenta(con: Conexion) -> None:
    historia(con)
    con.execute(
        "UPDATE markets SET loan_token = %s WHERE market_id = %s", (RARO, "0x" + M_OK.hex())
    )
    tanda = calcular(con, contratos(), defillama())
    assert (tanda.sin_oraculo, tanda.sin_decimales) == (1, 2)
    assert [f.protocolo for f in tanda.fotos] == ["aave"]
    assert tanda.sin_precio == [RARO]  # DefiLlama no lo conoce


def test_solo_se_pide_el_precio_de_lo_que_se_debe(con: Conexion) -> None:
    historia(con)
    sin_deudas, otro = bytes([5]) * 32, "0x" + "cd" * 20
    mercado(con, sin_deudas, WETH, ORACULO, IRM)
    con.execute(
        "UPDATE markets SET loan_token = %s WHERE market_id = %s",
        (otro, "0x" + sin_deudas.hex()),
    )
    urls: list[httpx.URL] = []
    tanda = calcular(con, contratos(), defillama(pedidas=urls))
    assert list(json.loads(urls[0].params["coins"])) == [f"base:{USDC}"]
    assert tanda.sin_precio == []


def test_las_participaciones_totales_tambien_son_las_del_contrato(con: Conexion) -> None:
    """Con el doble de participaciones en el contrato, cada una vale la mitad."""
    historia(con)
    responder = contratos(participaciones=2 * PARTICIPACIONES + 10**6)
    assert calcular(con, responder, defillama()).fotos[0].cifras.deuda == 500.0


def test_aplica_el_emode_del_contrato(con: Conexion) -> None:
    """Luis está en el e-Mode 1, donde el WETH tiene un umbral del 90 % y no del 80 %."""
    historia(con)
    con.execute("INSERT INTO aave.emode_state (address, category) VALUES (%s, 1)", (LUIS,))

    def pide(firma: str) -> str:
        return abi.selector(firma) + palabra(1)

    del_emode = {
        pide("getEModeCategoryCollateralConfig(uint8)"): (
            "0x" + palabra(8_800) + palabra(9_000) + palabra(10_200)
        ),
        pide("getEModeCategoryLabel(uint8)"): texto_abi("PRU"),
        pide("getEModeCategoryCollateralBitmap(uint8)"): "0x" + palabra(1),  # el WETH, el 0
        pide("getEModeCategoryBorrowableBitmap(uint8)"): "0x" + palabra(2),
        pide("getIsEModeCategoryIsolated(uint8)"): "0x" + palabra(0),
        pide("getEModeCategoryLtvzeroBitmap(uint8)"): "0x" + palabra(0),
    }
    base = contratos()

    def responder(contrato: str, datos: str) -> str | None:
        if contrato == POOL and datos in del_emode:
            return del_emode[datos]
        return base(contrato, datos)

    de_aave = calcular(con, responder, defillama()).fotos[-1]
    assert (de_aave.protocolo, de_aave.bloque) == ("aave", BLOQUE_AAVE)
    assert de_aave.cifras.hf == pytest.approx(1.8)  # 2.000 x 0,9 / 1.000


def test_un_precio_poco_fiable_deja_los_dolares_vacios(con: Conexion) -> None:
    historia(con)
    tanda = calcular(con, contratos(), defillama(confianza=0.5))
    c = tanda.fotos[0].cifras
    assert (c.garantia_usd, c.deuda_usd) == (None, None)
    assert c.hf == pytest.approx(1.72)  # el HF no necesita el precio en dólares
    # Sin saber cuánto debe en dólares, no se puede descartar por pequeña
    elegidas = fotografiar.con_deuda_desde(tanda.fotos, 5_000)
    assert [f.protocolo for f in elegidas] == ["morpho"]
    assert tanda.sin_precio == [USDC]


def test_las_fronteras_de_confianza_y_de_deuda_entran(con: Conexion) -> None:
    historia(con)
    tanda = calcular(con, contratos(), defillama(confianza=0.8))
    assert tanda.fotos[0].cifras.deuda_usd == pytest.approx(999.0)
    assert len(fotografiar.con_deuda_desde([foto(deuda_usd=100.0)], 100.0)) == 1


def test_sin_precios_no_hay_fotos(con: Conexion) -> None:
    """Si DefiLlama no da nada, es un fallo: mejor no guardar fotos sin dólares."""
    historia(con)
    with pytest.raises(RuntimeError, match="DefiLlama"):
        calcular(con, contratos(), defillama(vacio=True))


def test_sin_posiciones_de_morpho_se_guarda_aave(con: Conexion) -> None:
    """Sin mercados que valorar, que DefiLlama no dé precios no es un fallo."""
    historia(con)
    con.execute("DELETE FROM morpho.position_state")
    assert fotografiar.tomar(con, nodo(contratos()), cliente=defillama(vacio=True)) == 1


# -------------------------------------------------------------------------------------- guardar


def foto(
    quien: bytes = ANA,
    hf: float | None = 1.5,
    garantia_usd: float | None = 2_000.0,
    deuda_usd: float | None = 1_000.0,
    ts: int = T,
) -> fotografiar.Foto:
    cifras = fotos.Cifras(1.0, 1_000.0, garantia_usd, deuda_usd, hf)
    return fotografiar.Foto(
        "morpho", "0x" + M_OK.hex(), "0x" + quien.hex(), BLOQUE_MORPHO, ts, cifras
    )


def guardadas(con: Conexion) -> list[tuple[object, ...]]:
    return con.execute(
        "SELECT p.address, s.ts, s.block, s.collateral, s.debt, s.collateral_usd, s.debt_usd, s.hf"
        " FROM positions_snapshot AS s JOIN positions AS p ON p.id = s.position_id"
        " ORDER BY p.address, s.ts"
    ).fetchall()


def numeros(con: Conexion) -> dict[str, int]:
    return dict(con.execute("SELECT address, id FROM positions").fetchall())


def test_guardar_no_duplica(con: Conexion) -> None:
    dos = [foto(ANA), foto(LUIS)]
    assert fotografiar.guardar(con, dos) == 2
    assert fotografiar.guardar(con, dos) == 0  # el mismo bloque otra vez
    assert fotografiar.guardar(con, [replace(f, ts=T + 3_600) for f in dos]) == 2
    assert guardadas(con)[0] == (
        "0x" + ANA.hex(),
        datetime.fromtimestamp(T, UTC),
        BLOQUE_MORPHO,
        1.0,
        1_000.0,
        2_000.0,
        1_000.0,
        1.5,
    )
    antes = numeros(con)
    assert len(antes) == 2  # cada posición se apunta una sola vez
    fotografiar.guardar(con, [*dos, foto(EVA)])
    # Las repetidas no gastan números de la columna id
    assert numeros(con)["0x" + EVA.hex()] == max(antes.values()) + 1


def test_una_direccion_con_dos_posiciones(con: Conexion) -> None:
    """La misma persona en dos mercados: cada foto va a la suya."""
    uno = foto(ANA, hf=1.5)
    otro = replace(foto(ANA, hf=2.5, ts=T + 1), mercado="0x" + M_ROTO.hex())
    assert fotografiar.guardar(con, [uno]) == 1
    assert fotografiar.guardar(con, [otro]) == 1
    despues = [replace(uno, ts=T + 3_600), replace(otro, ts=T + 3_601)]
    assert fotografiar.guardar(con, despues) == 2
    assert (
        con.execute(
            "SELECT p.market_id, s.hf FROM positions_snapshot AS s"
            " JOIN positions AS p ON p.id = s.position_id ORDER BY 1, s.ts"
        ).fetchall()
        == [(uno.mercado, 1.5)] * 2 + [(otro.mercado, 2.5)] * 2
    )


def test_una_posicion_dos_veces_en_la_misma_tanda(con: Conexion) -> None:
    assert fotografiar.guardar(con, [foto(), foto(ts=T + 3_600)]) == 2


def test_guarda_las_cifras_sin_recortarlas(con: Conexion) -> None:
    """Un bloque de Base y unas cantidades que no caben en siete cifras."""
    f = foto()
    f = replace(f, cifras=replace(f.cifras, garantia=0.123456789012, deuda=12_345_678.912345))
    fotografiar.guardar(con, [replace(f, bloque=74_439_527)])
    assert con.execute("SELECT block, collateral, debt FROM positions_snapshot").fetchone() == (
        74_439_527,
        0.123456789012,
        12_345_678.912345,
    )


def test_guardar_adapta_lo_que_no_cabe(con: Conexion) -> None:
    """Las columnas ``real`` rechazan más de 3,4e38 y menos de 1e-38: daría error toda la tanda."""
    lista = [
        foto(ANA, hf=8.6e39, garantia_usd=1e39, deuda_usd=1e-50),
        foto(LUIS, hf=fotos.BAJO_UNO, garantia_usd=None, deuda_usd=None),
        foto(EVA, hf=None),
    ]
    assert fotografiar.guardar(con, lista) == 3
    ana, luis, eva = guardadas(con)
    assert ana[5:] == (None, 0.0, pytest.approx(3.4e38))
    assert luis[5:7] == (None, None)
    assert isinstance(luis[7], float) and luis[7] < 1  # sigue viéndose liquidable
    assert eva[7] is None


def test_guardar_es_todo_o_nada(con: Conexion) -> None:
    mala = replace(foto(LUIS), bloque=None)  # type: ignore[arg-type]
    with pytest.raises(errors.NotNullViolation):
        fotografiar.guardar(con, [foto(ANA), mala])
    assert guardadas(con) == []
    assert numeros(con) == {}


def test_guardar_espera_su_turno(con: Conexion, url_bd: str) -> None:
    """Sin turno, dos fotos a la vez se bloquean entre sí al apuntar posiciones nuevas."""
    with bd.conectar(url_bd) as otra, otra.transaction(force_rollback=True):
        otra.execute("SELECT pg_advisory_xact_lock(%s, %s)", fotografiar._CERROJO)
        con.execute("SET lock_timeout = '200ms'")
        with pytest.raises(errors.LockNotAvailable):
            fotografiar.guardar(con, [foto()])
    assert fotografiar.guardar(con, [foto()]) == 1


def test_el_turno_dura_toda_la_escritura_y_se_suelta(
    con_confirmada: Conexion, url_bd: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mientras ``guardar`` escribe, nadie más tiene turno; al acabar, lo suelta."""

    def libre(otra: Conexion, funcion: str) -> bool:
        consulta = f"SELECT {funcion}(%s, %s)".encode()
        fila = otra.execute(consulta, fotografiar._CERROJO).fetchone()
        assert fila is not None
        return bool(fila[0])

    visto: list[bool] = []
    original = fotografiar._hf

    def mientras_escribe(x: float | None) -> float | None:
        with bd.conectar(url_bd) as otra:
            visto.append(libre(otra, "pg_try_advisory_xact_lock_shared"))
        return original(x)

    monkeypatch.setattr(fotografiar, "_hf", mientras_escribe)
    fotografiar.guardar(con_confirmada, [foto()])
    assert visto == [False]
    with bd.conectar(url_bd) as otra:
        assert libre(otra, "pg_try_advisory_xact_lock")


# ---------------------------------------------------------------------------------------- tomar


def test_tomar(con: Conexion) -> None:
    historia(con)
    llamar = nodo(contratos())
    assert fotografiar.tomar(con, llamar, cliente=defillama()) == 2
    assert fotografiar.tomar(con, llamar, cliente=defillama()) == 0
    de_ana, de_luis = guardadas(con)
    assert de_ana[:5] == (
        "0x" + ANA.hex(),
        datetime.fromtimestamp(HORAS[BLOQUE_MORPHO], UTC),
        BLOQUE_MORPHO,
        1.0,
        1_000.0,
    )
    assert de_luis[:5] == (
        "0x" + LUIS.hex(),
        datetime.fromtimestamp(HORAS[BLOQUE_AAVE], UTC),
        BLOQUE_AAVE,
        None,
        None,
    )


def test_tomar_solo_las_grandes(con: Conexion) -> None:
    historia(con)
    posicion(con, M_OK, EVA, MIAS // 100, 10**18)  # debe unos 10 $: fuera sin pedir nada
    assert fotografiar.tomar(con, nodo(contratos()), cliente=defillama()) == 2
    assert [fila[0] for fila in guardadas(con)] == ["0x" + ANA.hex(), "0x" + LUIS.hex()]
    con.execute("DELETE FROM positions_snapshot")
    assert fotografiar.tomar(con, nodo(contratos()), 999.5, defillama()) == 1  # Ana debe 999 $
    assert [fila[0] for fila in guardadas(con)] == ["0x" + LUIS.hex()]


def test_tomar_avisa_de_lo_que_no_cuadra(con: Conexion, caplog: pytest.LogCaptureFixture) -> None:
    historia(con)
    llamar = nodo(contratos(activos_del_contrato=ACTIVOS + 1))
    fotografiar.tomar(con, llamar, cliente=defillama())
    assert "1 posiciones con el oráculo roto" in caplog.text
    assert "dólares de fiar" not in caplog.text
    fotografiar.tomar(con, llamar, cliente=defillama(confianza=0.5))
    assert f"sus fotos van sin dólares: {USDC}" in caplog.text


def test_los_avisos_graves_son_errores(con: Conexion, caplog: pytest.LogCaptureFixture) -> None:
    historia(con)
    llamar = nodo(contratos(activos_del_contrato=ACTIVOS + 1))
    tarde = HORAS[BLOQUE_AAVE] + 3_660
    fotografiar.tomar(con, llamar, cliente=defillama(), ahora=lambda: tarde)
    errores = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert any("parada la ingesta" in e for e in errores)
    assert any("no coincide" in e for e in errores)


def test_tomar_avisa_si_la_ingesta_esta_parada(
    con: Conexion, caplog: pytest.LogCaptureFixture
) -> None:
    """Cuenta el bloque más antiguo, el de Aave."""
    historia(con)
    llamar = nodo(contratos())
    hace_una_hora = HORAS[BLOQUE_AAVE] + 3_600
    fotografiar.tomar(con, llamar, cliente=defillama(), ahora=lambda: hace_una_hora)
    assert "parada la ingesta" not in caplog.text
    fotografiar.tomar(con, llamar, cliente=defillama(), ahora=lambda: hace_una_hora + 60)
    assert "hace 61 min: ¿está parada la ingesta?" in caplog.text


# ------------------------------------------------------------------------------- qué foto toca

DIA = T - T % 86_400  # las 00:00 UTC de un día
HORA = 3_600


def guardada(con: Conexion, ts: int, *deudas_usd: float | None) -> None:
    """Una foto a la hora ``ts`` con una posición por cada deuda en dólares."""
    fotografiar.guardar(
        con,
        [
            fotografiar.Foto(
                "aave", POOL, f"0x{n:040x}", 1, ts, fotos.Cifras(None, None, None, usd, 2.0)
            )
            for n, usd in enumerate(deudas_usd)
        ],
    )


def test_sin_ninguna_foto_toca_una_de_todas(con: Conexion) -> None:
    assert fotografiar.toca(con, DIA + 5 * HORA) == 0.0


def test_una_por_hora_y_la_primera_de_cada_dia_de_todas(con: Conexion) -> None:
    guardada(con, DIA + HORA, 500.0, 5.0)  # completa: lleva una deuda de menos de 100 $
    assert fotografiar.toca(con, DIA + HORA) is None
    assert fotografiar.toca(con, DIA + 2 * HORA - 1) is None  # sigue siendo la misma hora
    assert fotografiar.toca(con, DIA + 2 * HORA) == fotografiar.MINIMO_CADA_HORA
    assert fotografiar.toca(con, DIA + 24 * HORA - 1) == fotografiar.MINIMO_CADA_HORA
    assert fotografiar.toca(con, DIA + 24 * HORA) == 0.0  # día nuevo: la de ayer no cuenta


@pytest.mark.parametrize("deudas", [(500.0,), (100.0,), (500.0, None)])
def test_sin_la_foto_completa_del_dia_la_siguiente_es_de_todas(
    con: Conexion, deudas: tuple[float | None, ...]
) -> None:
    """Ni una foto parcial ni una deuda sin dólares cuentan como la completa."""
    guardada(con, DIA + HORA, *deudas)
    assert fotografiar.toca(con, DIA + 2 * HORA) == 0.0


def test_una_foto_de_datos_mas_nuevos_tambien_cuenta(con: Conexion) -> None:
    """Una hecha a mano puede ir por delante del bloque que conoce la ingesta."""
    guardada(con, DIA + 3 * HORA, 500.0)
    assert fotografiar.toca(con, DIA + 2 * HORA) is None


def test_la_hora_es_la_del_reloj_y_no_los_ultimos_60_minutos(con: Conexion) -> None:
    guardada(con, DIA + HORA + 3_000, 500.0, 5.0)  # a las 01:50
    assert fotografiar.toca(con, DIA + 2 * HORA) == fotografiar.MINIMO_CADA_HORA


def test_toca_mira_la_foto_mas_reciente(con: Conexion) -> None:
    guardada(con, DIA + HORA, 500.0, 5.0)
    guardada(con, DIA + 2 * HORA, 500.0)
    assert fotografiar.toca(con, DIA + 2 * HORA + 60) is None


def test_la_completa_de_las_cero_en_punto_cuenta(con: Conexion) -> None:
    guardada(con, DIA, 500.0, 5.0)
    assert fotografiar.toca(con, DIA + HORA) == fotografiar.MINIMO_CADA_HORA


def test_la_foto_que_hace_la_ingesta(con: Conexion) -> None:
    """Con la foto de verdad, de principio a fin: los tests de ``directo`` la cambian por otra."""
    historia(con)

    def nodo_de_eventos(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        raise AssertionError("la foto no usa los nodos de eventos")

    ahora = [0.0]
    ingesta = directo.Ingesta(
        "",
        getlogs.NodosDeEventos([nodo_de_eventos]),
        lambda: nodo(contratos()),
        lambda: ahora[0],
        defillama=defillama(),
    )
    foto = directo._Foto(BLOQUE_MORPHO, HORAS[BLOQUE_MORPHO], atrasada=False)
    # Con los saldos de cada protocolo en un bloque distinto, sería la foto de otra hora
    assert ingesta._fotografiar(con, foto) is False
    assert guardadas(con) == []
    AP.avanzar(con, BLOQUE_MORPHO)
    ahora[0] += directo.REINTENTO_FOTO
    ingesta._fotografiar(con, foto)
    assert [fila[0] for fila in guardadas(con)] == ["0x" + ANA.hex(), "0x" + LUIS.hex()]
    assert progreso.leer(con, progreso.FOTOS) == BLOQUE_MORPHO


@pytest.mark.parametrize(
    ("segundos", "definitivo", "dice"),
    [
        (3_590, 2_400, ""),
        (3_610, 2_400, "Foto recuperada"),
        (3_610, 0, "parada la ingesta"),
    ],
    ids=["cumple la hora mientras se hace", "ya la tenía", "la ingesta sí está parada"],
)
def test_si_una_foto_es_vieja_se_decide_antes_de_hacerla(
    con: Conexion,
    caplog: pytest.LogCaptureFixture,
    segundos: int,
    definitivo: int,
    dice: str,
) -> None:
    """El 28-12-2026, una empezada a los 59 min y acabada a los 60 dio la ingesta por parada."""
    caplog.set_level(logging.INFO)
    historia(con)
    AP.avanzar(con, BLOQUE_MORPHO)
    ts = HORAS[BLOQUE_MORPHO]
    pared = [float(ts + segundos)]
    responder = nodo(contratos())

    def lento(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        pared[0] += 30
        return responder(llamadas)

    ingesta = directo.Ingesta(
        "",
        getlogs.NodosDeEventos([lento]),
        lambda: lento,
        lambda: 0.0,
        defillama=defillama(),
        pared=lambda: pared[0],
    )
    ingesta.definitivo_ts = ts + definitivo
    ingesta._fotografiar(con, directo._Foto(BLOQUE_MORPHO, ts, atrasada=False))
    assert pared[0] > ts + 3_600  # ha tardado lo suficiente
    assert "Fotos en los bloques" in caplog.text
    avisos = [a for a in ("Foto recuperada", "parada la ingesta") if a in caplog.text]
    assert avisos == ([dice] if dice else [])


def test_una_foto_atrasada_no_avisa_de_que_es_vieja(
    con: Conexion, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    historia(con)
    tarde = HORAS[BLOQUE_AAVE] + 40 * 3_600
    fotografiar.tomar(
        con, nodo(contratos()), cliente=defillama(), ahora=lambda: tarde, atrasada=True
    )
    assert "Foto recuperada: la de hace 40 h" in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_se_puede_recuperar_una_hora_de_un_trozo_ya_comprimido(con: Conexion) -> None:
    """Tras semanas apagado, TimescaleDB puede haber comprimido ya el trozo donde va la foto."""
    guardada(con, DIA + HORA, 500.0, 5.0)
    con.execute("SELECT compress_chunk(t) FROM show_chunks('positions_snapshot') AS t")
    guardada(con, DIA + 2 * HORA, 500.0, 5.0)
    assert fotografiar.ultima_hora(con) == (DIA + 2 * HORA) // HORA
    assert con.execute("SELECT count(*) FROM positions_snapshot").fetchone() == (4,)


def test_sin_fotos_no_hay_ultima_hora(con: Conexion) -> None:
    assert fotografiar.ultima_hora(con) is None
