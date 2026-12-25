"""Hace el informe de calidad de cada día de la cadena y lo guarda. No termina nunca: Ctrl+C.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/calidad.py [--cada SEGUNDOS] [--una-vez]

También funciona como servicio. Para arrancarlo o actualizarlo sin tocar la ingesta:
    docker compose --profile directo up -d --build calidad

El equipo no tiene que estar siempre encendido: al volver hace, por orden, los de los días que
falten, cuando la ingesta termina de recuperar sus fotos. Tarda de 1 a 3 minutos por día. Lo que ha
salido se ve con scripts/informe_calidad.py.

Con --una-vez sale con 1 si la base de datos no contesta o no deja apuntar algún informe.
"""

import argparse
import contextlib
import logging
import sys
import time
from datetime import UTC, datetime

from vigia import bd, config, fuentes
from vigia.calidad import informes

log = logging.getLogger("calidad")

ESPERA_MAXIMA = 24 * 60 * 60
"""Segundos. Cada fallo seguido que no se pueda ni apuntar dobla la espera, hasta aquí."""


def main() -> None:
    opciones = argparse.ArgumentParser(description="Informes de calidad, día a día")
    opciones.add_argument("--cada", type=float, default=600, help="segundos entre comprobaciones")
    opciones.add_argument("--una-vez", action="store_true", help="hace los que toquen y termina")
    args = opciones.parse_args()
    config.iniciar_log()
    url, llamar, nodos = (
        config.variable("DATABASE_URL"),
        fuentes.nodo(),
        fuentes.nodos_por_separado(),
    )
    fallos = 0
    while True:
        quedan = False
        try:
            # Una conexión cada vez: si la base de datos se reinicia, la siguiente funciona
            with bd.conectar(url) as con:
                quedan = informes.siguiente(con, lambda f: informes.hacer(con, llamar, nodos, f))
                if args.una_vez:  # si uno se ha cortado, los demás también se intentan
                    quedan = bool(informes.tocan(con, datetime.now(UTC)))
            fallos = 0
        except Exception:  # pase lo que pase, más tarde se vuelve a intentar
            log.exception("No se ha podido hacer ni apuntar el informe")
            fallos += 1
            quedan = False
        if quedan:
            continue
        if args.una_vez:
            if fallos:
                sys.exit(1)
            return
        time.sleep(min(args.cada * 2 ** max(fallos - 1, 0), ESPERA_MAXIMA))


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        main()
