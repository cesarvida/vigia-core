"""Velas de 5 minutos de Coinbase y Binance, en la tabla ``prices``.

Una vela resume lo que pasó con un par (ETH-USD) en 5 minutos: a qué precio empezó y acabó, el más
alto, el más bajo y cuánto se movió. Aquí solo se guarda el último, el cierre.

``ts`` es la hora de **cierre** de la vela, no la de apertura, que es la que dan las dos bolsas. El
cierre de la vela de las 10:00 no se conoce hasta las 10:05: guardado a las 10:00, cualquier cálculo
«con lo que se sabía a las 10:00» estaría mirando 5 minutos al futuro.

El precio está en la segunda moneda del par: el de BTC-USDT son dólares de Tether, no dólares.

Las velas sin operaciones no se guardan. Coinbase no las da; Binance sí, repitiendo el precio
anterior, pero eso no es un precio nuevo.
"""

import math
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx

from vigia import series
from vigia.bd import Conexion
from vigia.series import Serie

VELA = 300
"""Segundos."""
MARGEN = 60
"""Segundos que se deja reposar una vela cerrada antes de pedirla."""
REPASO = timedelta(days=1)
"""Lo que se vuelve a pedir al seguir una descarga, por si la bolsa ha corregido algo."""

Bolsa = Literal["coinbase", "binance"]


@dataclass(frozen=True)
class Par:
    bolsa: Bolsa
    nombre: str
    """Con guion, como en Coinbase: «BTC-USDT»."""

    @property
    def serie(self) -> Serie:
        return Serie(self.nombre, self.bolsa)


PARES = (
    Par("coinbase", "BTC-USD"),
    Par("coinbase", "ETH-USD"),
    Par("coinbase", "XRP-USD"),
    Par("coinbase", "CBETH-USD"),
    Par("coinbase", "EURC-USDC"),
    Par("coinbase", "USDT-USD"),
    Par("binance", "BTC-USDT"),
    Par("binance", "ETH-USDT"),
    Par("binance", "XRP-USDT"),
    Par("binance", "EUR-USDT"),
    Par("binance", "USDC-USDT"),
    Par("binance", "USDE-USDT"),
)
"""Coinbase es la principal, porque cotiza en dólares. Binance aporta lo que Coinbase no tiene (USDC
y USDe), cubre sus cortes en BTC y ETH y sirve para comprobar el resto. USDT-USD solo sirve para
comparar las dos bolsas: en ``cotizaciones``, a dólares se pasa con el oráculo de ``tasas``."""


class Turnos:
    """Reparte las peticiones entre hilos: como mucho, una cada ``cada`` segundos."""

    def __init__(
        self,
        cada: float,
        reloj: Callable[[], float] = time.monotonic,
        espera: Callable[[float], None] = time.sleep,
    ) -> None:
        self.cada = cada
        self.reloj = reloj
        self.espera = espera
        self.siguiente = -math.inf
        self.cerrojo = threading.Lock()

    def esperar(self) -> None:
        with self.cerrojo:
            ahora = self.reloj()
            turno = max(ahora, self.siguiente)
            self.siguiente = turno + self.cada
        if turno > ahora:
            self.espera(turno - ahora)


class Cliente:
    """Pide velas a una bolsa. Lo pueden usar varios hilos a la vez.

    ``espera`` y ``transport`` solo se cambian en los tests, para no dormir ni usar la red.
    """

    url: str
    por_ventana: int
    """Máximo de velas por petición."""
    cada: float
    """Segundos entre peticiones."""

    def __init__(
        self,
        reintentos: int = 6,
        espera: Callable[[float], None] = time.sleep,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.reintentos = reintentos
        self.espera = espera
        self.turnos = Turnos(self.cada, espera=espera)
        self.http = httpx.Client(base_url=self.url, timeout=30, transport=transport)

    def pedir(self, ruta: str, params: Mapping[str, int | str]) -> list[Any]:
        """Si falla la red o la bolsa está saturada, se reintenta esperando cada vez el doble."""
        pausa = 0.0
        for intento in range(self.reintentos + 1):
            if intento:
                self.espera(max(pausa, 2.0 ** (intento - 1)))
            pausa = 0.0
            self.turnos.esperar()
            try:
                r = self.http.get(ruta, params=dict(params))
            except httpx.HTTPError as e:
                fallo = f"fallo de red ({type(e).__name__})"
                continue
            if r.status_code == httpx.codes.TOO_MANY_REQUESTS or r.is_server_error:
                fallo = f"respondió {r.status_code}"
                pausa = _segundos(r.headers.get("Retry-After"))
                continue
            if r.is_error:  # también el 418 de Binance: insistir alarga el bloqueo
                raise RuntimeError(f"{self.url} respondió {r.status_code}: {r.text[:200]}")
            try:
                velas = r.json()
            except ValueError:
                velas = None
            if not isinstance(velas, list):
                fallo = "no respondió con velas"
                continue
            return velas
        raise RuntimeError(f"{self.url} no contesta tras {self.reintentos} reintentos: {fallo}")

    def cierres(self, par: str, inicio: int, fin: int) -> dict[int, float]:
        """Precio de cierre de cada vela que abre en [inicio, fin), por hora de apertura."""
        raise NotImplementedError


def _segundos(cabecera: str | None) -> float:
    """``Retry-After`` en segundos, con un tope de 5 minutos. 0 si no viene o es una fecha."""
    return min(float(cabecera), 300.0) if cabecera and cabecera.isdigit() else 0.0


class Coinbase(Cliente):
    """https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-candles

    Permite 10 peticiones por segundo.
    """

    url = "https://api.exchange.coinbase.com"
    por_ventana = 300
    cada = 0.125

    def cierres(self, par: str, inicio: int, fin: int) -> dict[int, float]:
        velas = self.pedir(
            f"/products/{par}/candles",
            {"granularity": VELA, "start": _iso(inicio), "end": _iso(fin - VELA)},
        )
        # [apertura, mínimo, máximo, primero, último, volumen]
        return {int(v[0]): float(v[4]) for v in velas}


class Binance(Cliente):
    """https://github.com/binance/binance-spot-api-docs/blob/master/rest-api.md

    Permite 50 peticiones de velas por segundo; con 8 sobra.
    """

    url = "https://data-api.binance.vision"
    por_ventana = 1000
    cada = 0.125

    def cierres(self, par: str, inicio: int, fin: int) -> dict[int, float]:
        velas = self.pedir(
            "/api/v3/klines",
            {
                "symbol": par.replace("-", ""),
                "interval": "5m",
                "startTime": inicio * 1000,
                "endTime": (fin - VELA) * 1000,
                "limit": self.por_ventana,
            },
        )
        # [apertura (ms), primero, máximo, mínimo, último, …, número de operaciones (8), …]
        return {v[0] // 1000: float(v[4]) for v in velas if v[8] > 0}


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def comprobar(cierres: Mapping[int, float], inicio: int, fin: int) -> dict[int, float]:
    """Las velas que abren en [inicio, fin). Las de fuera se quitan: Coinbase avisa de que las da.

    Una hora que no es múltiplo de 5 minutos o un precio imposible es un error: se para todo.
    """
    buenas = {ts: p for ts, p in cierres.items() if inicio <= ts < fin}
    for ts, precio in buenas.items():
        if ts % VELA or not (math.isfinite(precio) and precio > 0):
            raise RuntimeError(f"vela imposible: {_iso(ts)}, precio {precio}")
    return buenas


def guardar(con: Conexion, par: Par, cierres: Mapping[int, float]) -> int:
    """Guarda cada cierre a la hora a la que se conoce. Devuelve cuántos son nuevos o cambian."""
    return series.guardar(con, par.serie, {ts + VELA: precio for ts, precio in cierres.items()})


def descargar(
    con: Conexion,
    cliente: Cliente,
    par: Par,
    desde: datetime,
    ahora: datetime,
    *,
    repasar: bool = False,
) -> int:
    """Descarga las velas de ``par`` que ya se han cerrado. Devuelve cuántas son nuevas o cambian.

    Va por orden y cada ventana se guarda antes de pedir la siguiente. Por eso, si se corta, basta
    con seguir desde la última vela guardada. Con ``repasar`` se vuelve a pedir todo, siempre desde
    el principio.

    Una ventana entera sin velas, que son días, es un error si el par ya cotizaba: si no, quedaría
    un hueco que nadie volvería a pedir.
    """
    hecho = None if repasar else series.ultimo(con, par.serie)
    if hecho is not None:
        desde = max(desde, hecho - REPASO)
    inicio = math.ceil(desde.timestamp() / VELA) * VELA
    final = math.floor((ahora.timestamp() - MARGEN) / VELA) * VELA
    ventana = cliente.por_ventana * VELA
    guardadas = 0
    cotiza = hecho is not None
    for a in range(inicio, final, ventana):
        b = min(a + ventana, final)
        cierres = comprobar(cliente.cierres(par.nombre, a, b), a, b)
        if cotiza and not cierres and b - a == ventana:
            raise RuntimeError(f"ninguna vela entre {_iso(a)} y {_iso(b)}")
        cotiza = cotiza or bool(cierres)
        guardadas += guardar(con, par, cierres)
    return guardadas
