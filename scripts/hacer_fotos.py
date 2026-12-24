"""Hace una foto del HF de las posiciones con deuda y la guarda en ``positions_snapshot``.

La ingesta en directo ya las hace sola: esto es para sacar una a mano, por ejemplo al probar un
cambio. Una hecha a mano cuenta como la de su hora.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/hacer_fotos.py [--todas]

Sin ``--todas``, las posiciones que deben 100 $ o más (la foto de cada hora); con ``--todas``,
también las demás (la de una vez al día). La foto es del bloque hasta el que la ingesta ha sumado
los saldos, así que repetirla antes de que avance no añade nada.
"""

import sys
import time

from vigia import bd, config, fuentes
from vigia.indexer import fotografiar


def main() -> None:
    if sys.argv[1:] not in ([], ["--todas"]):
        sys.exit("Uso: hacer_fotos.py [--todas]")
    config.iniciar_log()
    minimo = 0.0 if sys.argv[1:] else fotografiar.MINIMO_CADA_HORA
    inicio = time.monotonic()
    with bd.conectar(config.variable("DATABASE_URL")) as con:
        fotografiar.tomar(con, fuentes.nodo(), minimo)
    print(f"Tiempo: {time.monotonic() - inicio:.1f} s")


if __name__ == "__main__":
    main()
