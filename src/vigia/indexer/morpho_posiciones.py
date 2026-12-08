"""Posiciones de Morpho Blue en un bloque, reconstruidas sumando eventos.

Cada usuario tiene en cada mercado una garantía y una deuda. La deuda se apunta en participaciones:
los intereses no cambian cuántas tiene, sino lo que vale cada una.

    deuda = participaciones del usuario · deuda total del mercado / participaciones totales

Los intereses solo se apuntan cuando alguien usa el mercado. Para saber la deuda en un bloque
cualquiera hay que añadir los que se han generado desde entonces (``interes_pendiente``).

Las operaciones y los redondeos son los de ``MathLib.sol``, ``SharesMathLib.sol`` y ``Morpho.sol``
(etiqueta v1.0.0). Todo son enteros en unidades mínimas.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from vigia.indexer import abi, morpho
from vigia.indexer.carga import Conexion
from vigia.indexer.eventos import palabras
from vigia.indexer.mercados import WAD
from vigia.rpc import LlamarLote

ACTIVOS_VIRTUALES = 1
PARTICIPACIONES_VIRTUALES = 10**6
"""Las añade el contrato en cada conversión, para que nadie pueda manipular el precio."""

SIN_IRM = bytes(20)
"""Los mercados sin modelo de tipos (dirección cero) no cobran intereses."""

MERCADO = abi.selector("market(bytes32)")
TASA = abi.selector(
    "borrowRateView((address,address,address,address,uint256),"
    "(uint128,uint128,uint128,uint128,uint128,uint128))"
)


@dataclass(frozen=True)
class Posicion:
    mercado: bytes
    direccion: bytes
    participaciones: int
    garantia: int


@dataclass(frozen=True)
class DeudaMercado:
    """Deuda total de un mercado."""

    activos: int
    participaciones: int

    def con_interes(self, interes: int) -> "DeudaMercado":
        return DeudaMercado(self.activos + interes, self.participaciones)

    def de(self, participaciones: int) -> int:
        """Lo que deben esas participaciones, hacia arriba: a favor del protocolo."""
        numerador = participaciones * (self.activos + ACTIVOS_VIRTUALES)
        return -(-numerador // (self.participaciones + PARTICIPACIONES_VIRTUALES))


@dataclass(frozen=True)
class EstadoMercado:
    """Lo que guarda el contrato de un mercado, sin los intereses pendientes."""

    deuda: DeudaMercado
    actualizado: int  # hora Unix en la que se apuntaron los últimos intereses
    palabras: str  # el struct Market entero, en hexadecimal: se le pasa tal cual al IRM


def interes_pendiente(deuda: int, tasa: int, segundos: int) -> int:
    """Interés compuesto de ``deuda`` con esa tasa por segundo (en WAD).

    El contrato aproxima e^x - 1 con los tres primeros términos de su serie: x + x²/2 + x³/6.
    """
    primero = tasa * segundos
    segundo = primero * primero // (2 * WAD)
    tercero = segundo * primero // (3 * WAD)
    return deuda * (primero + segundo + tercero) // WAD


def posiciones(con: Conexion, bloque: int) -> list[Posicion]:
    """Posiciones con deuda o garantía al final de ``bloque``."""
    filas = con.execute(
        "SELECT id, address, sum(borrow_shares), sum(collateral) FROM morpho.position_changes"
        " WHERE block <= %s GROUP BY id, address"
        " HAVING sum(borrow_shares) <> 0 OR sum(collateral) <> 0",
        (bloque,),
    )
    lista = [Posicion(bytes(m), bytes(d), int(p), int(g)) for m, d, p, g in filas]
    if any(p.participaciones < 0 or p.garantia < 0 for p in lista):
        raise ValueError("Hay posiciones con saldo negativo: faltan eventos")
    return lista


def deudas(con: Conexion, bloque: int) -> dict[bytes, DeudaMercado]:
    """Deuda total de cada mercado al final de ``bloque``, sin los intereses pendientes.

    Al devolver un préstamo, el redondeo puede dejar el total en -1. El contrato lo corrige a 0, y
    ese ajuste no sale en ningún evento. Equivale a sumarle lo más bajo que cae el total acumulado.
    """
    filas = con.execute(
        "SELECT id, sum(borrow_assets) - least(0, min(acumulado)), sum(borrow_shares)"
        " FROM (SELECT id, borrow_assets, borrow_shares,"
        "  sum(borrow_assets) OVER (PARTITION BY id ORDER BY block, log_index) AS acumulado"
        "  FROM morpho.debt_changes WHERE block <= %s) AS m"
        " GROUP BY id",
        (bloque,),
    )
    return {bytes(m): DeudaMercado(int(a), int(p)) for m, a, p in filas}


def _llamar(
    llamar: LlamarLote, llamadas: Sequence[tuple[str, str]], bloque: int, palabras_min: int
) -> list[str]:
    """Resultados (hex, sin 0x) de varias lecturas (contrato, datos) en ``bloque``."""
    respuestas = llamar([("eth_call", [{"to": a, "data": d}, hex(bloque)]) for a, d in llamadas])
    resultados = []
    for (contrato, _), r in zip(llamadas, respuestas, strict=True):
        resultado = str(r.get("result") or "").removeprefix("0x")
        if r.get("error") or len(resultado) < 64 * palabras_min:
            raise RuntimeError(f"El contrato {contrato} no respondió: {r.get('error')}")
        resultados.append(resultado)
    return resultados


def leer_estados(
    llamar: LlamarLote, mercados: Sequence[bytes], bloque: int
) -> dict[bytes, EstadoMercado]:
    """Estado de cada mercado según el contrato."""
    resultados = _llamar(
        llamar, [(morpho.DIRECCION, MERCADO + m.hex()) for m in mercados], bloque, 6
    )
    estados = {}
    for m, resultado in zip(mercados, resultados, strict=True):
        _, _, activos, participaciones, actualizado, _ = (int(p, 16) for p in palabras(resultado))
        estados[m] = EstadoMercado(DeudaMercado(activos, participaciones), actualizado, resultado)
    return estados


def parametros(con: Conexion) -> dict[bytes, tuple[bytes, str]]:
    """Mercado → (IRM, struct MarketParams en hexadecimal)."""
    filas = con.execute(
        "SELECT id, loan_token, collateral_token, oracle, irm, lltv FROM morpho.create_market"
    )
    return {
        bytes(m): (
            bytes(irm),
            "".join(bytes(d).hex().rjust(64, "0") for d in (prestado, garantia, oraculo, irm))
            + f"{int(lltv):064x}",
        )
        for m, prestado, garantia, oraculo, irm, lltv in filas
    }


def leer_tasas(
    llamar: LlamarLote,
    params: Mapping[bytes, tuple[bytes, str]],
    estados: Mapping[bytes, EstadoMercado],
    bloque: int,
) -> dict[bytes, int]:
    """Tasa de interés por segundo (en WAD) desde la última vez que se apuntaron intereses."""
    con_irm = [m for m in estados if params[m][0] != SIN_IRM]
    resultados = _llamar(
        llamar,
        [("0x" + params[m][0].hex(), TASA + params[m][1] + estados[m].palabras) for m in con_irm],
        bloque,
        1,
    )
    tasas = dict.fromkeys(estados, 0)
    tasas |= {m: int(r, 16) for m, r in zip(con_irm, resultados, strict=True)}
    return tasas
