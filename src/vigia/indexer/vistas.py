"""Vistas SQL que decodifican ``events_raw``, generadas a partir del ABI oficial.

Una vista es una consulta guardada con nombre: no ocupa disco y siempre está al día. Cada tipo de
evento tiene la suya (``morpho.borrow``, ``morpho.repay``...) y traduce al consultarla los bytes de
``topics`` y ``data`` a columnas con nombre. Así no se duplican millones de filas y los eventos
nuevos aparecen decodificados en cuanto entran en ``events_raw``.

Cómo se reparten los parámetros de un evento:
- los ``indexed`` van en topic1, topic2 y topic3, por orden;
- el resto va en ``data``, una palabra de 32 bytes cada uno (un struct ocupa una por campo).

Los importes salen como ``numeric`` (entero exacto) y las direcciones e identificadores, en binario.
"""

import re
from collections.abc import Iterable, Mapping, Sequence

from vigia.indexer.abi import EventoAbi

FUNCIONES = """\
-- Palabra número ``palabra`` (desde 0) de 32 bytes, como entero sin signo exacto.
CREATE OR REPLACE FUNCTION abi_uint(datos bytea, palabra int) RETURNS numeric
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT ('0x' || encode(substring(datos FROM palabra * 32 + 1 FOR 32), 'hex'))::numeric
$$;

-- Lo mismo como dirección: los 20 últimos bytes de la palabra.
CREATE OR REPLACE FUNCTION abi_address(datos bytea, palabra int) RETURNS bytea
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT substring(datos FROM palabra * 32 + 13 FOR 20)
$$;
"""

Estructuras = Mapping[str, Sequence[str]]
"""Nombre del parámetro de tipo struct → nombres de sus campos (el ABI solo guarda los tipos)."""


def nombre_sql(nombre: str) -> str:
    """onBehalf → on_behalf; CreateMarket → create_market."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", nombre).lower()


def _expresion(tipo: str, origen: str, palabra: int) -> str:
    """SQL que extrae un valor de tipo ``tipo`` de la columna ``origen``."""
    if tipo == "address":
        return f"abi_address({origen}, {palabra})"
    if re.fullmatch(r"uint\d*", tipo):
        return f"abi_uint({origen}, {palabra})"
    if tipo == "bool":
        return f"abi_uint({origen}, {palabra}) <> 0"
    if tipo == "bytes32":
        return f"substring({origen} FROM {palabra * 32 + 1} FOR 32)"
    raise ValueError(f"Tipo no soportado en las vistas: {tipo}")


def columnas(evento: EventoAbi, estructuras: Estructuras) -> list[tuple[str, str]]:
    """(nombre de columna, expresión SQL) de cada parámetro del evento."""
    resultado = []
    topic, palabra = 1, 0
    for p in evento.parametros:
        if p.indexed:
            resultado.append((nombre_sql(p.nombre), _expresion(p.tipo, f"topic{topic}", 0)))
            topic += 1
            continue
        if p.tipo.startswith("("):
            campos = list(zip(estructuras[p.nombre], p.tipo[1:-1].split(","), strict=True))
        else:
            campos = [(p.nombre, p.tipo)]
        for nombre, tipo in campos:
            resultado.append((nombre_sql(nombre), _expresion(tipo, "data", palabra)))
            palabra += 1
    return resultado


def sql_vista(esquema: str, direccion: str, evento: EventoAbi, estructuras: Estructuras) -> str:
    lineas = ["block", "ts", "tx_hash", "log_index", "finalized"]
    lineas += [f"{sql} AS {nombre}" for nombre, sql in columnas(evento, estructuras)]
    cuerpo = ",\n  ".join(lineas)
    return (
        f"-- {evento.firma}\n"
        f"CREATE OR REPLACE VIEW {esquema}.{nombre_sql(evento.nombre)} AS SELECT\n  {cuerpo}\n"
        f"FROM events_raw\n"
        f"WHERE topic0 = '\\x{evento.topic0.removeprefix('0x').lower()}'\n"
        f"  AND address = '\\x{direccion.removeprefix('0x').lower()}';\n"
    )


def sql_vistas(
    esquema: str, direccion: str, eventos: Iterable[EventoAbi], estructuras: Estructuras
) -> str:
    """Archivo SQL completo. Se puede aplicar todas las veces que haga falta."""
    partes = [
        "-- Generado por scripts/generar_vistas.py a partir del ABI oficial. No editar a mano.\n",
        FUNCIONES,
        f"CREATE SCHEMA IF NOT EXISTS {esquema};\n",
        *(sql_vista(esquema, direccion, e, estructuras) for e in eventos),
    ]
    return "\n".join(partes)
