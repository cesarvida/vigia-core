"""Tests de qué mercados de Morpho son de fiar."""

import httpx
import pytest
from ayudas import nodo_falso, palabra, siempre, texto_abi

from vigia import tokens
from vigia.bd import Conexion
from vigia.indexer import fiabilidad as F
from vigia.precios import ClienteDefiLlama, Precio
from vigia.rpc import LlamarLote
from vigia.tokens import Token

USDC = "0x" + "c0" * 20
BTC = "0x" + "b0" * 20
INVENTADO = "0x" + "ee" * 20

DOLAR = Token(USDC, "USDC", 6, 10**15)  # existen mil millones
BITCOIN = Token(BTC, "cbBTC", 8, 10**12)  # existen diez mil
UN_DOLAR = Precio(1.0, 0.99)
CIEN_MIL = Precio(100_000.0, 0.99)


def estado(
    deuda: int = 50_000 * 10**6,
    garantia: int = 10**8,
    prestado: Token = DOLAR,
    colateral: Token = BITCOIN,
    precio_prestado: Precio | None = UN_DOLAR,
    precio_garantia: Precio | None = CIEN_MIL,
) -> str:
    """Por defecto, un mercado normal: 50.000 USDC prestados con un bitcoin de garantía."""
    return F.Mercado(
        "0x01",
        F.Parte(deuda, prestado, precio_prestado),
        F.Parte(garantia, colateral, precio_garantia),
    ).estado


def test_un_mercado_normal_o_vacio_es_de_fiar() -> None:
    assert estado() == F.OK
    assert estado(deuda=0, garantia=0) == F.OK


def test_tokens_raros() -> None:
    assert estado(colateral=Token(BTC, "X", None, 10**12)) == F.TOKEN_RARO
    assert estado(prestado=Token(USDC, "X", 6, None)) == F.TOKEN_RARO


def test_no_puede_haber_mas_de_lo_que_existe() -> None:
    assert estado(garantia=10**12) == F.OK
    assert estado(garantia=10**12 + 1) == F.IMPOSIBLE
    # Los 720 mercados falsos de abril de 2025: los intereses suman más bitcoins de los que hay.
    assert estado(deuda=10**15 + 1) == F.IMPOSIBLE


def test_sin_un_precio_fiable_no_vale() -> None:
    assert estado(precio_garantia=None) == F.SIN_PRECIO
    assert estado(precio_prestado=None) == F.SIN_PRECIO
    assert estado(precio_garantia=Precio(100_000.0, 0.79)) == F.SIN_PRECIO
    assert estado(precio_garantia=Precio(100_000.0, 0.8)) == F.OK


def test_un_mercado_que_debe_mas_de_lo_que_tiene_esta_en_quiebra() -> None:
    assert estado(deuda=100_000 * 10**6) == F.OK
    assert estado(deuda=100_001 * 10**6) == F.EN_QUIEBRA


def defillama(conocidos: dict[str, float]) -> ClienteDefiLlama:
    def responder(peticion: httpx.Request) -> httpx.Response:
        pedidos = peticion.url.path.rsplit("/", 1)[1].split(",")
        monedas = {
            m: {"price": conocidos[m.removeprefix("base:")], "confidence": 0.99}
            for m in pedidos
            if m.removeprefix("base:") in conocidos
        }
        return httpx.Response(200, json={"coins": monedas})

    return ClienteDefiLlama(transport=httpx.MockTransport(responder))


def nodo() -> LlamarLote:
    def contratos(contrato: str, datos: str) -> str:
        return {
            tokens.SELECTOR_SYMBOL: texto_abi("cbBTC" if contrato == INVENTADO else contrato[:4]),
            tokens.SELECTOR_DECIMALS: "0x" + palabra(6 if contrato == USDC else 8),
            tokens.SELECTOR_TOTAL_SUPPLY: "0x" + palabra(10**20),
        }[datos]

    return nodo_falso(contratos)


def crear_mercado(con: Conexion, n: int, garantia: str, deuda: int, total: int) -> None:
    """Mercado número ``n``, con dos usuarios que ponen la mitad de la garantía cada uno."""
    con.execute(
        "INSERT INTO markets (protocol, market_id, loan_token, collateral_token)"
        " VALUES ('morpho', %s, %s, %s)",
        ("0x" + f"{n:02x}" * 32, USDC, garantia),
    )
    con.execute(
        "INSERT INTO morpho.market_state (chain_id, id, borrow_assets, borrow_shares)"
        " VALUES (8453, %s, %s, 1)",
        (bytes([n]) * 32, deuda),
    )
    for usuario in (1, 2):
        con.execute(
            "INSERT INTO morpho.position_state (chain_id, id, address, borrow_shares, collateral)"
            " VALUES (8453, %s, %s, 1, %s)",
            (bytes([n]) * 32, bytes([usuario]) * 20, total // 2),
        )


def estados(con: Conexion) -> list[str | None]:
    return [e for (e,) in con.execute("SELECT status FROM markets ORDER BY market_id")]


PRECIOS = {USDC: 1.0, BTC: 100_000.0}


def test_revisar(con: Conexion) -> None:
    crear_mercado(con, 1, BTC, deuda=150_000 * 10**6, total=2 * 10**8)
    crear_mercado(con, 2, INVENTADO, deuda=10**6, total=10**10)
    crear_mercado(con, 3, BTC, deuda=250_000 * 10**6, total=2 * 10**8)
    con.execute(  # uno recién creado, sin usuarios
        "INSERT INTO markets (protocol, market_id, loan_token, collateral_token)"
        " VALUES ('morpho', %s, %s, %s)",
        ("0x" + "04" * 32, USDC, BTC),
    )
    assert estados(con) == [None] * 4
    mercados = F.revisar(con, nodo(), defillama(PRECIOS))
    assert estados(con) == [F.OK, F.SIN_PRECIO, F.EN_QUIEBRA, F.OK]
    assert mercados[0].deuda.usd == 150_000
    assert mercados[0].garantia.usd == 200_000
    filas = con.execute("SELECT address, symbol, decimals FROM tokens ORDER BY address").fetchall()
    assert filas == [(BTC, "0xb0", 8), (USDC, "0xc0", 6), (INVENTADO, "cbBTC", 8)]


def test_el_estado_puede_cambiar(con: Conexion) -> None:
    crear_mercado(con, 1, BTC, deuda=150_000 * 10**6, total=2 * 10**8)
    F.revisar(con, nodo(), defillama(PRECIOS))
    con.execute("UPDATE markets SET status_at = '2026-01-01'")
    F.revisar(con, nodo(), defillama(PRECIOS))  # sigue igual: no se toca la fecha
    assert con.execute("SELECT status_at < '2026-01-02' FROM markets").fetchone() == (True,)
    F.revisar(con, nodo(), defillama(PRECIOS | {BTC: 50_000.0}))  # el bitcoin cae a la mitad
    assert estados(con) == [F.EN_QUIEBRA]
    assert con.execute("SELECT status_at < '2026-01-02' FROM markets").fetchone() == (False,)


def test_si_falla_una_fuente_no_se_descarta_ningun_mercado(con: Conexion) -> None:
    crear_mercado(con, 1, BTC, deuda=1, total=2 * 10**8)
    F.revisar(con, nodo(), defillama(PRECIOS))
    with pytest.raises(RuntimeError, match="ningún precio"):
        F.revisar(con, nodo(), defillama({}))

    def caido(_llamadas: object) -> list[dict[str, object]]:
        raise RuntimeError("Ningún nodo respondió")

    with pytest.raises(RuntimeError, match="Ningún nodo"):
        F.revisar(con, caido, defillama(PRECIOS))
    assert estados(con) == [F.OK]


def test_un_token_que_no_responde_es_raro(con: Conexion) -> None:
    crear_mercado(con, 1, BTC, deuda=1, total=2)
    F.revisar(con, nodo_falso(siempre(None)), defillama(PRECIOS))
    assert estados(con) == [F.TOKEN_RARO]
