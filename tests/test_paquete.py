import importlib

import vigia

SUBPAQUETES = ["indexer", "risk", "api", "mcp", "alerts"]


def test_version_definida() -> None:
    assert vigia.__version__ == "0.1.0"


def test_subpaquetes_importables() -> None:
    for nombre in SUBPAQUETES:
        importlib.import_module(f"vigia.{nombre}")
