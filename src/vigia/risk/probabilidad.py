"""Probabilidad de liquidación de referencia: que el precio toque HF = 1 antes de unas horas.

El precio de la garantía sigue un movimiento browniano geométrico: cambios al azar, sin tendencia y
con volatilidad constante. Solo importan el HF y cuánto se mueve el precio en ese tiempo,
``s = sigma · √días``:

    P = Φ(-ln HF / s + s/2)  +  HF · Φ(-ln HF / s - s/2)

El primer sumando es la probabilidad de acabar por debajo de la barrera; el segundo, la de tocarla y
volver a subir. Cuentan los dos: se liquida al tocar, aunque el precio se recupere después.

Es el listón que tendrá que superar el modelo: no ve saltos, intereses ni lo que haga el usuario.
"""

import numpy as np
from numpy.typing import ArrayLike, NDArray
from scipy.special import ndtr  # Φ, la función de distribución de la normal

HORAS_POR_DIA = 24


def p_liq(hf: ArrayLike, sigma_d: ArrayLike, horas: ArrayLike) -> NDArray[np.float64]:
    """Probabilidad, de 0 a 1, de tocar HF = 1 antes de ``horas``.

    ``hf``, en unidades (1,0 = la barrera), no en WAD. ``sigma_d`` es la volatilidad **diaria**
    (0,04 = 4 %), como la da ``volatilidad.ewma``; si la deuda también se mueve, la del precio de la
    garantía medido en la moneda de la deuda. Los tres argumentos pueden ser números o columnas, y
    se combinan como en NumPy.

    Con un HF de 1 o menos da 1: ya ha llegado a la barrera. Sin deuda (HF infinito) o sin
    movimiento, 0. Si falta un dato (``NaN``) y hace falta para saberlo, ``NaN``: un 0 diría que no
    hay riesgo.
    """
    hf = np.asarray(hf, dtype=np.float64)
    dias = np.asarray(horas, dtype=np.float64) / HORAS_POR_DIA
    s = np.asarray(sigma_d, dtype=np.float64) * np.sqrt(dias)
    s = np.where(s < 0, np.nan, np.abs(s))  # ``abs`` quita el signo a un -0,0, que daría P = 1
    # Dividir por una s de 0 da infinito, que es lo que se quiere: una barrera inalcanzable. Los
    # casos en los que la fórmula no vale se calculan igual y se corrigen después
    with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
        distancia = np.log(hf) / s
        p = ndtr(-distancia + s / 2) + hf * ndtr(-distancia - s / 2)
    p = np.where(hf <= 1, 1.0, np.where(np.isposinf(hf), 0.0, p))
    return np.asarray(np.minimum(p, 1.0))  # el redondeo puede dejarla un pelo por encima
