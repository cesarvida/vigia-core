"""¿Ha ido bien la ingesta durante un tramo de horas?

Sirve para la prueba de 72 horas (T06) y para otras más largas, como 30 días seguidos. Aquí está
solo lo que se decide a partir de los datos. Quién los lee (la base de datos, Docker, Windows y
otros nodos) es ``scripts/comprobar_ingesta.py``.

Lo que se exige es que no falte nada: cada hora con su foto y ningún evento perdido. El equipo no
tiene que estar siempre encendido: apagarlo, suspenderlo o reiniciarlo no suspende el tramo, porque
al volver se recupera todo. Esas cosas solo se apuntan, para mirarlas.

Cada comprobación devuelve sus hallazgos. Los graves suspenden el tramo; los demás hay que mirarlos.
"""

import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any, NamedTuple

from vigia import progreso
from vigia.indexer import bloques, directo
from vigia.indexer.bloques import LectorMarcas


class Hallazgo(NamedTuple):
    grave: bool
    texto: str


def _cuando(momento: datetime) -> str:
    return momento.strftime("%d-%m %H:%M")


# ----------------------------------------------------------------------------------------- fotos

PROTOCOLOS_CON_FOTO = ("morpho", "aave")

MARGEN_FOTO = timedelta(minutes=40)
"""La foto de una hora se hace cuando su primer bloque ya es definitivo, unos 20 minutos después:
pasado este margen, tiene que estar, o la ingesta la tiene que estar recuperando."""

MAXIMO_SIN_DOLARES = 0.10
"""Lo normal es menos del 0,1 % de las posiciones. Con más de un 10 %, lo que falla son los precios,
y las cifras en dólares de esa hora no valen."""


class FotoHora(NamedTuple):
    """Lo que hay guardado de un protocolo en una hora de la cadena."""

    hora: datetime  # en punto, UTC
    protocolo: str
    momentos: int  # cuántas horas de bloque distintas
    primera: datetime  # la hora del primer bloque fotografiado
    bloques: frozenset[int]
    con_deuda: int  # posiciones con 100 $ o más de deuda, o sin dólares
    sin_dolares: int
    menores: int  # posiciones con menos de 100 $: solo las tienen las fotos completas


def horas_esperadas(desde: datetime, horas: int, ahora: datetime) -> list[datetime]:
    """Las horas del tramo que ya deberían tener su foto."""
    todas = (desde + timedelta(hours=i) for i in range(horas))
    return [h for h in todas if h + MARGEN_FOTO <= ahora]


def separar_pendientes(
    horas: Sequence[datetime], ultima: datetime | None
) -> tuple[list[datetime], list[datetime]]:
    """(Horas que ya tienen que tener foto, horas que la ingesta aún no ha recuperado).

    ``ultima`` es la hora de la foto más reciente. Se recuperan en orden: las posteriores a ella
    están por hacer, y una anterior que falte se ha perdido.
    """
    hechas = [h for h in horas if ultima is not None and h <= ultima]
    return hechas, list(horas[len(hechas) :])


def revisar_fotos(filas: Sequence[FotoHora], horas: Sequence[datetime]) -> list[Hallazgo]:
    """Una foto por hora y protocolo, y una completa cada día."""
    por_hora = {(f.hora, f.protocolo): f for f in filas}
    hallazgos: list[Hallazgo] = []
    for protocolo in PROTOCOLOS_CON_FOTO:
        antes = 0
        for hora in horas:
            f = por_hora.get((hora, protocolo))
            cual = f"la foto de las {_cuando(hora)} ({protocolo})"
            if f is None:
                hallazgos.append(Hallazgo(True, f"Falta {cual}"))
                continue
            if f.momentos > 1:
                hallazgos.append(Hallazgo(False, f"{f.momentos} fotos en vez de {cual}"))
            if f.primera - hora > timedelta(minutes=10):
                minuto = f.primera.minute
                hallazgos.append(Hallazgo(False, f"Tardía {cual}: es del minuto {minuto}"))
            if antes and abs(f.con_deuda - antes) > antes * 0.02:
                cambio = f"{antes:,} a {f.con_deuda:,} posiciones"
                hallazgos.append(Hallazgo(False, f"Salto en {cual}: de {cambio}"))
            if f.sin_dolares > 50:
                grave = f.sin_dolares > f.con_deuda * MAXIMO_SIN_DOLARES
                hallazgos.append(Hallazgo(grave, f"{f.sin_dolares:,} sin dólares en {cual}"))
            antes = f.con_deuda
    # La primera foto de cada día es de todos: si falló la de las 00:00, lo es la siguiente
    for dia in sorted({h.date() for h in horas if h.hour == 0}):
        if not any(f.menores for f in filas if f.hora.date() == dia):
            hallazgos.append(Hallazgo(True, f"Falta la foto completa del {dia:%d-%m}"))
    return hallazgos


# ------------------------------------------------------------------------------- log de la ingesta

_LINEA = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (DEBUG|INFO|WARNING|ERROR|CRITICAL) +(.*)")
_FOTO = re.compile(r"Fotos en los bloques ([\d,]+) \(Morpho\) y ([\d,]+) \(Aave\)")
_DEFINITIVO = re.compile(r"\(definitivo: ([\d,]+)\)")
_NORMALES = (
    re.compile(r"Sin foto: \d+ posiciones con el oráculo roto y 0 de tokens"),
    re.compile(r"Sin precio en dólares de fiar de [1-3] tokens "),
)

HUECO_PARA_MIRAR = timedelta(seconds=150)
"""Entre una vuelta y otra pasa un minuto. Una lectura lenta puede alargarlo sin perder nada."""

VUELTAS_FALLIDAS = 3
"""Seguidas y sin contar las de ``_SIN_RED``. Una suelta no pierde nada: se repite al minuto."""

_SIN_CONEXION = (
    r"(?:Ningún nodo respondió a la llamada: )?fallo de red \(Connect(?:Error|Timeout)\)"
)
_SIN_RED = re.compile(
    rf"RuntimeError: Ningún nodo dio los eventos: {_SIN_CONEXION}(?:; {_SIN_CONEXION})*"
)
"""No se pudo ni conectar con ningún nodo: es la red, no el programa."""


class Registro(NamedTuple):
    hora: datetime
    nivel: str
    mensaje: str
    traza: bool  # con el rastro de un error de Python debajo
    error: str = ""  # la última línea del rastro, que dice qué error fue


def leer_log(texto: str) -> list[Registro]:
    """Las líneas del log de la ingesta, que van en hora UTC."""
    registros: list[Registro] = []
    for linea in texto.splitlines():
        if m := _LINEA.match(linea):
            hora = datetime.fromisoformat(m[1]).replace(tzinfo=UTC)
            registros.append(Registro(hora, m[2], m[3], False))
        elif linea.startswith("Traceback") and registros:
            registros[-1] = registros[-1]._replace(traza=True)
        elif linea.strip() and not linea.startswith(" ") and registros and registros[-1].traza:
            registros[-1] = registros[-1]._replace(error=linea.strip())
    return registros


def _vueltas(registros: Sequence[Registro], desde: datetime, hasta: datetime) -> list[Registro]:
    return [r for r in registros if r.mensaje.startswith("Bloque ") and desde <= r.hora <= hasta]


def _minutos(rato: timedelta) -> str:
    return f"{rato / timedelta(minutes=1):.0f} min"


def revisar_latido(
    registros: Sequence[Registro],
    desde: datetime,
    hasta: datetime,
    suspensiones: Sequence[tuple[datetime, datetime]] = (),
    ahora: datetime | None = None,
) -> list[Hallazgo]:
    """Ratos sin vueltas. Si coinciden con un rato en suspensión, se dice.

    No suspenden: lo que pasa en ellos se recupera al volver, y si faltara algo lo dirían las fotos
    y los eventos. Un hueco que empieza dentro del tramo se mide entero, aunque acabe después: si
    no, una ingesta colgada en los últimos minutos pasaría por un hueco corto.
    """
    hallazgos: list[Hallazgo] = []
    momentos = [r.hora for r in _vueltas(registros, desde, hasta)]
    if ahora and hasta - [desde, *momentos][-1] > HUECO_PARA_MIRAR:
        hasta = next((r.hora for r in _vueltas(registros, hasta, ahora)), ahora)
    for a, b in pairwise([desde, *momentos, hasta]):
        if b - a <= HUECO_PARA_MIRAR:
            continue
        texto = f"{_minutos(b - a)} sin vueltas desde las {_cuando(a)}"
        if any(entra < b and sale > a for entra, sale in suspensiones):
            texto += ", con el portátil en suspensión"
        hallazgos.append(Hallazgo(False, texto))
    return hallazgos


def revisar_definitivo(
    registros: Sequence[Registro], desde: datetime, hasta: datetime
) -> list[Hallazgo]:
    """Hay vueltas, pero el bloque definitivo no avanza.

    Solo hay que mirarlo: la ingesta sigue leyendo y no se pierde nada. Puede ser la cadena, que
    tarda en dar los bloques por definitivos, o el nodo. Si dura tanto que se salta una hora, lo
    dicen las fotos. Sin ninguna vuelta en medio no se dice nada: ese rato lo cuenta el latido.
    """
    vueltas = _vueltas(registros, desde, hasta)
    avances: list[datetime] = []
    anterior = ""
    for r in vueltas:
        if (m := _DEFINITIVO.search(r.mensaje)) and m[1] != anterior:
            avances.append(r.hora)
            anterior = m[1]
    return [
        Hallazgo(False, f"{_minutos(b - a)} sin avanzar desde las {_cuando(a)}")
        for a, b in pairwise([desde, *avances, hasta])
        if b - a > progreso.RETRASO_MAXIMO and any(a < r.hora < b for r in vueltas)
    ]


def revisar_arranques(
    registros: Sequence[Registro], desde: datetime, final: datetime
) -> list[Hallazgo]:
    """Arranques que Docker ya no recuerda, porque la ingesta se reinició otra vez después.

    Los mercados se revisan al arrancar y luego una vez al día: dos revisiones en menos de 23 horas
    delatan un arranque entre ellas. No ve el que cae en la hora anterior a la revisión que tocaba.
    """
    revisiones = [r.hora for r in registros if r.mensaje.startswith("Mercados de Morpho: ")]
    seguidas = timedelta(seconds=directo.CADA_REVISION - 60 * 60)
    return [
        Hallazgo(False, f"La ingesta volvió a arrancar a las {_cuando(b)}")
        for a, b in pairwise(revisiones)
        if desde <= b <= final and b - a < seguidas
    ]


_DESAJUSTE = "La deuda de "
"""Así empieza el error de ``fotografiar.tomar`` si la deuda sumada no es la del contrato."""


def revisar_desajustes(filas: Sequence[FotoHora], registros: Sequence[Registro]) -> list[Hallazgo]:
    """Deuda que no cuadra en una foto del tramo, se hiciera cuando se hiciera.

    El error sale justo después de la línea de su foto: así se sabe de cuál es, aunque se
    recuperara pasado el tramo.
    """
    del_tramo = {bloque for f in filas for bloque in f.bloques}
    de_la_foto: set[int] = set()
    cuando: list[datetime] = []
    for r in registros:
        if m := _FOTO.match(r.mensaje):
            de_la_foto = {int(bloque.replace(",", "")) for bloque in m.groups()}
        elif r.mensaje.startswith(_DESAJUSTE) and de_la_foto & del_tramo:
            cuando.append(r.hora)
    if not cuando:
        return []
    primera = _cuando(cuando[0])
    texto = f"{len(cuando)} fotos con deuda que no cuadra (la primera, hecha el {primera})"
    return [Hallazgo(True, texto)]


def revisar_avisos(registros: Sequence[Registro], final: datetime | None = None) -> list[Hallazgo]:
    """Los avisos y errores del log, agrupados por su primera frase.

    Son graves los errores, los errores no previstos (llevan rastro) y varias vueltas fallidas
    seguidas. Los avisos de cada foto sobre oráculos rotos y tokens sin precio son normales.

    Las vueltas que fallan por no haber red solo hay que mirarlas, sean las que sean: es como tener
    el equipo apagado, y lo que faltara lo dirían las fotos y los eventos.

    Lo apuntado pasado ``final`` solo se enseña: lo que pudiera estropear del tramo, las fotos,
    su deuda (``revisar_desajustes``) y los eventos, se comprueba aparte.
    """
    grupos: dict[tuple[bool, str], list[datetime]] = {}
    fallidas = 0
    for r in registros:
        if r.mensaje.startswith("Bloque "):
            fallidas = 0
        if r.nivel in ("DEBUG", "INFO") or any(n.match(r.mensaje) for n in _NORMALES):
            continue
        if r.mensaje.startswith(_DESAJUSTE):
            continue
        primera_frase = re.split(r"[.,] ", r.mensaje)[0]
        if r.mensaje.startswith("La vuelta ha fallado"):
            if _SIN_RED.fullmatch(r.error):
                grave = False
                primera_frase += ": sin red"
            else:
                fallidas += 1
                grave = fallidas >= VUELTAS_FALLIDAS
        else:
            grave = r.nivel != "WARNING" or r.traza
        if final and r.hora > final:
            grave = False
        grupos.setdefault((grave, primera_frase), []).append(r.hora)
    return [
        Hallazgo(grave, f"{len(horas)} x «{frase}» (la primera, {_cuando(horas[0])})")
        for (grave, frase), horas in grupos.items()
    ]


def revisar_autoria(filas: Sequence[FotoHora], registros: Sequence[Registro]) -> list[Hallazgo]:
    """Cada foto tiene que constar en el log: una hecha a mano taparía una hora perdida.

    También falta si el log se ha perdido, que es lo que pasa al recrear el contenedor.
    """
    en_el_log = {
        int(bloque.replace(",", ""))
        for r in registros
        if (m := _FOTO.match(r.mensaje))
        for bloque in m.groups()
    }
    motivo = "no consta en el log de la ingesta (hecha a mano, o el log se ha perdido)"
    return [
        Hallazgo(True, f"La foto de las {_cuando(hora)} {motivo}")
        for hora in sorted({f.hora for f in filas if not f.bloques <= en_el_log})
    ]


# ----------------------------------------------------------------- Windows, contenedores y copias

_ENERGIA = "Microsoft-Windows-Kernel-Power"
_REINICIOS = {
    (41, _ENERGIA),
    (1074, "User32"),
    (6005, "EventLog"),
    (6006, "EventLog"),
    (6008, "EventLog"),
}
_ENTRA_EN_SUSPENSION = {(42, _ENERGIA), (506, _ENERGIA)}  # 506 y 507: la suspensión moderna
_SALE_DE_SUSPENSION = {(107, _ENERGIA), (507, _ENERGIA)}
_BD_GRAVE = re.compile(r"PANIC|No space left|out of memory")
_BD_PARA_MIRAR = re.compile(r"starting PostgreSQL|not properly shut down")
_COPIA_HECHA = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d) Copia hecha")
SIN_COPIA = timedelta(hours=26)
"""Lo mismo que aguanta el healthcheck de las copias."""


class EventoWindows(NamedTuple):
    id: int
    proveedor: str
    hora: datetime
    con_corriente: bool | None  # solo lo dice el 105, el cambio de alimentación


def leer_evento(linea: str) -> EventoWindows:
    """Una línea «id;proveedor;hora;AcOnline» de las que saca el guion del visor de eventos."""
    numero, proveedor, hora, corriente = linea.split(";")
    return EventoWindows(
        int(numero),
        proveedor,
        datetime.fromisoformat(hora),
        None if not corriente else corriente == "true",
    )


def periodos_en_suspension(
    eventos: Iterable[EventoWindows], desde: datetime, hasta: datetime
) -> list[tuple[datetime, datetime]]:
    """Los ratos del tramo que el portátil ha pasado en suspensión, cada uno (entrada, salida)."""
    periodos: list[tuple[datetime, datetime]] = []
    entrada: datetime | None = None
    for e in sorted(eventos, key=lambda e: e.hora):
        if (e.id, e.proveedor) in _ENTRA_EN_SUSPENSION:
            entrada = entrada or e.hora
        elif (e.id, e.proveedor) in _SALE_DE_SUSPENSION:
            # Si lo primero que hay es una salida, entró antes de que empezara el tramo
            if entrada or not periodos:
                periodos.append((entrada or desde, e.hora))
            entrada = None
    if entrada:
        periodos.append((entrada, hasta))
    return periodos


def revisar_windows(eventos: Iterable[EventoWindows]) -> list[Hallazgo]:
    hallazgos: list[Hallazgo] = []
    suspensiones: list[datetime] = []
    for e in sorted(eventos, key=lambda e: e.hora):
        clave, cuando = (e.id, e.proveedor), _cuando(e.hora)
        if clave in _REINICIOS:
            texto = f"Windows se apagó o arrancó a las {cuando} (evento {e.id})"
            hallazgos.append(Hallazgo(False, texto))
        elif clave in _ENTRA_EN_SUSPENSION:
            suspensiones.append(e.hora)
        elif clave == (105, _ENERGIA) and e.con_corriente is False:
            hallazgos.append(Hallazgo(False, f"El portátil se desenchufó a las {cuando}"))
    if suspensiones:
        primera = _cuando(suspensiones[0])
        texto = f"El portátil entró en suspensión (la primera vez, a las {primera})"
        hallazgos.append(Hallazgo(False, texto))
    return hallazgos


def revisar_contenedores(
    inspecciones: Iterable[Mapping[str, Any]], desde: datetime, final: datetime, ahora: datetime
) -> list[Hallazgo]:
    """Con la salida de ``docker inspect``: si alguno se ha parado, reiniciado o recreado.

    Solo suspende quedarse sin memoria: de lo demás se recupera al volver. Con el tramo ya
    terminado, que ahora esté parado o enfermo no cuenta.
    """
    hallazgos: list[Hallazgo] = []
    for c in inspecciones:
        nombre, estado = str(c["Name"]).lstrip("/"), c["State"]
        arranque = datetime.fromisoformat(estado["StartedAt"])
        parada = datetime.fromisoformat(estado["FinishedAt"])  # la última; año 1 si no ha parado
        if arranque > final:
            texto = f"{nombre} arrancó a las {_cuando(arranque)}, pasado el tramo"
            hallazgos.append(Hallazgo(False, texto))
        problemas = []
        if desde < parada <= final:
            problemas.append(f"se paró a las {_cuando(parada)}, dentro del tramo")
        if desde < arranque <= final:
            veces = c["RestartCount"]
            reinicios = f" (Docker lo ha reiniciado {veces} veces)" if veces else ""
            problemas.append(f"arrancó a las {_cuando(arranque)}, dentro del tramo{reinicios}")
        if estado["OOMKilled"]:
            hallazgos.append(Hallazgo(True, f"{nombre} se quedó sin memoria"))
        if ahora <= final:
            if not estado["Running"]:
                problemas.append("está parado")
            elif estado.get("Health", {}).get("Status") == "unhealthy":
                problemas.append("está unhealthy")
        hallazgos.extend(Hallazgo(False, f"{nombre} {p}") for p in problemas)
    return hallazgos


def revisar_log_bd(texto: str) -> list[Hallazgo]:
    """Falta de disco o memoria de PostgreSQL, que suspende, y arranques y apagados sucios.

    De un apagón PostgreSQL se recupera solo, así que estos solo hay que mirarlos.
    """
    return [
        Hallazgo(bool(_BD_GRAVE.search(x)), x[:150])
        for x in texto.splitlines()
        if _BD_GRAVE.search(x) or _BD_PARA_MIRAR.search(x)
    ]


def revisar_log_copias(texto: str, desde: datetime, hasta: datetime) -> list[Hallazgo]:
    """Copias fallidas, y ratos sin ninguna.

    La copia diaria no es parte de la prueba, así que sus problemas solo hay que mirarlos.
    """
    lineas = texto.splitlines()
    hallazgos = [Hallazgo(False, x[:150]) for x in lineas if "HA FALLADO" in x]
    hechas = [
        datetime.fromisoformat(m[1]).replace(tzinfo=UTC)
        for x in lineas
        if (m := _COPIA_HECHA.match(x))
    ]
    for a, b in pairwise([desde, *hechas, hasta]):
        if b - a > SIN_COPIA:
            horas = (b - a) / timedelta(hours=1)
            texto = f"{horas:.0f} h sin ninguna copia desde las {_cuando(a)}"
            hallazgos.append(Hallazgo(False, texto))
    return hallazgos


# ----------------------------------------------------------------------------------------- eventos


Evento = tuple[Any, ...]
"""Todas sus columnas, con el bloque la primera."""

Lector = Callable[[int, int], Iterable[Evento]]
"""Los eventos de un rango de bloques, ambos incluidos."""


def comparar_eventos(
    del_nodo: Lector, de_la_bd: Lector, desde: int, hasta: int, trozo: int = 2_000
) -> tuple[int, list[Evento], list[Evento]]:
    """(cuántos eventos da el nodo, los que faltan en la base de datos, los que sobran)."""
    total = 0
    faltan: list[Evento] = []
    sobran: list[Evento] = []
    for a in range(desde, hasta + 1, trozo):
        b = min(a + trozo - 1, hasta)
        suyos, mios = Counter(del_nodo(a, b)), Counter(de_la_bd(a, b))
        total += suyos.total()
        faltan += (suyos - mios).elements()
        sobran += (mios - suyos).elements()
    # Por bloque y posición. Entre iguales da lo mismo, y no todo lo demás se puede ordenar
    return total, sorted(faltan, key=lambda e: e[:3]), sorted(sobran, key=lambda e: e[:3])


def rango_a_comparar(
    leer: LectorMarcas, desde: datetime, hasta: datetime, tope: int
) -> tuple[int, int, datetime] | None:
    """Qué eventos se pueden comparar ya: primer bloque, último y hasta qué hora se llega.

    ``tope`` es el último bloque dado por definitivo. ``None`` si aún no llega ni al principio.
    """
    hora_tope = leer([tope])[tope]
    if hora_tope < desde.timestamp():
        return None
    primero = bloques.primer_bloque_desde(leer, int(desde.timestamp()), tope)
    if hora_tope < hasta.timestamp():
        ultimo = tope
    else:
        ultimo = bloques.primer_bloque_desde(leer, int(hasta.timestamp()), tope) - 1
    return primero, ultimo, datetime.fromtimestamp(hora_tope, UTC)


# --------------------------------------------------------------------------------------- veredicto


def veredicto(
    hallazgos: Sequence[Hallazgo],
    final: datetime,
    ahora: datetime,
    comparados: Sequence[datetime | None],
    pendientes: int = 0,
) -> tuple[bool, str]:
    """Si el tramo va bien, y la última línea del informe.

    ``comparados`` tiene, por cada nodo, la hora hasta la que se han comparado sus eventos (o
    ``None``); está vacío si no se ha preguntado a ninguno. ``pendientes`` son las horas cuya foto
    la ingesta aún no ha recuperado. Con el tramo terminado no basta con no tener fallos: mientras
    queden fotos por recuperar o eventos sin comparar, no se sabe si falta algo.
    """
    fallos = sum(h.grave for h in hallazgos)
    por_mirar = f"cosas que mirar: {len(hallazgos) - fallos}"
    if fallos:
        return False, f"Resultado: {fallos} fallos ({por_mirar})"
    if ahora < final:
        faltan = (final - ahora) / timedelta(hours=1)
        return True, f"Resultado: sin fallos de momento ({por_mirar}); faltan {faltan:.0f} h"
    if pendientes:
        return False, (
            f"Resultado: incompleto ({por_mirar}). Quedan {pendientes} horas sin foto, que la "
            "ingesta aún no ha recuperado: déjala en marcha (scripts/estado.py dice por dónde va) "
            "y vuelve a lanzarlo"
        )
    alcanzado = [c for c in comparados if c is not None]
    hasta = min(alcanzado) if alcanzado and len(alcanzado) == len(comparados) else None
    if hasta is None or hasta < final:
        if not comparados:
            visto = "ninguno"
        elif hasta is None:
            visto = "no con todos los nodos"
        else:
            visto = f"solo hasta las {_cuando(hasta)}"
        return False, (
            f"Resultado: incompleto ({por_mirar}). Eventos comparados: {visto}. Con la ingesta en "
            "marcha (si está parada, «docker start vigia-ingesta», sin reconstruirla: se perdería "
            "su log), vuelve a lanzarlo sin --rapido"
        )
    return True, f"Resultado: sin fallos ({por_mirar})"
