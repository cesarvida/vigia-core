"""Tests de las vistas que decodifican eventos y de la tabla de mercados."""

from typing import Any

import psycopg
import pytest

from vigia import migraciones
from vigia.bd import Conexion
from vigia.indexer import aave, mercados, morpho, vistas
from vigia.indexer.abi import EventoAbi, Parametro
from vigia.indexer.protocolos import PROTOCOLOS

MAX_UINT = 2**256 - 1


def test_nombre_sql() -> None:
    assert vistas.nombre_sql("onBehalf") == "on_behalf"
    assert vistas.nombre_sql("CreateMarket") == "create_market"
    assert vistas.nombre_sql("id") == "id"


def test_ninguna_columna_usa_una_palabra_reservada() -> None:
    """``SELECT user`` devolvería el usuario de PostgreSQL, sin error: un fallo silencioso."""
    for nombre in (*aave.EVENTOS_POOL, *aave.EVENTOS_ATOKEN):
        columnas = {c for c, _ in vistas.columnas(aave.ABI[nombre], {})}
        assert not columnas & vistas.RESERVADAS
    assert "user_address" in dict(vistas.columnas(aave.ABI["Supply"], {}))


def test_borrow_mezcla_topics_y_data() -> None:
    """En Borrow, ``caller`` no es indexed: va en data y desplaza a los demás."""
    assert vistas.columnas(morpho.ABI["Borrow"], {}) == [
        ("id", "substring(topic1 FROM 1 FOR 32)"),
        ("caller", "abi_address(data, 0)"),
        ("on_behalf", "abi_address(topic2, 0)"),
        ("receiver", "abi_address(topic3, 0)"),
        ("assets", "abi_uint(data, 1)"),
        ("shares", "abi_uint(data, 2)"),
    ]


def test_tipo_no_soportado_da_error() -> None:
    """Un texto o un entero con signo se decodificarían mal: es mejor fallar."""
    for tipo in ("string", "bytes", "int256"):
        evento = EventoAbi("Raro", (Parametro("x", tipo, False),))
        with pytest.raises(ValueError, match="no soportado"):
            vistas.columnas(evento, {})


def test_el_sql_guardado_coincide_con_el_abi() -> None:
    guardado = {a.nombre: a.sql for a in migraciones.leer(migraciones.CARPETA / "views")}
    for i, protocolo in enumerate(PROTOCOLOS.values(), 1):
        assert guardado[f"views/{i:02d}_{protocolo.nombre}.sql"] == protocolo.sql_vistas()


def insertar(
    con: Conexion,
    evento: EventoAbi,
    valores: dict[str, Any],
    tx: bytes = b"\xee" * 32,
    direccion: bytes = bytes.fromhex(morpho.DIRECCION[2:]),
) -> None:
    """Codifica un evento como lo haría el contrato y lo mete en events_raw."""
    topics: list[bytes | None] = []
    data = b""
    for p in evento.parametros:
        nombres = morpho.ESTRUCTURAS.get(p.nombre, (p.nombre,))
        palabras = b""
        for n in nombres:
            v = valores[n]
            palabras += v.to_bytes(32, "big") if isinstance(v, int) else v.rjust(32, b"\x00")
        if p.indexed:
            topics.append(palabras)
        else:
            data += palabras
    topics += [None] * (3 - len(topics))
    con.execute(
        "INSERT INTO events_raw (block, ts, log_index, tx_hash, address, topic0, topic1, topic2,"
        " topic3, data) VALUES (1, now(), 0, %s, %s, %s, %s, %s, %s, %s)",
        (tx, direccion, bytes.fromhex(evento.topic0[2:]), *topics, data),
    )


def valores_de_prueba(evento: EventoAbi) -> dict[str, Any]:
    """Un valor distinto para cada campo, para detectar si dos columnas se intercambian."""
    valores: dict[str, Any] = {}
    for p in evento.parametros:
        campos = [(p.nombre, p.tipo)]
        if p.nombre in morpho.ESTRUCTURAS:
            tipos = p.tipo[1:-1].split(",")
            campos = list(zip(morpho.ESTRUCTURAS[p.nombre], tipos, strict=True))
        for nombre, tipo in campos:
            i = len(valores) + 1
            valores[nombre] = {
                "address": bytes([i]) * 20,
                "bytes32": bytes([i]) * 32,
                "uint256": MAX_UINT - i,
                "uint16": 65_535 - i,
                "uint8": 255 - i,
                "bool": True,
            }[tipo]
    return valores


def leer_vista(con: Conexion, vista: str) -> dict[str, Any]:
    """La fila de la vista que corresponde al evento inventado."""
    cur = con.execute(f"SELECT * FROM {vista} WHERE tx_hash = %s".encode(), (b"\xee" * 32,))
    assert cur.description is not None
    fila = cur.fetchone()
    assert fila is not None
    return dict(zip([c.name for c in cur.description], fila, strict=True))


@pytest.mark.parametrize("nombre", morpho.EVENTOS_POSICIONES)
def test_ida_y_vuelta_morpho(con: Conexion, nombre: str) -> None:
    """Lo que se codifica como el contrato sale igual por la vista, en los 9 eventos."""
    evento = morpho.ABI[nombre]
    valores = valores_de_prueba(evento)
    insertar(con, evento, valores)
    leido = leer_vista(con, f"morpho.{vistas.nombre_sql(nombre)}")
    assert {k: leido[vistas.nombre_sql(k)] for k in valores} == valores


@pytest.mark.parametrize("nombre", [*aave.EVENTOS_POOL, *aave.EVENTOS_ATOKEN])
def test_ida_y_vuelta_aave(con: Conexion, nombre: str) -> None:
    evento = aave.ABI[nombre]
    valores = valores_de_prueba(evento)
    emisor = bytes.fromhex(aave.POOL[2:])
    if nombre in aave.EVENTOS_ATOKEN:  # lo emite un aToken que está en aave.reserves
        emisor = b"\xa7" * 20
        con.execute(
            "INSERT INTO aave.reserves VALUES ('0x00', 1, now(), 0, 'X', %s, '', 18, 0, 0, 0, 0, 0,"
            " 0, 0, true, false, false, true, true)",
            ("0x" + emisor.hex(),),
        )
    insertar(con, evento, valores, direccion=emisor)
    leido = leer_vista(con, f"aave.{vistas.nombre_sql(nombre)}")
    assert {k: leido[vistas.nombre_sql(k)] for k in valores} == valores
    if nombre in aave.EVENTOS_ATOKEN:
        assert leido["a_token"] == emisor


def test_ignora_el_mismo_evento_de_otro_contrato(con: Conexion) -> None:
    evento = morpho.ABI["Repay"]
    insertar(con, evento, valores_de_prueba(evento), direccion=b"\xaa" * 20)
    fila = con.execute(
        "SELECT count(*) FROM morpho.repay WHERE tx_hash = %s", (b"\xee" * 32,)
    ).fetchone()
    assert fila == (0,)


def test_ignora_los_eventos_de_otra_red(con: Conexion) -> None:
    """Morpho tiene la misma dirección en casi todas las redes."""
    evento = morpho.ABI["Repay"]
    insertar(con, evento, valores_de_prueba(evento))
    assert con.execute("SELECT chain_id FROM morpho.repay").fetchall() == [(8453,)]
    con.execute("UPDATE events_raw SET chain_id = 1")
    assert con.execute("SELECT chain_id FROM morpho.repay").fetchall() == []


def test_data_vacia_falla_en_lugar_de_inventar_un_numero(con: Conexion) -> None:
    with pytest.raises(psycopg.errors.InvalidTextRepresentation):
        con.execute("SELECT abi_uint(''::bytea, 0)")


def test_actualizar_mercados(con: Conexion) -> None:
    evento = morpho.ABI["CreateMarket"]
    valores = valores_de_prueba(evento) | {"lltv": 860_000_000_000_000_000}
    insertar(con, evento, valores)
    assert mercados.actualizar(con) == 0  # todavía es provisional: podría desaparecer
    con.execute("UPDATE events_raw SET finalized = true")
    assert mercados.actualizar(con) == 1
    assert mercados.actualizar(con) == 0  # repetir no cambia nada
    fila = con.execute(
        "SELECT loan_token, collateral_token, oracle, irm, lltv, lif, created_block FROM markets"
        " WHERE protocol = 'morpho' AND market_id = %s",
        ("0x" + "01" * 32,),
    ).fetchone()
    assert fila is not None
    assert fila[:4] == tuple("0x" + f"{i:02x}" * 20 for i in (2, 3, 4, 5))
    assert fila[4:] == (860_000_000_000_000_000, mercados.lif_wad(860_000_000_000_000_000), 1)
