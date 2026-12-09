"""Mantiene la base de datos al día con los eventos nuevos. No termina nunca: se para con Ctrl+C.

Uso (desde la raíz de vigia-core, con el histórico ya cargado):
    uv run --env-file .env python scripts/ingesta.py [--cada SEGUNDOS] [--una-vez]

También funciona como servicio, con reinicio automático: docker compose --profile directo up -d
Si se para unas horas o unos días, al volver descarga lo que falte.
"""

import argparse
import asyncio
import contextlib
import logging

from vigia import config, fuentes
from vigia.indexer.directo import Ingesta

log = logging.getLogger("ingesta")


async def main() -> None:
    opciones = argparse.ArgumentParser(description="Ingesta de eventos en directo")
    opciones.add_argument("--cada", type=float, default=60, help="segundos entre vueltas")
    opciones.add_argument("--una-vez", action="store_true", help="da una vuelta y termina")
    args = opciones.parse_args()
    config.iniciar_log()
    ingesta = Ingesta(config.variable("DATABASE_URL"), fuentes.cliente_hypersync(), fuentes.nodo())
    if args.una_vez:
        await ingesta.vuelta()
        return
    while True:
        try:
            await ingesta.vuelta()
        except Exception:  # pase lo que pase, a la vuelta siguiente se vuelve a intentar
            log.exception("La vuelta ha fallado")
        await asyncio.sleep(args.cada)


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
