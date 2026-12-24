"""Mantiene la base de datos al día con los eventos nuevos. No termina nunca: se para con Ctrl+C.

Uso (desde la raíz de vigia-core, con el histórico ya cargado):
    uv run --env-file .env python scripts/ingesta.py [--cada SEGUNDOS] [--una-vez]

También funciona como servicio, con reinicio automático: docker compose --profile directo up -d
Si se para unas horas o unos días, al volver descarga lo que falte.

También hace las fotos del HF: una por cada hora de la cadena, de las posiciones que deben 100 $ o
más, y la primera de cada día, de todas. Las horas en que está parada se quedan sin foto.
"""

import argparse
import contextlib
import logging
import time

from vigia import config, fuentes
from vigia.indexer.directo import Ingesta

log = logging.getLogger("ingesta")


def main() -> None:
    opciones = argparse.ArgumentParser(description="Ingesta de eventos en directo")
    opciones.add_argument("--cada", type=float, default=60, help="segundos entre vueltas")
    opciones.add_argument("--una-vez", action="store_true", help="da una vuelta y termina")
    args = opciones.parse_args()
    config.iniciar_log()
    ingesta = Ingesta(
        config.variable("DATABASE_URL"),
        fuentes.nodos_de_eventos(),
        fuentes.nodo(),
        nodo_foto=fuentes.nodo_con_prisa,
    )
    if args.una_vez:
        ingesta.vuelta()
        return
    while True:
        try:
            ingesta.vuelta()
        except Exception:  # pase lo que pase, a la vuelta siguiente se vuelve a intentar
            log.exception("La vuelta ha fallado")
        time.sleep(args.cada)


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        main()
