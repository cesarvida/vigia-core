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


def cadena(horas: dict[int, int]) -> tuple[B.LectorMarcas, list[int]]:
    """Un nodo cuyo bloque ``n`` tiene la hora ``horas[n]``, y los bloques que se le piden."""
    pedidos: list[int] = []

    def leer(numeros: Sequence[int]) -> dict[int, int]:
        pedidos.extend(numeros)
        return {n: horas[n] for n in numeros}

    return leer, pedidos


def test_se_encuentra_el_primer_bloque_de_un_momento() -> None:
    # Bloques de 2 s hasta el 500 y de 0,2 s después, como cuando Base cambió de ritmo
    horas = {n: n * 2 if n < 500 else 1_000 + (n - 500) // 5 for n in range(2_000)}
    leer, pedidos = cadena(horas)
    for momento in (0, 7, 998, 1_000, 1_001, 1_299):
        esperado = next(n for n in range(2_000) if horas[n] >= momento)
        assert B.primer_bloque_desde(leer, momento, 1_999) == esperado
    pedidos.clear()
    B.primer_bloque_desde(leer, 1_290, 1_999)
    assert len(pedidos) <= 10 and min(pedidos) >= 1_999 - (1_299 - 1_290) * 10 - 10
    # Con 10 bloques por segundo, lo más rápido que se da por posible, también
    rapida, _ = cadena({n: n // 10 for n in range(2_000)})
    assert B.primer_bloque_desde(rapida, 100, 1_999) == 1_000


def test_no_se_puede_buscar_un_momento_que_aun_no_ha_llegado() -> None:
    leer, _ = cadena({10: 100})
    with pytest.raises(ValueError, match="anterior"):
        B.primer_bloque_desde(leer, 101, 10)
