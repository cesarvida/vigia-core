"""¿Está al día la base de datos? Si algún proceso está parado, termina con error.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/estado.py

Docker lo ejecuta cada pocos minutos: en «docker compose ps», la ingesta sale como unhealthy si hace
más de media hora que no avanza (o más tiempo, en lo que no se hace cada minuto: ver
``vigia.progreso``).
"""

import sys
from datetime import timedelta

from vigia import bd, config, progreso


def main() -> None:
    with bd.conectar(config.variable("DATABASE_URL")) as con:
        estados = progreso.estados(con)
    for e in estados:
        minutos = e.retraso // timedelta(minutes=1)
        aviso = "  PARADO" if e.parado else ""
        print(f"{e.proceso:<16} hasta el bloque {e.bloque:>12,}, hace {minutos:,} min{aviso}")
    if not estados or any(e.parado for e in estados):
        sys.exit("La ingesta está parada")


if __name__ == "__main__":
    main()
