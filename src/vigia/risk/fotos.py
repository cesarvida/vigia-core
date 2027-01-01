"""Las cifras de una foto de una posición: garantía, deuda, su valor en dólares y el HF.

Funciones puras: reciben lo leído de la base de datos y del nodo en un mismo bloque y no leen nada.
El examen del HF (``scripts/examen_hf.py``) saca de aquí los saldos de Aave y los intereses de
Morpho; compara con la cadena el HF, no los dólares.

El HF se decide con enteros (``vigia.risk.salud``). Los importes y los dólares van en coma
flotante, como en la tabla ``positions_snapshot``: sirven para ordenar, mostrar y entrenar.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from vigia.indexer import aave_posiciones, morpho_posiciones
from vigia.risk import salud

USD_AAVE = 10**8
"""El oráculo de Aave da los precios en dólares con 8 decimales."""

BAJO_UNO = 1 - 2**-24
"""El mayor número menor que 1 que cabe en una columna ``real``."""


@dataclass(frozen=True)
class Cifras:
    """Las columnas de una foto en ``positions_snapshot``."""

    garantia: float | None
    """En unidades del token. None en Aave: una cuenta mezcla varios tokens."""
    deuda: float | None
    """Igual que ``garantia``."""
    garantia_usd: float | None
    """None si no se sabe el precio en dólares: el HF no lo necesita."""
    deuda_usd: float | None
    """Igual que ``garantia_usd``."""
    hf: float | None
    """None si no debe nada."""


def _hf(hf: int) -> float | None:
    """De WAD a coma flotante, sin que un HF menor que 1 llegue a verse como 1.

    Con HF < 1 se puede liquidar, y ``WAD - 1`` en coma flotante sería ``1.0``.
    """
    if hf == salud.SIN_DEUDA:
        return None
    return min(hf / salud.WAD, BAJO_UNO) if hf < salud.WAD else hf / salud.WAD


# ------------------------------------------------------------------------------- Morpho Blue


def deuda_al_dia(
    deuda: morpho_posiciones.DeudaMercado, tasa: int, segundos: int
) -> morpho_posiciones.DeudaMercado:
    """La deuda total de un mercado con los intereses que el contrato aún no ha apuntado.

    ``tasa``: por segundo y en WAD (``morpho_posiciones.leer_tasas``). ``segundos``: los que van
    desde la última vez que los apuntó (``EstadoMercado.actualizado``) hasta el bloque. Si son
    negativos, el estado y el bloque no salen de la misma lectura: ``ValueError``.
    """
    if segundos < 0:
        raise ValueError(f"El estado del mercado es {-segundos} s posterior al bloque")
    return deuda.con_interes(morpho_posiciones.interes_pendiente(deuda.activos, tasa, segundos))


def morpho(
    garantia: int,
    deuda: int,
    precio: int,
    lltv: int,
    decimales_garantia: int,
    decimales_prestado: int,
    usd_prestado: float | None,
) -> Cifras:
    """Las cifras de una posición de Morpho Blue.

    Entradas:

    - ``garantia`` y ``deuda``: en unidades mínimas; la deuda, con los intereses al día.
    - ``precio``: el ``price()`` del oráculo del mercado, o sea, cuántas unidades mínimas del token
      prestado vale una unidad mínima de garantía, multiplicado por
      ``salud.ESCALA_ORACULO_MORPHO``.
    - ``lltv``: en WAD.
    - ``decimales_garantia`` y ``decimales_prestado``: los de cada token.
    - ``usd_prestado``: lo que vale en dólares una unidad entera del token prestado; None si no se
      sabe.

    Salida (todo, también cuando no hay deuda):

    - ``garantia`` y ``deuda``: en unidades enteras de cada token, con sus decimales.
    - ``garantia_usd``: lo que vale la garantía **según el oráculo del mercado**, pasado a dólares
      con ``usd_prestado``. Así usa el mismo precio que el HF.
    - ``deuda_usd``: la deuda en dólares.
    - ``hf``: el de ``salud.morpho``, pasado de WAD con ``_hf``.

    Sin ``usd_prestado``, ``garantia_usd`` y ``deuda_usd`` son None y lo demás no cambia.
    """
    unidad_prestado = 10**decimales_prestado
    deuda_entera = deuda / unidad_prestado
    # El oráculo valora la garantía en unidades mínimas del token prestado: se divide por los
    # decimales de este, no por los de la garantía. Una sola división, para redondear una vez.
    valor = garantia * precio / (salud.ESCALA_ORACULO_MORPHO * unidad_prestado)
    return Cifras(
        garantia=garantia / 10**decimales_garantia,
        deuda=deuda_entera,
        garantia_usd=None if usd_prestado is None else valor * usd_prestado,
        deuda_usd=None if usd_prestado is None else deuda_entera * usd_prestado,
        hf=_hf(salud.morpho(garantia, deuda, precio, lltv)),
    )


# ------------------------------------------------------------------------------------ Aave V3


def saldos_aave(
    posiciones: Iterable[aave_posiciones.Posicion],
    indices: Mapping[bytes, tuple[int, int]],
    precios: Mapping[bytes, int],
    reglas: aave_posiciones.Reglas,
    bloque: int,
) -> list[salud.SaldoAave]:
    """Los saldos escalados de una cuenta, en importes de ``bloque`` y con las reglas que le tocan.

    ``indices``: activo → (de liquidez, de deuda), con los intereses hasta ``bloque``
    (``aave_posiciones.leer_indices``). ``precios``: los del oráculo de Aave.
    """
    saldos = []
    for q in posiciones:
        umbral, premio = reglas.umbral_y_premio(q.activo, q.emode)
        saldo = salud.SaldoAave(
            depositado=aave_posiciones.a_importe(q.depositado, indices[q.activo][0], bloque, False),
            deuda=aave_posiciones.a_importe(q.deuda, indices[q.activo][1], bloque, True),
            garantia=q.garantia,
            precio=precios[q.activo],
            decimales=reglas.decimales[q.activo],
            umbral=umbral,
            premio=premio,
        )
        saldos.append(saldo)
    return saldos


def aave(saldos: Sequence[salud.SaldoAave]) -> Cifras:
    """Las cifras de una cuenta de Aave V3: una foto por cuenta, con todos sus activos.

    En ``garantia_usd`` solo cuenta lo que cuenta en el HF: lo depositado que el usuario tiene
    activado como garantía y con un umbral de liquidación mayor que cero.
    """

    def dolares(importe: int, s: salud.SaldoAave) -> float:
        return importe / 10.0**s.decimales * s.precio / USD_AAVE

    return Cifras(
        garantia=None,
        deuda=None,
        garantia_usd=sum(
            (dolares(s.depositado, s) for s in saldos if s.garantia and s.umbral), 0.0
        ),
        deuda_usd=sum((dolares(s.deuda, s) for s in saldos), 0.0),
        hf=_hf(salud.aave(saldos)),
    )
