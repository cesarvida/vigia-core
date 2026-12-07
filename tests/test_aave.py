from collections.abc import Sequence

import pytest

from vigia.indexer import aave, abi
from vigia.rpc import Llamada, Respuesta

ACTIVOS = ["0x" + "11" * 20, "0x" + "22" * 20]
ATOKENS = ["0x" + "a1" * 20, "0x" + "a2" * 20]


def palabra(valor: int | str) -> str:
    if isinstance(valor, int):
        return f"{valor:064x}"
    return valor.removeprefix("0x").rjust(64, "0")


def rpc_falso(llamadas: Sequence[Llamada]) -> list[Respuesta]:
    """Responde como el Pool: la lista de activos y el aToken de cada uno."""
    respuestas: list[Respuesta] = []
    for metodo, params in llamadas:
        assert metodo == "eth_call"
        assert params[0]["to"] == aave.POOL
        datos: str = params[0]["data"]
        if datos == abi.selector("getReservesList()"):
            lista = [palabra(32), palabra(len(ACTIVOS)), *map(palabra, ACTIVOS)]
            respuestas.append({"result": "0x" + "".join(lista)})
        else:
            assert datos[:10] == abi.selector("getReserveAToken(address)")
            i = [palabra(a) for a in ACTIVOS].index(datos[10:])
            respuestas.append({"result": "0x" + palabra(ATOKENS[i])})
    return respuestas


def test_selector_conocido() -> None:
    assert abi.selector("decimals()") == "0x313ce567"


def test_reservas_y_atokens() -> None:
    assert aave.reservas(rpc_falso) == ACTIVOS
    assert aave.atokens(rpc_falso) == dict(zip(ACTIVOS, ATOKENS, strict=True))


def test_error_del_rpc_no_se_ignora() -> None:
    """Si faltara un aToken, se perderían sus traspasos sin darnos cuenta."""

    def roto(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        return [{"error": {"code": 3, "message": "execution reverted"}} for _ in llamadas]

    with pytest.raises(RuntimeError, match="Pool de Aave"):
        aave.atokens(roto)


def test_filtro_pide_el_pool_y_los_atokens() -> None:
    filtro = aave.filtro(ATOKENS)
    assert len(filtro[(aave.POOL,)]) == len(aave.EVENTOS_POOL) == 12
    assert filtro[tuple(ATOKENS)] == [aave.ABI["BalanceTransfer"].topic0]
