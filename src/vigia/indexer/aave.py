"""Aave V3 en Base: dirección del Pool y eventos, desde el ABI oficial.

Las firmas salen de ``abis/aave_v3.json``, generado por ``scripts/actualizar_abi_aave.py`` a partir
de la etiqueta v3.7.0 del repositorio oficial. En diciembre de 2026 Base ya ejecuta la v3.8
(revisión 12 del Pool), aún sin etiqueta: sus eventos, comprobados en el código verificado del
contrato, son idénticos. Los que usa Vigía tampoco han cambiado desde la v3.0, salvo los de déficit,
que existen desde la v3.3. Así que un solo ABI sirve para todo el histórico.

Aave emite eventos desde dos clases de contrato:
- el **Pool**: depósitos, préstamos, liquidaciones, uso como colateral, e-Mode...
- las **fichas** de cada activo: aToken (lo depositado) y variableDebtToken (lo que se debe).
"""

from pathlib import Path

from vigia.indexer import abi
from vigia.indexer.eventos import Evento

POOL = "0xA238Dd80C259a72e81d7e4664a9801593F98d1c5"
ABI = abi.cargar(Path(__file__).resolve().parent / "abis" / "aave_v3.json")


def evento(nombre: str) -> Evento:
    """El evento del Pool con ese nombre, con la firma del ABI oficial."""
    return Evento(protocolo="aave", direccion=POOL, firma=ABI[nombre].firma)
