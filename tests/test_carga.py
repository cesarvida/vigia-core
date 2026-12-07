"""Tests de la carga en PostgreSQL. Necesitan la base de datos en marcha:

    docker compose up -d
    uv run --env-file .env pytest -q tests/test_carga.py

Sin DATABASE_URL se saltan. Trabajan en un esquema temporal propio, con una copia vacía de las
tablas: nunca tocan los datos reales.
"""

import os
import secrets
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from vigia.indexer import carga, masiva

URL = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="sin DATABASE_URL: no hay base de datos")

CONTRATO = b"\xbb" * 20
T0 = b"\x01" * 32


@pytest.fixture
def con() -> Iterator[carga.Conexion]:
    esquema = f"prueba_{secrets.token_hex(6)}"
    with carga.conectar(URL) as c:
        c.execute(f"CREATE SCHEMA {esquema}".encode())
        try:
            for tabla in ("events_raw", "ingest_files"):
                crear = f"CREATE TABLE {esquema}.{tabla} (LIKE public.{tabla} INCLUDING ALL)"
                c.execute(crear.encode())
            c.execute(f"SET search_path TO {esquema}".encode())
            yield c
        finally:
            c.execute(f"DROP SCHEMA {esquema} CASCADE".encode())


def escribir(carpeta: Path, desde: int, hasta: int) -> Path:
    """Parquet con un evento por bloque entre ``desde`` y ``hasta`` (incluidos)."""
    bloques = list(range(desde, hasta + 1))
    n = len(bloques)
    tabla = pa.table(
        {
            "bloque": bloques,
            "ts": [1_700_000_000 + b for b in bloques],
            "log_index": [3] * n,
            "tx_hash": [b.to_bytes(32, "big") for b in bloques],
            "direccion": [CONTRATO] * n,
            "topic0": [T0] * n,
            "topic1": [b"\x02" * 32] * n,
            "topic2": [None] * n,
            "topic3": [None] * n,
            "data": [b"\x00\xff"] * n,
        },
        schema=masiva.ESQUEMA,
    )
    ruta = carpeta / f"eventos_{desde:010d}_{hasta:010d}.parquet"
    pq.write_table(tabla, ruta)
    return ruta


def contar(con: carga.Conexion) -> int:
    fila = con.execute("SELECT count(*) FROM events_raw").fetchone()
    assert fila is not None
    return int(fila[0])


def test_guarda_los_valores_exactos(con: carga.Conexion, tmp_path: Path) -> None:
    assert carga.cargar_archivo(con, "morpho", escribir(tmp_path, 5, 5)) == (1, 1)
    fila = con.execute(
        "SELECT block, extract(epoch FROM ts)::bigint, log_index, finalized, tx_hash, address,"
        " topic0, topic1, topic2, topic3, data FROM events_raw"
    ).fetchone()
    tx = (5).to_bytes(32, "big")
    assert fila == (
        *(5, 1_700_000_005, 3, True, tx, CONTRATO),
        *(T0, b"\x02" * 32, None, None, b"\x00\xff"),
    )


def test_cargar_dos_veces_no_duplica(con: carga.Conexion, tmp_path: Path) -> None:
    ruta = escribir(tmp_path, 0, 49)
    assert carga.cargar_archivo(con, "morpho", ruta) == (50, 50)
    con.execute("DELETE FROM ingest_files")  # como si no se hubiera anotado
    assert carga.cargar_archivo(con, "morpho", ruta) == (50, 0)
    assert contar(con) == 50


def test_archivos_solapados_solo_insertan_lo_nuevo(con: carga.Conexion, tmp_path: Path) -> None:
    carga.cargar_archivo(con, "morpho", escribir(tmp_path, 0, 49))
    assert carga.cargar_archivo(con, "morpho", escribir(tmp_path, 40, 59)) == (20, 10)
    assert contar(con) == 60


def test_pendientes_salta_lo_ya_cargado(con: carga.Conexion, tmp_path: Path) -> None:
    a, b = escribir(tmp_path, 0, 9), escribir(tmp_path, 10, 19)
    assert carga.pendientes(con, "morpho", tmp_path) == [a, b]
    carga.cargar_archivo(con, "morpho", a)
    assert carga.pendientes(con, "morpho", tmp_path) == [b]
    assert carga.pendientes(con, "aave", tmp_path) == [a, b]  # cada fuente lleva su cuenta


def test_si_falla_a_mitad_no_queda_nada(
    con: carga.Conexion, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Corte justo entre insertar los datos y anotar el archivo: se deshace todo."""
    ruta = escribir(tmp_path, 0, 49)
    with monkeypatch.context() as m:
        m.setattr(carga, "_ANOTAR", "SELECT 1 / 0, %s, %s, %s, %s")
        with pytest.raises(psycopg.Error):
            carga.cargar_archivo(con, "morpho", ruta)
    assert contar(con) == 0
    assert carga.pendientes(con, "morpho", tmp_path) == [ruta]
    assert carga.cargar_archivo(con, "morpho", ruta) == (50, 50)


def test_cada_archivo_queda_confirmado(con: carga.Conexion, tmp_path: Path) -> None:
    """Otra conexión ve los datos en cuanto termina el archivo, sin esperar al final."""
    ruta = escribir(tmp_path, 0, 9)
    carga.pendientes(con, "morpho", tmp_path)  # un SELECT antes, como en el uso real
    carga.cargar_archivo(con, "morpho", ruta)
    esquema = con.execute("SELECT current_schema()").fetchone()
    assert esquema is not None
    with carga.conectar(URL) as otra:
        otra.execute(f"SET search_path TO {esquema[0]}".encode())
        assert contar(otra) == 10


def test_contar_por_topic0(con: carga.Conexion, tmp_path: Path) -> None:
    carga.cargar_archivo(con, "morpho", escribir(tmp_path, 0, 49))
    otro = b"\xaa" * 20
    assert carga.contar_por_topic0(con, [CONTRATO]) == {T0: 50}
    assert carga.contar_por_topic0(con, [otro, CONTRATO]) == {T0: 50}
    assert carga.contar_por_topic0(con, [otro]) == {}
