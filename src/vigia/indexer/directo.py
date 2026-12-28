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
factor de salud (ver ``fotografiar``) del primer bloque de esa hora, y los saldos no pasan de él
hasta que está hecha. Tarda menos de un minuto; los eventos que llegan mientras tanto entran en la
vuelta siguiente.

El equipo no tiene por qué estar siempre encendido. Al volver de un parón se descargan primero
los eventos que faltan y después se recupera una foto por vuelta, la de cada hora por orden y sin
esperar entre vueltas: los precios, los intereses y las reglas se leen en el bloque de cada una, así
que sale lo mismo que habría salido entonces. Hace falta un nodo que guarde el estado antiguo
(Alchemy). Mientras se recupera no se revisan los mercados: las fotos atrasadas salen con la
revisión de antes del parón, y no con lo que se ha sabido después. Por lo mismo, un mercado creado
durante el parón no entra en ellas.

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
from dataclasses import dataclass
from datetime import UTC, datetime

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
ESTADOS = (morpho_posiciones.ESTADO, aave_posiciones.ESTADO)
"""Hasta dónde están sumados los saldos de cada protocolo."""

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

Cada intento gasta como mucho unas 600 unidades de Alchemy: un día entero fallando, unas 17.000.
"""

FALLOS_GRAVES = 8
"""Fallos seguidos de la foto a partir de los que se apunta como error: unas 4 horas sin fotos."""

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


@dataclass(frozen=True)
class _Foto:
    """La foto que toca hacer."""

    bloque: int  # los saldos no pasan de él hasta que esté hecha
    ts: int  # la hora Unix de ese bloque
    atrasada: bool  # de una hora ya pasada, que se está recuperando


class Ingesta:
    """Cada ``vuelta`` trae los eventos nuevos y, de vez en cuando, lo que cambia menos."""

    def __init__(
        self,
        url_bd: str,
        nodos: NodosDeEventos,
        nodo: Callable[[], LlamarLote],
        reloj: Callable[[], float] = time.monotonic,
        defillama: ClienteDefiLlama | None = None,
        pared: Callable[[], float] = time.time,
    ) -> None:
        self.url_bd = url_bd
        self.nodos = nodos
        # Da un nodo para cada lectura que no sea de eventos. Mejor de los que se rinden pronto
        # (``fuentes.nodo_con_prisa``): mientras uno reintenta no entran eventos
        self.nodo = nodo
        self.reloj = reloj
        # En suspensión ``reloj`` no corre: este es el que delata un parón así
        self.pared = pared
        # Con sus reintentos de siempre, para aguantar un «demasiadas peticiones» en las 40 seguidas
        # de la revisión de mercados. Lo que dura lo limita el plazo de cada lectura
        self.defillama = defillama or ClienteDefiLlama()
        self.definitivo = -1
        self.definitivo_ts = 0  # la hora Unix de ese bloque
        self._definitivo_a_las = 0.0  # cuándo se preguntó, según ``pared``
        self.filtro: dict[tuple[str, ...], Sequence[str]] = {}
        # Cuándo toca cada lectura, según ``reloj`` y según ``pared`` (ver ``_aun_no``)
        self._proxima_vez: dict[str, tuple[float, float]] = {}
        self._hora_fotografiada = -1  # la última hora que ya tiene foto
        self._buscada: tuple[int, int, int] | None = None  # hora pendiente, su bloque y su ts
        self._fotos_fallidas = 0  # seguidas
        self._proxima_foto = (-math.inf, -math.inf)

    def vuelta(self) -> bool:
        """Una vuelta. Devuelve True si ha recuperado una foto y quedan más: no hay que esperar."""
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
            tope, foto = self._foto_que_toca(con)
            for avanzar, protocolo in (
                (morpho_posiciones.avanzar, "morpho"),
                (aave_posiciones.avanzar, "aave"),
            ):
                avanzar(con, min(progreso.leer(con, progreso.eventos(protocolo)), tope))
            log.info(
                "Bloque %s (definitivo: %s), %s eventos, %s mercados nuevos, %.1f s",
                *(f"{hasta:,}", f"{self.definitivo:,}", leidos, nuevos, self.reloj() - inicio),
            )
            # Recuperando horas, los mercados se revisan al acabar: si no, las fotos de ayer
            # saldrían filtradas con lo de hoy. Tampoco con un bloque definitivo viejo, que no deja
            # ver lo que falta. La primera vez no se espera, pero hacen falta saldos sumados
            recuperando = foto.atrasada if foto else tope == progreso.SIN_EMPEZAR
            al_dia = self.pared() - self._definitivo_a_las <= 2 * CADA_DEFINITIVO
            primera = (
                progreso.leer(con, progreso.REVISION) == progreso.SIN_EMPEZAR
                and progreso.leer(con, morpho_posiciones.ESTADO) != progreso.SIN_EMPEZAR
            )
            if primera or (al_dia and not recuperando):
                self._de_vez_en_cuando(
                    "mercados de fiar", CADA_REVISION, lambda: self._revisar_mercados(con)
                )
            return foto is not None and self._fotografiar(con, foto)

    def _foto_que_toca(self, con: Conexion) -> tuple[int, _Foto | None]:
        """(Hasta qué bloque se pueden sumar los saldos, la foto que toca).

        Sin ninguna pendiente, hasta el definitivo: si contesta un nodo atrasado con uno viejo, los
        saldos no pasan de él y la hora que espera no se salta. Si no se ha podido saber de qué
        bloque es la foto, ``SIN_EMPEZAR``: no se mueven, porque después no se puede volver atrás.
        """
        definitiva = self.definitivo_ts // 3600
        try:
            # Desde el primer intento: si nunca sale ninguna, el healthcheck también avisa
            progreso.vigilar(con, progreso.FOTOS)
            ultima = fotografiar.ultima_hora(con)
            hecha = max(self._hora_fotografiada, -1 if ultima is None else ultima)
            if hecha >= definitiva:
                return self.definitivo, None
            hora = definitiva if hecha < 0 else hecha + 1
            if self._buscada is None or self._buscada[0] != hora:
                if self._aun_no(self._proxima_foto):
                    return progreso.SIN_EMPEZAR, None
                self._buscada = (hora, *self._bloque_de_la_hora(con, hora))
        except Exception as e:  # sea lo que sea, los eventos tienen que seguir entrando
            self._apuntar_fallo(e)
            return progreso.SIN_EMPEZAR, None
        _, bloque, ts = self._buscada
        return bloque, _Foto(bloque, ts, atrasada=ts // 3600 < definitiva)

    def _bloque_de_la_hora(self, con: Conexion, hora: int) -> tuple[int, int]:
        """El bloque del que hacer la foto de ``hora`` (Unix // 3600) y su hora Unix.

        Es el primero de esa hora. Si los saldos ya lo han pasado (algo los ha sumado fuera de la
        ingesta), es el bloque en el que están, y las horas de en medio se quedan sin foto.
        """
        llamar, _ = self._lectura()
        leer = bloques.lector_rpc(llamar)
        primero = bloques.primer_bloque_desde(leer, hora * 3600, self.definitivo)
        bloque = max(primero, *(progreso.leer(con, estado) for estado in ESTADOS))
        ts = leer([bloque])[bloque]
        if ts // 3600 > hora:
            desde = f"{datetime.fromtimestamp(hora * 3600, UTC):%d-%m %H:00}"
            log.error(
                "Fotos que se quedan sin hacer: %d, desde la de las %s (los saldos ya han pasado)",
                *(ts // 3600 - hora, desde),
            )
        return bloque, ts

    def _fotografiar(self, con: Conexion, foto: _Foto) -> bool:
        """Hace ``foto``, si no la ha hecho ya alguien. Si falla, la ingesta sigue.

        Devuelve True si era atrasada y ha salido: quedan más y no conviene esperar.
        """
        if self._aun_no(self._proxima_foto):
            return False
        try:
            # Con los saldos en otro bloque sería la foto de otra hora
            if any(progreso.leer(con, estado) != foto.bloque for estado in ESTADOS):
                self._buscada = None
                raise RuntimeError(f"Los saldos no están en el bloque {foto.bloque:,}")
            minimo = fotografiar.toca(con, foto.ts)
            if minimo is not None:
                llamar, defillama = self._lectura()
                # Al encender, la de la hora en curso también puede tener más de una hora. Con el
                # bloque definitivo igual de viejo no es eso, y entonces sí hay que avisar
                maximo = fotografiar.RETRASO_MAXIMO_FOTO
                # Una sola hora para todo: si ``tomar`` mirase el reloj al acabar, una foto que
                # cumple la hora mientras se hace daría la ingesta por parada
                ahora = self.pared()
                vieja = ahora - self.definitivo_ts <= maximo < ahora - foto.ts
                atrasada = foto.atrasada or vieja
                fotografiar.tomar(
                    con, llamar, minimo, defillama, ahora=lambda: ahora, atrasada=atrasada
                )
                progreso.anotar(con, progreso.FOTOS, foto.bloque)
        except Exception as e:  # sea lo que sea, los eventos tienen que seguir entrando
            self._apuntar_fallo(e)
            return False
        self._hora_fotografiada = foto.ts // 3600
        self._fotos_fallidas = 0
        return foto.atrasada

    def _apuntar_fallo(self, e: Exception) -> None:
        """Deja la foto para más tarde, cada vez más. Las de las horas siguientes la esperan."""
        self._fotos_fallidas += 1
        espera = min(REINTENTO_FOTO * 2 ** (self._fotos_fallidas - 1), 60 * 60)
        self._proxima_foto = self._dentro_de(espera)
        log.log(
            logging.ERROR if self._fotos_fallidas >= FALLOS_GRAVES else logging.WARNING,
            "No se ha podido hacer la foto, se reintenta en %d min. %s",
            *(espera // 60, e),
            exc_info=not isinstance(e, RuntimeError),
        )

    def _dentro_de(self, segundos: float) -> tuple[float, float]:
        """Un momento futuro, según los dos relojes."""
        return self.reloj() + segundos, self.pared() + segundos

    def _aun_no(self, momento: tuple[float, float]) -> bool:
        """En suspensión ``reloj`` no corre: basta con que haya llegado en uno de los dos."""
        return self.reloj() < momento[0] and self.pared() < momento[1]

    def _de_vez_en_cuando(self, nombre: str, segundos: float, leer: Callable[[], None]) -> None:
        """Lee algo de fuera, si toca. Si falla, vale lo que se leyó la última vez."""
        if nombre in self._proxima_vez and self._aun_no(self._proxima_vez[nombre]):
            return
        try:
            leer()
        except Exception as e:  # sea lo que sea, los eventos tienen que seguir entrando
            previsto = isinstance(e, RuntimeError)
            log.warning("No se ha podido leer: %s. %s", nombre, e, exc_info=not previsto)
            segundos *= REINTENTO
        self._proxima_vez[nombre] = self._dentro_de(segundos)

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
        self._definitivo_a_las = self.pared()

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
