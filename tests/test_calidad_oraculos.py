"""Tests de los oráculos parados, con contratos y DefiLlama inventados."""

import json
from collections.abc import Callable, Mapping
from typing import Any

import httpx
import pytest
import test_fotografiar as tf
from ayudas import nodo_por_bloque, palabra, un_dia

from vigia.bd import Conexion
from vigia.calidad import Control, oraculos
from vigia.indexer import aave_posiciones as AP
from vigia.precios import ClienteDefiLlama

DIA = un_dia(100, 900)
"""Los precios se leen en los bloques 100, 200, ... y 900."""

PrecioWeth = Callable[[int], float]
"""Bloque → dólares."""


def siempre_2000(_bloque: int) -> float:
    return 2_000


def defillama(
    weth: float, usdc: float = 1.0, confianza: float = 0.99, sin: str = ""
) -> ClienteDefiLlama:
    """Los dos precios, salvo el de ``sin``, a la hora por la que se pregunta."""
    usd = {f"base:{tf.WETH}": weth, f"base:{tf.USDC}": usdc}

    def responder(r: httpx.Request) -> httpx.Response:
        pedidos = json.loads(r.url.params["coins"])
        # Al acabar el día, como la última lectura: con el precio de otra hora no se compara
        assert {max(ts) for ts in pedidos.values()} == {int(DIA.fin.timestamp()) - 1}
        monedas = {
            m: {"prices": [{"timestamp": max(ts), "price": usd[m], "confidence": confianza}]}
            for m, ts in pedidos.items()
            if m != f"base:{sin}"
        }
        return httpx.Response(200, json={"coins": monedas})

    return ClienteDefiLlama(transport=httpx.MockTransport(responder))


def parados(
    con: Conexion,
    cliente: ClienteDefiLlama,
    en_morpho: PrecioWeth = siempre_2000,
    en_aave: PrecioWeth = siempre_2000,
    activos: int = tf.ACTIVOS,
    bien: bool = True,
) -> Control:
    """Un mercado de WETH contra USDC, otro igual con el oráculo roto, y Aave con esos dos."""
    tf.historia(con)
    los_de_siempre = tf.contratos(activos)

    def contratos(bloque: int, contrato: str, datos: str) -> str | None:
        if contrato == tf.ORACULO:
            return "0x" + palabra(int(en_morpho(bloque)) * 10**24)
        if (contrato, datos) == (tf.ORACULO_AAVE, AP.PRECIO + palabra(tf.WETH)):
            return "0x" + palabra(int(en_aave(bloque)) * 10**8)
        return los_de_siempre(contrato, datos)

    control = oraculos.parados(con, nodo_por_bloque(contratos), DIA, cliente)
    assert control.bien == bien  # un oráculo parado nunca es un fallo de nuestros datos
    return control


def sin_el_roto(control: Control) -> list[str]:
    [roto] = [a for a in control.avisos if "roto" in a]
    assert "0x" + tf.M_ROTO.hex() in roto
    return [a for a in control.avisos if a != roto]


@pytest.mark.parametrize(
    ("mercado", "aviso"),
    [
        (2_000, None),
        (1_910, None),
        (2_100, None),
        (1_900, "un 5% por encima"),
        (2_500, "un 20% por debajo"),
    ],
)
def test_parado_y_lejos(con: Conexion, mercado: float, aviso: str | None) -> None:
    """Sale en los dos protocolos. El USDC también está parado, pero en su sitio."""
    control = parados(con, defillama(mercado))
    assert control.revisados == 4
    avisos = sin_el_roto(control)
    assert len(avisos) == (2 if aviso else 0)
    assert all(aviso and aviso in a for a in avisos)


def test_el_mercado_de_morpho_va_en_su_moneda(con: Conexion) -> None:
    """Si el USDC vale medio dólar, 2.000 USDC por un WETH de 1.000 $ es lo justo."""
    avisos = sin_el_roto(parados(con, defillama(1_000, usdc=0.5)))
    assert len(avisos) == 2 and all(a.startswith("Aave") for a in avisos)


@pytest.mark.parametrize("bloque", [100, 500, 900])
def test_si_se_mueve_no_esta_parado(con: Conexion, bloque: int) -> None:
    """Basta un cambio en una de las lecturas, también la de la medianoche anterior."""

    def precio(b: int) -> float:
        return 2_001 if b == bloque else 2_000

    assert sin_el_roto(parados(con, defillama(1_000), precio, precio)) == []


def test_solo_uno_parado(con: Conexion) -> None:
    [aviso] = sin_el_roto(parados(con, defillama(1_000), en_aave=float))
    assert "0x" + tf.M_OK.hex() in aviso


def test_un_precio_poco_fiable_no_sirve(con: Conexion) -> None:
    """Lo que no se puede comparar no cuenta como mirado, y se dice. El roto se ve sin precio."""
    control = parados(con, defillama(1_000, confianza=0.5))
    [aviso] = sin_el_roto(control)
    assert control.revisados == 1
    assert all(x in aviso for x in ("sin precio", tf.M_OK.hex(), tf.WETH, tf.USDC))
    assert tf.M_ROTO.hex() not in aviso


@pytest.mark.parametrize("sin", [tf.WETH, tf.USDC])
def test_falta_el_precio_de_un_token(con: Conexion, sin: str) -> None:
    control = parados(con, defillama(2_000, sin=sin))
    [aviso] = sin_el_roto(control)
    assert control.revisados == 2  # el roto y el otro token de Aave
    assert tf.M_OK.hex() in aviso and f"Aave, {sin}" in aviso


def test_sin_precio_pero_en_movimiento(con: Conexion) -> None:
    control = parados(con, defillama(1_000, sin=tf.WETH), float, float)
    assert (control.revisados, sin_el_roto(control)) == (4, [])


def test_los_mercados_pequenos_no_se_miran(con: Conexion) -> None:
    control = parados(con, defillama(1_000), activos=99 * 10**6)
    assert control.revisados == 3
    assert all(a.startswith("Aave") for a in sin_el_roto(control))


@pytest.mark.parametrize(("peticiones_buenas", "revisados", "caidos"), [(0, 0, 2), (1, 2, 1)])
def test_si_falla_defillama(
    con: Conexion, peticiones_buenas: int, revisados: int, caidos: int
) -> None:
    """No se aprueba, pero no se pierde lo que ya se sabía del otro protocolo."""
    bueno, pedidos = defillama(1_000), 0

    class SeCae(ClienteDefiLlama):
        def pedir(self, ruta: str, params: Mapping[str, int | str]) -> dict[str, Any]:
            nonlocal pedidos
            pedidos += 1
            return bueno.pedir(ruta, params) if pedidos <= peticiones_buenas else {}

    control = parados(con, SeCae(), bien=False)
    assert (control.revisados, control.fallos, len(control.sin_mirar)) == (revisados, [], caidos)
    assert "no ha dado ningún precio" in control.sin_mirar[0]
    assert len(control.avisos) == revisados  # el parado y el roto de Morpho
