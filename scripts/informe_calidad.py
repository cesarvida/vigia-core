"""Informe de calidad de un día de la cadena. Solo lee: no cambia nada.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/informe_calidad.py [AAAA-MM-DD]

Sin fecha, el de ayer (UTC). Comprueba (``vigia.calidad``):

- que nuestros eventos de ese día explican, a la unidad, lo que ha cambiado en los contratos de
  Morpho Blue y Aave V3;
- que el HF de 200 posiciones de la foto completa del día (la mitad, de las que están al borde) es
  el de los contratos, con menos de un 0,1 % de diferencia. Los días anteriores a la primera foto se
  quedan sin este control.

Vale para cualquier día pasado, pero hace falta un nodo que guarde el estado antiguo (Alchemy). Si
algo no cuadra, termina con error.
"""

import sys
from datetime import UTC, date, datetime, timedelta

from vigia import bd, calidad, config, fuentes, progreso
from vigia.indexer import bloques

EJEMPLOS = 10
"""Fallos de cada control que se escriben."""


def main() -> None:
    try:
        [fecha] = map(date.fromisoformat, sys.argv[1:]) if sys.argv[1:] else [None]
    except ValueError:
        sys.exit("Uso: informe_calidad.py [AAAA-MM-DD]")
    fecha = fecha or datetime.now(UTC).date() - timedelta(days=1)
    llamar = fuentes.nodo()
    with bd.conectar(config.variable("DATABASE_URL")) as con:
        tope = min(progreso.leer(con, progreso.eventos(p)) for p in ("morpho", "aave"))
        if tope == progreso.SIN_EMPEZAR:
            sys.exit("No hay eventos en la base de datos")
        try:
            d = calidad.dia(bloques.lector_rpc(llamar), fecha, tope)
        except ValueError:
            sys.exit(f"Los eventos guardados no llegan al final del {fecha:%d-%m-%Y} (UTC)")
        print(f"Calidad del {fecha:%d-%m-%Y} (bloques {d.antes + 1:,} a {d.ultimo:,})", flush=True)
        controles = calidad.revisar(con, llamar, d)
        if not calidad.hay_fotos(con, d):
            print("Ese día aún no se hacían fotos: no se comprueba el HF")
    for c in controles:
        print(f"{'BIEN ' if c.bien else 'FALLO'}  {c.nombre}: {c.revisados:,} revisados")
        for fallo in c.fallos[:EJEMPLOS]:
            print(f"         {fallo}")
        if len(c.fallos) > EJEMPLOS:
            print(f"         ... y {len(c.fallos) - EJEMPLOS:,} más")
    mal = sum(not c.bien for c in controles)
    if mal:
        sys.exit(f"Resultado: {mal} controles no pasan")
    print("Resultado: todo cuadra")


if __name__ == "__main__":
    main()
