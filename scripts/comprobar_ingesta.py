"""¿Ha ido bien la ingesta durante un tramo de horas? Solo lee: no cambia nada.

Uso (desde la raíz de vigia-core, en el equipo donde corre la ingesta, con sus contenedores):
    uv run --env-file .env python scripts/comprobar_ingesta.py --desde 2026-12-25T00:00Z

``--horas`` dice cuántas dura el tramo (72 por defecto) y ``--rapido`` se salta la comparación de
los eventos con otros nodos, que tarda unos 10 minutos para 72 horas. Si el tramo no ha terminado,
comprueba lo que lleva. Termina con error si hay algún fallo o si, con el tramo ya terminado,
quedan fotos sin recuperar o eventos sin comparar.

El equipo puede haberse apagado o suspendido dentro del tramo: al volver la ingesta recupera lo que
falte, y eso es lo que se comprueba.
"""

import argparse
import json
import subprocess
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from vigia import bd, config, progreso, rpc, tramo
from vigia.bd import Conexion
from vigia.indexer import bloques, fotografiar
from vigia.indexer.getlogs import NodosDeEventos
from vigia.indexer.masiva import ESQUEMA
from vigia.indexer.protocolos import PROTOCOLOS
from vigia.tramo import EventoWindows, FotoHora, Hallazgo

# Para ver en el log la revisión de mercados anterior al tramo
_ANTES = timedelta(hours=25)

_FOTOS = """
SELECT date_trunc('hour', s.ts, 'UTC'), p.protocol, count(DISTINCT s.ts), min(s.ts),
  array_agg(DISTINCT s.block),
  count(*) FILTER (WHERE s.debt_usd >= 100 OR s.debt_usd IS NULL),
  count(*) FILTER (WHERE s.debt_usd IS NULL),
  count(*) FILTER (WHERE s.debt_usd < 100)
FROM positions_snapshot AS s JOIN positions AS p ON p.id = s.position_id
WHERE p.chain_id = %s AND s.ts >= %s AND s.ts < %s
GROUP BY 1, 2
"""

_EVENTOS = """
SELECT block, extract(epoch FROM ts)::bigint, log_index, tx_hash, address,
  topic0, topic1, topic2, topic3, data
FROM events_raw WHERE chain_id = %s AND topic0 = ANY(%s) AND block BETWEEN %s AND %s
"""

_VISOR = """
$ErrorActionPreference = 'Stop'
$filtro = @{{LogName='System'; Id=41,42,105,107,506,507,1074,6005,6006,6008
  StartTime=[datetime]::Parse('{desde}'); EndTime=[datetime]::Parse('{hasta}')}}
try {{ $eventos = @(Get-WinEvent -FilterHashtable $filtro -Oldest) }}
catch {{
  if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound*') {{ throw }}
  $eventos = @()
}}
foreach ($e in $eventos) {{
  $ac = ''
  if ($e.Id -eq 105) {{
    $ac = (([xml]$e.ToXml()).Event.EventData.Data | Where-Object Name -eq 'AcOnline').'#text'
  }}
  '{{0}};{{1}};{{2}};{{3}}' -f $e.Id, $e.ProviderName,
    $e.TimeCreated.ToUniversalTime().ToString('o'), $ac
}}
"""


def ejecutar(orden: Sequence[str]) -> str:
    """La salida de un programa, con sus errores. Si falla, ``RuntimeError``."""
    r = subprocess.run(
        orden,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if r.returncode:
        raise RuntimeError(f"{orden[0]} ha fallado: {r.stdout.strip()[-200:]}")
    return r.stdout


def docker_log(contenedor: str, desde: datetime, hasta: datetime | None = None) -> str:
    fin = ["--until", hasta.isoformat()] if hasta else []
    return ejecutar(["docker", "logs", "--since", desde.isoformat(), *fin, contenedor])


def fotos(con: Conexion, desde: datetime, hasta: datetime) -> list[FotoHora]:
    filas = con.execute(_FOTOS, (config.BASE, desde, hasta)).fetchall()
    return [
        FotoHora(
            hora.astimezone(UTC), protocolo, momentos, primera.astimezone(UTC), frozenset(b), *n
        )
        for hora, protocolo, momentos, primera, b, *n in filas
    ]


def eventos_de_windows(desde: datetime, hasta: datetime) -> list[EventoWindows] | None:
    """Los del visor de eventos que importan, o ``None`` si esto no es Windows."""
    if sys.platform != "win32":
        return None
    guion = _VISOR.format(desde=desde.isoformat(), hasta=hasta.isoformat())
    salida = ejecutar(["powershell", "-NoProfile", "-NonInteractive", "-Command", guion])
    return [tramo.leer_evento(x) for x in salida.splitlines() if x]


def comparar(
    con: Conexion, url: str, desde: datetime, hasta: datetime
) -> tuple[list[Hallazgo], str, datetime | None]:
    """Los eventos definitivos del tramo, contra los de un nodo público, y hasta qué hora llegan."""
    llamar = rpc.cliente_rpc(url, timeout=30, reintentos=4)
    leer = bloques.lector_rpc(llamar)
    tope = min(progreso.leer(con, progreso.eventos(p)) for p in PROTOCOLOS)
    rango = tramo.rango_a_comparar(leer, desde, hasta, tope)
    if rango is None:
        sin_nada = Hallazgo(False, "Todavía no hay nada definitivo del tramo que comparar")
        return [sin_nada], "", None
    primero, ultimo, comparado = rango
    filtro = {c: t for p in PROTOCOLOS.values() for c, t in p.filtro(llamar).items()}
    temas = sorted({bytes.fromhex(t[2:]) for temas in filtro.values() for t in temas})
    nodo = NodosDeEventos([llamar])
    hechos = 0

    def del_nodo(a: int, b: int) -> list[tuple[object, ...]]:
        nonlocal hechos
        hechos += 1
        if hechos % 50 == 0:
            print(f"  ... {url}: bloque {b:,} de {ultimo:,}", file=sys.stderr, flush=True)
        filas = nodo.eventos(filtro, a, b).to_pylist()
        return [tuple(e[k] for k in ESQUEMA.names) for e in filas]

    def de_la_bd(a: int, b: int) -> list[tuple[object, ...]]:
        return con.execute(_EVENTOS, (config.BASE, temas, a, b)).fetchall()

    total, faltan, sobran = tramo.comparar_eventos(del_nodo, de_la_bd, primero, ultimo)
    hallazgos = []
    if faltan or sobran or not total:
        texto = f"{total:,} en el nodo, faltan {faltan:,} y sobran {sobran:,}"
        hallazgos.append(Hallazgo(True, texto))
    if comparado + timedelta(seconds=60) < hasta:
        cuando = f"{comparado:%d-%m %H:%M}"
        texto = f"Solo comparados {total:,}, hasta las {cuando}: lo demás aún no es definitivo"
        hallazgos.append(Hallazgo(False, texto))
    return hallazgos, f"{total:,} iguales (bloques {primero:,} a {ultimo:,})", comparado


def informar(seccion: str, hallazgos: Sequence[Hallazgo], bien: str) -> Sequence[Hallazgo]:
    """Escribe el resultado de una comprobación y devuelve sus hallazgos."""
    if not hallazgos:
        print(f"BIEN   {seccion}: {bien}")
    graves_primero = sorted(hallazgos, key=lambda h: not h.grave)
    for h in graves_primero[:15]:
        print(f"{'FALLO' if h.grave else 'MIRAR'}  {seccion}: {h.texto}")
    if len(hallazgos) > 15:
        print(f"       {seccion}: y {len(hallazgos) - 15} más")
    return hallazgos


def main() -> None:
    opciones = argparse.ArgumentParser(description="Comprueba la ingesta en un tramo de horas")
    opciones.add_argument("--desde", type=datetime.fromisoformat, required=True, help="en UTC")
    opciones.add_argument("--horas", type=int, default=72)
    opciones.add_argument("--rapido", action="store_true", help="sin comparar los eventos")
    args = opciones.parse_args()
    desde: datetime = args.desde
    if desde.utcoffset() != timedelta(0) or desde.replace(minute=0, second=0) != desde:
        raise SystemExit("--desde tiene que ser una hora en punto en UTC, como 2026-12-25T00:00Z")
    ahora = datetime.now(UTC)
    final = desde + timedelta(hours=args.horas)
    hasta = min(final, ahora)
    if ahora <= desde:
        raise SystemExit("El tramo aún no ha empezado")
    horas = tramo.horas_esperadas(desde, args.horas, ahora)
    print(f"Tramo: {desde:%d-%m %H:%M} a {final:%d-%m %H:%M} UTC ({args.horas} h)")

    inspeccion = json.loads(ejecutar(["docker", "inspect", "vigia-db", "vigia-ingesta"]))
    eventos = eventos_de_windows(desde, hasta)
    suspensiones = tramo.periodos_en_suspension(eventos or [], desde, hasta)
    vistos: list[Hallazgo] = []
    with bd.conectar(config.variable("DATABASE_URL")) as con:
        con.execute("SET default_transaction_read_only = on")
        # La última, antes que la lista: una foto guardada entre medias queda como pendiente
        reciente = fotografiar.ultima_hora(con)
        guardadas = fotos(con, desde, final)
        # El log, después de las fotos: cada una se apunta en él justo después de guardarse
        registros = tramo.leer_log(docker_log("vigia-ingesta", desde - _ANTES))
        del_tramo = [r for r in registros if desde <= r.hora <= hasta + tramo.MARGEN_FOTO]
        ultima = None if reciente is None else datetime.fromtimestamp(reciente * 3600, UTC)
        horas, pendientes = tramo.separar_pendientes(horas, ultima)
        con_foto = f"{len(horas)} horas, los dos protocolos" if horas else "aún no toca ninguna"
        vistos += informar("Fotos", tramo.revisar_fotos(guardadas, horas), con_foto)
        if pendientes:
            texto = f"{len(pendientes)} horas por recuperar, desde las {pendientes[0]:%d-%m %H:%M}"
            vistos += informar("Fotos", [Hallazgo(False, texto)], "")
        vistos += informar(
            "Fotos en el log", tramo.revisar_autoria(guardadas, registros), "las hizo la ingesta"
        )
        vistos += informar(
            "Deuda",
            tramo.revisar_desajustes(guardadas, registros),
            "la sumada cuadra con la del contrato en todas las fotos",
        )
        vistos += informar(
            "Latido",
            tramo.revisar_latido(registros, desde, hasta, suspensiones, ahora),
            "sin huecos en el log",
        )
        vistos += informar(
            "Bloque definitivo",
            tramo.revisar_definitivo(registros, desde, hasta),
            "nunca ha estado parado",
        )
        vistos += informar(
            "Arranques",
            tramo.revisar_arranques(registros, desde, final),
            "ninguno dentro del tramo que conste en el log",
        )
        vistos += informar(
            "Avisos", tramo.revisar_avisos(del_tramo, final), "ninguno fuera de lo normal"
        )
        vistos += informar(
            "Contenedores",
            tramo.revisar_contenedores(inspeccion, desde, final, ahora),
            "la base de datos y la ingesta, sin reinicios",
        )
        vistos += informar(
            "Base de datos",
            tramo.revisar_log_bd(docker_log("vigia-db", desde, hasta)),
            "sin apagados ni errores graves",
        )
        vistos += informar(
            "Copias",
            tramo.revisar_log_copias(docker_log("vigia-copias", desde, hasta), desde, hasta),
            "ni fallos ni más de un día sin copia",
        )
        windows = (
            [Hallazgo(False, "No se ha comprobado: solo se sabe mirar en Windows")]
            if eventos is None
            else tramo.revisar_windows(eventos)
        )
        vistos += informar("Windows", windows, "ni reinicios, ni suspensiones, ni desenchufes")
        comparados: list[datetime | None] = []
        for url in () if args.rapido else config.NODOS_DE_EVENTOS:
            seccion = f"Eventos ({url.removeprefix('https://')})"
            try:
                hallazgos, bien, comparado = comparar(con, url, desde, hasta)
            except (RuntimeError, ValueError) as e:
                fallo = Hallazgo(False, f"No se han podido comparar: {e}")
                hallazgos, bien, comparado = [fallo], "", None
            comparados.append(comparado)
            vistos += informar(seccion, hallazgos, bien)

    print("CU     Se miran en el panel de Alchemy, día a día: menos de 150.000 (lo normal, 45.000)")
    if args.rapido:
        print("       Sin comparar los eventos: falta lanzarlo sin --rapido")
    bien_ido, linea = tramo.veredicto(vistos, final, ahora, comparados, len(pendientes))
    if not bien_ido:
        sys.exit(linea)
    print(linea)


if __name__ == "__main__":
    main()
