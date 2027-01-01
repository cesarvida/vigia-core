"""Factor de salud (HF) de una posición, con enteros y los mismos redondeos que el contrato.

El HF compara lo que vale la garantía, rebajada por el umbral de liquidación, con lo que se debe:

    HF = garantía · precio · umbral / deuda

Por debajo de 1, la posición se puede liquidar. Se devuelve en WAD (10^18 = un HF de 1), como lo
da Aave, para poder comparar a la unidad. Sin deuda, ``SIN_DEUDA``, el número que usa Aave.

Decidir si una posición es liquidable exige enteros, no coma flotante (ADR-001 de vigia-core).
"""

from collections.abc import Iterable
from dataclasses import dataclass

WAD = 10**18
SIN_DEUDA = 2**256 - 1
"""HF de quien no debe nada (``type(uint256).max`` en Aave)."""

ESCALA_ORACULO_MORPHO = 10**36
"""Los oráculos de Morpho dan el precio de una unidad mínima de garantía en unidades mínimas de lo
prestado, multiplicado por 10^36."""

PUNTOS_BASICOS = 100_00
"""Aave da los umbrales en puntos básicos: 8300 = 83 %."""


def morpho(garantia: int, deuda: int, precio: int, lltv: int) -> int:
    """HF de una posición de Morpho Blue (``Morpho._isHealthy``).

    ``garantia`` y ``deuda`` en unidades mínimas, la deuda con los intereses al día; ``precio``, el
    ``price()`` del oráculo del mercado; ``lltv``, en WAD. El contrato solo compara lo que se puede
    pedir con lo que se debe, redondeando a la baja lo que se puede pedir.
    """
    if deuda == 0:
        return SIN_DEUDA
    maximo = garantia * precio // ESCALA_ORACULO_MORPHO * lltv // WAD
    return maximo * WAD // deuda


@dataclass(frozen=True)
class SaldoAave:
    """Lo que tiene un usuario de Aave en un activo, ya en importes (no escalados)."""

    depositado: int  # en unidades mínimas
    deuda: int
    garantia: bool  # si lo depositado cuenta como garantía
    precio: int  # del oráculo de Aave: dólares con 8 decimales por unidad entera del activo
    decimales: int
    umbral: int  # de liquidación, en puntos básicos, ya con el del e-Mode si le toca
    premio: int = 0  # del liquidador, igual que el umbral: 10500 = 5 %. 0 si no se ha leído

    @property
    def valor_garantia(self) -> int:
        """En dólares con 8 decimales, hacia abajo. 0 si no cuenta como garantía."""
        if not (self.garantia and self.umbral):
            return 0
        unidad: int = 10**self.decimales
        return self.depositado * self.precio // unidad

    @property
    def valor_deuda(self) -> int:
        """En dólares con 8 decimales, hacia arriba."""
        unidad: int = 10**self.decimales
        return -(-self.deuda * self.precio // unidad)


def aave(saldos: Iterable[SaldoAave]) -> int:
    """HF de una cuenta de Aave V3 (``GenericLogic.calculateUserAccountData``, v3.8).

    Cada activo se pasa a dólares: la garantía, hacia abajo; la deuda, hacia arriba.
    """
    garantia = deuda = 0
    for s in saldos:
        garantia += s.valor_garantia * s.umbral
        deuda += s.valor_deuda
    if deuda == 0:
        return SIN_DEUDA
    return (garantia * WAD + deuda // 2) // deuda // PUNTOS_BASICOS  # wadDiv: a la mitad
