"""Reconstruye las posiciones de Morpho Blue en Base en un bloque.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/posiciones_morpho.py [bloque]

Sin bloque, toma el último del que están todos los eventos. Tarda unos segundos; con uno anterior a
los saldos ya sumados (los pone al día scripts/ingesta.py) hay que sumarlo todo, y son dos minutos.

Comprueba que la deuda total de cada mercado coincide con la del contrato en ese bloque: si alguna
no coincide, termina con error y no guarda nada. Guarda data/posiciones/morpho_<bloque>.parquet, con
las cantidades como texto (enteros exactos en unidades mínimas). Para sumar dólares hay que quedarse
con ``mercado_de_fiar``: hay muchos mercados con tokens inventados (``vigia.indexer.fiabilidad``).
"""

import sys
from collections import Counter
from pathlib import Path

import polars as pl

from vigia import bd, config, fuentes, progreso
from vigia.indexer import bloques, fiabilidad
from vigia.indexer import morpho_posiciones as P


def main() -> None:
    if len(sys.argv) > 2 or not all(a.isdecimal() for a in sys.argv[1:]):
        sys.exit("Uso: posiciones_morpho.py [bloque]")
    with bd.conectar(config.variable("DATABASE_URL")) as con:
        ultimo = progreso.leer(con, progreso.eventos("morpho"))
        if ultimo == progreso.SIN_EMPEZAR:
            sys.exit("No hay eventos de Morpho en la base de datos")
        bloque = int(sys.argv[1]) if sys.argv[1:] else ultimo
        if bloque > ultimo:
            sys.exit(f"Los eventos guardados llegan hasta el bloque {ultimo:,}")
        print(f"Bloque {bloque:,}. Sumando los movimientos de cada usuario...", flush=True)
        posiciones = P.posiciones(con, bloque)
        print("Sumando la deuda de cada mercado...", flush=True)
        deudas = P.deudas(con, bloque)
        params = P.parametros(con)
        de_fiar = {
            m
            for (m,) in con.execute(
                "SELECT market_id FROM markets WHERE chain_id = %s AND protocol = 'morpho'"
                " AND status = %s",
                (config.BASE, fiabilidad.OK),
            )
        }

    suma: Counter[bytes] = Counter()
    for p in posiciones:
        suma[p.mercado] += p.participaciones
    if any(suma[m] != d.participaciones for m, d in deudas.items()):
        sys.exit("Las participaciones de los usuarios no suman las del mercado")

    llamar = fuentes.nodo()
    ts = bloques.lector_rpc(llamar)([bloque])[bloque]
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
                "mercado_de_fiar": "0x" + p.mercado.hex() in de_fiar,
                "direccion": "0x" + p.direccion.hex(),
                "garantia": str(p.garantia),
                "participaciones": str(p.participaciones),
                "deuda": str(al_dia[p.mercado].de(p.participaciones) if p.participaciones else 0),
            }
            for p in posiciones
        ]
    ).sort("mercado", "direccion")
    con_deuda = tabla.filter(pl.col("participaciones") != "0")
    ruta = Path(f"data/posiciones/morpho_{bloque}.parquet")
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tabla.write_parquet(ruta)

    fiables = con_deuda.filter("mercado_de_fiar").height
    print(f"Posiciones: {tabla.height:,} ({con_deuda.height:,} con deuda)")
    print(f"Con deuda y en mercados de fiar: {fiables:,}")
    print(f"Usuarios con deuda: {con_deuda['direccion'].n_unique():,}")
    atrasados = sum(
        al_dia[m].activos > deudas[m].activos + deudas[m].activos // 1000 for m in activos
    )
    print(f"Mercados con más de un 0,1 % de intereses sin apuntar: {atrasados:,}")
    print(f"Guardado en {ruta}")


if __name__ == "__main__":
    main()
