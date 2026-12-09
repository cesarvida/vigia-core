"""Carga en PostgreSQL los eventos de un protocolo descargados con descargar_eventos.py.

Uso (desde la raíz de vigia-core, con la base de datos en marcha):
    uv run --env-file .env python scripts/cargar_eventos.py morpho|aave

Es reanudable: solo carga los archivos que falten. Se puede lanzar con la descarga en marcha: carga
los archivos ya terminados. Al acabar compara cuántos eventos de cada tipo hay en la base de datos
y en los Parquet.
"""

import argparse
import logging
import sys
import time
from pathlib import Path

from vigia import bd, config, progreso
from vigia.indexer import aave_posiciones, carga, masiva, mercados, morpho_posiciones
from vigia.indexer.protocolos import PROTOCOLOS

log = logging.getLogger("carga")

REINICIAR = {"morpho": morpho_posiciones.reiniciar, "aave": aave_posiciones.reiniciar}
"""Si se cargan eventos que faltaban, los saldos ya sumados se calculan otra vez."""


def main() -> None:
    opciones = argparse.ArgumentParser(description="Carga los Parquet en la base de datos")
    opciones.add_argument("protocolo", choices=PROTOCOLOS)
    protocolo = PROTOCOLOS[opciones.parse_args().protocolo]
    config.iniciar_log()

    carpeta = Path(f"data/{protocolo.nombre}_eventos")
    # La lista de archivos se fija al empezar: la descarga puede estar añadiendo más.
    archivos = sorted(carpeta.glob("eventos_*.parquet"))
    if not archivos:
        sys.exit(f"No hay eventos en {carpeta}: ejecuta antes scripts/descargar_eventos.py")
    with bd.conectar(config.variable("DATABASE_URL")) as con:
        pendientes = [r for r in carga.pendientes(con, protocolo.nombre, carpeta) if r in archivos]
        log.info("Archivos por cargar: %s", len(pendientes))
        proceso = progreso.eventos(protocolo.nombre)
        inicio, total = time.monotonic(), 0
        for i, ruta in enumerate(pendientes, 1):
            with con.transaction():
                filas, nuevos = carga.cargar_archivo(con, protocolo.nombre, ruta)
                completo = progreso.leer(con, proceso)
                hueco = nuevos.primer_bloque is not None and nuevos.primer_bloque <= completo
                if hueco:
                    REINICIAR[protocolo.nombre](con)
            total += filas
            ritmo = total / (time.monotonic() - inicio)
            log.info("%s/%s %s: %s filas, %s nuevas (%.0f filas/s)", i, len(pendientes), ruta.name,
                     f"{filas:,}", f"{nuevos.cuantos:,}", ritmo)  # fmt: skip
            if hueco:
                log.warning("Faltaban eventos desde el bloque %s", f"{nuevos.primer_bloque:,}")
        hasta = masiva.rango(archivos[-1])[1]
        if hasta > progreso.leer(con, proceso):
            progreso.anotar(con, proceso, hasta)
        if protocolo.nombre == "morpho":
            log.info("Mercados nuevos: %s", mercados.actualizar(con))

        log.info("Contando eventos...")
        en_parquet = masiva.contar(archivos)
        contratos = {contrato for contrato, _ in en_parquet}
        en_bd = carga.contar(con, contratos, hasta)

    print(f"{'':<56} {'base de datos':>14} {'Parquet':>14}")
    for clave in sorted(en_bd | en_parquet, key=lambda c: -en_parquet[c]):
        contrato, topic0 = clave
        nombre = f"{protocolo.eventos.get(topic0, topic0.hex())} 0x{contrato.hex()[:8]}"
        marca = "" if en_bd[clave] == en_parquet[clave] else "  DISTINTO"
        print(f"{nombre:<56} {en_bd[clave]:>14,} {en_parquet[clave]:>14,}{marca}")
    print(f"{'Total':<56} {en_bd.total():>14,} {en_parquet.total():>14,}")
    if en_bd != en_parquet:
        sys.exit("Los recuentos no coinciden")


if __name__ == "__main__":
    main()
