"""Tests de la carga en PostgreSQL. Confirman de verdad, en la base de datos de pruebas."""

from pathlib import Path

import psycopg
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from vigia import bd
from vigia.bd import Conexion
from vigia.indexer import carga, masiva

CONTRATO = b"\xbb" * 20
T0 = b"\x01" * 32


@pytest.fixture
def con(con_confirmada: Conexion) -> Conexion:
    return con_confirmada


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


def contar(con: Conexion) -> int:
    fila = con.execute("SELECT count(*) FROM events_raw").fetchone()
    assert fila is not None
    return int(fila[0])


def test_guarda_los_valores_exactos(con: Conexion, tmp_path: Path) -> None:
    assert carga.cargar_archivo(con, "morpho", escribir(tmp_path, 5, 5)) == (1, (1, 5))
    fila = con.execute(
        "SELECT block, extract(epoch FROM ts)::bigint, log_index, finalized, tx_hash, address,"
        " topic0, topic1, topic2, topic3, data FROM events_raw"
    ).fetchone()
    tx = (5).to_bytes(32, "big")
    assert fila == (
        *(5, 1_700_000_005, 3, True, tx, CONTRATO),
        *(T0, b"\x02" * 32, None, None, b"\x00\xff"),
    )


def test_cargar_dos_veces_no_duplica(con: Conexion, tmp_path: Path) -> None:
    ruta = escribir(tmp_path, 0, 49)
    assert carga.cargar_archivo(con, "morpho", ruta) == (50, (50, 0))
    con.execute("DELETE FROM ingest_files")  # como si no se hubiera anotado
    assert carga.cargar_archivo(con, "morpho", ruta) == (50, (0, None))
    assert contar(con) == 50


def test_archivos_solapados_solo_insertan_lo_nuevo(con: Conexion, tmp_path: Path) -> None:
    carga.cargar_archivo(con, "morpho", escribir(tmp_path, 0, 49))
    assert carga.cargar_archivo(con, "morpho", escribir(tmp_path, 40, 59)) == (20, (10, 50))
    assert contar(con) == 60


def test_pendientes_salta_lo_ya_cargado(con: Conexion, tmp_path: Path) -> None:
    a, b = escribir(tmp_path, 0, 9), escribir(tmp_path, 10, 19)
    assert carga.pendientes(con, "morpho", tmp_path) == [a, b]
    carga.cargar_archivo(con, "morpho", a)
    assert carga.pendientes(con, "morpho", tmp_path) == [b]
    assert carga.pendientes(con, "aave", tmp_path) == [a, b]  # cada fuente lleva su cuenta


def test_si_falla_a_mitad_no_queda_nada(
    con: Conexion, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Corte justo entre insertar los datos y anotar el archivo: se deshace todo."""
    ruta = escribir(tmp_path, 0, 49)
    with monkeypatch.context() as m:
        m.setattr(carga, "_ANOTAR", "SELECT 1 / 0, %s, %s, %s, %s")
        with pytest.raises(psycopg.Error):
            carga.cargar_archivo(con, "morpho", ruta)
    assert contar(con) == 0
    assert carga.pendientes(con, "morpho", tmp_path) == [ruta]
    assert carga.cargar_archivo(con, "morpho", ruta) == (50, (50, 0))


def test_cada_archivo_queda_confirmado(con: Conexion, url_bd: str, tmp_path: Path) -> None:
    """Otra conexión ve los datos en cuanto termina el archivo, sin esperar al final."""
    ruta = escribir(tmp_path, 0, 9)
    carga.pendientes(con, "morpho", tmp_path)  # un SELECT antes, como en el uso real
    carga.cargar_archivo(con, "morpho", ruta)
    with bd.conectar(url_bd) as otra:
        assert contar(otra) == 10


def test_el_historico_sustituye_a_lo_provisional(con: Conexion, tmp_path: Path) -> None:
    ruta = escribir(tmp_path, 10, 19)
    provisional = pq.read_table(escribir(tmp_path, 8, 21))
    otra_tx = [b"\xee" * 31 + bytes([i]) for i in range(14)]  # una rama que la red descartó
    columna = provisional.schema.get_field_index("tx_hash")
    carga.insertar(con, provisional.set_column(columna, "tx_hash", pa.array(otra_tx)), definitivo=0)
    carga.cargar_archivo(con, "morpho", ruta)
    filas = con.execute("SELECT block, finalized FROM events_raw ORDER BY block").fetchall()
    assert filas == [(b, 10 <= b <= 19) for b in range(8, 22)]


def test_contar(con: Conexion, tmp_path: Path) -> None:
    carga.cargar_archivo(con, "morpho", escribir(tmp_path, 0, 49))
    otro = b"\xaa" * 20
    assert carga.contar(con, [otro, CONTRATO], hasta=100) == {(CONTRATO, T0): 50}
    assert carga.contar(con, [CONTRATO], hasta=9) == {(CONTRATO, T0): 10}
    assert carga.contar(con, [otro], hasta=100) == {}
