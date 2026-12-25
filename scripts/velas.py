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
from datetime import UTC, datetime

from vigia import bd, config
from vigia import velas as V

DESDE = datetime(2025, 1, 1, tzinfo=UTC)
A_LA_VISTA = 5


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
        ver_resumen(con, ahora)
    if fallos:
        consejo = (
            "vuelve a lanzarlo con --repasar, y empezará de nuevo"
            if repasar
            else "vuelve a lanzarlo y seguirá por donde iba"
        )
        sys.exit(f"{fallos} pares sin terminar: {consejo}")


def ver_resumen(con: bd.Conexion, ahora: datetime) -> None:
    print(
        f"\n{'':24}{'velas':>9}{'cubierto':>10}  desde             hasta             huecos > 1 h"
    )
    for par in V.PARES:
        r = V.resumir(con, par, DESDE, ahora)
        print(
            f"{par.bolsa:10}{par.nombre:14}{r.velas:>9,}{r.velas / r.esperadas:>10.1%}"
            f"  {_hora(r.primera)}  {_hora(r.ultima)}  {len(r.huecos)}"
        )
        mayores = sorted(r.huecos, key=lambda h: h[0] - h[1])[:A_LA_VISTA]
        for a, b in mayores:
            print(f"{'':12}{_hora(a)} a {_hora(b)} ({b - a})")


def _hora(t: datetime | None) -> str:
    return f"{t.astimezone(UTC):%Y-%m-%d %H:%M}" if t else "-" * 16


if __name__ == "__main__":
    # En Windows, Ctrl+C no interrumpe la espera a los hilos: seguiría hasta el final. Así corta al
    # momento, y no estropea nada: cada ventana se guarda con una sola orden, entera o nada.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    main()
