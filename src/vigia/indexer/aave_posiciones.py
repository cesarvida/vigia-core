"""Posiciones de Aave V3 en un bloque, reconstruidas sumando eventos.

Aave no apunta importes sino saldos escalados: lo depositado y lo debido divididos por un índice que
crece con los intereses (``db/views/04_aave_posiciones.sql``). Cobrar o pagar intereses no cambia el
saldo escalado, solo lo que vale:

    depositado = saldo escalado · índice de liquidez / 10^27
    deuda      = deuda escalada · índice de deuda    / 10^27

Sumar los 19 millones de movimientos tarda unos minutos, así que los saldos ya sumados se guardan en
la tabla ``aave.position_state``. Solo incluye bloques definitivos; los eventos posteriores se suman
al consultar.

Los redondeos son los de ``WadRayMath.sol``: a la mitad hasta la v3.4 y, desde la v3.5, a favor de
Aave. Todo son enteros en unidades mínimas.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from vigia import bd, multicall, progreso
from vigia.bd import Conexion
from vigia.config import BASE
from vigia.indexer import aave, abi
from vigia.indexer.eventos import a_direccion
from vigia.rpc import LlamarLote

RAY = 10**27

V3_5 = 33_885_416
"""Primer bloque de la v3.5 en Base (revisión 9 del Pool). El mismo que en la función SQL
``aave.escalar``."""

TESORERIA = "0xba9424d650a4f5c80a0da641254d1acce2a37057"
"""Adonde manda Aave lo que gana. La vista la da por fija: ``scripts/posiciones_aave.py`` comprueba
que lo sigue siendo para todos los aTokens."""

ESTADO = "estado.aave"
"""Nombre, en la tabla ``progress``, del proceso que pone al día la tabla de estado."""

TOTAL = abi.selector("scaledTotalSupply()")
SALDO = abi.selector("scaledBalanceOf(address)")
DESTINO = abi.selector("RESERVE_TREASURY_ADDRESS()")
INDICE_LIQUIDEZ = abi.selector("getReserveNormalizedIncome(address)")
INDICE_DEUDA = abi.selector("getReserveNormalizedVariableDebt(address)")


@dataclass(frozen=True)
class Posicion:
    """Lo que tiene un usuario en un activo, escalado."""

    activo: bytes
    direccion: bytes
    depositado: int
    deuda: int


@dataclass(frozen=True)
class Fichas:
    """Los dos tokens de un activo: el aToken (lo depositado) y el de deuda."""

    a_token: str
    deuda: str


def a_importe(escalado: int, indice: int, bloque: int, arriba: bool) -> int:
    """Saldo escalado → importe, como ``balanceOf`` del contrato.

    Desde la v3.5, lo depositado se redondea hacia abajo y la deuda hacia arriba (``arriba``).
    """
    if bloque < V3_5:
        return (escalado * indice + RAY // 2) // RAY
    if arriba:
        return -(-escalado * indice // RAY)
    return escalado * indice // RAY


_POSICIONES = """
SELECT reserve, address, sum(scaled_balance), sum(scaled_debt)
FROM (
  SELECT reserve, address, scaled_balance, scaled_debt FROM aave.position_state
  WHERE chain_id = %(red)s AND %(desde)s >= 0
  UNION ALL
  SELECT reserve, address, scaled_balance, scaled_debt
  FROM aave.position_changes(%(desde)s, %(hasta)s)) AS m
GROUP BY reserve, address
HAVING sum(scaled_balance) <> 0 OR sum(scaled_debt) <> 0
"""

_SUMAR = """
INSERT INTO aave.position_state AS s (chain_id, reserve, address, scaled_balance, scaled_debt)
SELECT %(red)s, reserve, address, sum(scaled_balance), sum(scaled_debt)
FROM aave.position_changes(%(desde)s, %(hasta)s)
GROUP BY reserve, address
ON CONFLICT (chain_id, reserve, address) DO UPDATE SET
  scaled_balance = s.scaled_balance + EXCLUDED.scaled_balance,
  scaled_debt = s.scaled_debt + EXCLUDED.scaled_debt
"""


_ATOKENS_DESCONOCIDOS = """
SELECT DISTINCT address FROM events_raw
WHERE chain_id = %(red)s AND topic0 = %(traspaso)s AND block > %(desde)s AND block <= %(hasta)s
  AND address NOT IN (SELECT a_token FROM aave.atokens WHERE chain_id = %(red)s)
"""


def _comprobar_atokens(con: Conexion, tramo: dict[str, int]) -> None:
    """Da error si en el tramo hay traspasos de un aToken que aún no está en ``aave.reserves``.

    La vista solo cuenta los traspasos de los aTokens que conoce: sin esto, los de un activo nuevo
    se perderían sin que se notara, porque en los totales se anulan (lo que uno pierde, otro gana).
    """
    traspaso = bytes.fromhex(aave.ABI["BalanceTransfer"].topic0.removeprefix("0x"))
    filas = con.execute(_ATOKENS_DESCONOCIDOS, {**tramo, "traspaso": traspaso}).fetchall()
    if filas:
        nombres = ", ".join("0x" + bytes(a).hex() for (a,) in filas)
        raise ValueError(
            f"aTokens que no están en aave.reserves: {nombres}. Lee las reglas de Aave"
        )


def _tramo(con: Conexion, hasta: int) -> dict[str, int]:
    """Eventos que hay que sumar para llegar a ``hasta``.

    Desde la tabla de estado o, si ya lo ha pasado, desde el principio (tarda unos minutos).
    """
    estado = progreso.leer(con, ESTADO)
    desde = estado if estado <= hasta else progreso.SIN_EMPEZAR
    return {"red": BASE, "desde": desde, "hasta": hasta}


def avanzar(con: Conexion, hasta: int) -> None:
    """Pone la tabla de estado al día hasta ``hasta``, que tiene que ser un bloque definitivo."""
    with con.transaction():
        # Si otro programa está haciendo lo mismo, espera a que acabe. Leer sí se puede.
        con.execute("LOCK TABLE aave.position_state IN SHARE ROW EXCLUSIVE MODE")
        if progreso.leer(con, ESTADO) >= hasta:
            return
        tramo = _tramo(con, hasta)
        _comprobar_atokens(con, tramo)
        if tramo["desde"] == progreso.SIN_EMPEZAR:
            reiniciar(con)  # por si quedara algo de otra vez
        con.execute(_SUMAR, tramo)
        con.execute("DELETE FROM aave.position_state WHERE scaled_balance = 0 AND scaled_debt = 0")
        negativa = con.execute(
            "SELECT 1 FROM aave.position_state WHERE scaled_balance < 0 OR scaled_debt < 0 LIMIT 1"
        ).fetchone()
        if negativa:
            raise ValueError("Hay posiciones con saldo negativo: faltan eventos")
        progreso.anotar(con, ESTADO, hasta)


def reiniciar(con: Conexion) -> None:
    """Vacía la tabla de estado, para calcularla desde el principio."""
    with con.transaction():
        con.execute("DELETE FROM aave.position_state WHERE chain_id = %s", (BASE,))
        progreso.borrar(con, ESTADO)


def posiciones(con: Conexion, bloque: int) -> list[Posicion]:
    """Posiciones con algo depositado o debido al final de ``bloque``."""
    with bd.mismo_instante(con):
        tramo = _tramo(con, bloque)
        _comprobar_atokens(con, tramo)
        filas = con.execute(_POSICIONES, tramo).fetchall()
    lista = [Posicion(bytes(a), bytes(d), int(s), int(p)) for a, d, s, p in filas]
    if any(p.depositado < 0 or p.deuda < 0 for p in lista):
        raise ValueError("Hay posiciones con saldo negativo: faltan eventos")
    return lista


def fichas(con: Conexion) -> dict[bytes, Fichas]:
    """Activo → sus tokens, según la última lectura de las reglas de Aave."""
    filas = con.execute(
        "SELECT DISTINCT ON (asset) asset, a_token, debt_token FROM aave.reserves"
        " WHERE chain_id = %s ORDER BY asset, block DESC",
        (BASE,),
    )
    return {bytes.fromhex(a.removeprefix("0x")): Fichas(t, d) for a, t, d in filas}


def _argumento(direccion: bytes) -> str:
    return direccion.hex().rjust(64, "0")


def leer_totales(
    llamar: LlamarLote, tokens: Mapping[bytes, Fichas], bloque: int
) -> dict[bytes, tuple[int, int]]:
    """Activo → (total depositado, total debido), escalados, según el contrato."""
    activos = list(tokens)
    lecturas = [(f, TOTAL) for a in activos for f in (tokens[a].a_token, tokens[a].deuda)]
    r = [int(x, 16) for x in multicall.leer_todas(llamar, lecturas, bloque)]
    return {a: (r[2 * i], r[2 * i + 1]) for i, a in enumerate(activos)}


def leer_saldos(
    llamar: LlamarLote,
    tokens: Mapping[bytes, Fichas],
    pares: Sequence[tuple[bytes, bytes]],
    bloque: int,
) -> list[tuple[int, int]]:
    """(depositado, debido) escalados de cada (activo, dirección), según el contrato."""
    lecturas = [
        (f, SALDO + _argumento(d)) for a, d in pares for f in (tokens[a].a_token, tokens[a].deuda)
    ]
    r = [int(x, 16) for x in multicall.leer_todas(llamar, lecturas, bloque)]
    return list(zip(r[::2], r[1::2], strict=True))


def leer_indices(
    llamar: LlamarLote, activos: Sequence[bytes], bloque: int
) -> dict[bytes, tuple[int, int]]:
    """Activo → (índice de liquidez, índice de deuda) en ``bloque``, con los intereses al día."""
    llamadas = [f + _argumento(a) for a in activos for f in (INDICE_LIQUIDEZ, INDICE_DEUDA)]
    r = [int(x, 16) for x in aave.leer_pool(llamar, llamadas, bloque)]
    return {a: (r[2 * i], r[2 * i + 1]) for i, a in enumerate(activos)}


def leer_tesorerias(llamar: LlamarLote, tokens: Mapping[bytes, Fichas], bloque: int) -> set[str]:
    """Adonde manda cada aToken lo que gana Aave (debería ser siempre ``TESORERIA``)."""
    lecturas = [(f.a_token, DESTINO) for f in tokens.values()]
    return {a_direccion(r) for r in multicall.leer_todas(llamar, lecturas, bloque)}
