"""Enseña cuánto se mueve cada garantía: la volatilidad de ahora y la de desde enero de 2025.

Uso (desde la raíz de vigia-core; unos segundos):
    uv run --env-file .env python scripts/volatilidad.py

Solo lee la base de datos. Para tener lo último, lanza antes ``velas.py`` y ``tasas.py``.
"""

from datetime import UTC, datetime

from vigia import bd, config, cotizaciones
from vigia.risk import volatilidad

DESDE = datetime(2025, 1, 1, tzinfo=UTC)


def main() -> None:
    ahora = datetime.now(UTC)
    print(
        "Volatilidad diaria en %. EWMA pesa más lo reciente; 24 h es lo que se movió en ese día.\n"
    )
    print(f"{'':20}{'EWMA':>8}{'24 h':>8}  {'último precio':18}{'mediana':>8}{'máxima':>8}  cuándo")
    with bd.conectar(config.variable("DATABASE_URL")) as con:
        for receta in cotizaciones.RECETAS.values():
            precios = cotizaciones.en_dolares(con, receta, DESDE, ahora)
            ewma, dia = volatilidad.ewma(precios), volatilidad.realizada(precios)
            if ewma.is_empty() or dia.is_empty():
                print(f"{receta.simbolo:20}  sin precios suficientes")
                continue
            ts, sigma = ewma.row(-1)
            cuando, maxima = ewma.row(ewma["sigma"].arg_max() or 0)
            mediana = ewma["sigma"].quantile(0.5) or 0.0
            print(
                f"{receta.simbolo:20}{sigma:>8.2%}{dia['sigma'][-1]:>8.2%}  {ts:%Y-%m-%d %H:%M}  "
                f"{mediana:>8.2%}{maxima:>8.2%}  {cuando:%Y-%m-%d %H:%M}"
            )


if __name__ == "__main__":
    main()
