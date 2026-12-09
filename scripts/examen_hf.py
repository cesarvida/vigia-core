"""Examen del factor de salud (HF): el de Vigía frente al de la cadena, en 200 posiciones al azar.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/examen_hf.py [bloque]

Sin bloque, toma el último del que están todos los eventos de los dos protocolos. Elige al azar
100 posiciones con deuda de Morpho Blue (en mercados de fiar) y 100 cuentas con deuda de Aave V3:

- Aave: el HF de Vigía (saldos, garantías y e-Mode reconstruidos, reglas guardadas y precios de su
  oráculo) frente al que da el contrato, ``getUserAccountData``. Las reglas guardadas empiezan en
  diciembre de 2026: para un bloque anterior se leen del contrato en ese bloque.
- Morpho no da el HF, así que se calcula de las dos maneras con la misma fórmula: con la posición
  reconstruida y con la que guarda el contrato (``position`` y ``market``). El precio del oráculo,
  el LLTV y los intereses pendientes se leen una vez y valen para los dos.

Aprueba si al menos el 99 % difiere menos de un 0,1 %. Guarda data/examenes/hf_<bloque>.parquet.
"""

import random
import sys
from collections import defaultdict
from pathlib import Path

import polars as pl

from vigia import bd, config, fuentes, progreso
from vigia.indexer import aave_posiciones as AP
from vigia.indexer import aave_reservas, bloques, fiabilidad
from vigia.indexer import morpho_posiciones as MP
from vigia.risk import salud

MUESTRA = 100
"""Posiciones de cada protocolo."""

TOLERANCIA = 0.001
APROBADO = 0.99


def diferencia(vigia: int, cadena: int) -> float:
    """Diferencia relativa entre dos HF (0 si los dos son «sin deuda»)."""
    if vigia == cadena:
        return 0.0
    if salud.SIN_DEUDA in (vigia, cadena):
        return float("inf")
    return abs(vigia - cadena) / cadena


def main() -> None:
    if len(sys.argv) > 2 or not all(a.isdecimal() for a in sys.argv[1:]):
        sys.exit("Uso: examen_hf.py [bloque]")
    with bd.conectar(config.variable("DATABASE_URL")) as con:
        ultimo = min(progreso.leer(con, progreso.eventos(p)) for p in ("morpho", "aave"))
        bloque = int(sys.argv[1]) if sys.argv[1:] else ultimo
        if not 0 <= bloque <= ultimo:
            sys.exit(
                f"Los eventos guardados de los dos protocolos llegan hasta el bloque {ultimo:,}"
            )
        print(f"Bloque {bloque:,}. Reconstruyendo posiciones...", flush=True)
        morpho = MP.posiciones(con, bloque)
        deudas = MP.deudas(con, bloque)
        params = MP.parametros(con)
        de_fiar = {
            m
            for (m,) in con.execute(
                "SELECT market_id FROM markets WHERE chain_id = %s AND protocol = 'morpho'"
                " AND status = %s",
                (config.BASE, fiabilidad.OK),
            )
        }
        aave = AP.posiciones(con, bloque)
        reglas = AP.reglas(con, bloque)

    azar = random.Random(bloque)
    llamar = fuentes.nodo()
    filas = []

    # ------------------------------------------------------------------------------- Morpho Blue
    candidatas = [p for p in morpho if p.participaciones and "0x" + p.mercado.hex() in de_fiar]
    oraculos = {p.mercado: MP.oraculo_y_lltv(params[p.mercado][1]) for p in candidatas}
    leidos = MP.leer_precios(llamar, {m: o for m, (o, _) in oraculos.items()}, bloque)
    precios = {m: x for m, x in leidos.items() if x is not None}
    if len(precios) < len(leidos):  # sin precio no hay HF, ni en Vigía ni en el contrato
        print(f"{len(leidos) - len(precios)} mercados de fiar con el oráculo roto: no entran")
    candidatas = [p for p in candidatas if p.mercado in precios]
    muestra = azar.sample(candidatas, min(MUESTRA, len(candidatas)))
    mercados = sorted({p.mercado for p in muestra})
    estados = MP.leer_estados(llamar, mercados, bloque)
    tasas = MP.leer_tasas(llamar, params, estados, bloque)
    ts = bloques.lector_rpc(llamar)([bloque])[bloque]

    def al_dia(deuda: MP.DeudaMercado, mercado: bytes) -> MP.DeudaMercado:
        segundos = ts - estados[mercado].actualizado
        return deuda.con_interes(MP.interes_pendiente(deuda.activos, tasas[mercado], segundos))

    contrato = MP.leer_posiciones(llamar, [(p.mercado, p.direccion) for p in muestra], bloque)
    for p, (participaciones, garantia) in zip(muestra, contrato, strict=True):
        m = p.mercado
        precio, lltv = precios[m], oraculos[m][1]
        vigia = salud.morpho(p.garantia, al_dia(deudas[m], m).de(p.participaciones), precio, lltv)
        cadena = salud.morpho(
            garantia, al_dia(estados[m].deuda, m).de(participaciones), precio, lltv
        )
        filas.append(("morpho", "0x" + m.hex(), "0x" + p.direccion.hex(), vigia, cadena))

    # ------------------------------------------------------------------------------------ Aave V3
    por_usuario: defaultdict[bytes, list[AP.Posicion]] = defaultdict(list)
    for q in aave:
        por_usuario[q.direccion].append(q)
    deudores = sorted(u for u, lista in por_usuario.items() if any(q.deuda for q in lista))
    usuarios = azar.sample(deudores, min(MUESTRA, len(deudores)))
    if reglas is None:
        print("Las reglas de Aave guardadas son posteriores: se leen del contrato en ese bloque")
        reservas = aave_reservas.leer_reservas(llamar, bloque)
        reglas = AP.reglas_de(reservas, aave_reservas.leer_emodes(llamar, bloque))
    activos = sorted({q.activo for u in usuarios for q in por_usuario[u]})
    precios_aave = AP.leer_precios(llamar, activos, bloque)
    indices = AP.leer_indices(llamar, activos, bloque)
    for u, cadena in zip(usuarios, AP.leer_salud(llamar, usuarios, bloque), strict=True):
        saldos = [
            salud.SaldoAave(
                depositado=AP.a_importe(q.depositado, indices[q.activo][0], bloque, False),
                deuda=AP.a_importe(q.deuda, indices[q.activo][1], bloque, True),
                garantia=q.garantia,
                precio=precios_aave[q.activo],
                decimales=reglas.decimales[q.activo],
                umbral=reglas.umbral(q.activo, q.emode),
            )
            for q in por_usuario[u]
        ]
        filas.append(("aave", "", "0x" + u.hex(), salud.aave(saldos), cadena))

    # ------------------------------------------------------------------------------- resultado
    tabla = pl.DataFrame(
        [
            {
                "bloque": bloque,
                "protocolo": protocolo,
                "mercado": mercado,
                "direccion": direccion,
                "hf_vigia": str(vigia),
                "hf_cadena": str(cadena),
                "diferencia": diferencia(vigia, cadena),
            }
            for protocolo, mercado, direccion, vigia, cadena in filas
        ]
    )
    for protocolo in ("morpho", "aave"):
        parte = tabla.filter(pl.col("protocolo") == protocolo)
        dentro = parte.filter(pl.col("diferencia") < TOLERANCIA).height
        exactas = parte.filter(pl.col("diferencia") == 0).height
        peor = max(parte["diferencia"].to_list(), default=0.0)
        print(
            f"{protocolo}: {dentro} de {parte.height} a menos de un 0,1 % ({exactas} idénticas);"
            f" la mayor diferencia, {peor:.2e}"
        )
    fuera = tabla.filter(pl.col("diferencia") >= TOLERANCIA)
    for f in fuera.head(10).iter_rows(named=True):
        donde = f"{f['protocolo']} {f['mercado']} {f['direccion']}"
        print(f"  {donde}: Vigía {f['hf_vigia']}, cadena {f['hf_cadena']}")
    ruta = Path(f"data/examenes/hf_{bloque}.parquet")
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tabla.write_parquet(ruta)
    print(f"Guardado en {ruta}")
    nota = 1 - fuera.height / tabla.height
    if nota < APROBADO:
        sys.exit(f"Suspenso: {nota:.1%} a menos de un 0,1 % (hace falta un {APROBADO:.0%})")
    print(f"Aprobado: {nota:.1%} a menos de un 0,1 %")


if __name__ == "__main__":
    main()
