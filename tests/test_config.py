import logging
from collections.abc import Iterator

import httpx
import pytest

from vigia import config, rpc
from vigia.indexer.protocolos import PROTOCOLOS


@pytest.fixture
def log_limpio() -> Iterator[None]:
    """Deja el registro de mensajes como estaba: es común a todos los tests."""
    raiz = logging.getLogger()
    antes = raiz.handlers[:], raiz.level
    yield
    raiz.handlers, raiz.level = antes
    for biblioteca in ("httpx", "httpcore"):
        logging.getLogger(biblioteca).setLevel(logging.NOTSET)


def test_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UNA", "  valor ")
    assert config.variable("UNA") == "valor"
    monkeypatch.setenv("UNA", " ")
    with pytest.raises(SystemExit, match=r"Falta UNA en \.env"):
        config.variable("UNA")


def test_el_log_no_muestra_la_clave_de_la_url(
    log_limpio: None, caplog: pytest.LogCaptureFixture
) -> None:
    """httpx apunta la dirección completa de cada petición, y la de Alchemy lleva la clave."""
    config.iniciar_log()
    transporte = httpx.MockTransport(
        lambda r: httpx.Response(200, json=[{"id": 0, "result": "0x1"}])
    )
    with caplog.at_level(logging.INFO):
        rpc.cliente_rpc("https://rpc.ejemplo/v2/CLAVE", transport=transporte)([("eth_x", [])])
    assert "CLAVE" not in caplog.text


def test_cada_evento_de_un_protocolo_tiene_su_nombre() -> None:
    for protocolo in PROTOCOLOS.values():
        assert len(protocolo.eventos) == len(protocolo.abi)
    topic0 = bytes.fromhex("a4946ede45d0c6f06a0f5ce92c9ad3b4751452d2fe0e25010783bcab57a67e41")
    assert PROTOCOLOS["morpho"].eventos[topic0] == "Liquidate"
