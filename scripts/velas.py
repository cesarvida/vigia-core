"""Descarga las velas de 5 minutos de Coinbase y Binance, desde enero de 2025.

Uso (desde la raíz de vigia-core; la primera vez tarda unos 10 minutos):
    uv run --env-file .env python scripts/velas.py
    uv run --env-file .env python scripts/velas.py --repasar   # vuelve a pedirlo todo

No hace falta cuenta en ninguna de las dos. Se puede cortar cuando sea: al volver a lanzarlo, sigue
por donde iba. Con ``--repasar`` no: empieza de nuevo, porque no se apunta hasta dónde llegó.

Al final enseña qué hay de cada par y los ratos de más de una hora sin precio.
"""

import argparse
import signal
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta

from vigia import bd, config, series
from vigia import velas as V

DESDE = datetime(2025, 1, 1, tzinfo=UTC)


def main() -> None:
    args = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    args.add_argument("--repasar", action="store_true", help="vuelve a pedir todas las velas")
    repasar: bool = args.parse_args().repasar

    url = config.variable("DATABASE_URL")
    ahora = datetime.now(UTC)
    clientes: dict[V.Bolsa, V.Cliente] = {"coinbase": V.Coinbase(), "binance": V.Binance()}

    def descargar(par: V.Par) -> int:
        with bd.conectar(url) as con:
            return V.descargar(con, clientes[par.bolsa], par, DESDE, ahora, repasar=repasar)

    fallos = 0
    with ThreadPoolExecutor(len(V.PARES)) as hilos:
        tareas = {hilos.submit(descargar, par): par for par in V.PARES}
        for tarea in as_completed(tareas):
            par = tareas[tarea]
            try:
                print(f"{par.bolsa} {par.nombre}: {tarea.result():,} velas nuevas", flush=True)
            except Exception as e:
                fallos += 1
                print(f"{par.bolsa} {par.nombre}: HA FALLADO: {e}", file=sys.stderr, flush=True)

    with bd.conectar(url) as con:
        print(f"\n{series.cabecera()}")
        for par in V.PARES:
            tabla = series.leer(con, par.serie, DESDE, ahora)
            r = series.resumir(tabla, DESDE, ahora, timedelta(seconds=V.VELA))
            print(series.ver_resumen(f"{par.bolsa} {par.nombre}", r))
    if fallos:
        consejo = (
            "vuelve a lanzarlo con --repasar, y empezará de nuevo"
            if repasar
            else "vuelve a lanzarlo y seguirá por donde iba"
        )
        sys.exit(f"{fallos} pares sin terminar: {consejo}")


if __name__ == "__main__":
    # En Windows, Ctrl+C no interrumpe la espera a los hilos: seguiría hasta el final. Así corta al
    # momento, y no estropea nada: cada ventana se guarda con una sola orden, entera o nada.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    main()
