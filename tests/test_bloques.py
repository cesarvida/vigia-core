from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pytest

from vigia.indexer import bloques as B
from vigia.rpc import Llamada, Respuesta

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


def test_lector_rpc() -> None:
    def llamar(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        assert all(m == "eth_getBlockByNumber" for m, _ in llamadas)
        return [{"result": {"timestamp": hex(ts_real(int(p[0], 16)))}} for _, p in llamadas]

    bloques = [10, 20, 30, 40, 50]
    assert B.lector_rpc(llamar)(bloques) == {b: ts_real(b) for b in bloques}


@pytest.mark.parametrize("respuesta", [{"result": None}, {"error": {"code": -32000}}])
def test_bloque_que_no_existe_da_error(respuesta: Respuesta) -> None:
    def llamar(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        return [respuesta]

    with pytest.raises(RuntimeError, match="no devolvió el bloque 10"):
        B.lector_rpc(llamar)([10])
    with pytest.raises(RuntimeError, match="bloque definitivo"):
        B.ultimo_definitivo(llamar)
