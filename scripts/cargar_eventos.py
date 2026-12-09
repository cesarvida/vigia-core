"""Carga en PostgreSQL los eventos de un protocolo descargados con descargar_eventos.py.

Uso (desde la raíz de vigia-core, con la base de datos en marcha):
    uv run --env-file .env python scripts/cargar_eventos.py morpho|aave

Es reanudable: solo carga los archivos que falten. Se puede lanzar con la descarga en marcha: carga
los archivos ya terminados. Al acabar compara el recuento de cada tipo de evento en la base de datos
con el de los Parquet cargados. Para Aave hay que ejecutar antes reservas_aave.py.
"""

import os
import sys
import time
from pathlib import Path

from vigia import bd
from vigia.indexer import aave, carga, masiva, mercados, morpho

ABIS = {"morpho": morpho.ABI, "aave": aave.ABI}


def contratos(con: bd.Conexion, protocolo: str) -> list[bytes]:
    if protocolo == "morpho":
        return [bytes.fromhex(morpho.DIRECCION[2:])]
    filas = con.execute("SELECT DISTINCT a_token FROM aave.reserves").fetchall()
    if not filas:
        sys.exit("La tabla aave.reserves está vacía: ejecuta antes scripts/reservas_aave.py")
    return [bytes.fromhex(d[2:]) for d in (aave.POOL, *(f[0] for f in filas))]


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in ABIS:
        sys.exit(f"Indica el protocolo: {' o '.join(ABIS)}")
    protocolo = sys.argv[1]
    carpeta = Path(f"data/{protocolo}_eventos")
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        sys.exit("Falta DATABASE_URL en .env")
    with bd.conectar(url) as con:
        direcciones = contratos(con, protocolo)
        # La lista de archivos se fija al empezar: la descarga puede estar añadiendo más.
        archivos = sorted(carpeta.glob("eventos_*.parquet"))
        rutas = carga.pendientes(con, protocolo, carpeta)
        rutas = [r for r in rutas if r in archivos]
        print(f"Archivos por cargar: {len(rutas)}", flush=True)
        inicio = time.monotonic()
        total = 0
        for i, ruta in enumerate(rutas, 1):
            filas, insertadas = carga.cargar_archivo(con, protocolo, ruta)
            total += filas
            segundos = time.monotonic() - inicio
            print(
                f"{time.strftime('%H:%M:%S')}  {i:>3}/{len(rutas)}  {ruta.name}  "
                f"filas {filas:>8,}  nuevas {insertadas:>8,}  {total / segundos:>8,.0f} filas/s",
                flush=True,
            )
        if protocolo == "morpho":
            print(f"Mercados nuevos en la tabla markets: {mercados.actualizar(con):,}", flush=True)

        print("\nRecuentos (base de datos / Parquet):")
        en_bd = carga.contar_por_topic0(con, direcciones)
        en_parquet = masiva.contar_por_topic0(archivos)
        nombres = {bytes.fromhex(e.topic0[2:]): e.nombre for e in ABIS[protocolo].values()}
        for topic0, n in sorted(en_parquet.items(), key=lambda kv: -kv[1]):
            marca = "ok" if en_bd.get(topic0) == n else "DISTINTO"
            nombre = nombres.get(topic0, topic0.hex())
            print(f"  {nombre:<32} {en_bd.get(topic0, 0):>12,} {n:>12,}  {marca}")
        if en_bd != en_parquet:
            sys.exit("Los recuentos no coinciden")
        print(f"  {'Total':<32} {sum(en_bd.values()):>12,} {sum(en_parquet.values()):>12,}  ok")


if __name__ == "__main__":
    main()
