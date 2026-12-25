"""Precios en USD de tokens de Base, desde la API pública de DefiLlama (coins.llama.fi).

- ``/chart/{coins}?start=…&span=…&period=1d``: un precio por día, cerca de las 00:00 UTC.
- ``/prices/current/{coins}``: el último precio.
- ``/batchHistorical?coins=…``: el precio más cercano a cada una de varias horas, de varios tokens.

Todos traen una «confianza» (0 a 1) que DefiLlama asigna según la calidad de sus fuentes. Los
tokens que no conoce simplemente no aparecen.

Se pide siempre por dirección, nunca por símbolo: cualquiera puede crear un token llamado «USDC».
"""

import copy
import json
import math
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import polars as pl

URL = "https://coins.llama.fi"
CADENA = "base"
LIMITE_PETICIONES = 429
MAX_PUNTOS = 500
"""DefiLlama rechaza (400) las peticiones de más de 500 datos: tokens x días."""

CONFIANZA_MINIMA = 0.8
"""Por debajo, el precio no se usa: sale de mercados con poco dinero, fáciles de manipular."""

ANTIGUEDAD_MAXIMA = 3600
"""Segundos. ``precios_en`` no da un precio más viejo."""
MOMENTOS_PRECIO = (3000, 2400, 1800, 1200, 600, 300, 60, 0)
"""Segundos antes de la hora pedida por los que pregunta ``precios_en``. DefiLlama da el dato más
cercano a cada momento: preguntando solo por uno, a menudo es de después y el anterior se pierde
(medido: en algunas horas, a más de la mitad de los tokens). Los dos de 300 y 60 evitan quedarse
con un precio de hace 10 minutos cuando hay otro de hace uno."""

ESQUEMA = {"direccion": pl.String, "dia": pl.Date, "precio": pl.Float64, "confianza": pl.Float64}


@dataclass(frozen=True)
class Precio:
    usd: float
    confianza: float


class ClienteDefiLlama:
    """``espera`` y ``transport`` solo se cambian en los tests, para no dormir ni usar la red."""

    def __init__(
        self,
        reintentos: int = 5,
        espera: Callable[[float], None] = time.sleep,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.reintentos = reintentos
        self.espera = espera
        self.http = httpx.Client(base_url=URL, timeout=60, transport=transport)
        self.antes_de_pedir: Callable[[], None] = lambda: None

    def con_plazo(self, comprobar: Callable[[], None]) -> "ClienteDefiLlama":
        """El mismo cliente, que llama a ``comprobar`` antes de cada intento.

        Si ``comprobar`` lanza una excepción, no se pide nada más.
        """
        copia = copy.copy(self)
        copia.antes_de_pedir = comprobar
        return copia

    def pedir(self, ruta: str, params: Mapping[str, int | str]) -> dict[str, Any]:
        """Datos de cada token conocido, por dirección.

        Si falla la red o el servidor está saturado, se reintenta esperando cada vez el doble.
        """
        for intento in range(self.reintentos + 1):
            if intento:
                self.espera(2.0 ** (intento - 1))
            self.antes_de_pedir()
            try:
                r = self.http.get(ruta, params=dict(params))
            except httpx.HTTPError as e:
                fallo = f"fallo de red ({type(e).__name__})"
                continue
            if r.status_code == LIMITE_PETICIONES or r.is_server_error:
                fallo = f"respondió {r.status_code}"
                continue
            if r.is_error:
                raise RuntimeError(f"DefiLlama respondió {r.status_code}: {r.text[:200]}")
            try:
                monedas = r.json()["coins"]
            except (ValueError, KeyError):
                fallo = "no respondió con precios"
                continue
            return {clave.split(":", 1)[1].lower(): info for clave, info in monedas.items()}
        raise RuntimeError(f"DefiLlama no contesta tras {self.reintentos} reintentos: {fallo}")


def _monedas(direcciones: Iterable[str]) -> str:
    return ",".join(f"{CADENA}:{d}" for d in direcciones)


def inicio_dia(d: date) -> int:
    """Marca de tiempo Unix de las 00:00 UTC del día ``d``."""
    return int(datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp())


def dia_mas_cercano(ts: int) -> date:
    """El día cuya medianoche (00:00 UTC) está más cerca de ``ts``.

    DefiLlama da el precio del día unos minutos antes o después de las 00:00. El de las 23:55 del
    lunes es el del martes: si se asignara al lunes, sobraría un precio ese día y faltaría otro.
    """
    return (datetime.fromtimestamp(ts, UTC) + timedelta(hours=12)).date()


def precios_diarios(
    direcciones: Iterable[str],
    desde: date,
    dias: int,
    lote: int = 20,
    cliente: ClienteDefiLlama | None = None,
) -> pl.DataFrame:
    """Un precio por token y día, de ``desde`` a ``desde + dias - 1`` (00:00 UTC).

    El lote real se reduce para no pasar de ``MAX_PUNTOS`` datos por petición.
    """
    if not 1 <= dias <= MAX_PUNTOS:
        raise ValueError(f"dias debe estar entre 1 y {MAX_PUNTOS}")
    cliente = cliente or ClienteDefiLlama()
    lote = max(1, min(lote, MAX_PUNTOS // dias))
    lista = sorted({d.lower() for d in direcciones})
    params: dict[str, int | str] = {"start": inicio_dia(desde), "span": dias, "period": "1d"}
    filas: list[dict[str, object]] = []
    for i in range(0, len(lista), lote):
        datos = cliente.pedir(f"/chart/{_monedas(lista[i : i + lote])}", params)
        for direccion, info in datos.items():
            for punto in info.get("prices", []):
                dia = dia_mas_cercano(punto["timestamp"])
                filas.append(
                    {
                        "direccion": direccion,
                        "dia": dia,
                        "precio": float(punto["price"]),
                        "confianza": float(info.get("confidence", 0.0)),
                        "desfase": abs(punto["timestamp"] - inicio_dia(dia)),
                    }
                )
    tabla = pl.DataFrame(filas, schema={**ESQUEMA, "desfase": pl.Int64})
    ultimo = desde + timedelta(days=dias - 1)
    return (
        tabla.filter(pl.col("dia").is_between(desde, ultimo))
        .sort(["direccion", "dia", "desfase"])  # si hay dos, el más próximo a las 00:00
        .unique(subset=["direccion", "dia"], keep="first", maintain_order=True)
        .drop("desfase")
    )


def precios_actuales(
    direcciones: Iterable[str], lote: int = 80, cliente: ClienteDefiLlama | None = None
) -> dict[str, Precio]:
    """Último precio de cada token que conoce DefiLlama, por dirección."""
    cliente = cliente or ClienteDefiLlama()
    lista = sorted({d.lower() for d in direcciones})
    precios: dict[str, Precio] = {}
    for i in range(0, len(lista), lote):
        datos = cliente.pedir(f"/prices/current/{_monedas(lista[i : i + lote])}", {})
        for direccion, info in datos.items():
            precios[direccion] = Precio(float(info["price"]), float(info.get("confidence", 0.0)))
    return precios


def _es_numero(x: object) -> bool:
    return isinstance(x, int | float)


def precios_en(
    direcciones: Iterable[str],
    ts: int,
    lote: int = 40,
    cliente: ClienteDefiLlama | None = None,
    antiguedad: int = ANTIGUEDAD_MAXIMA,
    momentos: Sequence[int] = MOMENTOS_PRECIO,
) -> dict[str, Precio]:
    """Un precio reciente de cada token a la hora ``ts`` (Unix) o antes, por dirección.

    Nunca uno posterior: en una foto sería usar el futuro. Tampoco uno de más de ``antiguedad``
    segundos antes. De lo que da DefiLlama para ``momentos`` (segundos antes de ``ts``) se queda
    con el último. No salen los tokens sin precio en esa ventana, y un dato mal formado o
    que no es positivo se salta. Con 40 tokens la URL mide unos 6.800 caracteres, y DefiLlama
    admite 9.000: si se añaden momentos, hay que rehacer la cuenta.
    """
    cliente = cliente or ClienteDefiLlama()
    lista = sorted({d.lower() for d in direcciones})
    horas = [ts - segundos for segundos in momentos]
    precios: dict[str, Precio] = {}
    for i in range(0, len(lista), lote):
        pregunta = {f"{CADENA}:{d}": horas for d in lista[i : i + lote]}
        coins = json.dumps(pregunta, separators=(",", ":"))
        for direccion, info in cliente.pedir("/batchHistorical", {"coins": coins}).items():
            validos = [
                p
                for p in info.get("prices") or []
                if _es_numero(p.get("timestamp"))
                and ts - antiguedad <= p["timestamp"] <= ts
                and _es_numero(p.get("price"))
                and math.isfinite(p["price"])
                and p["price"] > 0
            ]
            if validos:
                ultimo = max(validos, key=lambda p: p["timestamp"])
                confianza = float(ultimo.get("confidence") or 0.0)
                precios[direccion] = Precio(float(ultimo["price"]), confianza)
    return precios
