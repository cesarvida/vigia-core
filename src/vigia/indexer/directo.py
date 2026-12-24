"""Ingesta en directo: mantiene la base de datos al día preguntando a un nodo cada poco.

Los eventos se piden con ``eth_getLogs`` (ver ``getlogs``) en tramos de ``TRAMO`` bloques y nunca
más allá del último bloque que tiene el nodo.

Los bloques más recientes aún pueden cambiar: si dos nodos crean a la vez bloques distintos, la red
acaba descartando uno (una «reorganización»). Base los da por definitivos a los 15-20 minutos. Por
eso los eventos se guardan de dos maneras:
- Los de bloques definitivos, con ``finalized = true``: no se vuelven a tocar.
- Los demás son provisionales. En cada vuelta se borran y se descargan otra vez, así que cualquier
  reorganización queda corregida a la vuelta siguiente.

Los tramos definitivos se guardan de uno en uno, y toda la parte provisional, de una vez. Cada
guardado es una sola transacción: borrar lo provisional, insertar lo nuevo y anotar hasta dónde se
ha llegado. Si el programa se corta, al arrancar sigue por ahí.

Al final de cada vuelta, si el bloque definitivo ha entrado en una hora nueva, se hace una foto del
factor de salud (ver ``fotografiar``). Tarda menos de un minuto; los eventos que llegan mientras
tanto entran en la vuelta siguiente.

Los eventos se leen de nodos propios. Todo lo demás que se pide fuera (el bloque definitivo y los
contratos, las reglas de Aave, la revisión de mercados y las fotos) hace esperar a los eventos: por
eso cada lectura usa un nodo nuevo, de los que se rinden pronto, y tiene un plazo
(``PLAZO_LECTURA``) para sus peticiones al nodo y a DefiLlama.
"""

import logging
import math
import time
from collections import Counter
from collections.abc import Callable, Sequence

import pyarrow as pa

from vigia import bd, progreso
from vigia.bd import Conexion
from vigia.indexer import (
    aave_posiciones,
    aave_reservas,
    bloques,
    carga,
    fiabilidad,
    fotografiar,
    mercados,
    morpho_posiciones,
)
from vigia.indexer.getlogs import NodosDeEventos
from vigia.indexer.masiva import Filtro
from vigia.indexer.protocolos import PROTOCOLOS
from vigia.precios import ClienteDefiLlama
from vigia.rpc import Llamada, LlamarLote, Respuesta

log = logging.getLogger(__name__)

PROCESOS = [progreso.eventos(nombre) for nombre in PROTOCOLOS]

CERROJO = 8453
"""Número del cerrojo de PostgreSQL que impide que funcionen dos ingestas a la vez."""

TRAMO = 2_000
"""Bloques que se piden de una vez. Base recomienda no pasar de unos 2.000.

En marcha, cada vuelta vuelve a leer desde el último bloque definitivo: de 4.500 a 7.500 bloques (de
15 a 25 minutos, con bloques de 0,2 s), o sea, tres o cuatro tramos."""

CADA_DEFINITIVO = 5 * 60
"""Segundos entre preguntas por el último bloque definitivo y por los contratos que hay que seguir.

Tiene que ser menos de lo que tarda un bloque en ser definitivo. Así, si Aave añade un activo, su
contrato entra en la lista antes de que sean definitivos sus primeros eventos."""

CADA_REGLAS = 60 * 60
"""Segundos entre lecturas de las reglas de riesgo de Aave."""

CADA_REVISION = 24 * 60 * 60
"""Segundos entre revisiones de qué mercados de Morpho son de fiar."""

REINTENTO = 1 / 24
"""Si una lectura falla, se espera esta parte de lo normal (la revisión diaria, una hora).

Con un fallo que dure, repetirlas en cada vuelta gastaría las peticiones gratuitas de todo el mes.
"""

REINTENTO_FOTO = 5 * 60
"""Segundos hasta repetir una foto que ha fallado. Se dobla con cada fallo seguido, hasta una hora.

Cada intento gasta unas 1.300 unidades de Alchemy: así, un día entero fallando gasta unas 35.000.
"""

PLAZO_LECTURA = 5 * 60
"""Segundos. Cada lectura, foto incluida, tarda normalmente menos de un minuto. Con el nodo o
DefiLlama respondiendo mal, los reintentos podrían alargarla horas sin que entraran eventos: pasado
este plazo no empieza ninguna llamada más al nodo ni ninguna petición a DefiLlama, y se deja para
luego. La llamada al nodo que ya esté en marcha termina antes sus lotes y reintentos.
"""


def _guardar(con: Conexion, eventos: pa.Table, desde: int, hasta: int, definitivo: int) -> None:
    """Guarda los eventos de los bloques ``desde`` a ``hasta``: todo o nada."""
    with con.transaction():
        carga.borrar_provisionales(con, desde)
        if eventos.num_rows:
            carga.insertar(con, eventos, definitivo)
        completo = min(hasta, definitivo)
        for proceso in PROCESOS:
            if completo > progreso.leer(con, proceso):
                progreso.anotar(con, proceso, completo)


def actualizar(
    con: Conexion, nodos: NodosDeEventos, filtro: Filtro, definitivo: int, tramo: int = TRAMO
) -> tuple[int, int]:
    """Descarga lo que falte hasta el último bloque. Devuelve (último bloque, eventos leídos)."""
    bloque = min(progreso.leer(con, p) for p in PROCESOS) + 1
    if bloque == 0:
        raise RuntimeError("Falta el histórico: ejecuta antes descargar_eventos y cargar_eventos")
    ultimo = nodos.ultimo_bloque(minimo=definitivo)
    leidos = 0
    sin_guardar = bloque
    partes: list[pa.Table] = []
    for n, desde in enumerate(range(bloque, ultimo + 1, tramo), start=1):
        hasta = min(desde + tramo - 1, ultimo)
        partes.append(nodos.eventos(filtro, desde, hasta))
        # Un tramo definitivo se guarda ya, para no volver a pedirlo si algo falla después. Lo
        # provisional, todo de una vez: repuesto por partes, quedaría un rato incompleto.
        if hasta <= definitivo or hasta == ultimo:
            eventos = pa.concat_tables(partes)
            _guardar(con, eventos, sin_guardar, hasta, definitivo)
            leidos += eventos.num_rows
            sin_guardar, partes = hasta + 1, []
        if n % 100 == 0:  # solo pasa al ponerse al día tras un parón
            log.info("Poniéndose al día: bloque %s de %s", f"{hasta:,}", f"{ultimo:,}")
    return max(ultimo, bloque - 1), leidos


def _plazo(reloj: Callable[[], float], segundos: float) -> Callable[[], None]:
    """Una comprobación que falla pasados ``segundos`` desde ahora."""
    limite = reloj() + segundos

    def comprobar() -> None:
        if reloj() > limite:
            raise RuntimeError(f"Lleva más de {segundos / 60:.0f} min: se deja para luego")

    return comprobar


def _con_plazo(llamar: LlamarLote, comprobar: Callable[[], None]) -> LlamarLote:
    """``llamar``, pero sin empezar ninguna llamada si ``comprobar`` falla."""

    def llamar_a_tiempo(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        comprobar()
        return llamar(llamadas)

    return llamar_a_tiempo


class Ingesta:
    """Cada ``vuelta`` trae los eventos nuevos y, de vez en cuando, lo que cambia menos."""

    def __init__(
        self,
        url_bd: str,
        nodos: NodosDeEventos,
        nodo: Callable[[], LlamarLote],
        reloj: Callable[[], float] = time.monotonic,
        defillama: ClienteDefiLlama | None = None,
    ) -> None:
        self.url_bd = url_bd
        self.nodos = nodos
        # Da un nodo para cada lectura que no sea de eventos. Mejor de los que se rinden pronto
        # (``fuentes.nodo_con_prisa``): mientras uno reintenta no entran eventos
        self.nodo = nodo
        self.reloj = reloj
        # Con sus reintentos de siempre, para aguantar un «demasiadas peticiones» en las 40 seguidas
        # de la revisión de mercados. Lo que dura lo limita el plazo de cada lectura
        self.defillama = defillama or ClienteDefiLlama()
        self.definitivo = -1
        self.definitivo_ts = 0  # la hora Unix de ese bloque
        self.filtro: dict[tuple[str, ...], Sequence[str]] = {}
        self._proxima_vez: dict[str, float] = {}
        self._hora_fotografiada = -1  # la última hora que ya tiene foto
        self._fotos_fallidas = 0  # seguidas
        self._proxima_foto = -math.inf

    def vuelta(self) -> None:
        self._de_vez_en_cuando("bloque definitivo", CADA_DEFINITIVO, self._leer_definitivo)
        if not self.filtro:
            raise RuntimeError("No se sabe qué contratos seguir: el nodo no contesta")
        inicio = self.reloj()
        # Una conexión por vuelta: si la base de datos se reinicia, la siguiente funciona.
        with bd.conectar(self.url_bd) as con:
            if con.execute("SELECT pg_try_advisory_lock(%s)", (CERROJO,)).fetchone() != (True,):
                raise RuntimeError("Ya hay otra ingesta funcionando con esta base de datos")
            hasta, leidos = actualizar(con, self.nodos, self.filtro, self.definitivo)
            nuevos = mercados.actualizar(con)
            # Las reglas, antes de sumar Aave: así aave.reserves ya conoce los aTokens nuevos.
            self._de_vez_en_cuando("reglas de Aave", CADA_REGLAS, lambda: self._leer_reglas(con))
            morpho_posiciones.avanzar(con, progreso.leer(con, progreso.eventos("morpho")))
            aave_posiciones.avanzar(con, progreso.leer(con, progreso.eventos("aave")))
            log.info(
                "Bloque %s (definitivo: %s), %s eventos, %s mercados nuevos, %.1f s",
                *(f"{hasta:,}", f"{self.definitivo:,}", leidos, nuevos, self.reloj() - inicio),
            )
            self._de_vez_en_cuando(
                "mercados de fiar", CADA_REVISION, lambda: self._revisar_mercados(con)
            )
            self._fotografiar(con)

    def _fotografiar(self, con: Conexion) -> None:
        """Hace la foto del HF si toca (ver ``fotografiar.toca``). Si falla, la ingesta sigue."""
        hora = self.definitivo_ts // 3600
        if hora <= self._hora_fotografiada or self.reloj() < self._proxima_foto:
            return
        try:
            # Desde el primer intento: si nunca sale ninguna, el healthcheck también avisa
            progreso.vigilar(con, progreso.FOTOS)
            minimo = fotografiar.toca(con, self.definitivo_ts)
            if minimo is not None:
                llamar, defillama = self._lectura()
                fotografiar.tomar(con, llamar, minimo, defillama)
                progreso.anotar(con, progreso.FOTOS, self.definitivo)
        except Exception as e:  # sea lo que sea, los eventos tienen que seguir entrando
            self._fotos_fallidas += 1
            espera = min(REINTENTO_FOTO * 2 ** (self._fotos_fallidas - 1), 60 * 60)
            self._proxima_foto = self.reloj() + espera
            log.warning(
                "No se ha podido hacer la foto, se reintenta en %d min. %s",
                *(espera // 60, e),
                exc_info=not isinstance(e, RuntimeError),
            )
        else:
            self._hora_fotografiada = hora
            self._fotos_fallidas = 0

    def _de_vez_en_cuando(self, nombre: str, segundos: float, leer: Callable[[], None]) -> None:
        """Lee algo de fuera, si toca. Si falla, vale lo que se leyó la última vez."""
        if self.reloj() < self._proxima_vez.get(nombre, -math.inf):
            return
        try:
            leer()
        except Exception as e:  # sea lo que sea, los eventos tienen que seguir entrando
            previsto = isinstance(e, RuntimeError)
            log.warning("No se ha podido leer: %s. %s", nombre, e, exc_info=not previsto)
            segundos *= REINTENTO
        self._proxima_vez[nombre] = self.reloj() + segundos

    def _lectura(self) -> tuple[LlamarLote, ClienteDefiLlama]:
        """El nodo y DefiLlama para una lectura, con un plazo común.

        El nodo es nuevo cada vez, para volver a probar el principal.
        """
        comprobar = _plazo(self.reloj, PLAZO_LECTURA)
        return _con_plazo(self.nodo(), comprobar), self.defillama.con_plazo(comprobar)

    def _leer_definitivo(self) -> None:
        llamar, _ = self._lectura()
        definitivo, ts = bloques.ultimo_definitivo(llamar)
        # Los contratos, después del bloque: así no falta ninguno de los que existían entonces.
        filtros = [p.filtro(llamar) for p in PROTOCOLOS.values()]
        filtro = {contratos: t for f in filtros for contratos, t in f.items()}
        if self.filtro and filtro != self.filtro:
            # Hay contratos nuevos, como el aToken de un activo nuevo de Aave: sus reglas se leen
            # en esta misma vuelta, antes de que sus primeros eventos sean definitivos.
            self._proxima_vez.pop("reglas de Aave", None)
        self.filtro = filtro
        self.definitivo, self.definitivo_ts = definitivo, ts

    def _leer_reglas(self, con: Conexion) -> None:
        llamar, _ = self._lectura()
        bloque, ts = bloques.ultimo_definitivo(llamar)
        reservas = aave_reservas.leer_reservas(llamar, bloque)
        emodes = aave_reservas.leer_emodes(llamar, bloque)
        cambios = aave_reservas.guardar(con, reservas, bloque, ts)
        cambios += aave_reservas.guardar(con, emodes, bloque, ts)
        progreso.anotar(con, progreso.REGLAS, bloque)
        if cambios:
            log.info("Aave ha cambiado %s reglas de riesgo", cambios)

    def _revisar_mercados(self, con: Conexion) -> None:
        estados = Counter(m.estado for m in fiabilidad.revisar(con, *self._lectura()))
        progreso.anotar(con, progreso.REVISION, progreso.leer(con, morpho_posiciones.ESTADO))
        log.info("Mercados de Morpho: %s", ", ".join(f"{n} {e}" for e, n in estados.items()))
