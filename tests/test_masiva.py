import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from vigia.indexer import masiva

T0 = b"\x01" * 32
DIRECCION = "0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb"


def hora(bloque: int) -> int:
    return 1_700_000_000 + bloque


class CadenaFalsa:
    """Cadena con un evento en cada bloque par. Sirve páginas de ``por_pagina`` bloques.

    Si ``caer_tras`` > 0, la petición número ``caer_tras`` + 1 lanza un error, como un corte de red.
    """

    def __init__(self, por_pagina: int = 10, caer_tras: int = 0) -> None:
        self.por_pagina = por_pagina
        self.caer_tras = caer_tras
        self.peticiones: list[int] = []

    async def get_arrow(self, q: Any) -> SimpleNamespace:
        if self.caer_tras and len(self.peticiones) >= self.caer_tras:
            raise ConnectionError("corte de red simulado")
        self.peticiones.append(q.from_block)
        self.selecciones = q.logs
        siguiente = min(q.from_block + self.por_pagina, q.to_block)
        bloques = [b for b in range(q.from_block, siguiente) if b % 2 == 0]
        n = len(bloques)
        logs = pa.table(
            {
                "log_index": pa.array([3] * n, pa.uint64()),
                "transaction_hash": pa.array([b.to_bytes(32, "big") for b in bloques], pa.binary()),
                "block_number": pa.array(bloques, pa.uint64()),
                "address": pa.array([b"\xbb" * 20] * n, pa.binary()),
                "data": pa.array([b"\x00" * 32] * n, pa.binary()),
                "topic0": pa.array([T0] * n, pa.binary()),
                "topic1": pa.array([b"\x02" * 32] * n, pa.binary()),
                "topic2": pa.array([None] * n, pa.binary()),
                "topic3": pa.array([None] * n, pa.binary()),
            }
        )
        blocks = pa.table(
            {
                "number": pa.array(bloques, pa.uint64()),
                "timestamp": pa.array([hora(b).to_bytes(8, "big") for b in bloques], pa.binary()),
            }
        )
        return SimpleNamespace(next_block=siguiente, data=SimpleNamespace(logs=logs, blocks=blocks))


def descargar(cadena: CadenaFalsa, carpeta: Path, hasta: int = 99, filas: int = 12) -> int:
    return asyncio.run(
        masiva.descargar_a_parquet(
            cadena, {(DIRECCION,): ["0x01"]}, 0, hasta, carpeta, filas_por_archivo=filas
        )
    )


def leer(carpeta: Path) -> pa.Table:
    return pa.concat_tables([pq.read_table(r) for r in sorted(carpeta.glob("eventos_*.parquet"))])


def test_descarga_completa_en_varios_archivos(tmp_path: Path) -> None:
    assert descargar(CadenaFalsa(), tmp_path) == 50  # bloques pares de 0 a 99
    tabla = leer(tmp_path)
    assert tabla["bloque"].to_pylist() == list(range(0, 100, 2))
    assert tabla["ts"].to_pylist() == [hora(b) for b in range(0, 100, 2)]
    assert tabla.schema.equals(masiva.ESQUEMA)
    assert len(list(tmp_path.glob("eventos_*.parquet"))) > 1


def test_incluye_el_ultimo_bloque(tmp_path: Path) -> None:
    descargar(CadenaFalsa(), tmp_path, hasta=100)
    assert leer(tmp_path)["bloque"].to_pylist()[-1] == 100


def test_filtra_varios_contratos_con_distintos_eventos(tmp_path: Path) -> None:
    cadena = CadenaFalsa()
    filtro = {("0xaa",): ["0x01", "0x02"], ("0xbb", "0xcc"): ["0x03"]}
    asyncio.run(masiva.descargar_a_parquet(cadena, filtro, 0, 9, tmp_path))
    pedido = [(s.address, s.topics) for s in cadena.selecciones]
    assert pedido == [(["0xaa"], [["0x01", "0x02"]]), (["0xbb", "0xcc"], [["0x03"]])]


def test_se_reanuda_tras_un_corte_sin_repetir_ni_perder(tmp_path: Path) -> None:
    with pytest.raises(ConnectionError):
        descargar(CadenaFalsa(caer_tras=5), tmp_path)
    guardado = json.loads((tmp_path / "progreso.json").read_text(encoding="utf-8"))
    assert 0 < guardado["siguiente_bloque"] < 100  # se quedó a medias

    reanudada = CadenaFalsa()
    assert descargar(reanudada, tmp_path) == 50
    assert reanudada.peticiones[0] == guardado["siguiente_bloque"]  # sigue donde iba
    tx = leer(tmp_path)["tx_hash"].to_pylist()
    assert len(tx) == len(set(tx)) == 50


def test_corte_entre_escribir_el_archivo_y_guardar_el_progreso(tmp_path: Path) -> None:
    """Si el corte ocurre tras escribir un archivo pero antes de anotarlo, no debe duplicarse."""
    descargar(CadenaFalsa(), tmp_path, hasta=59)
    archivos = sorted(tmp_path.glob("eventos_*.parquet"))
    # Simula el corte: el progreso vuelve al inicio del penúltimo archivo, que ya estaba escrito.
    inicio = int(archivos[-2].name.split("_")[1])
    filas = sum(pq.read_table(r).num_rows for r in archivos[:-2])
    (tmp_path / "progreso.json").write_text(
        json.dumps({"siguiente_bloque": inicio, "filas": filas}), encoding="utf-8"
    )
    reanudada = CadenaFalsa(por_pagina=7)
    assert descargar(reanudada, tmp_path, filas=9) == 50
    assert reanudada.peticiones[0] == 60  # los archivos que ya estaban no se vuelven a bajar
    tx = leer(tmp_path)["tx_hash"].to_pylist()
    assert len(tx) == len(set(tx)) == 50


def test_sin_progreso_no_borra_lo_descargado(tmp_path: Path) -> None:
    """Antes, perder este archivo de 50 bytes borraba horas de descarga."""
    descargar(CadenaFalsa(), tmp_path)
    (tmp_path / "progreso.json").unlink()
    archivos = list(tmp_path.glob("*.parquet"))
    otra = CadenaFalsa()
    with pytest.raises(RuntimeError, match=r"falta progreso\.json"):
        descargar(otra, tmp_path)
    assert otra.peticiones == []
    assert list(tmp_path.glob("*.parquet")) == archivos


def test_un_hueco_entre_archivos_da_error(tmp_path: Path) -> None:
    descargar(CadenaFalsa(), tmp_path)
    (tmp_path / "progreso.json").write_text('{"siguiente_bloque": 5}', encoding="utf-8")
    with pytest.raises(RuntimeError, match="Faltan los bloques 5 a"):
        descargar(CadenaFalsa(), tmp_path)


def con_filtro(carpeta: Path, hasta: int, filtro: masiva.Filtro) -> None:
    asyncio.run(masiva.descargar_a_parquet(CadenaFalsa(), filtro, 0, hasta, carpeta))


def test_pedir_un_evento_nuevo_a_un_contrato_ya_descargado_da_error(tmp_path: Path) -> None:
    con_filtro(tmp_path, 9, {("0xAA",): ["0x01"]})
    with pytest.raises(RuntimeError, match=r"0xaa .*0x02"):
        con_filtro(tmp_path, 19, {("0xaa",): ["0x01", "0x02"]})


def test_un_contrato_nuevo_se_admite(tmp_path: Path) -> None:
    """Por ejemplo, el aToken de un activo que Aave acaba de añadir."""
    con_filtro(tmp_path, 9, {("0xaa",): ["0x01"]})
    con_filtro(tmp_path, 19, {("0xaa", "0xbb"): ["0x01"]})
    guardado = json.loads((tmp_path / "progreso.json").read_text(encoding="utf-8"))
    assert guardado["filtro"] == {"0xaa": ["0x01"], "0xbb": ["0x01"]}


def test_los_progresos_antiguos_no_guardaban_el_filtro(tmp_path: Path) -> None:
    (tmp_path / "progreso.json").write_text(
        '{"siguiente_bloque": 10, "filas": 5}', encoding="utf-8"
    )
    con_filtro(tmp_path, 9, {("0xaa",): ["0x01"]})  # sin nada que descargar, ya lo apunta
    guardado = json.loads((tmp_path / "progreso.json").read_text(encoding="utf-8"))
    assert guardado == {"siguiente_bloque": 10, "filas": 5, "filtro": {"0xaa": ["0x01"]}}


def test_relanzar_una_descarga_terminada_no_hace_nada(tmp_path: Path) -> None:
    descargar(CadenaFalsa(), tmp_path)
    otra = CadenaFalsa()
    assert descargar(otra, tmp_path) == 50
    assert otra.peticiones == []


def test_un_tope_anterior_a_lo_descargado_no_retrocede(tmp_path: Path) -> None:
    """Relanzar con un ``hasta`` menor no debe mover el progreso hacia atrás ni duplicar después."""
    descargar(CadenaFalsa(), tmp_path)
    assert descargar(CadenaFalsa(), tmp_path, hasta=55) == 50
    assert descargar(CadenaFalsa(por_pagina=7), tmp_path) == 50
    tx = leer(tmp_path)["tx_hash"].to_pylist()
    assert len(tx) == len(set(tx)) == 50


def test_borra_restos_temporales(tmp_path: Path) -> None:
    (tmp_path / "eventos_x.parquet.tmp").write_bytes(b"a medias")
    descargar(CadenaFalsa(), tmp_path)
    assert not list(tmp_path.glob("*.tmp"))


def test_contar_por_topic0(tmp_path: Path) -> None:
    descargar(CadenaFalsa(), tmp_path)
    assert masiva.contar_por_topic0(tmp_path.glob("*.parquet")) == {T0: 50}
