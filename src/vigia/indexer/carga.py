"""Guardar eventos en PostgreSQL (tabla ``events_raw``).

Los Parquet que descarga ``masiva`` se cargan archivo a archivo, cada uno en una transacción:
1. ``COPY`` de las filas a una tabla temporal (mucho más rápido que un INSERT por fila).
2. ``INSERT ... ON CONFLICT DO NOTHING`` a ``events_raw``: un evento que ya estaba se ignora.
3. Se anota el archivo en ``ingest_files``, para saltarlo la próxima vez.

Los datos y la anotación se confirman a la vez. Si el proceso se corta, PostgreSQL deshace el
archivo a medias y al relanzar se repite entero: ni se pierde ni se duplica.
"""

from collections import Counter
from collections.abc import Collection
from pathlib import Path
from typing import NamedTuple

import pyarrow as pa
import pyarrow.parquet as pq

from vigia.bd import Conexion
from vigia.config import BASE
from vigia.indexer import masiva

# Columna del Parquet → tipo en PostgreSQL. COPY binario no convierte tipos: hay que decirlos.
_COLUMNAS = {
    "bloque": "int8",
    "ts": "int8",
    "log_index": "int4",
    "tx_hash": "bytea",
    "direccion": "bytea",
    "topic0": "bytea",
    "topic1": "bytea",
    "topic2": "bytea",
    "topic3": "bytea",
    "data": "bytea",
}

_CREAR_TEMPORAL = """
CREATE TEMP TABLE IF NOT EXISTS carga (
  block int8, ts int8, log_index int4, tx_hash bytea, address bytea,
  topic0 bytea, topic1 bytea, topic2 bytea, topic3 bytea, data bytea
) ON COMMIT DROP
"""

_COPIAR = """
COPY carga (block, ts, log_index, tx_hash, address, topic0, topic1, topic2, topic3, data)
FROM STDIN (FORMAT BINARY)
"""

_INSERTAR = """
WITH nuevos AS (
  INSERT INTO events_raw (chain_id, block, ts, log_index, finalized, tx_hash, address,
    topic0, topic1, topic2, topic3, data)
  SELECT %s, block, to_timestamp(ts), log_index, block <= %s, tx_hash, address,
    topic0, topic1, topic2, topic3, data
  FROM carga
  ON CONFLICT (tx_hash, log_index) DO NOTHING
  RETURNING block)
SELECT count(*), min(block) FROM nuevos
"""

_ANOTAR = """
INSERT INTO ingest_files (source, file, rows, inserted) VALUES (%s, %s, %s, %s)
"""


def pendientes(con: Conexion, fuente: str, carpeta: Path) -> list[Path]:
    """Archivos de ``carpeta`` que aún no se han cargado, por orden de bloque."""
    filas = con.execute("SELECT file FROM ingest_files WHERE source = %s", (fuente,))
    hechos = {archivo for (archivo,) in filas}
    return [r for r in sorted(carpeta.glob("eventos_*.parquet")) if r.name not in hechos]


class Nuevos(NamedTuple):
    """Los eventos que no estaban."""

    cuantos: int
    primer_bloque: int | None


def insertar(con: Conexion, eventos: pa.Table, definitivo: int) -> Nuevos:
    """Inserta los eventos que falten de una tabla con ``masiva.ESQUEMA``.

    Los de bloques posteriores a ``definitivo`` quedan como provisionales.
    """
    with con.transaction(), con.cursor() as cur:
        cur.execute(_CREAR_TEMPORAL)
        cur.execute("TRUNCATE carga")
        with cur.copy(_COPIAR) as copia:
            copia.set_types(list(_COLUMNAS.values()))
            for lote in eventos.select(list(_COLUMNAS)).to_batches(max_chunksize=10_000):
                columnas = [columna.to_pylist() for columna in lote.columns]
                for fila in zip(*columnas, strict=True):
                    copia.write_row(fila)
        cur.execute(_INSERTAR, (BASE, definitivo))
        return Nuevos(*cur.fetchone() or (0, None))


def borrar_provisionales(con: Conexion, desde: int, hasta: int | None = None) -> None:
    """Borra los eventos provisionales de esos bloques (incluidos). No toca los definitivos."""
    con.execute(
        "DELETE FROM events_raw WHERE NOT finalized AND chain_id = %s AND block >= %s"
        " AND block <= coalesce(%s, block)",
        (BASE, desde, hasta),
    )


def cargar_archivo(con: Conexion, fuente: str, ruta: Path) -> tuple[int, Nuevos]:
    """Carga un Parquet. Devuelve cuántos eventos tiene y cuáles no estaban.

    El histórico solo contiene bloques definitivos: sustituye a lo provisional que hubiera.
    """
    desde, hasta = masiva.rango(ruta)
    tabla = pq.read_table(ruta, columns=list(_COLUMNAS))
    with con.transaction():
        borrar_provisionales(con, desde, hasta)
        nuevos = insertar(con, tabla, definitivo=hasta)
        con.execute(_ANOTAR, (fuente, ruta.name, tabla.num_rows, nuevos.cuantos))
    return tabla.num_rows, nuevos


def contar(con: Conexion, contratos: Collection[bytes], hasta: int) -> Counter[tuple[bytes, bytes]]:
    """Cuántos eventos hay en ``events_raw`` de cada (contrato, topic0) hasta un bloque."""
    filas = con.execute(
        "SELECT address, topic0, count(*) FROM events_raw"
        " WHERE chain_id = %s AND address = ANY(%s) AND block <= %s GROUP BY address, topic0",
        (BASE, list(contratos), hasta),
    )
    return Counter({(bytes(contrato), bytes(topic0)): n for contrato, topic0, n in filas})
