"""Crea o pone al día el esquema de la base de datos (ver src/vigia/migraciones.py).

Uso (desde la raíz de vigia-core, con la base de datos en marcha):
    uv run --env-file .env python scripts/migrar.py

Se puede ejecutar siempre que se quiera: si no hay nada pendiente, no hace nada.
``--adoptar N`` es solo para una base de datos creada antes de que hubiera migraciones: da por
aplicadas las N primeras sin ejecutarlas.
"""

import argparse
import time

from vigia import bd, config, migraciones


def main() -> None:
    opciones = argparse.ArgumentParser(description="Pone al día el esquema de la base de datos")
    opciones.add_argument("--adoptar", type=int, default=0, metavar="N")
    adoptar: int = opciones.parse_args().adoptar
    inicio = time.monotonic()
    with bd.conectar(config.variable("DATABASE_URL")) as con:
        aplicados = migraciones.migrar(con, adoptar=adoptar)
    for nombre in aplicados:
        print(f"Aplicado {nombre}")
    if not aplicados:
        print("El esquema ya estaba al día")
    print(f"{time.monotonic() - inicio:.1f} s")


if __name__ == "__main__":
    main()
