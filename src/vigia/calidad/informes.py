"""Los informes guardados, uno por día de la cadena, y cuáles faltan.

El equipo no tiene que estar siempre encendido: lo que manda es qué días hay sin informe, no la
hora. Un día se puede revisar cuando ya está la primera foto del siguiente, porque las fotos se
hacen por orden: entonces las suyas están todas, y sus eventos son definitivos.

Cada informe acaba de una de estas tres maneras:

- ``BIEN``: se ha mirado todo y todo cuadra.
- ``MAL``: algún dato está mal. No se repite solo, porque volvería a salir lo mismo: hay que
  arreglarlo y pedirlo a mano (``scripts/informe_calidad.py --repetir``).
- ``INCOMPLETO``: algo no se ha podido mirar, porque un servicio de fuera no ha contestado. Se
  repite solo, cada vez más tarde y hasta ``MAXIMO_INTENTOS``, y mientras tanto se hacen los de los
  demás días.
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from vigia import calidad, progreso
from vigia.bd import Conexion
from vigia.calidad.base import Control, Dia
from vigia.config import BASE
from vigia.indexer import bloques, fotografiar
from vigia.indexer.getlogs import NodosDeEventos
from vigia.indexer.protocolos import PROTOCOLOS
from vigia.rpc import LlamarLote

log = logging.getLogger(__name__)

BIEN, MAL, INCOMPLETO = "ok", "failed", "incomplete"

UN_DIA = timedelta(days=1)

REINTENTO = timedelta(hours=1)
"""Espera antes de repetir un informe incompleto. Se dobla con cada intento, hasta un día.

Cada informe gasta unas 12.000 unidades de Alchemy, la cuarta parte que un día de ingesta."""

MAXIMO_INTENTOS = 10
"""A partir de aquí, casi una semana, hay que repetirlo a mano. Sin tope, con un servicio caído un
mes se repetirían 30 días cada día, y se gastarían las unidades que necesita la ingesta."""

PLAZO = UN_DIA
"""Desde que acaba un día hasta que se echa de menos su informe. Lo normal es media hora."""


@dataclass(frozen=True)
class Informe:
    fecha: date
    resultado: str
    intento: datetime  # cuándo fue el último
    intentos: int
    error: str | None  # por qué se cortó el último, si se cortó
    controles: Sequence[Control]


# ---------------------------------------------------------------------------------- hacer uno


class TodaviaNo(ValueError):
    """A ese día aún le faltan eventos o fotos."""


def hacer(
    con: Conexion, llamar: LlamarLote, nodos: Mapping[str, NodosDeEventos], fecha: date
) -> tuple[Dia, list[Control]]:
    """Revisa ese día, sin guardar nada. ``TodaviaNo`` si aún le faltan eventos o fotos."""
    tope = min(progreso.leer(con, progreso.eventos(p)) for p in PROTOCOLOS)
    if tope == progreso.SIN_EMPEZAR:
        raise TodaviaNo("no hay eventos en la base de datos")
    try:
        d = calidad.dia(bloques.lector_rpc(llamar), fecha, tope)
    except ValueError as e:
        raise TodaviaNo(str(e)) from None
    hora = fotografiar.ultima_hora(con)
    if hora is not None and hora * 3600 < d.fin.timestamp():
        raise TodaviaNo("la ingesta aún no ha hecho todas sus fotos")
    return d, calidad.revisar(con, llamar, nodos, d)


def resultado(controles: Sequence[Control]) -> str:
    """Si algo se ha quedado sin mirar, ``INCOMPLETO``, aunque ya haya fallos: hay que repetirlo."""
    if not controles or any(c.sin_mirar for c in controles):
        return INCOMPLETO
    return BIEN if all(c.bien for c in controles) else MAL


# ------------------------------------------------------------------------------------- guardar

_INFORME = """
INSERT INTO quality_reports (chain_id, day, result, first_block, last_block, tried_at)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT (chain_id, day) DO UPDATE SET
  result = EXCLUDED.result, first_block = EXCLUDED.first_block, last_block = EXCLUDED.last_block,
  tried_at = EXCLUDED.tried_at, attempts = quality_reports.attempts + 1, error = NULL
"""

_CONTROL = """
INSERT INTO quality_checks
  (chain_id, day, position, name, checked, failures, warnings, unchecked)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
"""

_CORTADO = """
INSERT INTO quality_reports (chain_id, day, result, tried_at, error) VALUES (%s, %s, %s, %s, %s)
ON CONFLICT (chain_id, day) DO UPDATE SET
  tried_at = EXCLUDED.tried_at, attempts = quality_reports.attempts + 1, error = EXCLUDED.error
"""


def guardar(con: Conexion, d: Dia, controles: Sequence[Control], ahora: datetime) -> None:
    """Guarda el informe de ese día, en lugar del que hubiera."""
    informe = (BASE, d.fecha, resultado(controles), d.antes + 1, d.ultimo, ahora)
    filas = [
        (BASE, d.fecha, i, c.nombre, c.revisados, list(c.fallos), list(c.avisos), list(c.sin_mirar))
        for i, c in enumerate(controles, 1)
    ]
    with con.transaction(), con.cursor() as cur:
        cur.execute(_INFORME, informe)
        cur.execute("DELETE FROM quality_checks WHERE chain_id = %s AND day = %s", (BASE, d.fecha))
        cur.executemany(_CONTROL, filas)


def apuntar_corte(con: Conexion, fecha: date, motivo: str, ahora: datetime) -> None:
    """El intento se ha cortado a medias: se apunta, y se conserva lo que se supiera de ese día."""
    con.execute(_CORTADO, (BASE, fecha, INCOMPLETO, ahora, motivo))


def leer(con: Conexion, desde: date, hasta: date) -> list[Informe]:
    """Los guardados de esos días, los dos incluidos, por orden."""
    controles: dict[date, list[Control]] = {}
    for fecha, *resto in con.execute(
        "SELECT day, name, checked, failures, warnings, unchecked FROM quality_checks"
        " WHERE chain_id = %s AND day BETWEEN %s AND %s ORDER BY day, position",
        (BASE, desde, hasta),
    ):
        controles.setdefault(fecha, []).append(Control(*resto))
    return [
        Informe(fecha, salio, intento, intentos, error, controles.get(fecha, []))
        for fecha, salio, intento, intentos, error in con.execute(
            "SELECT day, result, tried_at, attempts, error FROM quality_reports"
            " WHERE chain_id = %s AND day BETWEEN %s AND %s ORDER BY day",
            (BASE, desde, hasta),
        )
    ]


# ------------------------------------------------------------------------------- cuáles faltan


def primer_dia(con: Conexion) -> date | None:
    """El primero que empezó ya con fotos, o None si no hay ninguna."""
    [(primera,)] = con.execute("SELECT min(ts) FROM positions_snapshot").fetchall()
    if primera is None:
        return None
    primera = primera.astimezone(UTC)
    fecha: date = primera.date()
    return fecha if primera.hour == 0 else fecha + UN_DIA


def _sin_terminar(con: Conexion, hasta: date) -> dict[date, Informe | None]:
    """Los días sin informe, o con uno incompleto, hasta ``hasta`` (incluido)."""
    primero = primer_dia(con)
    if primero is None:
        return {}
    hechos = {i.fecha: i for i in leer(con, primero, hasta)}
    todos = [primero + UN_DIA * n for n in range((hasta - primero).days + 1)]
    return {f: hechos.get(f) for f in todos if f not in hechos or hechos[f].resultado == INCOMPLETO}


def tocan(con: Conexion, ahora: datetime) -> list[date]:
    """Los días que se pueden revisar ya, por orden.

    Ninguno mientras la ingesta recupera fotos: gastan del mismo nodo, y ella va primero.
    """
    hora = fotografiar.ultima_hora(con)
    if hora is None or int(ahora.timestamp()) // 3600 - hora > 1:
        return []
    completo = datetime.fromtimestamp(hora * 3600, UTC).date() - UN_DIA
    return [
        fecha
        for fecha, informe in _sin_terminar(con, completo).items()
        if informe is None
        or (
            informe.intentos < MAXIMO_INTENTOS
            and ahora - informe.intento >= min(REINTENTO * 2 ** (informe.intentos - 1), UN_DIA)
        )
    ]


def atrasados(con: Conexion, ahora: datetime) -> list[date]:
    """Los días que acabaron hace más de ``PLAZO`` y siguen sin un informe completo."""
    return list(_sin_terminar(con, (ahora - PLAZO).astimezone(UTC).date() - UN_DIA))


# ----------------------------------------------------------------------------------- el servicio


def siguiente(
    con: Conexion,
    revisar: Callable[[date], tuple[Dia, list[Control]]],
    ahora: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> bool:
    """Hace el informe del primer día que toque. Devuelve True si quedan más: no hay que esperar.

    Si se corta, se apunta y se deja para más tarde: un día que falle no frena a los demás.
    """
    fechas = tocan(con, ahora())
    if not fechas:
        return False
    fecha = fechas[0]
    try:
        d, controles = revisar(fecha)
        guardar(con, d, controles, ahora())
    except Exception as e:  # sea lo que sea, los demás días tienen que seguir
        # El texto de un error inesperado podría llevar la dirección de un nodo, con su clave
        previsto = isinstance(e, RuntimeError)
        motivo = str(e) if previsto else type(e).__name__
        log.warning("Informe del %s, a medias: %s", fecha, motivo, exc_info=not previsto)
        apuntar_corte(con, fecha, motivo, ahora())
        return False
    _apuntar_en_el_log(fecha, controles)
    return len(fechas) > 1


def _apuntar_en_el_log(fecha: date, controles: Sequence[Control]) -> None:
    pasan, avisos = sum(c.bien for c in controles), sum(len(c.avisos) for c in controles)
    log.info("Informe del %s: pasan %d de %d, %d avisos", fecha, pasan, len(controles), avisos)
    for c in controles:
        if c.fallos:
            log.error("%s, %s: %d fallos, como: %s", fecha, c.nombre, len(c.fallos), c.fallos[0])
        elif not c.revisados and not c.sin_mirar:
            log.error("%s, %s: no había nada que mirar", fecha, c.nombre)
        for motivo in c.sin_mirar:
            log.warning("%s, %s: sin mirar. %s", fecha, c.nombre, motivo)
