"""Lo lejos que está una posición de liquidarse, y con qué probabilidad llega en unas horas.

Tres medidas, de la más simple a la más completa:

- ``distancia``: cuánto tiene que caer el precio. No sabe si eso es mucho o poco.
- ``z``: esa caída (en logaritmos), medida en lo que el precio suele moverse en ese tiempo.
- ``p_liq``: la probabilidad de referencia, que el precio toque HF = 1 antes de que acabe el plazo.

El HF va en unidades (1,0 = la barrera), no en WAD como lo da ``salud``. Sin deuda, infinito.

El precio de la garantía sigue un movimiento browniano geométrico: cambios al azar, sin tendencia y
con volatilidad constante. Solo importan el HF y cuánto se mueve el precio en ese tiempo,
``s = sigma · √días``:

    z = ln HF / s        P = Φ(-z + s/2)  +  HF · Φ(-z - s/2)

El primer sumando es la probabilidad de acabar por debajo de la barrera; el segundo, la de tocarla y
volver a subir. Cuentan los dos: se liquida al tocar, aunque el precio se recupere después.

Es el listón que tendrá que superar el modelo: no ve saltos, intereses ni lo que haga el usuario.
"""

import numpy as np
from numpy.typing import ArrayLike, NDArray
from scipy.special import ndtr  # Φ, la función de distribución de la normal

HORAS_POR_DIA = 24


def distancia(hf: ArrayLike) -> NDArray[np.float64]:
    """Caída del precio de la garantía que lleva a la liquidación: 0,05 = un 5 %.

    Es exacta con una sola garantía, como en Morpho. En una cuenta de Aave con varias, solo si caen
    todas a la vez: si cae una, aguanta más, y hay que recalcular el HF con ``salud``.

    Si la deuda también se mueve, es la caída del precio de la garantía medido en la moneda de la
    deuda. Por debajo de HF = 1 sale negativa: lo que tendría que subir para volver a 1. Sin deuda
    (HF infinito), 1: ni perdiéndolo todo.
    """
    with np.errstate(divide="ignore"):  # sin garantía (HF = 0), menos infinito
        return np.asarray(1 - 1 / np.asarray(hf, dtype=np.float64))


def _movimiento(sigma_d: ArrayLike, horas: ArrayLike) -> NDArray[np.float64]:
    """``s``: lo que el precio suele moverse en ese tiempo."""
    dias = np.asarray(horas, dtype=np.float64) / HORAS_POR_DIA
    s = np.asarray(sigma_d, dtype=np.float64) * np.sqrt(dias)
    # ``abs`` quita el signo a un -0,0, que cambiaría el de la división. Uno negativo es un error
    return np.where(s < 0, np.nan, np.abs(s))


def z(hf: ArrayLike, sigma_d: ArrayLike, horas: ArrayLike) -> NDArray[np.float64]:
    """A cuántos movimientos normales está la liquidación. Los argumentos, como en ``p_liq``.

    Con 1 o menos está cerca; con 3, lejos. Negativo si el HF ya está por debajo de 1, e infinito si
    no hay deuda o el precio no se mueve.
    """
    hf, s = np.asarray(hf, dtype=np.float64), _movimiento(sigma_d, horas)
    # Dividir por una s de 0 da infinito, que es lo que se quiere: una barrera inalcanzable
    with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
        lejos = np.log(hf) / s
    return np.where(hf == 1, 0.0, np.where(np.isposinf(hf), np.inf, lejos))


def p_liq(hf: ArrayLike, sigma_d: ArrayLike, horas: ArrayLike) -> NDArray[np.float64]:
    """Probabilidad, de 0 a 1, de tocar HF = 1 antes de ``horas``.

    ``sigma_d`` es la volatilidad **diaria** (0,04 = 4 %), como la da ``volatilidad.ewma``; si la
    deuda también se mueve, la del precio de la garantía medido en la moneda de la deuda. Los tres
    argumentos pueden ser números o columnas, y se combinan como en NumPy.

    Con un HF de 1 o menos da 1: ya ha llegado a la barrera. Sin deuda (HF infinito) o sin
    movimiento, 0. Si falta un dato (``NaN``) y hace falta para saberlo, ``NaN``: un 0 diría que no
    hay riesgo.
    """
    hf = np.asarray(hf, dtype=np.float64)
    s, lejos = _movimiento(sigma_d, horas), z(hf, sigma_d, horas)
    # Donde la fórmula no vale se calcula igual y se corrige después
    with np.errstate(invalid="ignore"):
        p = ndtr(-lejos + s / 2) + hf * ndtr(-lejos - s / 2)
    p = np.where(hf <= 1, 1.0, np.where(np.isposinf(hf), 0.0, p))
    return np.asarray(np.minimum(p, 1.0))  # el redondeo puede dejarla un pelo por encima
