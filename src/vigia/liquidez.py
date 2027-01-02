"""Cuánta garantía se puede vender en los DEX de Base sin hundir el precio.

``vigia.risk.estres`` supone que la garantía se vende a lo que dice el oráculo. Con poca liquidez no
es así: quien vende mucho de golpe baja el precio, cobra menos, y a los prestamistas les falta más.

Se pregunta a KyberSwap, un agregador que busca el mejor reparto entre todos los DEX, cuánto daría
hoy por ventas cada vez mayores (``ESCALA``). No hace falta cuenta ni clave, y no se firma ni se
compra nada: solo se pide el precio. Lo que se cobra se compara con el precio del oráculo en ese
momento, que es el que usa el contrato para repartir la garantía.

Tres límites de la medida:

- Es la liquidez de un día normal. En una caída suele haber menos.
- Solo cuenta los DEX de Base. cbBTC también se vende fuera, y mGLO o wFalconX se devuelven a quien
  los emite: de ahí que sin liquidez aquí pueda haberla en otra parte, más despacio.
- Dos garantías pueden vender en los mismos fondos, y Aave también. Se mide cada par por separado.
"""

import math
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import httpx
import numpy as np

from vigia.cartera import Mercado
from vigia.indexer import morpho_posiciones
from vigia.risk.salud import ESCALA_ORACULO_MORPHO
from vigia.rpc import ABRIR, LlamarLote
from vigia.velas import Turnos

ESCALA = (10_000, 30_000, 100_000, 300_000, 1_000_000, 3_000_000, 10_000_000)
"""Dólares de garantía que se prueba a vender, según el oráculo."""

GRANDE = 3_000_000
"""Se pregunta siempre, para saber cuánto hay en total. No por 10 millones: con ventas tan grandes
KyberSwap reparte peor y puede dar menos (por cbDOGE, 12.600 $ en vez de 65.900, el 2-ene-2027)."""

IMPACTO = 0.02
"""Lo que se acepta perder al vender: un 2 %. El premio del liquidador, con un LLTV del 86 %, es un
4,4 %, y de ahí tienen que salir también su gasto y su ganancia."""

SIN_RUTA = {4008, 4010, 4011}
"""Códigos de KyberSwap: no hay ruta, ningún fondo sirve o no conoce el token."""


@dataclass(frozen=True)
class Liquidez:
    """Lo que dan los DEX por una garantía. ``ventas``: dólares vendidos → dólares cobrados."""

    ventas: Mapping[int, float]

    @property
    def profundidad(self) -> int:
        """La mayor venta de la escala que pierde como mucho ``IMPACTO``. 0 si ni la menor."""
        return max((x for x, cobrado in self.ventas.items() if _aguanta(x, cobrado)), default=0)

    @property
    def maximo(self) -> float:
        """Los dólares que se han llegado a cobrar: vender más no da menos."""
        return max(self.ventas.values(), default=0.0)

    def parte(self, venta: float) -> float:
        """Qué parte del valor se cobra, como poco, si se venden ``venta`` dólares de golpe.

        Pasa de 1 si en los DEX se paga más de lo que dice el oráculo.

        Entre dos medidas, la línea recta: cada dólar vendido da menos que el anterior, así que lo
        que se cobra va siempre por encima. Más allá de la última, no se cuenta con nada más.
        """
        if venta <= 0:
            return 1.0
        x = [0, *sorted(self.ventas)]
        y = np.maximum.accumulate([0.0, *(self.ventas[v] for v in x[1:])])
        return float(np.interp(venta, x, y)) / venta


def _aguanta(venta: float, cobrado: float) -> bool:
    return cobrado >= venta * (1 - IMPACTO)


class KyberSwap:
    """Desde el instante ``hasta`` (de ``time.monotonic``) no pregunta más: da un error.

    ``espera`` y ``transport`` solo se cambian en los tests, para no dormir ni usar la red.
    """

    URL = "https://aggregator-api.kyberswap.com/base/api/v1/routes"
    CADA = 0.5
    """Segundos entre peticiones. Sin clave admite 20 cada 10 segundos (medido el 2-ene-2027)."""

    def __init__(
        self,
        reintentos: int = 3,
        hasta: float = math.inf,
        espera: Callable[[float], None] = time.sleep,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.reintentos = reintentos
        self.hasta = hasta
        self.espera = espera
        self.turnos = Turnos(self.CADA, espera=espera)
        self.http = httpx.Client(transport=transport)

    def vender(self, token: bytes, por: bytes, cantidad: int) -> int:
        """Cuánto ``por`` darían por ``cantidad`` de ``token``, en unidades mínimas. 0 sin ruta.

        Si no contesta, o contesta otra cosa, ``RuntimeError``: no saberlo no es que no haya.
        """
        params = {
            "tokenIn": f"0x{token.hex()}",
            "tokenOut": f"0x{por.hex()}",
            "amountIn": str(cantidad),
        }
        fallo = ""
        for intento in range(self.reintentos + 1):
            if intento:
                self.espera(min(2.0**intento, max(0.0, self.hasta - time.monotonic())))
            self._queda()  # sin tiempo, tampoco se espera el turno
            self.turnos.esperar()
            queda = self._queda()
            try:
                # Cada fase (abrir, cifrar y leer) tiene su propio plazo: se reparte lo que queda
                plazo = min(10.0, queda / 3)
                plazos = httpx.Timeout(plazo, connect=min(plazo, ABRIR))
                r = self.http.get(self.URL, params=params, timeout=plazos)
            except httpx.HTTPError as e:
                fallo = f"fallo de red ({type(e).__name__})"
                continue
            if r.status_code == httpx.codes.TOO_MANY_REQUESTS or r.is_server_error:
                fallo = f"respondió {r.status_code}"
                continue
            try:
                cuerpo = r.json()
                if cuerpo["code"] in SIN_RUTA:
                    return 0
                r.raise_for_status()
                return int(cuerpo["data"]["routeSummary"]["amountOut"])
            except (ValueError, KeyError, TypeError, httpx.HTTPStatusError) as e:
                raise RuntimeError(f"KyberSwap respondió {r.status_code}: {r.text[:200]}") from e
        raise RuntimeError(f"KyberSwap no contesta tras {self.reintentos} reintentos: {fallo}")

    def _queda(self) -> float:
        """Segundos que quedan para preguntar."""
        queda = self.hasta - time.monotonic()
        if queda <= 0:
            raise RuntimeError("se acabó el tiempo para preguntar a KyberSwap")
        return queda


type Par = tuple[bytes, bytes]
"""Garantía y prestado."""


def medir(
    mercados: Sequence[Mercado], llamar: LlamarLote, kyber: KyberSwap | None = None
) -> dict[Par, Liquidez | None]:
    """La liquidez de la garantía de esos mercados, vendida por lo que presta cada uno.

    Una vez por par, con el oráculo de su primer mercado: los demás pueden decir otro precio. None
    si no se sabe: falla el oráculo o KyberSwap no contesta.
    """
    kyber = kyber or KyberSwap()
    pares: dict[Par, Mercado] = {}
    for m in mercados:
        pares.setdefault((m.garantia, m.prestado), m)
    oraculos = {m.id: m.oraculo for m in pares.values()}
    precios = morpho_posiciones.leer_precios(llamar, oraculos, None)

    def uno(m: Mercado) -> Liquidez | None:
        precio = precios[m.id]
        try:
            return _buscar(m, precio, kyber) if precio else None
        except RuntimeError:
            return None

    with ThreadPoolExecutor(4) as hilos:
        return dict(zip(pares, hilos.map(uno, pares.values()), strict=True))


def _buscar(m: Mercado, precio: int, kyber: KyberSwap) -> Liquidez:
    """Busca por mitades hasta dónde aguanta: con 7 tamaños bastan 3 preguntas, y ``GRANDE``."""
    ventas: dict[int, float] = {}

    def preguntar(venta: int) -> None:
        pedido = int(venta / m.usd * 10**m.decimales)  # en unidades mínimas de lo prestado
        cantidad = pedido * ESCALA_ORACULO_MORPHO // precio
        ventas[venta] = venta * kyber.vender(m.garantia, m.prestado, cantidad) / pedido

    aguanta, cede = -1, len(ESCALA)
    while cede - aguanta > 1:
        medio = (aguanta + cede) // 2
        venta = ESCALA[medio]
        preguntar(venta)
        if _aguanta(venta, ventas[venta]):
            aguanta = medio
        else:
            cede = medio
    if GRANDE not in ventas:
        preguntar(GRANDE)
    return Liquidez(ventas)
