"""Vigila que Vigía funcione y avisa a quien la opera cuando algo se para y cuando se arregla.

El equipo no tiene que estar siempre encendido, así que un parón no es una avería por sí mismo. Por
eso aquí no se mira cuánto hace que algo no avanza, sino cuánto lleva sin avanzar **con el equipo
despierto**. Lo mide el reloj monótono, que en Docker Desktop se para mientras el equipo está
suspendido; donde no se para, lo limita ``PASO_MAXIMO``.

Las cuentas se guardan en un archivo (``Memoria``) y siguen donde iban aunque el equipo se apague
cada poco. No van en la base de datos porque ella también se puede caer.

Cada comprobación (``Medida``) tiene una marca:

- ``None``: está bien.
- Un texto: hay algo pendiente, y no cuenta como avería hasta que lleva ``limite`` con la misma
  marca. La de la ingesta, por ejemplo, es el último bloque: si cambia, avanza.

Para no molestar sin motivo:

- Al encender y al despertar hay un ``MARGEN`` sin avisos nuevos, para que los servicios se pongan
  al día.
- El tiempo sin Internet no cuenta para lo que lo necesita (todo menos ``SIN_INTERNET``). Al volver
  la conexión, cada cuenta sigue donde iba: los cortes no suman y, aunque sean muchos, una avería se
  avisa en cuanto llega a su límite con conexión.
- Si se para la base de datos o la ingesta, lo que depende de ellas deja de contar: un solo aviso.
- En cada vuelta se pregunta a Telegram si contesta, aunque no haya nada que decir: es como se sabe
  si hay Internet. Si solo falla Telegram, también cuenta como corte. Quedan apuntados en el log.
- De cada avería sale un mensaje al empezar y otro al arreglarse. Un mensaje que no llega no se
  guarda para luego: cuando vuelve la conexión se mira otra vez cómo está todo.
"""

import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import NamedTuple, Protocol
from zoneinfo import ZoneInfo

import psycopg

from vigia import progreso
from vigia.alerts.telegram import NoEntregado
from vigia.bd import Conexion
from vigia.calidad import informes
from vigia.calidad.informes import Informe
from vigia.config import BASE
from vigia.indexer import fotografiar
from vigia.indexer.protocolos import PROTOCOLOS

log = logging.getLogger(__name__)

ZONA = ZoneInfo("Europe/Madrid")
"""La hora que se escribe en los mensajes."""

MARGEN = 10 * 60
"""Segundos sin avisos nuevos tras encender o despertar."""

PASO_MAXIMO = 2 * 60
"""Segundos. Entre dos vueltas pasa un minuto. Si la hora ha corrido esto de más, el equipo ha
estado suspendido, y nunca se cuenta más que esto: el resto no lo ha visto nadie."""

ARREGLADO = 20 * 60
"""Segundos seguidos sin pasar de su límite para dar algo por arreglado. Tiene que ser más que el
límite de la ingesta: si no, lo que falla a ratos mandaría dos mensajes cada vez."""

MINUTOS, HORAS = 60, 3600

LIMITES = {
    "base de datos": 3 * MINUTOS,
    "ingesta": 15 * MINUTOS,
    "fotos": 2 * HORAS,
    "reglas": 6 * HORAS,
    "mercados": 48 * HORAS,
    "informes": 3 * HORAS,
    "copia": 2 * HORAS,
    "copia fuera": 12 * HORAS,
}
"""Segundos que puede llevar cada cosa sin avanzar: despierto y, salvo ``SIN_INTERNET``, con red.

La ingesta avanza cada minuto, pero si el servicio de precios se cuelga durante una foto espera
hasta 5 minutos y medio, y puede pasar varias veces seguidas.
Las fotos son una por hora y salen con hasta 25 minutos de retraso. Los informes esperan a que estén
todas, y cada uno tarda hasta 3 minutos: tras un mes apagado, hora y media. Si la copia falla, se
repite a la hora. La de fuera se reintenta cada 10 minutos, pero con mala conexión puede tardar."""

SIN_INTERNET = {"base de datos", "copia"}
"""Lo que avanza aunque no haya Internet. Para lo demás solo cuenta el tiempo con conexión."""


class Medida(NamedTuple):
    clave: str  # de ``LIMITES``
    marca: str | None
    mal: str  # lo que se escribe si se avisa
    bien: str  # y cuando se arregla. Vacío: ahora mismo está mal
    depende: tuple[str, ...] = ()  # si alguna de esas está parada, esta no cuenta
    pausa: bool = False  # ahora no se le puede pedir que avance


class Lectura(NamedTuple):
    """Cómo está todo en un momento."""

    medidas: Sequence[Medida]
    informes: Sequence[Informe] = ()  # los hechos desde la última vez, por orden
    resumen: Sequence[str] = ()


# --------------------------------------------------------------------------------- mirar cómo está


def _hora(cuando: datetime) -> str:
    return f"{cuando.astimezone(ZONA):%d-%m a las %H:%M}"


def _duracion(segundos: float) -> str:
    minutos = int(segundos // 60)
    if minutos < 120:
        return f"{minutos} min"
    return f"{minutos // 60} h" if minutos < 48 * 60 else f"{minutos // (24 * 60)} días"


def _dia(copia: str) -> str:
    return copia.removeprefix("vigia_").removesuffix(".dump")


def leer(
    con: Conexion,
    copias: Path,
    ahora: datetime,
    informes_desde: datetime,
    subida: Path | None = None,
) -> Lectura:
    """Lo que dicen la base de datos y la carpeta de las copias. No escribe nada.

    ``subida`` es el archivo donde ``db/copias/subir.sh`` apunta la última copia que ya está fuera
    del ordenador. Si no existe, ese servicio no se usa y no se vigila.
    """
    bloque = {e.proceso: e.bloque for e in progreso.estados(con)}
    definitivo = min(bloque.get(progreso.eventos(p), progreso.SIN_EMPEZAR) for p in PROTOCOLOS)
    # El bloque definitivo avanza a saltos de hasta 10 minutos; los eventos provisionales, en cada
    # vuelta. Con uno de los dos basta. Usa el índice que solo tiene los provisionales
    provisional = con.execute(
        "SELECT block, ts FROM events_raw WHERE NOT finalized AND chain_id = %s"
        " ORDER BY block DESC LIMIT 1",
        (BASE,),
    ).fetchone()
    pendientes = fotografiar.horas_pendientes(con, ahora)
    recuperando = pendientes is not None and pendientes > 1
    foto = fotografiar.ultima_hora(con)
    # Al volver tras semanas, la ingesta baja primero los eventos que faltan, y puede tardar más de
    # una hora. Mientras, no hay provisionales recientes y no salen fotos ni se leen las reglas
    bajando = provisional is None or ahora - provisional[1] > timedelta(hours=1)
    atrasados = informes.atrasados(con, ahora)
    ultima_copia = max((c.name for c in copias.glob("vigia_????-??-??.dump")), default=None)
    hay_copia = ultima_copia == f"vigia_{ahora.astimezone(UTC):%Y-%m-%d}.dump"

    fuera = subida.read_text(encoding="utf-8").strip() if subida and subida.is_file() else None

    medidas = [
        Medida("base de datos", None, "", "La base de datos vuelve a contestar"),
        Medida(
            "ingesta",
            f"{definitivo} {provisional[0] if provisional else ''}",
            "La ingesta no trae bloques nuevos",
            "La ingesta vuelve a traer bloques",
        ),
        Medida(
            "fotos",
            str(foto),
            "No salen las fotos del factor de salud",
            "Vuelven a salir las fotos del factor de salud",
            depende=("ingesta",),
            pausa=bajando,
        ),
        Medida(
            "reglas",
            str(bloque.get(progreso.REGLAS)),
            "No se pueden leer las reglas de riesgo de Aave",
            "Se vuelven a leer las reglas de riesgo de Aave",
            depende=("ingesta",),
            pausa=bajando,
        ),
        Medida(
            "mercados",
            str(bloque.get(progreso.REVISION)),
            "No se revisa qué mercados de Morpho son de fiar",
            "Se vuelve a revisar qué mercados de Morpho son de fiar",
            depende=("ingesta",),
            pausa=recuperando,  # mientras tanto no se revisan a propósito
        ),
        Medida(
            "informes",
            "faltan" if atrasados else None,
            f"Faltan informes de calidad: {', '.join(f'{f:%d-%m}' for f in atrasados[:10])}",
            "Ya están todos los informes de calidad",
            depende=("ingesta", "fotos"),
            pausa=recuperando,
        ),
        Medida(
            "copia",
            None if hay_copia else "falta",
            "Falta la copia de seguridad de hoy",
            "La copia de seguridad de hoy ya está hecha",
        ),
    ]
    if fuera is not None:
        # La marca no lleva la copia que falta: cambia cada día, y el plazo no se cumpliría nunca
        medidas.append(
            Medida(
                "copia fuera",
                None if fuera == ultima_copia else f"la última es {fuera}",
                f"La copia de seguridad no sale del ordenador (la última fuera: {_dia(fuera)})",
                "La última copia de seguridad ya está fuera del ordenador",
            )
        )

    hoy = ahora.astimezone(UTC).date()
    ultimos = informes.leer(con, hoy - timedelta(days=400), hoy)  # por si se vuelve tras meses
    resumen = []
    if provisional:
        resumen.append(f"Último evento: hace {_duracion((ahora - provisional[1]).total_seconds())}")
    if foto is not None:
        texto = f"Última foto: {_hora(datetime.fromtimestamp(foto * 3600, UTC))}"
        resumen.append(texto + (f", quedan {pendientes} por recuperar" if recuperando else ""))
    if ultimos:
        resumen.append(_linea(ultimos[-1]))
    resumen.append(f"Última copia: {_dia(ultima_copia) if ultima_copia else 'ninguna'}")
    if fuera is not None:
        resumen.append(f"Última copia fuera del ordenador: {_dia(fuera)}")
    nuevos = sorted((i for i in ultimos if i.intento > informes_desde), key=lambda i: i.intento)
    return Lectura(medidas, nuevos, resumen)


def _linea(i: Informe) -> str:
    """Un informe de calidad, en una línea."""
    nombre = {informes.BIEN: "bien", informes.MAL: "FALLO", informes.INCOMPLETO: "incompleto"}
    texto = f"Informe del {i.fecha:%d-%m}: {nombre[i.resultado]}"
    # No haber encontrado nada que revisar tampoco es aprobar: ver ``Control.bien``
    mal = [c.nombre for c in i.controles if c.fallos or not (c.bien or c.sin_mirar)]
    a_medias = [c.nombre for c in i.controles if c.sin_mirar]
    texto += f". No pasan: {'; '.join(mal)}" if mal else ""
    return texto + (f". Sin mirar del todo: {'; '.join(a_medias)}" if a_medias else "")


# ---------------------------------------------------------------------------------------- recordar


@dataclass
class Cuenta:
    """Lo que se sabe de una comprobación."""

    marca: str | None = None
    quieta: float = 0  # segundos que cuentan (ver ``LIMITES``) con la misma marca
    sana: float = 0  # segundos que cuentan sin pasar de su límite
    avisada: bool = False


@dataclass
class Memoria:
    """Lo que hay que recordar aunque el programa se corte."""

    informes_hasta: str  # hora del último informe del que ya no hay que decir nada
    cuentas: dict[str, Cuenta] = field(default_factory=dict)
    informes_malos: list[str] = field(default_factory=list)  # avisados y sin arreglar
    ultimo_resumen: str = ""  # el día


def cargar(ruta: Path, ahora: datetime) -> Memoria:
    """La memoria guardada, o una nueva, que no avisa de los informes anteriores a ``ahora``."""
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
        cuentas = {clave: Cuenta(**c) for clave, c in datos.pop("cuentas").items()}
        memoria = Memoria(cuentas=cuentas, **datos)
        datetime.fromisoformat(memoria.informes_hasta)
        return memoria
    except FileNotFoundError:
        pass
    except (ValueError, TypeError, KeyError, AttributeError):
        log.warning("La memoria no se puede leer: se empieza de cero")
    return Memoria(informes_hasta=ahora.isoformat())


def guardar(ruta: Path, memoria: Memoria) -> None:
    """La cambia de golpe: si se corta a la mitad, queda la anterior."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    nueva = ruta.with_suffix(".tmp")
    nueva.write_text(json.dumps(asdict(memoria), ensure_ascii=False, indent=1), encoding="utf-8")
    nueva.replace(ruta)


# ----------------------------------------------------------------------------------------- decidir


class Canal(Protocol):
    """Por dónde salen los mensajes. ``enviar`` lanza ``NoEntregado`` si no llega."""

    def enviar(self, texto: str) -> None: ...
    def contesta(self) -> bool: ...


class Vigilante:
    """Cada ``vuelta`` mira cómo está todo y envía lo que toque."""

    def __init__(
        self,
        mirar: Callable[[datetime, datetime], Lectura],
        canal: Canal,
        ruta: Path,
        hora_resumen: int = 9,
        reloj: Callable[[], float] = time.monotonic,
        pared: Callable[[], float] = time.time,
    ) -> None:
        self.mirar = mirar  # (ahora, informes desde) → lectura
        self.canal = canal
        self.ruta = ruta
        self.hora_resumen = hora_resumen
        self.reloj = reloj
        self.pared = pared
        self.memoria = cargar(ruta, datetime.fromtimestamp(pared(), UTC))
        self._antes = (reloj(), pared())
        self._margen_desde = reloj()
        self._corte_desde: float | None = None  # si no hay conexión, desde cuándo
        self._ingesta_al_dia = False  # ¿ha avanzado desde que se encendió o desde el último corte?

    def vuelta(self) -> None:
        paso = self._despierto()
        ahora = datetime.fromtimestamp(self.pared(), UTC)
        try:
            lectura = self.mirar(ahora, datetime.fromisoformat(self.memoria.informes_hasta))
        except psycopg.Error as e:
            motivo = f"La base de datos no contesta ({type(e).__name__})"
            log.warning("%s: %s", motivo, e)  # la causa: caída, contraseña mala, usuario sin crear…
            caida = Medida("base de datos", "caída", motivo, "")
            lectura = Lectura([caida])
        conexion = self._hay_conexion()
        self._contar(lectura.medidas, paso, conexion)
        if conexion and self.reloj() - self._margen_desde >= MARGEN:
            try:
                self._avisar(lectura, ahora)
            except NoEntregado as e:
                log.warning("Mensaje sin entregar: %s", e)
        guardar(self.ruta, self.memoria)

    def _despierto(self) -> float:
        """Segundos despierto desde la vuelta anterior. Si el equipo ha dormido, abre un margen."""
        reloj, pared = self.reloj(), self.pared()
        paso, hora = reloj - self._antes[0], pared - self._antes[1]
        self._antes = (reloj, pared)
        if max(paso, hora - paso) > PASO_MAXIMO:
            self._margen_desde = reloj
        return min(paso, PASO_MAXIMO)

    def _hay_conexion(self) -> bool:
        """¿Contesta Telegram? Apunta en el log cuándo deja de contestar y cuándo vuelve."""
        hay = self.canal.contesta()
        if hay and self._corte_desde is not None:
            duracion = _duracion(self.reloj() - self._corte_desde)
            log.info("Telegram vuelve a contestar, tras %s", duracion)
            self._corte_desde = None
        elif not hay:
            if self._corte_desde is None:
                log.warning("Telegram no contesta: sin Internet, caído o clave rechazada")
                self._corte_desde = self.reloj()
            self._ingesta_al_dia = False
        return hay

    def _parada(self, clave: str) -> bool:
        cuenta = self.memoria.cuentas.get(clave)
        return cuenta is not None and cuenta.quieta >= LIMITES[clave]

    def _contar(self, medidas: Sequence[Medida], paso: float, conexion: bool) -> None:
        for m in medidas:
            cuenta = paso if conexion or m.clave in SIN_INTERNET else 0
            c = self.memoria.cuentas.setdefault(m.clave, Cuenta(m.marca))
            if m.clave == "ingesta" and m.marca != c.marca:
                self._ingesta_al_dia = True
            if m.marca is None or m.marca != c.marca:
                c.quieta = 0
            elif not m.pausa and not any(self._parada(d) for d in m.depende):
                c.quieta += cuenta
            c.marca = m.marca
            c.sana = 0 if self._parada(m.clave) else c.sana + cuenta

    def _avisar(self, lectura: Lectura, ahora: datetime) -> None:
        for m in lectura.medidas:
            c = self.memoria.cuentas[m.clave]
            if self._parada(m.clave) and not c.avisada:
                lleva = _duracion(c.quieta)
                red = "" if m.clave in SIN_INTERNET else " y con Internet"
                self._enviar(f"🔴 {m.mal}. Lleva {lleva} así con el equipo encendido{red}.")
                c.avisada = True
            elif c.avisada and m.bien and c.sana >= ARREGLADO:
                self._enviar(f"🟢 Arreglado. {m.bien}.")
                c.avisada = False
        for i in lectura.informes:
            self._avisar_informe(i)
            self.memoria.informes_hasta = i.intento.isoformat()
        hoy = ahora.astimezone(ZONA)
        # Tras un corte o al encender aún no se sabe si la ingesta funciona. Hasta que avance, o se
        # avise de que está parada, el resumen podría decir «funciona» sin ser verdad
        se_sabe = self._ingesta_al_dia or self.memoria.cuentas["ingesta"].avisada
        if lectura.resumen and hoy.hour >= self.hora_resumen and se_sabe:
            self._resumir(lectura, hoy.date())

    def _avisar_informe(self, i: Informe) -> None:
        dia, malos = i.fecha.isoformat(), self.memoria.informes_malos
        # Un fallo se avisa aunque otro control se haya quedado sin mirar y haya que repetirlo
        if i.resultado == informes.MAL or any(c.fallos for c in i.controles):
            if dia not in malos:
                self._enviar(f"🔴 {_linea(i)}.")
                malos.append(dia)
        elif i.resultado == informes.BIEN and dia in malos:
            self._enviar(f"🟢 Arreglado. {_linea(i)}.")
            malos.remove(dia)

    def _resumir(self, lectura: Lectura, dia: date) -> None:
        """Una vez al día. Sirve también para vigilar al vigilante: si no llega, algo pasa."""
        if self.memoria.ultimo_resumen == dia.isoformat():
            return
        mal = [m.mal for m in lectura.medidas if self.memoria.cuentas[m.clave].avisada]
        if self.memoria.informes_malos:
            mal.append(f"Informes en FALLO: {', '.join(sorted(self.memoria.informes_malos))}")
        titulo = f"🔴 {'. '.join(mal)}." if mal else "🟢 Vigía funciona."
        self._enviar("\n".join([titulo, *lectura.resumen]))
        self.memoria.ultimo_resumen = dia.isoformat()

    def _enviar(self, texto: str) -> None:
        self.canal.enviar(texto)
        log.info("Enviado: %s", texto.replace("\n", " | "))
