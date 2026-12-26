"""Tipos de cambio en la cadena: cuántos ETH vale un wstETH, hora a hora.

Muchas garantías no cotizan en las grandes bolsas, pero son ETH, BTC o dólares «envueltos»: valen lo
que su activo por un tipo de cambio que crece poco a poco con los intereses. Ese tipo de cambio lo
publica un contrato, y suele ser el que usa el oráculo de los mercados: el que decide si alguien se
liquida.

También están los oráculos de tres monedas (USDC, USDT y EURC), que juntan el precio de muchas
bolsas. Una sola engaña en los pánicos: el 10-oct-2025, en Coinbase, USDT subió un 1,8 % y EURC bajó
un 5 %, y aquí casi ni se notó.

Se lee el estado de cada contrato al final de la última hora, todas las horas. Vale para esa hora
aunque el contrato lleve días sin cambiar: es lo que leería el oráculo.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from vigia import multicall, series
from vigia.bd import Conexion
from vigia.config import BASE
from vigia.indexer import abi
from vigia.rpc import LlamarLote
from vigia.series import Serie

HORA = timedelta(hours=1)
SILENCIO_MAXIMO = 2 * HORA
"""Sin ningún evento de Aave. El 25-jun-2026, Base produjo bloques vacíos durante 75 minutos; más
tiempo, lo más probable es que nos falten eventos."""
REPASO = 3 * HORA
"""Lo que se vuelve a leer al seguir: los últimos bloques podrían haber cambiado."""
POR_VENTANA = 240
"""Horas que se leen antes de guardar."""

UNA_UNIDAD = f"{10**18:064x}"
LECTURAS = {
    "latestRoundData": (abi.selector("latestRoundData()"), 1),
    "convertToAssets": (abi.selector("convertToAssets(uint256)") + UNA_UNIDAD, 0),
    "price": (abi.selector("price()"), 0),
}
"""Qué se le pregunta al contrato y en qué palabra de la respuesta está el valor. Un oráculo con el
formato de Chainlink, una bóveda (cuánto dan por una unidad) y un oráculo de Morpho."""


@dataclass(frozen=True)
class Tasa:
    nombre: str
    """Qué y en qué: «wstETH-ETH»."""
    contrato: str
    decimales: int = 18
    lectura: str = "latestRoundData"
    desde: datetime | None = None
    """Su primer dato bueno. Lo de antes no se guarda, aunque el contrato diga algo."""

    @property
    def serie(self) -> Serie:
        return Serie(self.nombre, self.contrato, BASE)


TASAS = (
    Tasa("weETH-ETH", "0x35e9d7001819ea3b39da906ae6b06a62cfe2c181"),
    Tasa("wstETH-ETH", "0xb88bac61a4ca37c43a3725912b1f472c9a5bc061"),
    Tasa("cbETH-ETH", "0x868a501e68f3d1e89cfc0d22f6b22e8dabce5f04"),
    Tasa("wrsETH-ETH", "0xe8dd07ccf5bc4922424140e44eb970f5950725ef"),
    Tasa("bsdETH-ETH", "0xe96e954541fc17d84c6d6c79f7db9c6a52c0012c"),
    Tasa(
        "wsuperOETHb-ETH",
        "0x7fcd174e80f264448ebee8c88a7c4476aaf58ea6",
        lectura="convertToAssets",
    ),
    Tasa("LBTC-BTC", "0x5c4c8d6f6bf79b718f3e8399aabdfed01cb7e48f", 8),
    Tasa("PT-LBTC-29MAY2025-BTC", "0xf799e4c029d14f41dc1918c9a4c67242f565710e"),
    # Del 30-jul al 11-ago-2025 a las 16:00 dio un valor 10 veces menor. Nadie lo usaba aún.
    Tasa(
        "syrupUSDC-USDC",
        "0x311d3a3faa1d5939c681e33c2cdac041ff388eb2",
        desde=datetime(2025, 8, 11, 17, tzinfo=UTC),
    ),
    # El valor liquidativo. Los oráculos de sus dos mercados le restan un porcentaje fijo.
    Tasa(
        "mGLO-USD",
        "0x6b593a5fabb90f36e125562db833f761d274fcbc",
        8,
        desde=datetime(2026, 6, 16, 19, tzinfo=UTC),
    ),
    # Su oráculo lo multiplica por el precio de USR, que en esos meses fue siempre 1 $.
    Tasa(
        "PT-USR-24APR2025-USD",
        "0x75d0c87d6da8c6ea07888b41504c15a5b216d8b1",
        desde=datetime(2025, 2, 20, 14, tzinfo=UTC),
    ),
    # El mercado de Morpho no mira ningún precio: para él, un USDe es siempre un USDC.
    Tasa(
        "USDe-USDC",
        "0xf4b17c79492d68775e22e8dd0a2bb22854a39a47",
        24,
        "price",
        desde=datetime(2026, 5, 27, 11, tzinfo=UTC),
    ),
    Tasa("USDC-USD", "0x7e860098f58bbfc8648a4311b374b1d669a2bc6b", 8),
    Tasa("USDT-USD", "0xf19d560eb8d2adf07bd6d13ed03e1d11215721f9", 8),
    # Aave usó este hasta el 29-mar-2026; después, un gemelo que se separa como mucho un 0,3 %.
    Tasa("EURC-USD", "0xdae398520e2b67cd3f27aef9cf14d93d927f8250", 8),
)


def bloques_por_hora(con: Conexion, desde: datetime, hasta: datetime) -> list[tuple[datetime, int]]:
    """El último bloque con eventos antes de cada hora en punto de [desde, hasta].

    Se queda en la última hora completa que tenga eventos después. Como en ``colaterales``, con los
    avisos de Aave, que salen cada pocos segundos.
    """
    horas = [desde + i * HORA for i in range((hasta - desde) // HORA + 1)]
    filas = con.execute(
        "SELECT width_bucket(ts, %s::timestamptz[]), max(block), max(ts)"
        " FROM aave.reserve_data_updated WHERE chain_id = %s AND ts >= %s AND ts < %s GROUP BY 1",
        (horas, BASE, desde - SILENCIO_MAXIMO, hasta + HORA),
    ).fetchall()
    if horas and not filas:
        raise ValueError("No hay eventos de Aave en esas fechas: cárgalos antes (ver el README)")
    por_tramo = {int(k): (int(b), ts) for k, b, ts in filas}
    ultimo_tramo = max(por_tramo, default=0)
    bloques = []
    anterior = por_tramo.get(0)
    for k, hora in enumerate(horas):
        if k >= ultimo_tramo:
            break  # la hora aún no ha terminado, o la ingesta no ha llegado hasta ahí
        anterior = por_tramo.get(k, anterior)
        if anterior is None or hora - anterior[1] > SILENCIO_MAXIMO:
            raise ValueError(f"No hay eventos antes de {hora:%Y-%m-%d %H:%M}")
        bloques.append((hora, anterior[0]))
    return bloques


def leer(
    llamar: LlamarLote, tasas: Sequence[Tasa], bloques: Sequence[int]
) -> list[list[float | None]]:
    """El valor de cada tasa en cada bloque; None si el contrato no existe aún o no da ninguno."""
    datos = multicall.codificar([(t.contrato, LECTURAS[t.lectura][0]) for t in tasas])
    respuestas = llamar(
        [("eth_call", [{"to": multicall.DIRECCION, "data": datos}, hex(b)]) for b in bloques]
    )
    valores = []
    for bloque, r in zip(bloques, respuestas, strict=True):
        if r.get("error") or len(r.get("result") or "") <= len("0x"):
            raise RuntimeError(f"El nodo no puede leer el bloque {bloque}: {r.get('error')}")
        crudos = multicall.decodificar(r["result"], len(tasas))
        valores.append([_valor(t, c) for t, c in zip(tasas, crudos, strict=True)])
    return valores


def _valor(tasa: Tasa, crudo: str | None) -> float | None:
    palabra = LECTURAS[tasa.lectura][1]
    trozo = (crudo or "0x")[2 + 64 * palabra : 2 + 64 * (palabra + 1)]
    if len(trozo) < 64:
        return None
    numero = int(trozo, 16)
    # Con el bit de signo, sería negativo: un oráculo averiado.
    return numero / 10**tasa.decimales if 0 < numero < 2**255 else None


def descargar(
    con: Conexion,
    llamar: LlamarLote,
    tasas: Sequence[Tasa],
    desde: datetime,
    ahora: datetime,
    *,
    repasar: bool = False,
    avisar: Callable[[datetime], object] = lambda _: None,
) -> int:
    """Lee y guarda las tasas de cada hora. Devuelve cuántas son nuevas, cambian o se borran.

    Todas se leen juntas, desde la que vaya más atrasada. Cada ventana se guarda entera, en una
    transacción, antes de leer la siguiente: si se corta, se sigue desde ahí. Con ``repasar`` se
    borran también las horas guardadas que ya no valen. A ``avisar`` se le dice por qué hora va.
    """
    if not repasar:
        inicios = []
        for t in tasas:
            hecha = series.ultimo(con, t.serie)
            inicios.append(max(desde, hecha - REPASO if hecha else t.desde or desde))
        desde = min(inicios)
    horas = bloques_por_hora(con, desde, ahora.replace(minute=0, second=0, microsecond=0))
    guardadas = 0
    for i in range(0, len(horas), POR_VENTANA):
        ventana = horas[i : i + POR_VENTANA]
        valores = leer(llamar, tasas, [bloque for _, bloque in ventana])
        with con.transaction():
            for k, tasa in enumerate(tasas):
                de_la_tasa = {
                    int(hora.timestamp()): valor
                    for (hora, _), fila in zip(ventana, valores, strict=True)
                    if (valor := fila[k]) is not None and (not tasa.desde or hora >= tasa.desde)
                }
                guardadas += series.guardar(con, tasa.serie, de_la_tasa)
                if repasar:
                    horas_leidas = {int(hora.timestamp()) for hora, _ in ventana}
                    guardadas += series.borrar(con, tasa.serie, horas_leidas - de_la_tasa.keys())
        avisar(ventana[-1][0])
    return guardadas
