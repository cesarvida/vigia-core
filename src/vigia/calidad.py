"""Controles de calidad de los datos, día a día de la cadena.

Cada control mira un día (UTC) entero y ya definitivo, y se puede hacer cuando se quiera: si el
equipo ha estado apagado, los días pendientes se revisan al volver.

La conciliación compara dos cuentas del mismo día:

    lo que ha cambiado en el contrato entre las dos medianoches = la suma de nuestros eventos

Tiene que salir igual a la unidad. Si no, falta o sobra algún evento de ese día, o está mal
traducido. Partir de la medianoche anterior, y no del origen, dice en qué día está el fallo y evita
sumar toda la historia.

Los totales solos no bastan. La garantía de Morpho no tiene un total en el contrato, un traspaso de
aTokens no cambia el de Aave, y activar una garantía o un e-Mode no mueve ningún saldo. Por eso se
comparan también, una a una, las posiciones que se han movido y sus interruptores.

Lo que no se ve aquí es lo que falta entero sin dejar rastro en un total: todos los movimientos del
día de una posición, si solo eran de esos tipos, o un mercado nuevo del que no ha llegado nada.
"""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from vigia import multicall
from vigia.bd import Conexion
from vigia.config import BASE
from vigia.indexer import aave_posiciones as AP
from vigia.indexer import abi, bloques
from vigia.indexer import morpho_posiciones as MP
from vigia.rpc import LlamarLote

SALDO = abi.selector("scaledBalanceOf(address)")

Par = tuple[bytes, bytes]
"""(mercado o activo, dirección)."""


@dataclass(frozen=True)
class Dia:
    """Un día de la cadena: los bloques de ``antes`` + 1 a ``ultimo``."""

    fecha: date
    antes: int  # el último bloque del día anterior
    ultimo: int


@dataclass(frozen=True)
class Control:
    """El resultado de un control."""

    nombre: str
    revisados: int
    fallos: Sequence[str]

    @property
    def bien(self) -> bool:
        """Sin fallos y habiendo mirado algo: no haber encontrado nada que mirar no es aprobar."""
        return self.revisados > 0 and not self.fallos


def dia(leer: bloques.LectorMarcas, fecha: date, tope: int) -> Dia:
    """Los bloques de ``fecha``. ``tope``: hasta dónde están los eventos, y son definitivos.

    Da ``ValueError`` si el día no ha terminado antes de ``tope``.
    """
    medianoche = datetime.combine(fecha, time(), UTC)
    fin = bloques.primer_bloque_desde(leer, int((medianoche + timedelta(days=1)).timestamp()), tope)
    inicio = bloques.primer_bloque_desde(leer, int(medianoche.timestamp()), fin)
    return Dia(fecha, inicio - 1, fin - 1)


# --------------------------------------------------------------------------------- Morpho Blue

_DEUDAS_MORPHO = """
SELECT id, sum(borrow_assets), min(acumulado), sum(borrow_shares),
       count(*) FILTER (WHERE borrow_assets < 0)
FROM (
  SELECT id, borrow_assets, borrow_shares,
         sum(borrow_assets) OVER (PARTITION BY id ORDER BY block, log_index) AS acumulado
  FROM morpho.debt_changes
  WHERE chain_id = %(red)s AND block > %(antes)s AND block <= %(ultimo)s) AS m
GROUP BY id
"""

_POSICIONES_MORPHO = """
SELECT id, address, sum(borrow_shares), sum(collateral) FROM morpho.position_changes
WHERE chain_id = %(red)s AND block > %(antes)s AND block <= %(ultimo)s
GROUP BY id, address
"""


def _tramo(d: Dia) -> dict[str, int]:
    return {"red": BASE, "antes": d.antes, "ultimo": d.ultimo}


def deuda_morpho(con: Conexion, llamar: LlamarLote, d: Dia) -> Control:
    """La deuda total de cada mercado, en activos y en participaciones."""
    movido = {
        bytes(m): (int(suma), int(minimo), int(p), pagos)
        for m, suma, minimo, p, pagos in con.execute(_DEUDAS_MORPHO, _tramo(d))
    }
    # Todos, también los que no se han movido: ahí es donde se vería un evento perdido
    mercados = sorted({bytes(m) for (m,) in con.execute("SELECT id FROM morpho.create_market")})
    mercados += sorted(movido.keys() - set(mercados))
    al_empezar = MP.leer_estados(llamar, mercados, d.antes)
    al_acabar = MP.leer_estados(llamar, mercados, d.ultimo)
    fallos = []
    for m in mercados:
        suma, minimo, participaciones, pagos = movido.get(m, (0, 0, 0, 0))
        antes, contrato = al_empezar[m].deuda, al_acabar[m].deuda
        # Si el redondeo de un pago deja el total en -1, el contrato lo sube a 0 (MP.deudas). Más de
        # una unidad por pago no es redondeo: es deuda que no nos ha llegado
        ajuste = -min(0, antes.activos + minimo)
        activos = antes.activos + suma + ajuste
        vigia = MP.DeudaMercado(activos, antes.participaciones + participaciones)
        if vigia != contrato:
            fallos.append(f"mercado 0x{m.hex()}: Vigía {vigia}, contrato {contrato}")
        elif ajuste > pagos:
            fallos.append(f"mercado 0x{m.hex()}: se ha pagado más de lo debido, {ajuste} unidades")
    return Control("Morpho: deuda de los mercados", len(mercados), fallos)


def posiciones_morpho(con: Conexion, llamar: LlamarLote, d: Dia) -> Control:
    """La deuda y la garantía de cada posición que se ha movido ese día."""
    movido = {
        (bytes(m), bytes(u)): (int(p), int(g))
        for m, u, p, g in con.execute(_POSICIONES_MORPHO, _tramo(d))
    }
    pares = sorted(movido)
    return _cambios(
        "Morpho: posiciones que se han movido",
        movido,
        dict(zip(pares, MP.leer_posiciones(llamar, pares, d.antes), strict=True)),
        dict(zip(pares, MP.leer_posiciones(llamar, pares, d.ultimo), strict=True)),
    )


# ------------------------------------------------------------------------------------- Aave V3

_POSICIONES_AAVE = """
SELECT reserve, address, sum(scaled_balance), sum(scaled_debt)
FROM aave.position_changes(%(antes)s, %(ultimo)s) GROUP BY reserve, address
"""

GARANTIAS = int("10" * 128, 2)
"""Los bits de garantía del mapa de configuración de un usuario (``AP.leer_usuarios``)."""


def _leer_tokens(
    llamar: LlamarLote, lecturas: Sequence[multicall.Lectura], bloque: int
) -> list[int]:
    """Un número de cada token. Uno que aún no existía en ese bloque responde «0x»: es un 0."""
    numeros = []
    for (token, _), r in zip(lecturas, multicall.leer(llamar, lecturas, bloque), strict=True):
        if r is None:
            raise RuntimeError(f"El token {token} no respondió")
        numeros.append(int(r, 16) if r != "0x" else 0)
    return numeros


def _de_dos_en_dos(numeros: Sequence[int]) -> list[tuple[int, int]]:
    return list(zip(numeros[::2], numeros[1::2], strict=True))


def aave(con: Conexion, llamar: LlamarLote, d: Dia) -> list[Control]:
    """Lo depositado y lo debido, escalados (totales y posiciones movidas), garantías y e-Mode."""
    AP.comprobar_atokens(con, d.antes, d.ultimo)
    movido = {
        (bytes(a), bytes(u)): (int(s), int(p))
        for a, u, s, p in con.execute(_POSICIONES_AAVE, _tramo(d))
    }
    tokens = AP.fichas(con)
    desconocidos = {a for a, _ in movido} - tokens.keys()
    if desconocidos:
        nombres = ", ".join(f"0x{a.hex()}" for a in sorted(desconocidos))
        raise ValueError(f"Activos que no están en aave.reserves: {nombres}")

    activos, pares = sorted(tokens), sorted(movido)
    totales = [(t, AP.TOTAL) for a in activos for t in (tokens[a].a_token, tokens[a].deuda)]
    saldos = [
        (t, SALDO + u.hex().rjust(64, "0"))
        for a, u in pares
        for t in (tokens[a].a_token, tokens[a].deuda)
    ]

    def leer(bloque: int) -> tuple[dict[Par, tuple[int, int]], dict[Par, tuple[int, int]]]:
        de_totales = _de_dos_en_dos(_leer_tokens(llamar, totales, bloque))
        de_saldos = _de_dos_en_dos(_leer_tokens(llamar, saldos, bloque))
        return (
            {(a, b""): x for a, x in zip(activos, de_totales, strict=True)},
            dict(zip(pares, de_saldos, strict=True)),
        )

    suma: dict[Par, tuple[int, int]] = {(a, b""): (0, 0) for a in activos}
    for (a, _), (depositado, deuda) in movido.items():
        antes = suma[a, b""]
        suma[a, b""] = antes[0] + depositado, antes[1] + deuda
    (totales_antes, saldos_antes), (totales_despues, saldos_despues) = leer(d.antes), leer(d.ultimo)
    return [
        _cambios("Aave: totales de los activos", suma, totales_antes, totales_despues),
        _cambios("Aave: posiciones que se han movido", movido, saldos_antes, saldos_despues),
        _interruptores(con, llamar, d, tokens, {u for _, u in movido}),
    ]


def _interruptores(
    con: Conexion,
    llamar: LlamarLote,
    d: Dia,
    tokens: Mapping[bytes, AP.Fichas],
    con_movimientos: set[bytes],
) -> Control:
    """Qué depósitos son garantía y el e-Mode, de quien los ha cambiado o ha movido algo.

    Lo que había en el contrato al empezar el día, más nuestros cambios, es lo que hay al acabar.
    """
    garantias: defaultdict[bytes, list[tuple[int, bool]]] = defaultdict(list)
    for a, u, puesta in con.execute(
        "SELECT reserve, address, enabled FROM aave.collateral_changes(%(antes)s, %(ultimo)s)",
        _tramo(d),
    ):
        garantias[bytes(u)].append((tokens[bytes(a)].numero, puesta))
    emodes = {
        bytes(u): categoria
        for u, categoria in con.execute(
            "SELECT address, category FROM aave.emode_changes(%(antes)s, %(ultimo)s)", _tramo(d)
        )
    }
    usuarios = sorted(con_movimientos | garantias.keys() | emodes.keys())
    al_empezar = AP.leer_usuarios(llamar, usuarios, d.antes)
    al_acabar = AP.leer_usuarios(llamar, usuarios, d.ultimo)
    fallos = []
    for u, (mapa, emode), (mapa_final, emode_final) in zip(
        usuarios, al_empezar, al_acabar, strict=True
    ):
        mapa &= GARANTIAS
        for numero, puesta in garantias.get(u, []):
            bit = 1 << (2 * numero + 1)
            mapa = mapa | bit if puesta else mapa & ~bit
        vigia, contrato = (mapa, emodes.get(u, emode)), (mapa_final & GARANTIAS, emode_final)
        if vigia != contrato:
            fallos.append(
                f"0x{u.hex()}: garantías {vigia[0]:#x} y e-Mode {vigia[1]} según Vigía,"
                f" {contrato[0]:#x} y {contrato[1]} según el contrato"
            )
    return Control("Aave: garantías y e-Mode", len(usuarios), fallos)


# --------------------------------------------------------------------------------------- común


def _cambios(
    nombre: str,
    movido: Mapping[Par, tuple[int, int]],
    antes: Mapping[Par, tuple[int, int]],
    despues: Mapping[Par, tuple[int, int]],
) -> Control:
    """Compara el cambio de cada par de cantidades en el contrato con el de los eventos."""
    fallos = []
    for clave, vigia in movido.items():
        contrato = despues[clave][0] - antes[clave][0], despues[clave][1] - antes[clave][1]
        if vigia != contrato:
            donde = " ".join(f"0x{parte.hex()}" for parte in clave if parte)
            fallos.append(f"{donde}: cambio según Vigía {vigia}, según el contrato {contrato}")
    return Control(nombre, len(movido), fallos)


def conciliar(con: Conexion, llamar: LlamarLote, d: Dia) -> list[Control]:
    """Los eventos de ese día, contra los contratos de los dos protocolos."""
    return [
        deuda_morpho(con, llamar, d),
        posiciones_morpho(con, llamar, d),
        *aave(con, llamar, d),
    ]
