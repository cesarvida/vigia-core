"""Qué es un día de la cadena y qué es un control."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from vigia.indexer import bloques


@dataclass(frozen=True)
class Dia:
    """Un día de la cadena: los bloques de ``antes`` + 1 a ``ultimo``."""

    fecha: date
    antes: int  # el último bloque del día anterior
    ultimo: int

    @property
    def inicio(self) -> datetime:
        """Su medianoche (UTC)."""
        return datetime.combine(self.fecha, time(), UTC)

    @property
    def fin(self) -> datetime:
        """La medianoche con la que acaba: ya es del día siguiente."""
        return self.inicio + timedelta(days=1)


@dataclass(frozen=True)
class Control:
    """El resultado de un control.

    - Un fallo es que nuestros datos están mal.
    - Un aviso, algo que conviene saber y no los estropea: un oráculo que se ha quedado parado.
    - Sin mirar se queda lo que dependía de un servicio de fuera que no ha contestado. No dice nada
      de los datos: hay que repetirlo.
    """

    nombre: str
    revisados: int
    fallos: Sequence[str]
    avisos: Sequence[str] = ()
    sin_mirar: Sequence[str] = ()

    @property
    def bien(self) -> bool:
        """Sin fallos y habiéndolo mirado todo: no haber encontrado nada que mirar no es aprobar."""
        return self.revisados > 0 and not self.fallos and not self.sin_mirar


def dia(leer: bloques.LectorMarcas, fecha: date, tope: int) -> Dia:
    """Los bloques de ``fecha``. ``tope``: hasta dónde están los eventos, y son definitivos.

    Da ``ValueError`` si el día no ha terminado antes de ``tope``.
    """
    medianoche = datetime.combine(fecha, time(), UTC)
    fin = bloques.primer_bloque_desde(leer, int((medianoche + timedelta(days=1)).timestamp()), tope)
    inicio = bloques.primer_bloque_desde(leer, int(medianoche.timestamp()), fin)
    return Dia(fecha, inicio - 1, fin - 1)
