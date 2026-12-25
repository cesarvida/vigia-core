"""Los eventos de un día: los mismos que tienen otros nodos, y con su hora.

Es la única manera de ver un movimiento perdido que no deja rastro en ningún total (los que no ve
``vigia.calidad.conciliacion``): preguntar a otro que también lo haya guardado.
"""

from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor

from vigia import tramo
from vigia.bd import Conexion
from vigia.calidad.base import Control, Dia
from vigia.config import BASE
from vigia.indexer.bloques import LectorMarcas
from vigia.indexer.getlogs import NodosDeEventos
from vigia.indexer.masiva import ESQUEMA, Filtro
from vigia.indexer.protocolos import PROTOCOLOS
from vigia.rpc import LlamarLote

TROZO = 10_000
"""Bloques por petición: un día son 43. Si a un nodo le parecen demasiados eventos, se parte."""

_EVENTOS = """
SELECT block, extract(epoch FROM ts)::bigint, log_index, tx_hash, address,
  topic0, topic1, topic2, topic3, data
FROM events_raw WHERE chain_id = %s AND topic0 = ANY(%s) AND block BETWEEN %s AND %s
"""


def filtro_de_todos(llamar: LlamarLote) -> Filtro:
    """Los contratos y los eventos que sigue Vigía, de todos los protocolos."""
    return {c: t for p in PROTOCOLOS.values() for c, t in p.filtro(llamar).items()}


def lector_bd(con: Conexion, filtro: Filtro) -> tramo.Lector:
    """Nuestros eventos de un rango de bloques."""
    temas = sorted({bytes.fromhex(t[2:]) for temas in filtro.values() for t in temas})
    return lambda a, b: con.execute(_EVENTOS, (BASE, temas, a, b)).fetchall()


def lector_nodo(nodo: NodosDeEventos, filtro: Filtro) -> tramo.Lector:
    """Los de un nodo, con la misma forma."""
    return lambda a, b: [
        tuple(e[k] for k in ESQUEMA.names) for e in nodo.eventos(filtro, a, b).to_pylist()
    ]


def en_otros_nodos(
    con: Conexion, filtro: Filtro, nodos: Mapping[str, NodosDeEventos], d: Dia
) -> Control:
    """Los eventos del día, uno a uno, contra cada nodo de ``nodos`` (nombre → nodo).

    El primero es del que lee la ingesta: que esté de acuerdo dice poco, y si no contesta (guarda
    un mes) es solo un aviso. Los demás son la segunda opinión: sin ellos, queda sin mirar.
    """
    de_la_bd = lector_bd(con, filtro)

    def comparar(nombre: str) -> tuple[int, list[str], str]:
        """(eventos del nodo, diferencias, por qué no ha contestado)."""
        try:
            total, faltan, sobran = tramo.comparar_eventos(
                lector_nodo(nodos[nombre], filtro), de_la_bd, d.antes + 1, d.ultimo, TROZO
            )
        except RuntimeError as e:
            return 0, [], f"{nombre} no ha dado los eventos: {e}"
        lineas = [
            f"{nombre}: {que} {len(cuales):,}, el primero en el bloque {cuales[0][0]:,}"
            for que, cuales in (("faltan", faltan), ("sobran", sobran))
            if cuales
        ]
        return total, lineas, ""

    with ThreadPoolExecutor(len(nodos)) as hilos:
        resultados = list(hilos.map(comparar, nodos))
    fallos = [linea for _, lineas, _ in resultados for linea in lineas]
    avisos = [motivo for _, _, motivo in resultados[:1] if motivo]
    sin_mirar = [motivo for _, _, motivo in resultados[1:] if motivo]
    vistos = max(total for total, _, _ in resultados)
    return Control("Eventos: los mismos en otros nodos", vistos, fallos, avisos, sin_mirar)


# Un bloque tiene una sola hora, dentro del día, y nunca anterior a la del bloque de antes
_HORAS_MAL = """
SELECT block, primera, ultima, anterior, count(*) OVER () FROM (
  SELECT block, min(ts) AS primera, max(ts) AS ultima,
         lag(max(ts)) OVER (ORDER BY block) AS anterior
  FROM events_raw WHERE chain_id = %(red)s AND block > %(antes)s AND block <= %(ultimo)s
  GROUP BY block) AS b
WHERE primera <> ultima OR primera < anterior OR primera < %(desde)s OR ultima >= %(hasta)s
ORDER BY block LIMIT 1
"""


def horas(con: Conexion, leer: LectorMarcas, d: Dia) -> Control:
    """La hora de los eventos es posible, y la de cada foto es la de su bloque en la cadena."""
    buscar = {
        "red": BASE,
        "antes": d.antes,
        "ultimo": d.ultimo,
        "desde": d.inicio,
        "hasta": d.fin,
    }
    [(bloques,)] = con.execute(
        "SELECT count(DISTINCT block) FROM events_raw"
        " WHERE chain_id = %(red)s AND block > %(antes)s AND block <= %(ultimo)s",
        buscar,
    ).fetchall()
    fallos = []
    for bloque, primera, ultima, anterior, cuantos in con.execute(_HORAS_MAL, buscar):
        fallos.append(
            f"{cuantos:,} bloques con eventos a una hora imposible; el primero, el {bloque:,}"
            f" (de {primera} a {ultima}; el anterior, {anterior})"
        )
    fotos = [
        (bloque, int(ts.timestamp()))
        for ts, bloque in con.execute(
            "SELECT DISTINCT ts, block FROM positions_snapshot"
            " WHERE ts >= %(desde)s AND ts < %(hasta)s",
            buscar,
        )
    ]
    reales = leer(sorted({b for b, _ in fotos})) if fotos else {}
    fallos += [
        f"La foto del bloque {b:,} dice {ts}, y su hora es {reales[b]} (Unix)"
        for b, ts in fotos
        if ts != reales[b]
    ]
    return Control("Horas: eventos y fotos", bloques + len(fotos), fallos)
