"""Precios diarios en USD de tokens de Base, desde la API pública de DefiLlama (coins.llama.fi).

``GET /chart/{coins}?start=…&span=…&period=1d`` devuelve, para cada token pedido como
``base:0x…``, un precio por día a las 00:00 UTC y una «confianza» (0 a 1) que DefiLlama asigna
según la calidad de sus fuentes. Los tokens que DefiLlama no conoce simplemente no aparecen.

Se pide siempre por dirección, nunca por símbolo: cualquiera puede crear un token llamado «USDC».
"""

import time
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta

import httpx
import polars as pl

URL = "https://coins.llama.fi"
CADENA = "base"
LIMITE_PETICIONES = 429
MAX_PUNTOS = 500
"""DefiLlama rechaza (400) las peticiones de más de 500 datos: tokens x días."""

ESQUEMA = {"direccion": pl.String, "dia": pl.Date, "precio": pl.Float64, "confianza": pl.Float64}


def inicio_dia(d: date) -> int:
    """Marca de tiempo Unix de las 00:00 UTC del día ``d``."""
    return int(datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp())


def precios_diarios(
    direcciones: Iterable[str],
    desde: date,
    dias: int,
    lote: int = 20,
    reintentos: int = 5,
    espera: Callable[[float], None] = time.sleep,
    transport: httpx.BaseTransport | None = None,
) -> pl.DataFrame:
    """Un precio por token y día, de ``desde`` a ``desde + dias - 1`` (00:00 UTC).

    El lote real se reduce para no pasar de ``MAX_PUNTOS`` datos por petición.
    """
    if not 1 <= dias <= MAX_PUNTOS:
        raise ValueError(f"dias debe estar entre 1 y {MAX_PUNTOS}")
    lote = max(1, min(lote, MAX_PUNTOS // dias))
    lista = sorted({d.lower() for d in direcciones})
    filas: list[dict[str, object]] = []
    with httpx.Client(base_url=URL, timeout=60, transport=transport) as cliente:
        for i in range(0, len(lista), lote):
            monedas = ",".join(f"{CADENA}:{d}" for d in lista[i : i + lote])
            params: dict[str, int | str] = {
                "start": inicio_dia(desde),
                "span": dias,
                "period": "1d",
            }
            for intento in range(reintentos + 1):
                r = cliente.get(f"/chart/{monedas}", params=params)
                if r.status_code != LIMITE_PETICIONES:
                    break
                if intento == reintentos:
                    raise RuntimeError("DefiLlama sigue limitando las peticiones (429)")
                espera(2.0**intento)
            if r.is_error:
                raise RuntimeError(f"DefiLlama respondió {r.status_code}: {r.text[:200]}")
            for clave, info in r.json().get("coins", {}).items():
                direccion = clave.split(":", 1)[1].lower()
                for punto in info.get("prices", []):
                    filas.append(
                        {
                            "direccion": direccion,
                            "dia": datetime.fromtimestamp(punto["timestamp"], UTC).date(),
                            "precio": float(punto["price"]),
                            "confianza": float(info.get("confidence", 0.0)),
                        }
                    )
    tabla = pl.DataFrame(filas, schema=ESQUEMA)
    ultimo = desde + timedelta(days=dias - 1)
    return (
        tabla.filter(pl.col("dia").is_between(desde, ultimo))
        .unique(subset=["direccion", "dia"], keep="first")
        .sort(["direccion", "dia"])
    )
