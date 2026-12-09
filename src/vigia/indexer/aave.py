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

from collections.abc import Iterable
from pathlib import Path

from vigia.config import BASE
from vigia.indexer import abi, vistas
from vigia.indexer.eventos import Evento, a_direccion, palabras
from vigia.indexer.masiva import Filtro
from vigia.rpc import LlamarLote

POOL = "0xA238Dd80C259a72e81d7e4664a9801593F98d1c5"
ABI = abi.cargar(Path(__file__).resolve().parent / "abis" / "aave_v3.json")

EVENTOS_POOL = (
    "Supply",
    "Withdraw",
    "Borrow",
    "Repay",
    "LiquidationCall",
    "ReserveDataUpdated",
    "ReserveUsedAsCollateralEnabled",
    "ReserveUsedAsCollateralDisabled",
    "UserEModeSet",
    "DeficitCreated",
    "DeficitCovered",
    "MintedToTreasury",
)
"""Eventos del Pool que necesita el indexador para reconstruir posiciones."""

EVENTOS_ATOKEN = ("BalanceTransfer",)
"""Traspasos de aTokens entre usuarios: mueven colateral sin que el Pool diga cuánto."""


def leer_pool(llamar: LlamarLote, llamadas: list[str], bloque: int | None = None) -> list[str]:
    """Resultados (hex) de varias llamadas de lectura al Pool, en ``bloque`` o en el último."""
    momento = "latest" if bloque is None else hex(bloque)
    respuestas = llamar([("eth_call", [{"to": POOL, "data": d}, momento]) for d in llamadas])
    resultados = []
    for r in respuestas:
        if r.get("error") or not r.get("result") or r["result"] == "0x":
            raise RuntimeError(f"El Pool de Aave no respondió: {r.get('error')}")
        resultados.append(str(r["result"]))
    return resultados


def reservas(llamar: LlamarLote) -> list[str]:
    """Direcciones de los activos de Aave V3 en Base, en el orden del Pool."""
    [resultado] = leer_pool(llamar, [abi.selector("getReservesList()")])
    _, longitud, *direcciones = palabras(resultado)  # un array: [posición, longitud, elementos...]
    if len(direcciones) != int(longitud, 16):
        raise RuntimeError("Lista de reservas de Aave mal formada")
    return [a_direccion(d) for d in direcciones]


def atokens(llamar: LlamarLote) -> dict[str, str]:
    """Activo → dirección de su aToken."""
    activos = reservas(llamar)
    funcion = abi.selector("getReserveAToken(address)")
    resultados = leer_pool(llamar, [funcion + a.removeprefix("0x").rjust(64, "0") for a in activos])
    return dict(zip(activos, map(a_direccion, resultados), strict=True))


def filtro(direcciones_atokens: Iterable[str]) -> Filtro:
    """Qué eventos descargar: los del Pool y los traspasos de todos los aTokens."""
    return {
        (POOL,): [ABI[n].topic0 for n in EVENTOS_POOL],
        tuple(direcciones_atokens): [ABI[n].topic0 for n in EVENTOS_ATOKEN],
    }


def sql_vistas() -> str:
    """SQL de las vistas ``aave.*``: los eventos del Pool y los traspasos de aTokens.

    Los aTokens se toman de la tabla ``aave.reserves``: si Aave añade un activo, entra solo.
    """
    pool = vistas.un_contrato(POOL)
    fichas = (
        "IN (SELECT decode(substring(a_token FROM 3), 'hex') FROM aave.reserves"
        f" WHERE chain_id = {BASE})"
    )
    return vistas.sql_archivo(
        "aave",
        [vistas.sql_vista("aave", pool, ABI[n], {}) for n in EVENTOS_POOL]
        + [vistas.sql_vista("aave", fichas, ABI[n], {}, "a_token") for n in EVENTOS_ATOKEN],
    )


def evento(nombre: str) -> Evento:
    """El evento del Pool con ese nombre, con la firma del ABI oficial."""
    return Evento(protocolo="aave", direccion=POOL, firma=ABI[nombre].firma)
