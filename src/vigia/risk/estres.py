"""Prueba de estrés de un mercado de Morpho Blue: qué pasa si el precio salta de golpe.

Dos medidas, las dos en unidades mínimas del token prestado:

- ``deuda_en_riesgo`` (DaR): la deuda de las posiciones que se podrían liquidar a ese precio.
- ``deuda_incobrable``: la parte que no se recuperaría ni vendiendo toda la garantía.

El liquidador se lleva garantía por lo que paga multiplicado por su premio, el LIF. Con toda la
garantía recupera, como mucho, ``garantía · precio / LIF``; el resto lo pierden los prestamistas.

Supone un salto instantáneo, sin liquidaciones por el camino: por ese lado, la cifra es prudente. No
cuenta lo que bajaría el precio al vender la garantía: con poca liquidez se puede perder más.

Con enteros y los redondeos del contrato, como ``salud``: una posición justo en HF = 1 no es
liquidable.
"""

from collections.abc import Iterable

from vigia.indexer.mercados import lif_wad
from vigia.risk import salud
from vigia.risk.salud import ESCALA_ORACULO_MORPHO, PUNTOS_BASICOS, WAD

type Posicion = tuple[int, int]
"""Garantía y deuda, en unidades mínimas; la deuda, con los intereses al día."""


def precio_tras(precio: int, cambio: int) -> int:
    """El precio después de un salto de ``cambio`` puntos básicos: -2000 = cae un 20 %."""
    if cambio < -PUNTOS_BASICOS:
        raise ValueError(f"Un precio no puede caer más del 100 %: {cambio} puntos básicos")
    return precio * (PUNTOS_BASICOS + cambio) // PUNTOS_BASICOS


def es_liquidable(garantia: int, deuda: int, precio: int, lltv: int) -> bool:
    """Si el contrato dejaría liquidarla a ese precio (HF < 1)."""
    return salud.morpho(garantia, deuda, precio, lltv) < WAD


def incobrable(garantia: int, deuda: int, precio: int, lltv: int) -> int:
    """Lo que queda sin pagar de una posición si el liquidador se lleva toda la garantía.

    Los dos redondeos hacia arriba son los de ``Morpho.liquidate``. El contrato hace la cuenta en
    participaciones, así que el importe que apunta puede diferir en alguna unidad mínima.
    """
    if not es_liquidable(garantia, deuda, precio, lltv):
        return 0
    valor = -(-garantia * precio // ESCALA_ORACULO_MORPHO)
    pagado = -(-valor * WAD // lif_wad(lltv))
    return max(0, deuda - pagado)


def deuda_en_riesgo(posiciones: Iterable[Posicion], precio: int, lltv: int) -> int:
    """DaR: la deuda entera de las posiciones liquidables a ``precio``.

    Incluye las que ya lo eran antes del salto. Las posiciones son de un mismo mercado: comparten
    precio, LLTV y token prestado. Para sumar mercados hay que pasar antes a dólares.
    """
    return sum(
        deuda for garantia, deuda in posiciones if es_liquidable(garantia, deuda, precio, lltv)
    )


def deuda_incobrable(posiciones: Iterable[Posicion], precio: int, lltv: int) -> int:
    """La deuda que perderían los prestamistas de ese mercado a ``precio``."""
    return sum(incobrable(garantia, deuda, precio, lltv) for garantia, deuda in posiciones)
