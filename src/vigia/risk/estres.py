"""Prueba de estrés de Morpho Blue y Aave V3: qué pasa si los precios saltan de golpe.

Dos medidas:

- Deuda en riesgo (DaR): la de las posiciones que se podrían liquidar a esos precios.
- Deuda incobrable: la parte que no se recuperaría ni vendiendo toda la garantía.

El liquidador se lleva garantía por lo que paga multiplicado por su premio. Con toda la garantía
recupera, como mucho, ``garantía · precio / premio``; el resto lo pierden los prestamistas.

- **Morpho:** cada mercado tiene una garantía, una deuda y un premio, el LIF. Las cifras van en
  unidades mínimas del token prestado.
- **Aave:** una cuenta mezcla activos, y cada garantía tiene su premio, o el de su e-Mode. Se
  cambian los precios (``precios_tras``), se rehacen los saldos (``fotos.saldos_aave``) y se suma la
  cuenta entera, en dólares con 8 decimales.

Supone un salto instantáneo, sin liquidaciones por el camino: por ese lado, la cifra es prudente. No
cuenta lo que bajaría el precio al vender la garantía: con poca liquidez se puede perder más. Para
eso, en Morpho, está ``venta``: el precio al que se vende, si no es el del oráculo.

Con enteros y los redondeos del contrato, como ``salud``: una posición justo en HF = 1 no es
liquidable.
"""

from collections.abc import Iterable, Mapping, Sequence

from vigia.indexer.mercados import lif_wad
from vigia.risk import salud
from vigia.risk.salud import ESCALA_ORACULO_MORPHO, PUNTOS_BASICOS, WAD, SaldoAave

type Posicion = tuple[int, int]
"""Garantía y deuda, en unidades mínimas; la deuda, con los intereses al día."""


def precio_tras(precio: int, cambio: int) -> int:
    """El precio después de un salto de ``cambio`` puntos básicos: -2000 = cae un 20 %."""
    if cambio < -PUNTOS_BASICOS:
        raise ValueError(f"Un precio no puede caer más del 100 %: {cambio} puntos básicos")
    return precio * (PUNTOS_BASICOS + cambio) // PUNTOS_BASICOS


def precios_tras(precios: Mapping[bytes, int], cambios: Mapping[bytes, int]) -> dict[bytes, int]:
    """Los precios de Aave (activo → dólares) con el salto de cada uno; sin salto, igual."""
    return {activo: precio_tras(p, cambios.get(activo, 0)) for activo, p in precios.items()}


# ------------------------------------------------------------------------------- Morpho Blue


def precio_relativo(precio: int, garantia: int, deuda: int) -> int:
    """El precio de un mercado de Morpho si saltan la garantía y lo prestado, cada uno lo suyo.

    El oráculo da la garantía en unidades del token prestado: si los dos caen lo mismo, no cambia.
    ``garantia`` y ``deuda``, en puntos básicos, como en ``precio_tras``.
    """
    if deuda <= -PUNTOS_BASICOS:
        raise ValueError(f"Lo prestado no puede caer un 100 % o más: {deuda} puntos básicos")
    # Multiplicar antes hace exacta la primera división: se redondea una sola vez
    return precio_tras(precio * PUNTOS_BASICOS, garantia) // (PUNTOS_BASICOS + deuda)


def es_liquidable(garantia: int, deuda: int, precio: int, lltv: int) -> bool:
    """Si el contrato dejaría liquidarla a ese precio (HF < 1)."""
    return salud.morpho(garantia, deuda, precio, lltv) < WAD


def incobrable(garantia: int, deuda: int, precio: int, lltv: int, venta: int | None = None) -> int:
    """Lo que queda sin pagar de una posición si el liquidador se lleva toda la garantía.

    ``precio``, el del oráculo, decide si se puede liquidar. ``venta``, a cuánto se vende de verdad.

    Los dos redondeos hacia arriba son los de ``Morpho.liquidate``. El contrato hace la cuenta en
    participaciones, así que el importe que apunta puede diferir en alguna unidad mínima.
    """
    if not es_liquidable(garantia, deuda, precio, lltv):
        return 0
    valor = -(-garantia * (precio if venta is None else venta) // ESCALA_ORACULO_MORPHO)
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


def deuda_incobrable(
    posiciones: Iterable[Posicion], precio: int, lltv: int, venta: int | None = None
) -> int:
    """La deuda que perderían los prestamistas de ese mercado a ``precio``."""
    return sum(incobrable(garantia, deuda, precio, lltv, venta) for garantia, deuda in posiciones)


def garantia_en_riesgo(posiciones: Iterable[Posicion], precio: int, lltv: int) -> int:
    """Lo que vale, en unidades de lo prestado, toda la garantía de las posiciones liquidables."""
    return sum(
        garantia * precio // ESCALA_ORACULO_MORPHO
        for garantia, deuda in posiciones
        if es_liquidable(garantia, deuda, precio, lltv)
    )


# ----------------------------------------------------------------------------------- Aave V3


def incobrable_aave(saldos: Sequence[SaldoAave]) -> int:
    """Lo que queda sin pagar de una cuenta si se liquidan todas sus garantías.

    Solo cuenta lo que el usuario tiene activado como garantía: lo demás no se le puede quitar. La
    comisión de Aave sale del premio, así que no cambia lo que se pierde.
    """
    if salud.aave(saldos) >= WAD:
        return 0
    recuperado = 0
    for s in saldos:
        if valor := s.valor_garantia:
            if s.premio < PUNTOS_BASICOS:
                raise ValueError(f"Falta el premio del liquidador: {s}")
            recuperado += valor * PUNTOS_BASICOS // s.premio
    return max(0, sum(s.valor_deuda for s in saldos) - recuperado)


def deuda_en_riesgo_aave(cuentas: Iterable[Sequence[SaldoAave]]) -> int:
    """DaR: la deuda entera de las cuentas con HF < 1, también las que ya lo tenían."""
    return sum(s.valor_deuda for saldos in cuentas if salud.aave(saldos) < WAD for s in saldos)


def deuda_incobrable_aave(cuentas: Iterable[Sequence[SaldoAave]]) -> int:
    """La deuda que se perdería. Lo que sobra en una cuenta no paga lo que falta en otra."""
    return sum(map(incobrable_aave, cuentas))
