"""Reconstruye las posiciones de Morpho Blue en Base en un bloque.

Uso (desde la raíz de vigia-core, con los eventos cargados hasta ese bloque):
    uv run --env-file .env python scripts/posiciones_morpho.py <bloque>

Comprueba que la deuda total de cada mercado coincide con la del contrato en ese bloque: si alguna
no coincide, termina con error y no guarda nada. Guarda data/posiciones/morpho_<bloque>.parquet, con
las cantidades como texto (enteros exactos en unidades mínimas).
"""

import json
import os
import sys
from collections import Counter
from pathlib import Path

import polars as pl

from vigia import rpc
from vigia.indexer import bloques, carga
from vigia.indexer import morpho_posiciones as P

PROGRESO = Path("data/morpho_eventos/progreso.json")


def main() -> None:
    if len(sys.argv) != 2 or not sys.argv[1].isdecimal():
        sys.exit("Indica el bloque")
    bloque = int(sys.argv[1])
    if bloque >= json.loads(PROGRESO.read_text(encoding="utf-8"))["siguiente_bloque"]:
        sys.exit(f"Los eventos descargados no llegan al bloque {bloque:,}")
    url, clave = (os.environ.get(v, "").strip() for v in ("DATABASE_URL", "ALCHEMY_API_KEY"))
    if not url or not clave:
        sys.exit("Faltan DATABASE_URL o ALCHEMY_API_KEY en .env")
    rpc_url = f"https://base-mainnet.g.alchemy.com/v2/{clave}"
    llamar = rpc.cliente_rpc(rpc_url)
    ts = bloques.lector_rpc(rpc_url)([bloque])[bloque]

    with carga.conectar(url) as con:
        if con.execute("SELECT 1 FROM morpho.position_changes LIMIT 1").fetchone() is None:
            sys.exit("No hay eventos de Morpho en la base de datos")
        print("Sumando los movimientos de cada usuario...", flush=True)
        posiciones = P.posiciones(con, bloque)
        print("Sumando la deuda de cada mercado...", flush=True)
        deudas = P.deudas(con, bloque)
        params = P.parametros(con)

    suma: Counter[bytes] = Counter()
    for p in posiciones:
        suma[p.mercado] += p.participaciones
    if any(suma[m] != d.participaciones for m, d in deudas.items()):
        sys.exit("Las participaciones de los usuarios no suman las del mercado")

    activos = [m for m, d in deudas.items() if d.participaciones]
    estados = P.leer_estados(llamar, activos, bloque)
    distintos = [m for m in activos if estados[m].deuda != deudas[m]]
    for m in distintos[:10]:
        print(f"  0x{m.hex()}: Vigía {deudas[m]}, contrato {estados[m].deuda}")
    if distintos:
        sys.exit(f"{len(distintos)} mercados no coinciden con el contrato")
    print(f"{len(activos):,} mercados con deuda: todos coinciden con el contrato")

    tasas = P.leer_tasas(llamar, params, estados, bloque)
    al_dia = {
        m: deudas[m].con_interes(
            P.interes_pendiente(deudas[m].activos, tasas[m], ts - estados[m].actualizado)
        )
        for m in activos
    }
    tabla = pl.DataFrame(
        [
            {
                "bloque": bloque,
                "mercado": "0x" + p.mercado.hex(),
                "direccion": "0x" + p.direccion.hex(),
                "garantia": str(p.garantia),
                "participaciones": str(p.participaciones),
                "deuda": str(al_dia[p.mercado].de(p.participaciones) if p.participaciones else 0),
            }
            for p in posiciones
        ]
    ).sort("mercado", "direccion")
    ruta = Path(f"data/posiciones/morpho_{bloque}.parquet")
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tabla.write_parquet(ruta)

    con_deuda = tabla.filter(pl.col("participaciones") != "0")
    print(f"Posiciones: {tabla.height:,} ({con_deuda.height:,} con deuda)")
    print(f"Usuarios con deuda: {con_deuda['direccion'].n_unique():,}")
    atrasados = sum(
        al_dia[m].activos > deudas[m].activos + deudas[m].activos // 1000 for m in activos
    )
    print(f"Mercados con más de un 0,1 % de intereses sin apuntar: {atrasados:,}")
    print(f"Guardado en {ruta}")


if __name__ == "__main__":
    main()
