"""Eventos de un contrato a partir de su código fuente oficial (ABI de eventos).

Regla del plan (sección 8.2): las firmas de los eventos salen de los repositorios oficiales, nunca
se escriben a mano. Este módulo lee las declaraciones ``event`` de un archivo Solidity, traduce los
tipos propios del protocolo (por ejemplo ``Id`` → ``bytes32``) y guarda el resultado en un JSON
con su procedencia. De ese JSON salen las firmas canónicas y el topic0 de cada evento.

Firma canónica: nombre y tipos sin espacios ni nombres de parámetros, con los structs como tuplas,
por ejemplo ``CreateMarket(bytes32,(address,address,address,address,uint256))``. Su hash Keccak-256
es el topic0 del evento.
"""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import hypersync

_EVENTO = re.compile(r"\bevent\s+(\w+)\s*\(([^)]*)\)\s*;", re.DOTALL)
_COMENTARIO = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)


@dataclass(frozen=True)
class Parametro:
    nombre: str
    tipo: str  # tipo ABI canónico: uint256, address, bytes32, (address,uint256)...
    indexed: bool


@dataclass(frozen=True)
class EventoAbi:
    nombre: str
    parametros: tuple[Parametro, ...]

    @property
    def firma(self) -> str:
        """Firma canónica: la que se hashea para obtener el topic0."""
        return f"{self.nombre}({','.join(p.tipo for p in self.parametros)})"

    @property
    def topic0(self) -> str:
        return str(hypersync.signature_to_topic0(self.firma))


def selector(firma: str) -> str:
    """Los 4 primeros bytes del hash de la firma de una función: identifican a cuál se llama."""
    return str(hypersync.signature_to_topic0(firma))[:10]


def parsear_solidity(codigo: str, alias: dict[str, str]) -> list[EventoAbi]:
    """Extrae los eventos de un archivo Solidity.

    ``alias`` traduce los tipos propios a tipos ABI, por ejemplo {"Id": "bytes32"}.
    Un tipo desconocido que no esté en ``alias`` y no sea un tipo ABI básico da error:
    es preferible fallar a calcular un topic0 equivocado.
    """
    eventos = []
    for nombre, cuerpo in _EVENTO.findall(_COMENTARIO.sub("", codigo)):
        parametros = []
        for trozo in (t.strip() for t in cuerpo.split(",") if t.strip()):
            partes = trozo.split()
            tipo, indexed, nombre_param = partes[0], "indexed" in partes[1:], partes[-1]
            tipo = alias.get(tipo, tipo)
            if not _es_tipo_abi(tipo):
                raise ValueError(f"Tipo sin traducir en {nombre}: {partes[0]!r}")
            parametros.append(Parametro(nombre_param, tipo, indexed))
        eventos.append(EventoAbi(nombre, tuple(parametros)))
    return eventos


def _es_tipo_abi(tipo: str) -> bool:
    if tipo.startswith("(") and tipo.endswith(")"):
        return all(_es_tipo_abi(t) for t in tipo[1:-1].split(","))
    return bool(re.fullmatch(r"address|bool|string|bytes\d*|u?int\d*", tipo))


def guardar(eventos: list[EventoAbi], procedencia: dict[str, str], ruta: Path) -> None:
    datos = {
        "procedencia": procedencia,
        "eventos": [
            {
                "nombre": e.nombre,
                "firma": e.firma,
                "topic0": e.topic0,
                "parametros": [
                    {"nombre": p.nombre, "tipo": p.tipo, "indexed": p.indexed} for p in e.parametros
                ],
            }
            for e in eventos
        ],
    }
    ruta.write_text(json.dumps(datos, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def cargar(ruta: Path) -> dict[str, EventoAbi]:
    """Eventos del JSON, por nombre."""
    datos: dict[str, Any] = json.loads(ruta.read_text(encoding="utf-8"))
    return {
        e["nombre"]: EventoAbi(
            e["nombre"],
            tuple(Parametro(p["nombre"], p["tipo"], p["indexed"]) for p in e["parametros"]),
        )
        for e in datos["eventos"]
    }
