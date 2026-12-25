"""Informes de calidad de los datos, día a día de la cadena.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/informe_calidad.py                 # los guardados
    uv run --env-file .env python scripts/informe_calidad.py AAAA-MM-DD      # el de ese día
    uv run --env-file .env python scripts/informe_calidad.py AAAA-MM-DD --repetir

Sin fecha, una línea por cada uno de los últimos 30 días, y termina con error si alguno acabó hace
más de un día y sigue sin su informe: así sabe Docker si el servicio ``calidad`` va bien.

Con fecha, el informe entero. Si no está guardado, o con ``--repetir``, lo hace y lo guarda (de 1 a
3 minutos). Termina con error si algo no cuadra. Comprueba (``vigia.calidad``):

- que nuestros eventos de ese día explican, a la unidad, lo que ha cambiado en los contratos de
  Morpho Blue y Aave V3, y que son los mismos que dan los dos nodos de eventos: el que lee la
  ingesta y otro que hace de segunda opinión;
- que las horas son posibles;
- que hay una foto por hora y una completa, sin cifras imposibles ni que se contradigan, y que la
  deuda de la completa suma la de los contratos;
- que el HF de 200 posiciones de la foto completa del día (la mitad, de las que están al borde) es
  el de los contratos, con menos de un 0,1 % de diferencia, y en Morpho también su garantía.

Los días anteriores a la primera foto se quedan sin los controles de las fotos. Lo que sale como
MIRAR no es un fallo: por ejemplo, un oráculo parado lejos del precio de mercado. SIN MIRAR es que
un servicio de fuera no ha contestado: hay que repetirlo, y el servicio lo hace
solo durante casi una semana.

Vale para cualquier día pasado, pero hace falta un nodo que guarde el estado antiguo (Alchemy).
"""

import argparse
import sys
from datetime import UTC, date, datetime, timedelta

from vigia import bd, config, fuentes
from vigia.bd import Conexion
from vigia.calidad import Control, informes
from vigia.calidad.informes import Informe

DIAS = 30
"""Los que salen en la lista."""

EJEMPLOS = 10
"""Fallos y avisos de cada control que se escriben."""

RESULTADOS = {informes.BIEN: "BIEN", informes.MAL: "FALLO", informes.INCOMPLETO: "INCOMPLETO"}


def linea(i: Informe) -> str:
    """Un informe en una línea, con los controles que no pasan."""
    texto = f"{i.fecha:%d-%m-%Y}  {RESULTADOS[i.resultado]:<10}"
    texto += f"  pasan {sum(c.bien for c in i.controles)} de {len(i.controles)}"
    texto += f", {sum(len(c.avisos) for c in i.controles)} avisos"
    if mal := [c.nombre for c in i.controles if not c.bien]:
        texto += f". No pasan: {'; '.join(mal)}"
    if i.error:
        texto += f". Último intento, cortado: {i.error}"
    if i.resultado == informes.INCOMPLETO and i.intentos >= informes.MAXIMO_INTENTOS:
        texto += f". Tras {i.intentos} intentos ya no se repite solo"
    return texto


def lista(con: Conexion) -> None:
    ahora = datetime.now(UTC)
    hoy = ahora.date()
    guardados = informes.leer(con, hoy - timedelta(days=DIAS), hoy)
    for i in guardados:
        print(linea(i))
    if not guardados:
        print("Todavía no hay ningún informe")
    if faltan := informes.atrasados(con, ahora):
        sys.exit(f"Sin informe completo: {', '.join(f'{f:%d-%m-%Y}' for f in faltan)}")


def hacer(con: Conexion, fecha: date) -> None:
    """Hace el informe de ese día y lo guarda."""
    print(f"Revisando el {fecha:%d-%m-%Y} (UTC)...", file=sys.stderr, flush=True)
    try:
        d, controles = informes.hacer(con, fuentes.nodo(), fuentes.nodos_por_separado(), fecha)
    except informes.TodaviaNo as e:
        sys.exit(f"El {fecha:%d-%m-%Y} (UTC) todavía no se puede revisar: {e}")
    informes.guardar(con, d, controles, datetime.now(UTC))


def escribir(c: Control) -> None:
    estado = "SIN MIRAR" if c.sin_mirar and not c.fallos else "BIEN" if c.bien else "FALLO"
    print(f"{estado:<9}  {c.nombre}: {c.revisados:,} revisados")
    for lineas, que in ((c.fallos, ""), (c.sin_mirar, ""), (c.avisos, "MIRAR")):
        for texto in lineas[:EJEMPLOS]:
            print(f"  {que:<9}{texto}")
        if len(lineas) > EJEMPLOS:
            print(f"  {que:<9}... y {len(lineas) - EJEMPLOS:,} más")


def main() -> None:
    opciones = argparse.ArgumentParser(description="Informes de calidad de los datos")
    opciones.add_argument("fecha", nargs="?", type=date.fromisoformat, help="AAAA-MM-DD, en UTC")
    opciones.add_argument("--repetir", action="store_true", help="lo hace aunque esté guardado")
    args = opciones.parse_args()
    fecha: date | None = args.fecha
    with bd.conectar(config.variable("DATABASE_URL")) as con:
        if fecha is None:
            if args.repetir:
                opciones.error("--repetir necesita una fecha")
            return lista(con)
        guardado = informes.leer(con, fecha, fecha)
        if args.repetir or not guardado or not guardado[0].controles:
            hacer(con, fecha)
        [informe] = informes.leer(con, fecha, fecha)
    for c in informe.controles:
        escribir(c)
    print(f"\n{linea(informe)}")
    if informe.resultado != informes.BIEN:
        sys.exit(1)


if __name__ == "__main__":
    main()
