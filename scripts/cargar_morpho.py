"""Carga en PostgreSQL los eventos de Morpho Blue descargados en data/morpho_eventos/.

Uso (desde la raíz de vigia-core, con la base de datos en marcha):
    uv run --env-file .env python scripts/cargar_morpho.py [máximo de archivos]

Es reanudable: solo carga los archivos que falten. Al terminar completa la tabla de mercados y
compara el recuento de cada tipo de evento en la base de datos con el de los Parquet.
"""

import os
import sys
import time
from pathlib import Path

from vigia.indexer import carga, masiva, mercados, morpho

CARPETA = Path("data/morpho_eventos")
FUENTE = "morpho"


def main() -> None:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        sys.exit("Falta DATABASE_URL en .env")
    with carga.conectar(url) as con:
        rutas = carga.pendientes(con, FUENTE, CARPETA)
        completa = len(sys.argv) < 2
        if not completa:
            rutas = rutas[: int(sys.argv[1])]
        print(f"Archivos por cargar: {len(rutas)}", flush=True)
        inicio = time.monotonic()
        total = 0
        for i, ruta in enumerate(rutas, 1):
            filas, insertadas = carga.cargar_archivo(con, FUENTE, ruta)
            total += filas
            segundos = time.monotonic() - inicio
            print(
                f"{time.strftime('%H:%M:%S')}  {i:>3}/{len(rutas)}  {ruta.name}  "
                f"filas {filas:>8,}  nuevas {insertadas:>8,}  {total / segundos:>8,.0f} filas/s",
                flush=True,
            )
        print(f"Mercados nuevos en la tabla markets: {mercados.actualizar(con):,}", flush=True)
        if not completa:
            return

        print("\nRecuentos (base de datos / Parquet):")
        en_bd = carga.contar_por_topic0(con, bytes.fromhex(morpho.DIRECCION[2:]))
        en_parquet = masiva.contar_por_topic0(CARPETA)
        nombres = {bytes.fromhex(morpho.ABI[n].topic0[2:]): n for n in morpho.EVENTOS_POSICIONES}
        for topic0, n in sorted(en_parquet.items(), key=lambda kv: -kv[1]):
            marca = "ok" if en_bd.get(topic0) == n else "DISTINTO"
            nombre = nombres.get(topic0, topic0.hex())
            print(f"  {nombre:<20} {en_bd.get(topic0, 0):>12,} {n:>12,}  {marca}")
        if en_bd != en_parquet:
            sys.exit("Los recuentos no coinciden")
        print(f"  {'Total':<20} {sum(en_bd.values()):>12,} {sum(en_parquet.values()):>12,}  ok")


if __name__ == "__main__":
    main()
