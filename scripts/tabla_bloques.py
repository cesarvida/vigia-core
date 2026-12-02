"""Construye la tabla bloque → marca de tiempo de Base y la guarda en data/bloques_tiempo.parquet.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/tabla_bloques.py [desde] [hasta]

Por defecto cubre el periodo analizado en el plan (26-sep a 27-nov-2026).
"""

import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from vigia.indexer import bloques as B

DESDE, HASTA = 51_810_776, 62_760_776
RUTA = Path("data/bloques_tiempo.parquet")


def fecha(ts: int) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def main() -> None:
    desde = int(sys.argv[1]) if len(sys.argv) > 1 else DESDE
    hasta = int(sys.argv[2]) if len(sys.argv) > 2 else HASTA
    clave = os.environ.get("ALCHEMY_API_KEY", "").strip()
    if not clave:
        sys.exit("Falta ALCHEMY_API_KEY en .env")

    leer = B.lector_rpc(f"https://base-mainnet.g.alchemy.com/v2/{clave}")
    tabla = B.construir_tabla(leer, desde, hasta)
    B.guardar(tabla, RUTA)

    bl, ts = tabla["bloque"].to_list(), tabla["ts"].to_list()
    print(f"Muestras: {tabla.height:,}  ->  {RUTA}")
    print(f"Primer bloque {bl[0]:,}: {fecha(ts[0])}")
    print(f"Último bloque {bl[-1]:,}: {fecha(ts[-1])}")

    ritmos = [(ts[i + 1] - ts[i]) / (bl[i + 1] - bl[i]) for i in range(len(bl) - 1)]
    cambios = [i for i in range(len(ritmos) - 1) if abs(ritmos[i] - ritmos[i + 1]) > 0.5]
    for i in cambios:
        print(
            f"Cambio de ritmo entre los bloques {bl[i + 1]:,} y {bl[i + 2]:,} "
            f"({fecha(ts[i + 1])}): {ritmos[i]:.2f} s -> {ritmos[i + 1]:.2f} s por bloque"
        )
    if not cambios:
        print("Sin cambios de ritmo en el rango.")


if __name__ == "__main__":
    main()
