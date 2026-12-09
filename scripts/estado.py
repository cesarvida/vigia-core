"""¿Está al día la base de datos? Si no lo está, termina con error.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/estado.py

Docker lo ejecuta cada pocos minutos: en «docker compose ps», la ingesta sale como unhealthy si hace
más de media hora que no avanza.
"""

import sys
from datetime import timedelta

from vigia import bd, config

RETRASO_MAXIMO = timedelta(minutes=30)


def main() -> None:
    with bd.conectar(config.variable("DATABASE_URL")) as con:
        filas = con.execute(
            "SELECT process, block, now() - updated_at FROM progress WHERE chain_id = %s"
            " ORDER BY process",
            (config.BASE,),
        ).fetchall()
    for proceso, bloque, retraso in filas:
        minutos = retraso // timedelta(minutes=1)
        print(f"{proceso:<16} hasta el bloque {bloque:>12,}, hace {minutos:,} min")
    if not filas or max(retraso for *_, retraso in filas) > RETRASO_MAXIMO:
        sys.exit("La ingesta está parada")


if __name__ == "__main__":
    main()
