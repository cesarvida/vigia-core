"""Revisa qué mercados de Morpho Blue son de fiar y cuánta deuda tienen.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/revisar_mercados.py

La ingesta en directo ya lo hace una vez al día. Si la ingesta está recuperando fotos atrasadas
(scripts/estado.py lo dice), no la lances: lo que guarda cambia qué mercados entran en ellas.
"""

from vigia import bd, config, fuentes, progreso
from vigia.indexer import fiabilidad
from vigia.indexer import morpho_posiciones as P


def main() -> None:
    with bd.conectar(config.variable("DATABASE_URL")) as con:
        # Los saldos los adelanta la ingesta, hora a hora: aquí solo si aún no se han sumado nunca
        if progreso.leer(con, P.ESTADO) == progreso.SIN_EMPEZAR:
            P.avanzar(con, progreso.leer(con, progreso.eventos("morpho")))
        mercados = fiabilidad.revisar(con, fuentes.nodo())
    print(f"{'':<24}{'mercados':>9}{'con deuda':>10}{'deuda (M$)':>13}{'garantía (M$)':>15}")
    for estado in sorted({m.estado for m in mercados}, key=lambda e: (e != fiabilidad.OK, e)):
        grupo = [m for m in mercados if m.estado == estado]
        con_deuda = sum(m.deuda.cantidad > 0 for m in grupo)
        deuda = sum(m.deuda.usd for m in grupo) / 1e6
        garantia = sum(m.garantia.usd for m in grupo) / 1e6
        print(f"{estado:<24}{len(grupo):>9,}{con_deuda:>10,}{deuda:>13,.1f}{garantia:>15,.1f}")


if __name__ == "__main__":
    main()
