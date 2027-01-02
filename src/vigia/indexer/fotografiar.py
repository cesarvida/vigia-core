"""Las fotos del HF: lee las posiciones, pide lo que falta y llena ``positions_snapshot``.

Va en tres pasos:

1. ``leer``: de la base de datos, las posiciones con deuda (en Morpho, solo las de mercados de
   fiar), en el bloque hasta el que están sumados los saldos. Todo en un mismo instante.
2. ``calcular``: del nodo, en ese bloque, la hora, los precios de los oráculos, los totales y los
   intereses de cada mercado de Morpho y las reglas de Aave; de DefiLlama, lo que valían en dólares
   los tokens prestados de Morpho a esa hora o poco antes. Las cifras salen de ``vigia.risk.fotos``.
3. ``guardar``: en ``positions`` y ``positions_snapshot``, todo o nada.

Cada protocolo va con su bloque: la ingesta suma primero uno y luego el otro, y leer uno por delante
de sus saldos guardados obligaría a sumar toda la historia.

Una posición que no se puede calcular (oráculo roto o token sin decimales) no se guarda: se cuenta.
Un ``hf`` vacío significaría «no debe nada», y sería mentira.
"""

import logging
import time
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from vigia import bd, precios, progreso
from vigia.bd import Conexion
from vigia.config import BASE
from vigia.indexer import aave, aave_reservas, bloques, fiabilidad
from vigia.indexer import aave_posiciones as AP
from vigia.indexer import morpho_posiciones as MP
from vigia.precios import CONFIANZA_MINIMA, ClienteDefiLlama
from vigia.risk import fotos
from vigia.rpc import LlamarLote

log = logging.getLogger(__name__)

MINIMO_CADA_HORA = 100.0
"""Dólares de deuda a partir de los que una posición se fotografía cada hora."""

RETRASO_MAXIMO_FOTO = 3600
"""Segundos. El bloque definitivo va unos 20 minutos por detrás: más de una hora es que la ingesta
se ha parado."""

_CERROJO = (BASE, 6)
"""Para que dos fotos a la vez no se bloqueen entre sí: la segunda espera a la primera. Con dos
números (la red y la tarea T06) no choca con los cerrojos de la ingesta ni de las migraciones."""

MAXIMO_REAL = 3.4e38
MINIMO_REAL = 1e-37
"""Fuera de este rango, PostgreSQL rechaza un número en una columna ``real``."""


@dataclass(frozen=True)
class PosicionesMorpho:
    """Lo que hace falta de Morpho Blue, leído de la base de datos."""

    bloque: int
    posiciones: Sequence[MP.Posicion]  # con deuda, en mercados de fiar
    deudas: Mapping[bytes, MP.DeudaMercado]
    params: Mapping[bytes, tuple[bytes, str]]
    prestado: Mapping[bytes, str]  # mercado → dirección del token prestado
    decimales: Mapping[bytes, tuple[int | None, int | None]]  # mercado → (garantía, prestado)


@dataclass(frozen=True)
class CuentasAave:
    """Lo que hace falta de Aave V3, leído de la base de datos."""

    bloque: int
    cuentas: Mapping[bytes, Sequence[AP.Posicion]]  # usuario → sus activos; solo quien debe algo


@dataclass(frozen=True)
class DatosMorpho:
    """Lo que no está en la base de datos: lo que dicen el nodo y DefiLlama en ese bloque."""

    al_dia: Mapping[bytes, MP.DeudaMercado]  # mercado → deuda total, con los intereses
    precios: Mapping[bytes, int | None]  # del oráculo; None si falla
    lltv: Mapping[bytes, int]
    usd: Mapping[str, float]  # token prestado → dólares; sin los que no tienen un precio de fiar
    desajustes: int  # mercados cuya deuda reconstruida no coincide con la del contrato


@dataclass(frozen=True)
class DatosAave:
    """Lo que dice el contrato de Aave en ese bloque."""

    precios: Mapping[bytes, int]
    indices: Mapping[bytes, tuple[int, int]]
    reglas: AP.Reglas


@dataclass(frozen=True)
class Foto:
    protocolo: str  # "morpho" o "aave"
    mercado: str  # en Aave, el Pool: cada cuenta es una sola posición
    direccion: str
    bloque: int
    ts: int  # hora Unix del bloque
    cifras: fotos.Cifras


@dataclass(frozen=True)
class Tanda:
    """Las fotos calculadas y lo que se ha quedado fuera."""

    fotos: Sequence[Foto]
    sin_oraculo: int = 0  # posiciones de Morpho cuyo oráculo falla
    sin_decimales: int = 0
    desajustes: int = 0  # mercados cuya deuda reconstruida no coincide con la del contrato
    ts: int = 0  # hora del más antiguo de los dos bloques
    sin_precio: Sequence[str] = ()  # tokens prestados sin un precio en dólares de fiar


# ----------------------------------------------------------------------------------------- leer


def _bloque(con: Conexion, proceso: str) -> int:
    bloque = progreso.leer(con, proceso)
    if bloque == progreso.SIN_EMPEZAR:
        raise RuntimeError(f"Aún no hay saldos sumados ({proceso}): lanza antes la ingesta")
    return bloque


def _leer_morpho(con: Conexion) -> PosicionesMorpho:
    bloque = _bloque(con, MP.ESTADO)
    filas = con.execute(
        "SELECT m.market_id, m.loan_token, g.decimals, p.decimals FROM markets AS m"
        " LEFT JOIN tokens AS p ON p.chain_id = m.chain_id AND p.address = m.loan_token"
        " LEFT JOIN tokens AS g ON g.chain_id = m.chain_id AND g.address = m.collateral_token"
        " WHERE m.chain_id = %s AND m.protocol = 'morpho' AND m.status = %s",
        (BASE, fiabilidad.OK),
    ).fetchall()
    prestado: dict[bytes, str] = {}
    decimales: dict[bytes, tuple[int | None, int | None]] = {}
    for mercado, token, de_garantia, de_prestado in filas:
        clave = bytes.fromhex(mercado.removeprefix("0x"))
        prestado[clave] = token
        decimales[clave] = de_garantia, de_prestado
    posiciones = [
        p for p in MP.posiciones(con, bloque) if p.participaciones and p.mercado in prestado
    ]
    return PosicionesMorpho(
        bloque, posiciones, MP.deudas(con, bloque), MP.parametros(con), prestado, decimales
    )


def _leer_aave(con: Conexion) -> CuentasAave:
    bloque = _bloque(con, AP.ESTADO)
    por_usuario: defaultdict[bytes, list[AP.Posicion]] = defaultdict(list)
    for q in AP.posiciones(con, bloque):
        por_usuario[q.direccion].append(q)
    deben = {u: lista for u, lista in por_usuario.items() if any(q.deuda for q in lista)}
    return CuentasAave(bloque, deben)


def leer(con: Conexion) -> tuple[PosicionesMorpho, CuentasAave]:
    """Las posiciones con deuda de los dos protocolos, leídas en el mismo instante."""
    with bd.mismo_instante(con):
        return _leer_morpho(con), _leer_aave(con)


# ------------------------------------------------------------------------------------- calcular


def datos_morpho(
    m: PosicionesMorpho, ts: int, llamar: LlamarLote, cliente: ClienteDefiLlama | None = None
) -> DatosMorpho:
    """Precios, LLTV y deudas al día de los mercados de esas posiciones. ``ts``: hora del bloque."""
    mercados = sorted({p.mercado for p in m.posiciones})
    estados = MP.leer_estados(llamar, mercados, m.bloque)
    tasas = MP.leer_tasas(llamar, m.params, estados, m.bloque)
    oraculos = {x: MP.oraculo_y_lltv(m.params[x][1]) for x in mercados}
    de_oraculo = MP.leer_precios(llamar, {x: o for x, (o, _) in oraculos.items()}, m.bloque)
    en_dolares = precios.precios_en({m.prestado[x] for x in mercados}, ts, cliente=cliente)
    if mercados and not en_dolares:
        raise RuntimeError("DefiLlama no ha dado ningún precio")
    # Los totales, del contrato en ese bloque; las participaciones de cada uno, de los eventos
    al_dia = {
        x: fotos.deuda_al_dia(estados[x].deuda, tasas[x], ts - estados[x].actualizado)
        for x in mercados
    }
    return DatosMorpho(
        al_dia,
        de_oraculo,
        {x: lltv for x, (_, lltv) in oraculos.items()},
        {d: p.usd for d, p in en_dolares.items() if p.confianza >= CONFIANZA_MINIMA},
        # Sin los intereses pendientes, la deuda sumada desde los eventos es la que guarda el
        # contrato. Si no lo es, pueden faltar eventos, y entonces tampoco son de fiar las
        # participaciones
        sum(m.deudas[x] != estados[x].deuda for x in mercados),
    )


def _morpho(
    m: PosicionesMorpho, ts: int, llamar: LlamarLote, cliente: ClienteDefiLlama | None
) -> Tanda:
    d = datos_morpho(m, ts, llamar, cliente)
    calculadas: list[Foto] = []
    sin_oraculo = sin_decimales = 0
    for p in m.posiciones:
        x = p.mercado
        precio = d.precios[x]
        de_garantia, de_prestado = m.decimales[x]
        if precio is None:
            sin_oraculo += 1
        elif de_garantia is None or de_prestado is None:
            sin_decimales += 1
        else:
            cifras = fotos.morpho(
                p.garantia,
                d.al_dia[x].de(p.participaciones),
                precio,
                d.lltv[x],
                de_garantia,
                de_prestado,
                d.usd.get(m.prestado[x]),
            )
            direccion = "0x" + p.direccion.hex()
            calculadas.append(Foto("morpho", "0x" + x.hex(), direccion, m.bloque, ts, cifras))
    sin_precio = sorted({m.prestado[x] for x in d.al_dia} - d.usd.keys())
    return Tanda(calculadas, sin_oraculo, sin_decimales, d.desajustes, sin_precio=sin_precio)


def datos_aave(a: CuentasAave, llamar: LlamarLote) -> DatosAave:
    """Precios, índices y reglas de los activos de esas cuentas, en su bloque."""
    activos = sorted({q.activo for lista in a.cuentas.values() for q in lista})
    de_oraculo = AP.leer_precios(llamar, activos, a.bloque)
    indices = AP.leer_indices(llamar, activos, a.bloque)
    # Las reglas, del contrato en el bloque de la foto: las guardadas en la base de datos van con
    # el bloque en que se leyeron, que puede ser posterior (un activo nuevo aún no estaría)
    reservas = aave_reservas.leer_reservas(llamar, a.bloque)
    reglas = AP.reglas_de(reservas, aave_reservas.leer_emodes(llamar, a.bloque))
    return DatosAave(de_oraculo, indices, reglas)


def _aave(a: CuentasAave, ts: int, llamar: LlamarLote) -> list[Foto]:
    if not a.cuentas:
        return []
    d = datos_aave(a, llamar)
    pool = aave.POOL.lower()
    return [
        Foto(
            "aave",
            pool,
            "0x" + usuario.hex(),
            a.bloque,
            ts,
            fotos.aave(fotos.saldos_aave(lista, d.indices, d.precios, d.reglas, a.bloque)),
        )
        for usuario, lista in a.cuentas.items()
    ]


def calcular(
    morpho: PosicionesMorpho,
    cuentas: CuentasAave,
    llamar: LlamarLote,
    cliente: ClienteDefiLlama | None = None,
) -> Tanda:
    """Las cifras de cada posición, con los precios y la hora de su bloque."""
    horas = bloques.lector_rpc(llamar)([morpho.bloque, cuentas.bloque])
    de_morpho = _morpho(morpho, horas[morpho.bloque], llamar, cliente)
    de_aave = _aave(cuentas, horas[cuentas.bloque], llamar)
    return Tanda(
        [*de_morpho.fotos, *de_aave],
        de_morpho.sin_oraculo,
        de_morpho.sin_decimales,
        de_morpho.desajustes,
        min(horas.values()),
        de_morpho.sin_precio,
    )


def con_deuda_desde(lista: Sequence[Foto], minimo_usd: float) -> list[Foto]:
    """Las que deben ``minimo_usd`` o más. Las de deuda en dólares desconocida, también."""
    return [f for f in lista if f.cifras.deuda_usd is None or f.cifras.deuda_usd >= minimo_usd]


# -------------------------------------------------------------------------------------- guardar

_TEMPORAL = """
CREATE TEMPORARY TABLE fotos_nuevas (
  protocol text, market_id text, address text, ts timestamptz, block bigint,
  collateral double precision, debt double precision,
  collateral_usd real, debt_usd real, hf real)
"""

# Solo las que faltan: un INSERT que choca también gasta un número de la columna id.
_POSICIONES = """
INSERT INTO positions (chain_id, protocol, market_id, address)
SELECT %(red)s, protocol, market_id, address FROM fotos_nuevas AS n
WHERE NOT EXISTS (
  SELECT FROM positions AS p WHERE p.chain_id = %(red)s AND p.protocol = n.protocol
  AND p.market_id = n.market_id AND p.address = n.address)
ON CONFLICT (chain_id, protocol, market_id, address) DO NOTHING
"""

_FOTOS = """
INSERT INTO positions_snapshot
  (ts, position_id, block, collateral, debt, collateral_usd, debt_usd, hf)
SELECT n.ts, p.id, n.block, n.collateral, n.debt, n.collateral_usd, n.debt_usd, n.hf
FROM fotos_nuevas AS n JOIN positions AS p
  ON p.chain_id = %(red)s AND p.protocol = n.protocol AND p.market_id = n.market_id
  AND p.address = n.address
ON CONFLICT (position_id, ts) DO NOTHING
"""


def _dolares(x: float | None) -> float | None:
    """Unos dólares que quepan en ``real``. Si son más, no se guardan; si casi 0, 0."""
    if x is None or x > MAXIMO_REAL:
        return None
    return x if x >= MINIMO_REAL else 0.0


def _hf(x: float | None) -> float | None:
    """Un HF que quepa en ``real``: uno enorme se queda en el máximo, que sigue siendo sano."""
    if x is None:
        return None
    return min(x, MAXIMO_REAL) if x >= MINIMO_REAL else 0.0


def guardar(con: Conexion, lista: Sequence[Foto]) -> int:
    """Guarda las fotos, todas o ninguna. Devuelve cuántas son nuevas.

    Repetir un bloque no duplica nada: hay una sola foto por posición y hora de bloque.
    """
    with con.transaction():
        con.execute("SELECT pg_advisory_xact_lock(%s, %s)", _CERROJO)
        con.execute(_TEMPORAL)
        with con.cursor() as cur, cur.copy("COPY fotos_nuevas FROM STDIN") as copia:
            for f in lista:
                c = f.cifras
                copia.write_row(
                    (
                        f.protocolo,
                        f.mercado,
                        f.direccion,
                        datetime.fromtimestamp(f.ts, UTC),
                        f.bloque,
                        c.garantia,
                        c.deuda,
                        _dolares(c.garantia_usd),
                        _dolares(c.deuda_usd),
                        _hf(c.hf),
                    )
                )
        con.execute(_POSICIONES, {"red": BASE})
        nuevas = con.execute(_FOTOS, {"red": BASE}).rowcount
        con.execute("DROP TABLE fotos_nuevas")
    return nuevas


def ultima_hora(con: Conexion) -> int | None:
    """La hora de la cadena (Unix // 3600) de la foto más reciente, o None si no hay ninguna."""
    [(ultima,)] = con.execute("SELECT max(ts) FROM positions_snapshot").fetchall()
    return None if ultima is None else int(ultima.timestamp()) // 3600


def horas_pendientes(con: Conexion, ahora: datetime) -> int | None:
    """Horas de la cadena sin foto, contando la hora en curso, o None si no hay ninguna foto.

    Una es lo normal: la de la hora en curso espera a que su bloque sea definitivo. Con más, el
    equipo ha estado parado y la ingesta las está recuperando.
    """
    ultima = ultima_hora(con)
    return None if ultima is None else int(ahora.timestamp()) // 3600 - ultima


def toca(con: Conexion, ts: int) -> float | None:
    """Qué foto falta cuando los saldos llegan hasta la hora Unix ``ts``.

    Una por cada hora (UTC) de la cadena, de quienes deben ``MINIMO_CADA_HORA`` o más; la primera de
    cada día, de todos (devuelve 0). None si la de esa hora ya está. Lo mira en la propia tabla: así
    un reinicio no repite ninguna, y una foto hecha a mano también cuenta.
    """
    ultima = ultima_hora(con)
    if ultima is not None and ultima >= ts // 3600:
        return None
    hoy = datetime.fromtimestamp(ts - ts % 86_400, UTC)
    # Solo las fotos completas tienen deudas por debajo del mínimo
    completa = con.execute(
        "SELECT 1 FROM positions_snapshot WHERE ts >= %s AND debt_usd < %s LIMIT 1",
        (hoy, MINIMO_CADA_HORA),
    ).fetchone()
    return MINIMO_CADA_HORA if completa else 0.0


def tomar(
    con: Conexion,
    llamar: LlamarLote,
    minimo_usd: float = MINIMO_CADA_HORA,
    cliente: ClienteDefiLlama | None = None,
    ahora: Callable[[], float] = time.time,
    atrasada: bool = False,
) -> int:
    """Hace una foto de las posiciones que deben ``minimo_usd`` o más. Devuelve las nuevas.

    Con ``atrasada``, la ingesta ya sabe que es vieja (una hora que se recupera, o la primera al
    encender) y no pregunta si está parada.
    """
    de_morpho, de_aave = leer(con)
    tanda = calcular(de_morpho, de_aave, llamar, cliente)
    retraso = ahora() - tanda.ts
    if atrasada:
        log.info("Foto recuperada: la de hace %.0f h", retraso / 3600)
    elif retraso > RETRASO_MAXIMO_FOTO:
        log.error("La foto es de hace %.0f min: ¿está parada la ingesta?", retraso / 60)
    elegidas = con_deuda_desde(tanda.fotos, minimo_usd)
    nuevas = guardar(con, elegidas)
    log.info(
        "Fotos en los bloques %s (Morpho) y %s (Aave): %s calculadas, %s con %s $ o más, %s nuevas",
        f"{de_morpho.bloque:,}",
        f"{de_aave.bloque:,}",
        f"{len(tanda.fotos):,}",
        f"{len(elegidas):,}",
        f"{minimo_usd:,.0f}",
        f"{nuevas:,}",
    )
    if tanda.sin_oraculo or tanda.sin_decimales:
        log.warning(
            "Sin foto: %d posiciones con el oráculo roto y %d de tokens sin decimales",
            tanda.sin_oraculo,
            tanda.sin_decimales,
        )
    if tanda.sin_precio:
        log.warning(
            "Sin precio en dólares de fiar de %d tokens prestados, sus fotos van sin dólares: %s",
            len(tanda.sin_precio),
            ", ".join(tanda.sin_precio),
        )
    if tanda.desajustes:
        log.error(
            "La deuda de %d mercados no coincide con la del contrato: pueden faltar eventos",
            tanda.desajustes,
        )
    return nuevas
