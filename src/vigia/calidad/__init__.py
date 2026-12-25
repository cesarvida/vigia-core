"""Controles de calidad de los datos, día a día de la cadena.

Cada control mira un día (UTC) entero y ya definitivo, y se puede hacer cuando se quiera: si el
equipo ha estado apagado, los días pendientes se revisan al volver.

- ``conciliacion``: nuestros eventos explican, a la unidad, lo que ha cambiado en los contratos.
- ``eventos``: son los mismos que dan los nodos de eventos, y su hora es posible.
- ``fotos``: hay una por hora, sin cifras imposibles ni que se contradigan, y la deuda de la
  completa suma la de los contratos.
- ``hf``: el factor de salud y la garantía de una muestra de la completa son los de los contratos.
- ``oraculos``: avisa de los que se han quedado parados lejos del precio de mercado.

``informes`` los guarda en la base de datos y sabe qué días faltan.

Lo que no se ve: si un token estuviera mal valorado en dólares en toda la foto (los de Morpho salen
de DefiLlama; el HF no depende de ellos), y un error suelto en la foto de una hora que no se
contradiga con sus otras cifras: las cuentas con los contratos son de la foto completa.
"""

from collections.abc import Mapping

from vigia.bd import Conexion
from vigia.calidad import conciliacion, eventos, fotos, hf, oraculos
from vigia.calidad.base import Control, Dia, dia
from vigia.indexer import bloques
from vigia.indexer.getlogs import NodosDeEventos
from vigia.precios import ClienteDefiLlama
from vigia.rpc import LlamarLote

__all__ = ["Control", "Dia", "dia", "revisar"]


def revisar(
    con: Conexion,
    llamar: LlamarLote,
    nodos: Mapping[str, NodosDeEventos],
    d: Dia,
    cliente: ClienteDefiLlama | None = None,
) -> list[Control]:
    """Todos los controles de ese día. Los de las fotos, solo si ya se hacían.

    ``llamar`` tiene que ser un nodo que guarde el pasado. ``nodos``: los de ``eventos``.
    """
    controles = [
        *conciliacion.conciliar(con, llamar, d),
        eventos.en_otros_nodos(con, eventos.filtro_de_todos(llamar), nodos, d),
        eventos.horas(con, bloques.lector_rpc(llamar), d),
        oraculos.parados(con, llamar, d, cliente),
    ]
    if fotos.hay_fotos(con, d):
        controles += [
            fotos.huecos(con, d),
            fotos.imposibles(con, d),
            fotos.coherentes(con, d),
            *fotos.deuda(con, llamar, d),
            *hf.contra_los_contratos(con, llamar, d),
        ]
    return controles
