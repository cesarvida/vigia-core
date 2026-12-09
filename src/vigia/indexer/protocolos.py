"""Protocolos que sigue Vigía. Para añadir otro basta con apuntarlo aquí.

Cada uno vive en su módulo, porque funcionan de manera distinta, pero todos ofrecen lo mismo: sus
eventos, cuáles hay que descargar y las vistas que los traducen (ADR-001, punto 6).
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from vigia.indexer import aave, morpho
from vigia.indexer.abi import EventoAbi
from vigia.indexer.masiva import Filtro
from vigia.rpc import LlamarLote


@dataclass(frozen=True)
class Protocolo:
    nombre: str  # también es el esquema de sus vistas en la base de datos
    abi: Mapping[str, EventoAbi]
    filtro: Callable[[LlamarLote], Filtro]
    """Qué eventos descargar. Pide un nodo porque los contratos de Aave se leen de la blockchain."""
    sql_vistas: Callable[[], str]

    @property
    def eventos(self) -> dict[bytes, str]:
        """topic0 → nombre del evento."""
        return {bytes.fromhex(e.topic0[2:]): e.nombre for e in self.abi.values()}


PROTOCOLOS = {
    p.nombre: p
    for p in (
        Protocolo("morpho", morpho.ABI, lambda _: morpho.filtro(), morpho.sql_vistas),
        Protocolo(
            "aave",
            aave.ABI,
            lambda llamar: aave.filtro(aave.atokens(llamar).values()),
            aave.sql_vistas,
        ),
    )
}
