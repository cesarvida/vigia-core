import json
from collections.abc import Sequence
from pathlib import Path

import httpx
import numpy as np
import pytest

from vigia.indexer import bloques as B

T0 = 1_700_000_000
CAMBIO = 53_556_127  # bloque desde el que la cadena falsa va a 0,2 s


def ts_real(b: int) -> int:
    """Cadena falsa: 2 s por bloque hasta CAMBIO y 0,2 s después (marcas enteras, como en Base)."""
    return T0 + 2 * min(b, CAMBIO) + max(b - CAMBIO, 0) // 5


class Lector:
    def __init__(self) -> None:
        self.llamadas: list[int] = []

    def __call__(self, bloques: Sequence[int]) -> dict[int, int]:
        self.llamadas.append(len(bloques))
        return {b: ts_real(b) for b in bloques}


def test_rejilla_incluye_los_extremos() -> None:
    assert B._rejilla(0, 25, 10) == [0, 10, 20, 25]


def test_cadena_regular_no_refina() -> None:
    lector = Lector()
    tabla = B.construir_tabla(lector, 1_000_000, 1_100_000)
    assert len(lector.llamadas) == 1
    assert tabla.height == 11


def test_refina_el_tramo_del_cambio_de_ritmo() -> None:
    desde, hasta = 53_400_000, 53_700_000
    lector = Lector()
    tabla = B.construir_tabla(lector, desde, hasta)
    assert len(lector.llamadas) == 2  # gruesa + fina

    consulta = np.arange(desde, hasta, 37)
    error = np.abs(B.bloque_a_ts(tabla, consulta) - np.array([ts_real(int(b)) for b in consulta]))
    assert error.max() <= 60  # con refinamiento: menos de un minuto


def test_sin_refinar_el_error_es_de_horas() -> None:
    desde, hasta = 53_400_000, 53_700_000
    tabla = B.construir_tabla(Lector(), desde, hasta, tolerancia=float("inf"))
    consulta = np.arange(desde, hasta, 37)
    error = np.abs(B.bloque_a_ts(tabla, consulta) - np.array([ts_real(int(b)) for b in consulta]))
    assert error.max() > 1_000  # por eso existe el refinamiento


def test_tabla_ordenada_y_sin_duplicados() -> None:
    tabla = B.construir_tabla(Lector(), 53_400_000, 53_700_000)
    assert tabla["bloque"].is_sorted()
    assert tabla["bloque"].n_unique() == tabla.height
    assert tabla["ts"].is_sorted()


def test_fuera_de_rango_da_error() -> None:
    tabla = B.construir_tabla(Lector(), 1_000_000, 1_100_000)
    with pytest.raises(ValueError):
        B.bloque_a_ts(tabla, [999_999])


def test_rango_invalido_da_error() -> None:
    with pytest.raises(ValueError):
        B.construir_tabla(Lector(), 10, 10)


def test_guardar_y_cargar(tmp_path: Path) -> None:
    tabla = B.construir_tabla(Lector(), 1_000_000, 1_100_000)
    ruta = tmp_path / "sub" / "bloques.parquet"
    B.guardar(tabla, ruta)
    assert B.cargar(ruta).equals(tabla)


def _rpc_falso(peticion: httpx.Request) -> httpx.Response:
    lote = json.loads(peticion.content)
    return httpx.Response(
        200,
        json=[
            {
                "jsonrpc": "2.0",
                "id": p["id"],
                "result": {"timestamp": hex(ts_real(int(p["params"][0], 16)))},
            }
            for p in lote
        ],
    )


def test_lector_rpc_lee_por_lotes() -> None:
    leer = B.lector_rpc(
        "https://rpc.ejemplo/v2/CLAVE", lote=3, transport=httpx.MockTransport(_rpc_falso)
    )
    bloques = [10, 20, 30, 40, 50]
    assert leer(bloques) == {b: ts_real(b) for b in bloques}


def test_lector_rpc_no_filtra_la_clave_en_errores() -> None:
    esperas: list[float] = []
    transporte = httpx.MockTransport(lambda r: httpx.Response(429))
    leer = B.lector_rpc(
        "https://rpc.ejemplo/v2/CLAVE-SECRETA",
        reintentos=3,
        espera=esperas.append,
        transport=transporte,
    )
    with pytest.raises(RuntimeError) as e:
        leer([1, 2])
    assert "CLAVE-SECRETA" not in str(e.value)
    assert esperas == [1.0, 2.0, 4.0]  # espera exponencial antes de rendirse


def test_lector_rpc_reintenta_solo_los_bloques_limitados() -> None:
    """Alchemy responde 200 pero marca con 429 algunos elementos del lote."""
    pedidos: list[list[int]] = []

    def rpc(peticion: httpx.Request) -> httpx.Response:
        lote = json.loads(peticion.content)
        pedidos.append([int(p["params"][0], 16) for p in lote])
        primera = len(pedidos) == 1
        return httpx.Response(
            200,
            json=[
                {"jsonrpc": "2.0", "id": p["id"], "error": {"code": 429, "message": "lento"}}
                if primera and int(p["params"][0], 16) % 2 == 0
                else {
                    "jsonrpc": "2.0",
                    "id": p["id"],
                    "result": {"timestamp": hex(ts_real(int(p["params"][0], 16)))},
                }
                for p in lote
            ],
        )

    esperas: list[float] = []
    leer = B.lector_rpc(
        "https://rpc.ejemplo", espera=esperas.append, transport=httpx.MockTransport(rpc)
    )
    assert leer([1, 2, 3, 4]) == {b: ts_real(b) for b in [1, 2, 3, 4]}
    assert pedidos == [[1, 2, 3, 4], [2, 4]]
    assert esperas == [1.0]
