"""Avisa por Telegram si Vigía deja de funcionar, y cuando se arregla. No termina nunca: Ctrl+C.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/avisos.py --chats      # quién ha escrito al bot
    uv run --env-file .env python scripts/avisos.py --probar     # envía un mensaje de prueba
    uv run --env-file .env python scripts/avisos.py [--resumen HORA]

Para prepararlo: crear un bot con @BotFather, poner su clave en ``TELEGRAM_BOT_TOKEN`` (.env),
escribirle cualquier cosa y poner en ``TELEGRAM_CHAT_ID`` el número que dice ``--chats``.

Apagar o suspender el equipo no es una avería: solo cuenta el tiempo que está despierto y, para
lo que necesita Internet, con conexión. Qué se vigila y con qué límites, en ``vigia.vigilante``. Una
vez al día, a partir de la hora de ``--resumen`` (la de España), manda además cómo va todo.
"""

import argparse
import contextlib
import logging
import sys
import time
from datetime import datetime
from pathlib import Path

from vigia import bd, config
from vigia.alerts.telegram import NoEntregado, Telegram
from vigia.vigilante import Lectura, Vigilante, leer

log = logging.getLogger("avisos")

CADA = 60
"""Segundos entre dos vueltas. ``vigilante.PASO_MAXIMO`` cuenta con esto."""


def main() -> None:
    opciones = argparse.ArgumentParser(description="Avisos al operador por Telegram")
    opciones.add_argument("--resumen", type=int, default=9, help="hora del resumen diario")
    opciones.add_argument("--copias", type=Path, default=Path("data/copias"))
    opciones.add_argument("--subida", type=Path, default=Path("data/nube/subida"))
    opciones.add_argument("--memoria", type=Path, default=Path("data/avisos/memoria.json"))
    opciones.add_argument("--chats", action="store_true", help="quién ha escrito al bot, y termina")
    opciones.add_argument("--probar", action="store_true", help="envía un mensaje y termina")
    args = opciones.parse_args()
    config.iniciar_log()
    clave = config.variable("TELEGRAM_BOT_TOKEN")
    try:
        if args.chats:
            chats = Telegram(clave).conversaciones()
            for numero, nombre in chats.items():
                print(f"TELEGRAM_CHAT_ID={numero}  # {nombre}")  # se puede pegar en .env
            if not chats:
                sys.exit("Nadie ha escrito al bot en las últimas 24 horas: escríbele y repite")
            return
        telegram = Telegram(clave, config.variable("TELEGRAM_CHAT_ID"))
        if args.probar:
            return telegram.enviar("Vigía puede escribirte por aquí.")
    except NoEntregado as e:
        sys.exit(str(e))
    url = config.variable("DATABASE_URL")

    def mirar(ahora: datetime, informes_desde: datetime) -> Lectura:
        # Una conexión cada vez: si la base de datos se reinicia, la siguiente funciona
        with bd.conectar(url) as con:
            con.execute("SET default_transaction_read_only = on")
            con.execute("SET statement_timeout = '20s'")
            return leer(con, args.copias, ahora, informes_desde, args.subida)

    vigilante = Vigilante(mirar, telegram, args.memoria, args.resumen)
    while True:
        try:
            vigilante.vuelta()
        except Exception:  # pase lo que pase, se vuelve a intentar. Sin memoria nueva, Docker avisa
            log.exception("La vuelta ha fallado")
        time.sleep(CADA)


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        main()
