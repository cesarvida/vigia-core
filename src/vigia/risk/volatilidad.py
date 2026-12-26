"""Cuánto se mueve un precio: volatilidad diaria a partir de precios de 5 minutos.

Un 0,04 quiere decir que un día normal el precio se mueve un 4 %, arriba o abajo (una desviación
típica). Hay dos medidas:

- ``realizada``: lo que se ha movido en las últimas 24 horas, o las que se pidan. Todo cuenta igual.
- ``ewma``: pesa más lo reciente. Es la que usa la probabilidad de liquidación de referencia.

Valen para cualquier tabla de precios con las columnas de ``series.ESQUEMA``. Si la deuda también se
mueve, el precio que importa es el de la garantía medido en la moneda de la deuda: un préstamo de
WETH con garantía en wstETH casi no tiene riesgo, aunque ETH se desplome.

**Sin mirar al futuro:** la cifra de las 12:00 solo usa precios de las 12:00 o de antes.

**Con huecos:** si faltan precios, el salto de después se reparte entre el tiempo que pasó. Tratarlo
como un movimiento de 5 minutos dispararía la cifra.
"""

from datetime import timedelta

import polars as pl

DIA = timedelta(days=1)
VIDA_MEDIA = timedelta(hours=48)
"""En cuánto tiempo un movimiento pasa a pesar la mitad.

La λ de 0,94 por hora, la clásica de RiskMetrics, son 11 horas: olvida demasiado deprisa. Con los
precios de 2025, la probabilidad de liquidación a 24 y 72 horas acierta más con 48 horas, en ETH,
BTC y XRP. Entre 48 y 96 horas casi da igual, y 48 reacciona antes."""
CALENTAMIENTO = 4
"""Vidas medias que tienen que pasar para dar la primera cifra de ``ewma``. Al principio depende
demasiado del primer movimiento: después de cuatro, 8 días, solo le queda un 6 % del peso."""


def _movimientos(precios: pl.DataFrame) -> pl.DataFrame:
    """De cada precio al siguiente: el rendimiento logarítmico al cuadrado y los días que pasaron.

    ``edad`` es el tiempo desde el primer precio.
    """
    return precios.select(
        "ts",
        cuadrado=pl.col("precio").log().diff() ** 2,
        dias=pl.col("ts").diff() / DIA,
        edad=pl.col("ts") - pl.col("ts").first(),
    ).drop_nulls()


def ewma(precios: pl.DataFrame, vida_media: timedelta = VIDA_MEDIA) -> pl.DataFrame:
    """``ts`` y ``sigma``, la volatilidad diaria con más peso para lo reciente."""
    varianza = (pl.col("cuadrado") / pl.col("dias")).ewm_mean_by("ts", half_life=vida_media)
    return (
        _movimientos(precios)
        .with_columns(sigma=varianza.sqrt())
        .filter(pl.col("edad") >= CALENTAMIENTO * vida_media)
        .select("ts", "sigma")
    )


def realizada(precios: pl.DataFrame, ventana: timedelta = DIA) -> pl.DataFrame:
    """``ts`` y ``sigma``, la volatilidad diaria de los movimientos de (ts - ventana, ts]."""
    suma = pl.col("cuadrado").rolling_sum_by("ts", ventana)
    dias = pl.col("dias").rolling_sum_by("ts", ventana)
    return (
        _movimientos(precios)
        # La suma móvil resta lo que sale: tras un salto grande puede quedar un pelo por debajo de 0
        .with_columns(sigma=(suma.clip(lower_bound=0) / dias).sqrt())
        .filter(pl.col("edad") >= ventana)
        .select("ts", "sigma")
    )
