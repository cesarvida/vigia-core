import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from vigia.indexer import eventos as E
from vigia.indexer import liquidaciones as L

# Log real de Morpho Blue en Base (bloque 60.000.376), tal como lo devuelve HyperSync.
MORPHO_REAL = E.LogCrudo(
    bloque=60_000_376,
    ts=0x6B006EB2,
    tx_hash="0x037318fa33bd98e4549d93bd53da77579ff3a0429c7f9dc5925b10f8fa080c00",
    log_index=3,
    topics=(
        "0xa4946ede45d0c6f06a0f5ce92c9ad3b4751452d2fe0e25010783bcab57a67e41",
        "0x9103c3b4e834476c9a62ea009ba2c884ee42e94e6e314a26f04d312434191836",
        "0x0000000000000000000000009cbb82b990ed997d440db1119d07519777c00005",
        "0x0000000000000000000000004e982bb3042a5c31c67b76b300bd0dfa37ed5904",
    ),
    data="0x"
    + "0000000000000000000000000000000000000000000000000000002a29bf09c4"
    + "000000000000000000000000000000000000000000000000023927b44630ef6d"
    + "00000000000000000000000000000000000000000000000000000000130017bf"
    + "0" * 64
    + "0" * 64,
)


def palabra_dir(direccion: str) -> str:
    return "0" * 24 + direccion.removeprefix("0x").lower()


def palabra_num(n: int) -> str:
    return f"{n:064x}"


AAVE_FALSO = E.LogCrudo(
    bloque=55_000_000,
    ts=1_762_000_000,
    tx_hash="0xabc",
    log_index=7,
    topics=(
        L.AAVE_LIQUIDATION_CALL.topic0,
        "0x" + palabra_dir("0x4200000000000000000000000000000000000006"),  # WETH
        "0x" + palabra_dir("0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"),  # USDC
        "0x" + palabra_dir("0x1111111111111111111111111111111111111111"),
    ),
    data="0x"
    + palabra_num(2_500_000_000)  # 2.500 USDC (6 decimales)
    + palabra_num(10**18)  # 1 WETH
    + palabra_dir("0x2222222222222222222222222222222222222222")
    + palabra_num(0),
)


def test_topic0_de_las_firmas() -> None:
    assert L.MORPHO_LIQUIDATE.topic0 == MORPHO_REAL.topics[0]
    assert (
        L.AAVE_LIQUIDATION_CALL.topic0
        == "0xe413a321e8681d831f4dbccbca790d2952b56f977908e45be37335533e005286"
    )


def test_palabras_exige_multiplos_de_32_bytes() -> None:
    assert E.palabras("0x" + "00" * 64) == ["0" * 64, "0" * 64]
    with pytest.raises(ValueError):
        E.palabras("0x" + "00" * 33)


def test_decodifica_morpho_real() -> None:
    f = L.decodificar_morpho(MORPHO_REAL)
    assert f["market_id"] == MORPHO_REAL.topics[1]
    assert f["liquidador"] == "0x9cbb82b990ed997d440db1119d07519777c00005"
    assert f["prestatario"] == "0x4e982bb3042a5c31c67b76b300bd0dfa37ed5904"
    assert f["repaid_assets"] == str(0x2A29BF09C4)
    assert f["repaid_shares"] == str(0x023927B44630EF6D)
    assert f["seized_assets"] == str(0x130017BF)
    assert f["bad_debt_assets"] == "0"
    assert f["bad_debt_shares"] == "0"


def test_decodifica_aave() -> None:
    f = L.decodificar_aave(AAVE_FALSO)
    assert f["activo_colateral"] == "0x4200000000000000000000000000000000000006"
    assert f["activo_deuda"] == "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
    assert f["prestatario"] == "0x1111111111111111111111111111111111111111"
    assert f["debt_to_cover"] == "2500000000"
    assert f["liquidated_collateral"] == str(10**18)
    assert f["liquidador"] == "0x2222222222222222222222222222222222222222"
    assert f["receive_atoken"] is False


def test_importes_enormes_sin_perder_precision() -> None:
    maximo = 2**256 - 1
    log = E.LogCrudo(**{**MORPHO_REAL.__dict__, "data": "0x" + palabra_num(maximo) * 5})
    assert L.decodificar_morpho(log)["repaid_assets"] == str(maximo)  # 78 dígitos exactos


def test_formato_inesperado_da_error() -> None:
    corto = E.LogCrudo(**{**MORPHO_REAL.__dict__, "topics": MORPHO_REAL.topics[:3]})
    with pytest.raises(ValueError):
        L.decodificar_morpho(corto)


def test_a_tabla_quita_duplicados_y_ordena() -> None:
    otro = E.LogCrudo(**{**MORPHO_REAL.__dict__, "bloque": 59_000_000, "log_index": 1})
    tabla = L.a_tabla(L.MORPHO_LIQUIDATE, [MORPHO_REAL, otro, MORPHO_REAL])
    assert tabla.height == 2
    assert tabla["bloque"].to_list() == [59_000_000, 60_000_376]


# --------------------------------------------------------------------------- descarga


def log_hs(bloque: int, idx: int) -> SimpleNamespace:
    return SimpleNamespace(
        block_number=bloque,
        log_index=idx,
        transaction_hash=f"0x{bloque:x}",
        topics=[*MORPHO_REAL.topics, None][:4],
        data=MORPHO_REAL.data,
    )


class ClienteFalso:
    """Devuelve las páginas preparadas, una por llamada."""

    def __init__(self, paginas: list[tuple[list[int], int]]) -> None:
        self.paginas = paginas
        self.desde: list[int] = []

    async def get(self, query: Any) -> SimpleNamespace:
        self.desde.append(query.from_block)
        bloques, siguiente = self.paginas.pop(0)
        return SimpleNamespace(
            next_block=siguiente,
            data=SimpleNamespace(
                logs=[log_hs(b, 0) for b in bloques],
                blocks=[SimpleNamespace(number=b, timestamp=hex(1000 + b)) for b in bloques],
            ),
        )


def test_descargar_sigue_las_paginas() -> None:
    cliente = ClienteFalso([([100, 150], 200), ([], 300), ([299], 301)])
    logs = asyncio.run(E.descargar(cliente, L.MORPHO_LIQUIDATE, 100, 300))
    assert [lg.bloque for lg in logs] == [100, 150, 299]
    assert [lg.ts for lg in logs] == [1100, 1150, 1299]
    assert cliente.desde == [100, 200, 300]  # cada página empieza donde acabó la anterior


def test_descargar_detecta_que_no_avanza() -> None:
    cliente = ClienteFalso([([], 100)])
    with pytest.raises(RuntimeError):
        asyncio.run(E.descargar(cliente, L.MORPHO_LIQUIDATE, 100, 300))
