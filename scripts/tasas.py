"""Lee cada hora el tipo de cambio de las garantías que no cotizan en bolsa, desde enero de 2025.

Uso (desde la raíz de vigia-core; la primera vez tarda una media hora):
    uv run --env-file .env python scripts/tasas.py
    uv run --env-file .env python scripts/tasas.py --repasar   # vuelve a leerlo todo

Usa nodos públicos, sin cuenta y sin gastar la cuota de Alchemy. Necesita los eventos de Aave en la
base de datos, para saber qué bloque había a cada hora. Se puede cortar cuando sea: al volver a
lanzarlo, sigue por donde iba. Con ``--repasar`` no: empieza de nuevo.

Al final enseña qué hay de cada tasa y del precio en dólares de cada garantía.
"""

import argparse
from datetime import UTC, datetime

from vigia import bd, config, cotizaciones, fuentes, series
from vigia import tasas as T

DESDE = datetime(2025, 1, 1, tzinfo=UTC)


def main() -> None:
    args = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    args.add_argument("--repasar", action="store_true", help="vuelve a leer todas las horas")
    repasar: bool = args.parse_args().repasar

    ahora = datetime.now(UTC)
    with bd.conectar(config.variable("DATABASE_URL")) as con:
        n = T.descargar(
            con,
            fuentes.nodo_historico(),
            T.TASAS,
            DESDE,
            ahora,
            repasar=repasar,
            avisar=lambda hora: print(f"hasta el {hora:%Y-%m-%d %H:%M}", flush=True),
        )
        print(f"{n:,} tasas nuevas, cambiadas o borradas\n\n{series.cabecera()}")
        for t in T.TASAS:
            r = series.resumir(series.leer(con, t.serie, DESDE, ahora), DESDE, ahora, T.HORA)
            print(series.ver_resumen(t.nombre, r))
        # Un precio sirve una hora: si falta una fila, es que ya había pasado ese tiempo
        print(f"\nEn dólares, cada 5 minutos\n{series.cabecera('ratos sin precio')}")
        for receta in cotizaciones.RECETAS.values():
            tabla = cotizaciones.en_dolares(con, receta, DESDE, ahora)
            r = series.resumir(tabla, DESDE, ahora, cotizaciones.CADA, hueco=cotizaciones.CADA)
            print(series.ver_resumen(receta.simbolo, r))


if __name__ == "__main__":
    main()
