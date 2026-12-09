import pytest
from ayudas import nodo_falso, palabra, siempre

from vigia.indexer import aave, abi

ACTIVOS = ["0x" + "11" * 20, "0x" + "22" * 20]
ATOKENS = ["0x" + "a1" * 20, "0x" + "a2" * 20]


def pool(contrato: str, datos: str) -> str:
    """Responde como el Pool: la lista de activos y el aToken de cada uno."""
    assert contrato == aave.POOL.lower()
    if datos == abi.selector("getReservesList()"):
        return "0x" + palabra(32) + palabra(len(ACTIVOS)) + "".join(map(palabra, ACTIVOS))
    assert datos[:10] == abi.selector("getReserveAToken(address)")
    return "0x" + palabra(ATOKENS[[palabra(a) for a in ACTIVOS].index(datos[10:])])


def test_selector_conocido() -> None:
    assert abi.selector("decimals()") == "0x313ce567"


def test_reservas_y_atokens() -> None:
    assert aave.reservas(nodo_falso(pool)) == ACTIVOS
    assert aave.atokens(nodo_falso(pool)) == dict(zip(ACTIVOS, ATOKENS, strict=True))


def test_un_fallo_del_pool_no_se_ignora() -> None:
    """Si faltara un aToken, se perderían sus traspasos sin darnos cuenta."""
    with pytest.raises(RuntimeError, match="no respondió"):
        aave.atokens(nodo_falso(siempre(None)))


def test_filtro_pide_el_pool_y_los_atokens() -> None:
    filtro = aave.filtro(ATOKENS)
    assert len(filtro[(aave.POOL,)]) == len(aave.EVENTOS_POOL) == 12
    assert filtro[tuple(ATOKENS)] == [aave.ABI["BalanceTransfer"].topic0]
