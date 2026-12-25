"""Velas de 5 minutos de Coinbase y Binance, en la tabla ``prices``.

Una vela resume lo que pasó con un par (ETH-USD) en 5 minutos: a qué precio empezó y acabó, el más
alto, el más bajo y cuánto se movió. Aquí solo se guarda el último, el cierre.

``ts`` es la hora de **cierre** de la vela, no la de apertura, que es la que dan las dos bolsas. El
cierre de la vela de las 10:00 no se conoce hasta las 10:05: guardado a las 10:00, cualquier cálculo
«con lo que se sabía a las 10:00» estaría mirando 5 minutos al futuro.

En ``asset`` va el par entero, y ``price`` está en su segunda moneda: el de BTC-USDT son dólares de
Tether, no dólares. ``chain_id`` es ``SIN_RED``: una bolsa no está en ninguna cadena.

Las velas sin operaciones no se guardan. Coinbase no las da; Binance sí, repitiendo el precio
anterior, pero eso no es un precio nuevo.
"""

import math
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any, Literal

import httpx

from vigia.bd import Conexion

VELA = 300
"""Segundos."""
SIN_RED = 0
MARGEN = 60
"""Segundos que se deja reposar una vela cerrada antes de pedirla."""
REPASO = timedelta(days=1)
"""Lo que se vuelve a pedir al seguir una descarga, por si la bolsa ha corregido algo."""
HUECO = timedelta(hours=1)

Bolsa = Literal["coinbase", "binance"]


@dataclass(frozen=True)
class Par:
    bolsa: Bolsa
    nombre: str
    """Con guion, como en Coinbase: «BTC-USDT»."""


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
y USDe) y sirve para comprobar el resto. USDT-USD pasa a dólares los pares de Binance."""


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
    if not cierres:
        return 0
    cur = con.execute(
        """
        INSERT INTO prices (chain_id, asset, source, ts, price)
        SELECT %s, %s, %s, to_timestamp(v.ts), v.price
        FROM unnest(%s::bigint[], %s::double precision[]) AS v (ts, price)
        ON CONFLICT (chain_id, asset, source, ts) DO UPDATE SET price = EXCLUDED.price
        WHERE prices.price IS DISTINCT FROM EXCLUDED.price
        """,
        (
            SIN_RED,
            par.nombre,
            par.bolsa,
            [ts + VELA for ts in cierres],
            list(cierres.values()),
        ),
    )
    return cur.rowcount


def ultimo(con: Conexion, par: Par) -> datetime | None:
    fila = con.execute(
        "SELECT max(ts) FROM prices WHERE chain_id = %s AND asset = %s AND source = %s",
        (SIN_RED, par.nombre, par.bolsa),
    ).fetchone()
    assert fila is not None
    momento: datetime | None = fila[0]
    return momento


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
    """
    hecho = None if repasar else ultimo(con, par)
    if hecho is not None:
        desde = max(desde, hecho - REPASO)
    inicio = math.ceil(desde.timestamp() / VELA) * VELA
    final = math.floor((ahora.timestamp() - MARGEN) / VELA) * VELA
    ventana = cliente.por_ventana * VELA
    guardadas = 0
    for a in range(inicio, final, ventana):
        b = min(a + ventana, final)
        guardadas += guardar(con, par, comprobar(cliente.cierres(par.nombre, a, b), a, b))
    return guardadas


@dataclass(frozen=True)
class Resumen:
    velas: int
    esperadas: int
    primera: datetime | None
    ultima: datetime | None
    huecos: list[tuple[datetime, datetime]]
    """Ratos de más de ``HUECO`` sin ningún precio, también al principio y al final."""


def resumir(con: Conexion, par: Par, desde: datetime, hasta: datetime) -> Resumen:
    """Qué hay guardado de ``par`` en (desde, hasta]."""
    momentos: list[datetime] = [
        ts
        for (ts,) in con.execute(
            """
            SELECT ts FROM prices
            WHERE chain_id = %s AND asset = %s AND source = %s AND ts > %s AND ts <= %s
            ORDER BY ts
            """,
            (SIN_RED, par.nombre, par.bolsa, desde, hasta),
        )
    ]
    limites = [desde, *momentos, hasta]
    return Resumen(
        velas=len(momentos),
        esperadas=int((hasta - desde).total_seconds()) // VELA,
        primera=momentos[0] if momentos else None,
        ultima=momentos[-1] if momentos else None,
        huecos=[(a, b) for a, b in pairwise(limites) if b - a > HUECO],
    )
