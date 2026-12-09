"""Reconstruye las posiciones de Aave V3 en Base en un bloque.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/posiciones_aave.py [bloque]

Sin bloque, toma el último del que están todos los eventos. Tarda unos segundos; con uno anterior a
los saldos ya sumados (los pone al día scripts/ingesta.py) hay que sumarlo todo, y son unos minutos.

Comprueba con el contrato, en ese bloque, que lo depositado y lo debido de cada activo coincide con
la suma de los usuarios, y que la tesorería de Aave es la que da por hecha la vista. Si algo no
coincide, termina con error y no guarda nada. Guarda data/posiciones/aave_<bloque>.parquet, con los
saldos escalados y lo que valen, como texto (enteros exactos en unidades mínimas).
"""

import sys
from collections import Counter
from pathlib import Path

import polars as pl

from vigia import bd, config, fuentes, progreso
from vigia.indexer import aave_posiciones as P


def main() -> None:
    if len(sys.argv) > 2 or not all(a.isdecimal() for a in sys.argv[1:]):
        sys.exit("Uso: posiciones_aave.py [bloque]")
    with bd.conectar(config.variable("DATABASE_URL")) as con:
        ultimo = progreso.leer(con, progreso.eventos("aave"))
        if ultimo == progreso.SIN_EMPEZAR:
            sys.exit("No hay eventos de Aave en la base de datos")
        bloque = int(sys.argv[1]) if sys.argv[1:] else ultimo
        if bloque > ultimo:
            sys.exit(f"Los eventos guardados llegan hasta el bloque {ultimo:,}")
        print(f"Bloque {bloque:,}. Sumando los movimientos de cada usuario...", flush=True)
        posiciones = P.posiciones(con, bloque)
        tokens = P.fichas(con)
        simbolos: dict[bytes, str] = dict(
            con.execute(
                "SELECT DISTINCT ON (asset) decode(substring(asset FROM 3), 'hex'), symbol"
                " FROM aave.reserves WHERE chain_id = %s ORDER BY asset, block DESC",
                (config.BASE,),
            ).fetchall()
        )

    desconocidos = {p.activo for p in posiciones} - tokens.keys()
    if desconocidos:
        sys.exit(f"Activos sin tokens en aave.reserves: {sorted(a.hex() for a in desconocidos)}")
    depositado: Counter[bytes] = Counter()
    debido: Counter[bytes] = Counter()
    for p in posiciones:
        depositado[p.activo] += p.depositado
        debido[p.activo] += p.deuda

    llamar = fuentes.nodo()
    tesorerias = P.leer_tesorerias(llamar, tokens, bloque)
    if tesorerias != {P.TESORERIA}:
        sys.exit(f"La tesorería de Aave ya no es solo {P.TESORERIA}: {sorted(tesorerias)}")
    totales = P.leer_totales(llamar, tokens, bloque)
    distintos = [a for a in tokens if (depositado[a], debido[a]) != totales[a]]
    for a in distintos:
        print(
            f"  {simbolos[a]}: Vigía {depositado[a]} / {debido[a]},"
            f" contrato {totales[a][0]} / {totales[a][1]}"
        )
    if distintos:
        sys.exit(f"{len(distintos)} activos no coinciden con el contrato")
    print(f"{len(tokens)} activos: lo depositado y lo debido coinciden con el contrato")

    indices = P.leer_indices(llamar, list(tokens), bloque)
    tabla = pl.DataFrame(
        [
            {
                "bloque": bloque,
                "activo": "0x" + p.activo.hex(),
                "simbolo": simbolos[p.activo],
                "direccion": "0x" + p.direccion.hex(),
                "depositado_escalado": str(p.depositado),
                "deuda_escalada": str(p.deuda),
                "depositado": str(P.a_importe(p.depositado, indices[p.activo][0], bloque, False)),
                "deuda": str(P.a_importe(p.deuda, indices[p.activo][1], bloque, True)),
            }
            for p in posiciones
        ]
    ).sort("activo", "direccion")
    ruta = Path(f"data/posiciones/aave_{bloque}.parquet")
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tabla.write_parquet(ruta)

    con_deuda = tabla.filter(pl.col("deuda_escalada") != "0")
    print(f"Posiciones: {tabla.height:,} ({con_deuda.height:,} con deuda)")
    print(f"Usuarios: {tabla['direccion'].n_unique():,}")
    print(f"Usuarios con deuda: {con_deuda['direccion'].n_unique():,}")
    print(f"Guardado en {ruta}")


if __name__ == "__main__":
    main()
