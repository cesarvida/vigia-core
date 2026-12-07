"""Morpho Blue en Base: dirección del contrato y eventos, desde el ABI oficial.

Las firmas salen de ``abis/morpho_blue.json``, generado por ``scripts/actualizar_abi_morpho.py`` a
partir de ``EventsLib.sol`` de la etiqueta v1.0.0 del repositorio oficial (la versión desplegada).
"""

from pathlib import Path

from vigia.indexer import abi, vistas
from vigia.indexer.eventos import Evento
from vigia.indexer.masiva import Filtro

DIRECCION = "0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb"
ABI = abi.cargar(Path(__file__).resolve().parent / "abis" / "morpho_blue.json")

EVENTOS_POSICIONES = (
    "CreateMarket",
    "Supply",
    "Withdraw",
    "Borrow",
    "Repay",
    "SupplyCollateral",
    "WithdrawCollateral",
    "Liquidate",
    "AccrueInterest",
)
"""Los 9 eventos que necesita el indexador para reconstruir mercados y posiciones (plan, 8.2)."""

ESTRUCTURAS = {"marketParams": ("loanToken", "collateralToken", "oracle", "irm", "lltv")}
"""Campos del struct MarketParams (IMorpho.sol), en el orden en que van en ``data``."""


def filtro() -> Filtro:
    """Qué eventos descargar."""
    return {(DIRECCION,): [ABI[n].topic0 for n in EVENTOS_POSICIONES]}


def sql_vistas() -> str:
    """SQL de las vistas ``morpho.*``, una por cada evento de ``EVENTOS_POSICIONES``."""
    contrato = vistas.un_contrato(DIRECCION)
    return vistas.sql_archivo(
        "morpho",
        [vistas.sql_vista("morpho", contrato, ABI[n], ESTRUCTURAS) for n in EVENTOS_POSICIONES],
    )


def evento(nombre: str) -> Evento:
    """El evento de Morpho Blue con ese nombre, con la firma del ABI oficial."""
    return Evento(protocolo="morpho", direccion=DIRECCION, firma=ABI[nombre].firma)
