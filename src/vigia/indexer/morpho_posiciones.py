"""Posiciones de Morpho Blue en un bloque, reconstruidas sumando eventos.

Cada usuario tiene en cada mercado una garantía y una deuda. La deuda se apunta en participaciones:
los intereses no cambian cuántas tiene, sino lo que vale cada una.

    deuda = participaciones del usuario · deuda total del mercado / participaciones totales

Los intereses solo se apuntan cuando alguien usa el mercado. Para saber la deuda en un bloque
cualquiera hay que añadir los que se han generado desde entonces (``interes_pendiente``).

Sumar 26 millones de eventos tarda más de un minuto, así que los saldos ya sumados se guardan en las
tablas ``morpho.position_state`` y ``morpho.market_state``. Solo incluyen bloques definitivos; los
eventos posteriores se suman al consultar.

Las operaciones y los redondeos son los de ``MathLib.sol``, ``SharesMathLib.sol`` y ``Morpho.sol``
(etiqueta v1.0.0). Todo son enteros en unidades mínimas.
"""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

from vigia import bd, multicall, progreso
from vigia.bd import Conexion
from vigia.config import BASE
from vigia.indexer import abi, morpho
from vigia.indexer.eventos import palabras
from vigia.indexer.mercados import WAD
from vigia.rpc import LlamarLote

ACTIVOS_VIRTUALES = 1
PARTICIPACIONES_VIRTUALES = 10**6
"""Las añade el contrato en cada conversión, para que nadie pueda manipular el precio."""

SIN_IRM = bytes(20)
"""Los mercados sin modelo de tipos (dirección cero) no cobran intereses."""

ESTADO = "estado.morpho"
"""Nombre, en la tabla ``progress``, del proceso que pone al día las tablas de estado."""

MERCADO = abi.selector("market(bytes32)")
POSICION = abi.selector("position(bytes32,address)")
PRECIO = abi.selector("price()")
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


_POSICIONES = """
SELECT id, address, sum(borrow_shares), sum(collateral)
FROM (
  SELECT id, address, borrow_shares, collateral FROM morpho.position_state
  WHERE chain_id = %(red)s AND %(desde)s >= 0
  UNION ALL
  SELECT id, address, borrow_shares, collateral FROM morpho.position_changes
  WHERE block > %(desde)s AND block <= %(hasta)s) AS m
GROUP BY id, address
HAVING sum(borrow_shares) <> 0 OR sum(collateral) <> 0
"""

# El estado guardado cuenta como si fuera el primer movimiento.
_DEUDAS = """
SELECT id, sum(borrow_assets) - least(0, min(acumulado)), sum(borrow_shares)
FROM (
  SELECT id, borrow_assets, borrow_shares,
         sum(borrow_assets) OVER (PARTITION BY id ORDER BY block, log_index) AS acumulado
  FROM (
    SELECT id, -1 AS block, -1 AS log_index, borrow_assets, borrow_shares FROM morpho.market_state
    WHERE chain_id = %(red)s AND %(desde)s >= 0
    UNION ALL
    SELECT id, block, log_index, borrow_assets, borrow_shares FROM morpho.debt_changes
    WHERE block > %(desde)s AND block <= %(hasta)s) AS movimientos) AS m
GROUP BY id
"""

_SUMAR_POSICIONES = """
INSERT INTO morpho.position_state AS s (chain_id, id, address, borrow_shares, collateral)
SELECT %(red)s, id, address, sum(borrow_shares), sum(collateral) FROM morpho.position_changes
WHERE block > %(desde)s AND block <= %(hasta)s
GROUP BY id, address
ON CONFLICT (chain_id, id, address) DO UPDATE SET
  borrow_shares = s.borrow_shares + EXCLUDED.borrow_shares,
  collateral = s.collateral + EXCLUDED.collateral
"""

_SUMAR_DEUDAS = f"""
INSERT INTO morpho.market_state AS s (chain_id, id, borrow_assets, borrow_shares)
SELECT %(red)s, d.* FROM ({_DEUDAS}) AS d
ON CONFLICT (chain_id, id) DO UPDATE SET
  borrow_assets = EXCLUDED.borrow_assets, borrow_shares = EXCLUDED.borrow_shares
WHERE (s.borrow_assets, s.borrow_shares) <> (EXCLUDED.borrow_assets, EXCLUDED.borrow_shares)
"""


def _tramo(con: Conexion, hasta: int) -> dict[str, int]:
    """Eventos que hay que sumar para llegar a ``hasta``.

    Desde las tablas de estado o, si ya lo han pasado, desde el principio (tarda un minuto largo).
    """
    estado = progreso.leer(con, ESTADO)
    desde = estado if estado <= hasta else progreso.SIN_EMPEZAR
    return {"red": BASE, "desde": desde, "hasta": hasta}


def avanzar(con: Conexion, hasta: int) -> None:
    """Pone las tablas de estado al día hasta ``hasta``, que tiene que ser un bloque definitivo."""
    with con.transaction():
        # Si otro programa está haciendo lo mismo, espera a que acabe. Leer sí se puede.
        con.execute("LOCK TABLE morpho.position_state IN SHARE ROW EXCLUSIVE MODE")
        if progreso.leer(con, ESTADO) >= hasta:
            return
        tramo = _tramo(con, hasta)
        if tramo["desde"] == progreso.SIN_EMPEZAR:
            reiniciar(con)  # por si quedara algo de otra vez
        con.execute(_SUMAR_POSICIONES, tramo)
        con.execute(_SUMAR_DEUDAS.encode(), tramo)
        con.execute("DELETE FROM morpho.position_state WHERE borrow_shares = 0 AND collateral = 0")
        negativa = con.execute(
            "SELECT 1 FROM morpho.position_state WHERE borrow_shares < 0 OR collateral < 0 LIMIT 1"
        ).fetchone()
        if negativa:
            raise ValueError("Hay posiciones con saldo negativo: faltan eventos")
        progreso.anotar(con, ESTADO, hasta)


def reiniciar(con: Conexion) -> None:
    """Vacía las tablas de estado, para calcularlas desde el principio."""
    with con.transaction():
        con.execute("DELETE FROM morpho.position_state WHERE chain_id = %s", (BASE,))
        con.execute("DELETE FROM morpho.market_state WHERE chain_id = %s", (BASE,))
        progreso.borrar(con, ESTADO)


def posiciones(con: Conexion, bloque: int) -> list[Posicion]:
    """Posiciones con deuda o garantía al final de ``bloque``."""
    with bd.mismo_instante(con):
        filas = con.execute(_POSICIONES, _tramo(con, bloque)).fetchall()
    lista = [Posicion(bytes(m), bytes(d), int(p), int(g)) for m, d, p, g in filas]
    if any(p.participaciones < 0 or p.garantia < 0 for p in lista):
        raise ValueError("Hay posiciones con saldo negativo: faltan eventos")
    return lista


def deudas(con: Conexion, bloque: int) -> dict[bytes, DeudaMercado]:
    """Deuda total de cada mercado al final de ``bloque``, sin los intereses pendientes.

    Al devolver un préstamo, el redondeo puede dejar el total en -1. El contrato lo corrige a 0, y
    ese ajuste no sale en ningún evento. Equivale a sumarle lo más bajo que cae el total acumulado.
    """
    with bd.mismo_instante(con):
        filas = con.execute(_DEUDAS, _tramo(con, bloque)).fetchall()
    return {bytes(m): DeudaMercado(int(a), int(p)) for m, a, p in filas}


Saldos = dict[tuple[bytes, bytes], tuple[int, int]]
"""(mercado, dirección) → (participaciones de deuda, garantía)."""


def historia(
    con: Conexion, cortes: Sequence[int]
) -> Iterator[tuple[int, Saldos, dict[bytes, DeudaMercado]]]:
    """Saldos y deudas al final de cada bloque de ``cortes``, leyendo los eventos una sola vez.

    Para muchas fotos del pasado: pedirlas una a una obligaría a sumarlo todo en cada foto. Los
    diccionarios se reutilizan entre un corte y el siguiente: no hay que guardarlos ni cambiarlos.
    """
    if not cortes:
        return
    if list(cortes) != sorted(set(cortes)):
        raise ValueError("Los cortes tienen que ir en orden y sin repetir")
    # Tramo 0: hasta el primer corte; tramo 1: desde ahí hasta el segundo...
    params = {"limites": [c + 1 for c in cortes], "ultimo": cortes[-1]}
    with bd.mismo_instante(con):
        por_usuario = con.execute(
            "SELECT width_bucket(block, %(limites)s::bigint[]) AS tramo, id, address,"
            " sum(borrow_shares), sum(collateral)"
            " FROM morpho.position_changes WHERE block <= %(ultimo)s"
            " GROUP BY tramo, id, address ORDER BY tramo",
            params,
        ).fetchall()
        por_mercado = con.execute(
            "SELECT tramo, id, sum(borrow_assets), min(acumulado), sum(borrow_shares) FROM ("
            " SELECT tramo, id, borrow_assets, borrow_shares, sum(borrow_assets)"
            "  OVER (PARTITION BY tramo, id ORDER BY block, log_index) AS acumulado"
            " FROM (SELECT *, width_bucket(block, %(limites)s::bigint[]) AS tramo"
            "  FROM morpho.debt_changes WHERE block <= %(ultimo)s) AS c) AS m"
            " GROUP BY tramo, id ORDER BY tramo",
            params,
        ).fetchall()
    saldos: Saldos = {}
    totales: dict[bytes, DeudaMercado] = {}
    usuarios, mercados = iter(por_usuario), iter(por_mercado)
    usuario, mercado = next(usuarios, None), next(mercados, None)
    for tramo, corte in enumerate(cortes):
        while usuario and usuario[0] == tramo:
            clave = bytes(usuario[1]), bytes(usuario[2])
            p, g = saldos.pop(clave, (0, 0))
            p, g = p + int(usuario[3]), g + int(usuario[4])
            if p < 0 or g < 0:
                raise ValueError("Hay posiciones con saldo negativo: faltan eventos")
            if p or g:
                saldos[clave] = p, g
            usuario = next(usuarios, None)
        while mercado and mercado[0] == tramo:
            m = bytes(mercado[1])
            antes = totales.get(m, DeudaMercado(0, 0))
            suma, minimo, p = map(int, mercado[2:])
            activos = antes.activos + suma - min(0, antes.activos + minimo)
            totales[m] = DeudaMercado(activos, antes.participaciones + p)
            mercado = next(mercados, None)
        yield corte, saldos, totales


def leer_estados(
    llamar: LlamarLote, mercados: Sequence[bytes], bloque: int
) -> dict[bytes, EstadoMercado]:
    """Estado de cada mercado según el contrato."""
    lecturas = [(morpho.DIRECCION, MERCADO + m.hex()) for m in mercados]
    resultados = multicall.leer_todas(llamar, lecturas, bloque, palabras_min=6)
    estados = {}
    for m, resultado in zip(mercados, resultados, strict=True):
        _, _, activos, participaciones, actualizado, _ = (int(p, 16) for p in palabras(resultado))
        estados[m] = EstadoMercado(
            DeudaMercado(activos, participaciones), actualizado, resultado.removeprefix("0x")
        )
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
    lecturas = [
        ("0x" + params[m][0].hex(), TASA + params[m][1] + estados[m].palabras) for m in con_irm
    ]
    resultados = multicall.leer_todas(llamar, lecturas, bloque)
    tasas = dict.fromkeys(estados, 0)
    tasas |= {m: int(r, 16) for m, r in zip(con_irm, resultados, strict=True)}
    return tasas


def oraculo_y_lltv(struct: str) -> tuple[str, int]:
    """Del struct MarketParams en hexadecimal (``parametros``): el oráculo y el LLTV (en WAD)."""
    _, _, oraculo, _, lltv = (struct[i : i + 64] for i in range(0, 320, 64))
    return "0x" + oraculo[24:], int(lltv, 16)


def leer_posiciones(
    llamar: LlamarLote, pares: Sequence[tuple[bytes, bytes]], bloque: int
) -> list[tuple[int, int]]:
    """(participaciones de deuda, garantía) de cada (mercado, dirección), según el contrato."""
    lecturas = [(morpho.DIRECCION, POSICION + m.hex() + d.hex().rjust(64, "0")) for m, d in pares]
    resultados = multicall.leer_todas(llamar, lecturas, bloque, palabras_min=3)
    return [(int(p[1], 16), int(p[2], 16)) for p in map(palabras, resultados)]


def leer_precios(
    llamar: LlamarLote, oraculos: Mapping[bytes, str], bloque: int | None
) -> dict[bytes, int | None]:
    """Mercado → ``price()`` de su oráculo en ``bloque``, o en el último si es None.

    Es el precio de ``vigia.risk.salud.morpho``.

    None si el oráculo falla. Pasa: entonces nadie puede pedir prestado ni liquidar en ese mercado.
    """
    mercados = list(oraculos)
    r = multicall.leer(llamar, [(oraculos[m], PRECIO) for m in mercados], bloque)
    return {m: int(x, 16) if x and len(x) >= 66 else None for m, x in zip(mercados, r, strict=True)}
