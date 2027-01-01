"""Posiciones de Aave V3 en un bloque, reconstruidas sumando eventos.

Aave no apunta importes sino saldos escalados: lo depositado y lo debido divididos por un índice que
crece con los intereses (``db/views/04_aave_posiciones.sql``). Cobrar o pagar intereses no cambia el
saldo escalado, solo lo que vale:

    depositado = saldo escalado · índice de liquidez / 10^27
    deuda      = deuda escalada · índice de deuda    / 10^27

Sumar los 19 millones de movimientos tarda unos minutos, así que los saldos ya sumados se guardan en
la tabla ``aave.position_state``. Solo incluye bloques definitivos; los eventos posteriores se suman
al consultar.

Para el factor de salud hace falta además saber qué depósitos cuentan como garantía y en qué
categoría e-Mode está cada usuario (``db/views/05_aave_garantias.sql``). No se suman: vale el último
cambio. Se guardan en ``aave.collateral_state`` y ``aave.emode_state``, hasta el mismo bloque.

Los redondeos son los de ``WadRayMath.sol``: a la mitad hasta la v3.4 y, desde la v3.5, a favor de
Aave. Todo son enteros en unidades mínimas.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from vigia import bd, multicall, progreso
from vigia.bd import Conexion
from vigia.config import BASE
from vigia.indexer import aave, abi
from vigia.indexer.aave_reservas import EMode, Reserva
from vigia.indexer.eventos import a_direccion, palabras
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
DESTINO = abi.selector("RESERVE_TREASURY_ADDRESS()")
INDICE_LIQUIDEZ = abi.selector("getReserveNormalizedIncome(address)")
INDICE_DEUDA = abi.selector("getReserveNormalizedVariableDebt(address)")
CONFIGURACION = abi.selector("getUserConfiguration(address)")
EMODE = abi.selector("getUserEMode(address)")
PROVEEDOR = abi.selector("ADDRESSES_PROVIDER()")
ORACULO = abi.selector("getPriceOracle()")
PRECIO = abi.selector("getAssetPrice(address)")
CUENTA = abi.selector("getUserAccountData(address)")


@dataclass(frozen=True)
class Posicion:
    """Lo que tiene un usuario en un activo, escalado.

    ``garantia``: si lo depositado cuenta como garantía. ``emode``: la categoría e-Mode del usuario
    (0 si no tiene).
    """

    activo: bytes
    direccion: bytes
    depositado: int
    deuda: int
    garantia: bool
    emode: int


@dataclass(frozen=True)
class Fichas:
    """El aToken (lo depositado) y el token de deuda de un activo, y su número en el Pool."""

    a_token: str
    deuda: str
    numero: int


@dataclass(frozen=True)
class Reglas:
    """Lo que hace falta para el HF y el estrés, según la última lectura de las reglas de Aave.

    Umbral de liquidación y premio del liquidador, en puntos básicos (el premio, con el 100 %).
    """

    liquidacion: dict[bytes, tuple[int, int]]  # activo → (umbral, premio)
    decimales: dict[bytes, int]
    emodes: dict[int, tuple[int, int, frozenset[bytes]]]
    """Categoría → (umbral, premio, activos de garantía)."""

    def umbral_y_premio(self, activo: bytes, emode: int) -> tuple[int, int]:
        """Los de la categoría e-Mode si el activo es garantía en ella; si no, los del activo."""
        if emode in self.emodes:
            umbral, premio, garantias = self.emodes[emode]
            if activo in garantias:
                return umbral, premio
        return self.liquidacion[activo]

    def umbral(self, activo: bytes, emode: int) -> int:
        return self.umbral_y_premio(activo, emode)[0]


def _a_bytes(direccion: str) -> bytes:
    return bytes.fromhex(direccion.removeprefix("0x"))


def reglas(con: Conexion, bloque: int) -> Reglas | None:
    """Umbrales, premios, decimales y categorías e-Mode vigentes en ``bloque`` (sin los retirados).

    None si las reglas guardadas empiezan después: su historia completa aún no se guarda.
    """
    params = {"red": BASE, "bloque": bloque}
    activos = con.execute(
        "SELECT * FROM (SELECT DISTINCT ON (asset) asset, liquidation_threshold,"
        " liquidation_bonus, decimals, retired FROM aave.reserves"
        " WHERE chain_id = %(red)s AND block <= %(bloque)s"
        " ORDER BY asset, block DESC) AS r WHERE NOT retired",
        params,
    ).fetchall()
    categorias = con.execute(
        "SELECT * FROM (SELECT DISTINCT ON (category) category, liquidation_threshold,"
        " liquidation_bonus, collateral, retired FROM aave.emodes"
        " WHERE chain_id = %(red)s AND block <= %(bloque)s"
        " ORDER BY category, block DESC) AS e WHERE NOT retired",
        params,
    ).fetchall()
    if not activos:
        return None
    return Reglas(
        liquidacion={_a_bytes(a): (u, p) for a, u, p, _, _ in activos},
        decimales={_a_bytes(a): d for a, _, _, d, _ in activos},
        emodes={c: (u, p, frozenset(map(_a_bytes, g))) for c, u, p, g, _ in categorias},
    )


def reglas_de(reservas: Sequence[Reserva], emodes: Sequence[EMode]) -> Reglas:
    """Las mismas reglas, a partir de lo leído del contrato (``vigia.indexer.aave_reservas``)."""
    return Reglas(
        liquidacion={
            _a_bytes(r.asset): (r.liquidation_threshold, r.liquidation_bonus) for r in reservas
        },
        decimales={_a_bytes(r.asset): r.decimals for r in reservas},
        emodes={
            e.category: (
                e.liquidation_threshold,
                e.liquidation_bonus,
                frozenset(map(_a_bytes, e.collateral)),
            )
            for e in emodes
        },
    )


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
WITH saldos AS (
  SELECT reserve, address, sum(scaled_balance) AS depositado, sum(scaled_debt) AS deuda
  FROM (
    SELECT reserve, address, scaled_balance, scaled_debt FROM aave.position_state
    WHERE chain_id = %(red)s AND %(desde)s >= 0
    UNION ALL
    SELECT reserve, address, scaled_balance, scaled_debt
    FROM aave.position_changes(%(desde)s, %(hasta)s)) AS m
  GROUP BY reserve, address
  HAVING sum(scaled_balance) <> 0 OR sum(scaled_debt) <> 0)
-- Garantía y e-Mode: el último cambio del tramo y, si no hay, lo que diga la tabla de estado.
SELECT s.reserve, s.address, s.depositado, s.deuda,
       coalesce(gc.enabled, g.address IS NOT NULL), coalesce(ec.category, e.category, 0)
FROM saldos AS s
LEFT JOIN aave.collateral_state AS g
  ON g.chain_id = %(red)s AND %(desde)s >= 0 AND g.reserve = s.reserve AND g.address = s.address
LEFT JOIN aave.collateral_changes(%(desde)s, %(hasta)s) AS gc
  ON gc.reserve = s.reserve AND gc.address = s.address
LEFT JOIN aave.emode_state AS e
  ON e.chain_id = %(red)s AND %(desde)s >= 0 AND e.address = s.address
LEFT JOIN aave.emode_changes(%(desde)s, %(hasta)s) AS ec ON ec.address = s.address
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

# Las dos partes ven la tabla como estaba antes: no se pisan porque cada par sale una sola vez.
_GARANTIAS = """
WITH cambios AS (SELECT * FROM aave.collateral_changes(%(desde)s, %(hasta)s)),
quitadas AS (
  DELETE FROM aave.collateral_state AS s USING cambios AS c
  WHERE s.chain_id = %(red)s AND s.reserve = c.reserve AND s.address = c.address AND NOT c.enabled)
INSERT INTO aave.collateral_state (chain_id, reserve, address)
SELECT %(red)s, reserve, address FROM cambios WHERE enabled
ON CONFLICT DO NOTHING
"""

_EMODES = """
WITH cambios AS (SELECT * FROM aave.emode_changes(%(desde)s, %(hasta)s)),
sin_emode AS (
  DELETE FROM aave.emode_state AS s USING cambios AS c
  WHERE s.chain_id = %(red)s AND s.address = c.address AND c.category = 0)
INSERT INTO aave.emode_state AS s (chain_id, address, category)
SELECT %(red)s, address, category FROM cambios WHERE category <> 0
ON CONFLICT (chain_id, address) DO UPDATE SET category = EXCLUDED.category
"""

_VACIAR = (
    "DELETE FROM aave.position_state WHERE chain_id = %s",
    "DELETE FROM aave.collateral_state WHERE chain_id = %s",
    "DELETE FROM aave.emode_state WHERE chain_id = %s",
)


_ATOKENS_DESCONOCIDOS = """
SELECT DISTINCT address FROM events_raw
WHERE chain_id = %(red)s AND topic0 = %(traspaso)s AND block > %(desde)s AND block <= %(hasta)s
  AND address NOT IN (SELECT a_token FROM aave.atokens WHERE chain_id = %(red)s)
"""


def comprobar_atokens(con: Conexion, desde: int, hasta: int) -> None:
    """Da error si hay traspasos de un aToken que aún no está en ``aave.reserves``.

    Mira los bloques de ``desde`` + 1 a ``hasta``.

    La vista solo cuenta los traspasos de los aTokens que conoce: sin esto, los de un activo nuevo
    se perderían sin que se notara, porque en los totales se anulan (lo que uno pierde, otro gana).
    """
    traspaso = bytes.fromhex(aave.ABI["BalanceTransfer"].topic0.removeprefix("0x"))
    params = {"red": BASE, "desde": desde, "hasta": hasta, "traspaso": traspaso}
    filas = con.execute(_ATOKENS_DESCONOCIDOS, params).fetchall()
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
    """Pone las tablas de estado al día hasta ``hasta``, que tiene que ser un bloque definitivo."""
    with con.transaction():
        # Si otro programa está haciendo lo mismo, espera a que acabe. Leer sí se puede.
        con.execute("LOCK TABLE aave.position_state IN SHARE ROW EXCLUSIVE MODE")
        if progreso.leer(con, ESTADO) >= hasta:
            return
        tramo = _tramo(con, hasta)
        comprobar_atokens(con, tramo["desde"], tramo["hasta"])
        if tramo["desde"] == progreso.SIN_EMPEZAR:
            reiniciar(con)  # por si quedara algo de otra vez
        con.execute(_SUMAR, tramo)
        con.execute("DELETE FROM aave.position_state WHERE scaled_balance = 0 AND scaled_debt = 0")
        con.execute(_GARANTIAS, tramo)
        con.execute(_EMODES, tramo)
        negativa = con.execute(
            "SELECT 1 FROM aave.position_state WHERE scaled_balance < 0 OR scaled_debt < 0 LIMIT 1"
        ).fetchone()
        if negativa:
            raise ValueError("Hay posiciones con saldo negativo: faltan eventos")
        progreso.anotar(con, ESTADO, hasta)


def reiniciar(con: Conexion) -> None:
    """Vacía las tablas de estado, para calcularlas desde el principio."""
    with con.transaction():
        for consulta in _VACIAR:
            con.execute(consulta, (BASE,))
        progreso.borrar(con, ESTADO)


def posiciones(con: Conexion, bloque: int) -> list[Posicion]:
    """Posiciones con algo depositado o debido al final de ``bloque``."""
    with bd.mismo_instante(con):
        tramo = _tramo(con, bloque)
        comprobar_atokens(con, tramo["desde"], tramo["hasta"])
        filas = con.execute(_POSICIONES, tramo).fetchall()
    lista = [Posicion(bytes(a), bytes(d), int(s), int(p), g, e) for a, d, s, p, g, e in filas]
    if any(p.depositado < 0 or p.deuda < 0 for p in lista):
        raise ValueError("Hay posiciones con saldo negativo: faltan eventos")
    return lista


def fichas(con: Conexion) -> dict[bytes, Fichas]:
    """Activo → sus tokens y su número, según la última lectura de las reglas de Aave."""
    filas = con.execute(
        "SELECT DISTINCT ON (asset) asset, a_token, debt_token, reserve_id FROM aave.reserves"
        " WHERE chain_id = %s ORDER BY asset, block DESC",
        (BASE,),
    )
    return {bytes.fromhex(a.removeprefix("0x")): Fichas(t, d, n) for a, t, d, n in filas}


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


def leer_usuarios(
    llamar: LlamarLote, usuarios: Sequence[bytes], bloque: int
) -> list[tuple[int, int]]:
    """(mapa de configuración, categoría e-Mode) de cada usuario, según el contrato.

    En el mapa, cada activo ocupa dos bits según su número ``n``: el ``2n``, si lo debe, y el
    ``2n + 1``, si lo usa como garantía (``es_garantia``).
    """
    llamadas = [f + _argumento(u) for u in usuarios for f in (CONFIGURACION, EMODE)]
    r = [int(x, 16) for x in aave.leer_pool(llamar, llamadas, bloque)]
    return list(zip(r[::2], r[1::2], strict=True))


def es_garantia(mapa: int, numero: int) -> bool:
    """Si el mapa de configuración de un usuario marca como garantía el activo número ``numero``."""
    return bool(mapa >> (2 * numero + 1) & 1)


def leer_precios(llamar: LlamarLote, activos: Sequence[bytes], bloque: int) -> dict[bytes, int]:
    """Activo → precio del oráculo de Aave en ``bloque``: dólares con 8 decimales por unidad."""
    [proveedor] = aave.leer_pool(llamar, [PROVEEDOR], bloque)
    [oraculo] = multicall.leer_todas(llamar, [(a_direccion(proveedor), ORACULO)], bloque)
    lecturas = [(a_direccion(oraculo), PRECIO + _argumento(a)) for a in activos]
    r = multicall.leer_todas(llamar, lecturas, bloque)
    return {a: int(x, 16) for a, x in zip(activos, r, strict=True)}


def leer_salud(llamar: LlamarLote, usuarios: Sequence[bytes], bloque: int) -> list[int]:
    """Factor de salud de cada usuario según el contrato (``getUserAccountData``), en WAD."""
    llamadas = [CUENTA + _argumento(u) for u in usuarios]
    return [int(palabras(r)[5], 16) for r in aave.leer_pool(llamar, llamadas, bloque)]
