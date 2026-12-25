"""¿Está al día la base de datos? Si algún proceso está parado, termina con error.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/estado.py

También dice de qué hora es la última foto del HF y, si el equipo ha estado apagado, cuántas
horas quedan por recuperar.

Docker lo ejecuta cada pocos minutos: en «docker compose ps», la ingesta sale como unhealthy si hace
más de media hora que no avanza (o más tiempo, en lo que no se hace cada minuto: ver
``vigia.progreso``).
"""

import sys
import time
from datetime import UTC, datetime, timedelta

from vigia import bd, config, progreso
from vigia.indexer import fotografiar


def main() -> None:
    with bd.conectar(config.variable("DATABASE_URL")) as con:
        estados = progreso.estados(con)
        foto = fotografiar.ultima_hora(con)
    quedan = 0 if foto is None else int(time.time()) // 3600 - foto
    recuperando = quedan > 1  # con una de retraso es la hora en curso, que aún no es definitiva
    parados = progreso.parados(estados, recuperando)
    for e in estados:
        minutos = e.retraso // timedelta(minutes=1)
        aviso = "  PARADO" if e in parados else ""
        print(f"{e.proceso:<16} hasta el bloque {e.bloque:>12,}, hace {minutos:,} min{aviso}")
    if foto is not None:
        cuando = datetime.fromtimestamp(foto * 3600, UTC)
        linea = f"Última foto: la de las {cuando:%H:00 del %d-%m} (UTC)"
        if recuperando:
            linea += f". Recuperando: quedan unas {quedan} horas (unos {quedan // 3 + 1} min)"
        print(linea)
    if not estados or parados:
        sys.exit("La ingesta está parada")


if __name__ == "__main__":
    main()
