"""Tests de la ingesta en directo, con una cadena inventada que a veces se reorganiza."""

from collections.abc import Callable, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from vigia import progreso
from vigia.bd import Conexion
from vigia.indexer import (
    aave_posiciones,
    bloques,
    carga,
    directo,
    fotografiar,
    getlogs,
    masiva,
    morpho_posiciones,
)
from vigia.precios import ClienteDefiLlama
from vigia.risk import fotos
from vigia.rpc import Llamada, LlamarLote, Respuesta

FILTRO: masiva.Filtro = {("0xbb",): ["0x01"]}
Cadena = list[list[int]]
"""Los eventos de cada bloque. Cada evento es un número distinto."""


def un_log(bloque: int, posicion: int, numero: int) -> dict[str, Any]:
    """Un evento como lo da ``eth_getLogs``."""
    return {
        "blockNumber": hex(bloque),
        "blockTimestamp": hex(1_700_000_000 + bloque),
        "logIndex": hex(posicion),
        "transactionHash": "0x" + numero.to_bytes(32, "big").hex(),
        "address": "0x" + "bb" * 20,
        "topics": ["0x" + "01" * 32],
        "data": "0x",
    }


class CadenaFalsa:
    """Un nodo que sirve ``cadena`` y apunta desde qué bloque le piden eventos."""

    def __init__(self, cadena: Cadena) -> None:
        self.cadena = cadena
        self.peticiones: list[int] = []
        self.caer_tras: int | None = None

    def __call__(self, llamadas: Sequence[Llamada]) -> list[Respuesta]:
        return [self._responder(metodo, params) for metodo, params in llamadas]

    def _responder(self, metodo: str, params: list[Any]) -> Respuesta:
        if metodo == "eth_blockNumber":
            return {"result": hex(len(self.cadena) - 1)}
        assert metodo == "eth_getLogs"
        if self.caer_tras is not None and len(self.peticiones) >= self.caer_tras:
            raise RuntimeError("corte de red simulado")
        desde, hasta = int(params[0]["fromBlock"], 16), int(params[0]["toBlock"], 16)
        if hasta >= len(self.cadena):  # lo que contesta un nodo de verdad
            return {"error": {"message": "block range extends beyond current head block"}}
        if "0xbb" not in params[0]["address"]:
            return {"result": []}
        self.peticiones.append(desde)
        logs = [
            un_log(b, i, e) for b in range(desde, hasta + 1) for i, e in enumerate(self.cadena[b])
        ]
        return {"result": logs}


def tablas(eventos: Sequence[tuple[int, int, int]]) -> SimpleNamespace:
    """Eventos (bloque, posición, número) como los da HyperSync, que es como llega el histórico."""
    n = len(eventos)
    bloques = sorted({b for b, _, _ in eventos})
    logs = pa.table(
        {
            "log_index": pa.array([i for _, i, _ in eventos], pa.uint64()),
            "transaction_hash": [e.to_bytes(32, "big") for _, _, e in eventos],
            "block_number": pa.array([b for b, _, _ in eventos], pa.uint64()),
            "address": [b"\xbb" * 20] * n,
            "data": [b""] * n,
            "topic0": [b"\x01" * 32] * n,
            "topic1": pa.nulls(n, pa.binary()),
            "topic2": pa.nulls(n, pa.binary()),
            "topic3": pa.nulls(n, pa.binary()),
        }
    )
    marcas = [(1_700_000_000 + b).to_bytes(8, "big") for b in bloques]
    blocks = pa.table({"number": pa.array(bloques, pa.uint64()), "timestamp": marcas})
    return SimpleNamespace(logs=logs, blocks=blocks)


def actualizar(
    con: Conexion, nodo: CadenaFalsa, definitivo: int, tramo: int = 10
) -> tuple[int, int]:
    return directo.actualizar(con, getlogs.NodosDeEventos([nodo]), FILTRO, definitivo, tramo)


def empezar(con: Conexion, bloque: int = 0) -> None:
    """Como si el histórico ya estuviera cargado hasta ``bloque``."""
    for proceso in directo.PROCESOS:
        progreso.anotar(con, proceso, bloque)


def guardados(con: Conexion) -> list[tuple[int, int, int, bool]]:
    filas = con.execute(
        "SELECT block, log_index, tx_hash, finalized FROM events_raw ORDER BY block, log_index"
    )
    return [(b, i, int.from_bytes(tx, "big"), f) for b, i, tx, f in filas]


def esperados(cadena: Cadena, definitivo: int) -> list[tuple[int, int, int, bool]]:
    return [(b, i, e, b <= definitivo) for b, es in enumerate(cadena) for i, e in enumerate(es)]


def test_lo_reciente_es_provisional_hasta_que_es_definitivo(con: Conexion) -> None:
    cadena = [[], [11], [], [31, 32], [41]]
    empezar(con)
    nodo = CadenaFalsa(cadena)
    assert actualizar(con, nodo, definitivo=1) == (4, 4)
    assert guardados(con) == esperados(cadena, definitivo=1)
    assert [progreso.leer(con, p) for p in directo.PROCESOS] == [1, 1]

    cadena += [[], [61]]
    assert actualizar(con, nodo, definitivo=3) == (6, 4)  # vuelve a leer lo provisional
    assert guardados(con) == esperados(cadena, definitivo=3)
    assert nodo.peticiones == [1, 2]


def test_una_reorganizacion_se_corrige_en_la_vuelta_siguiente(con: Conexion) -> None:
    empezar(con)
    actualizar(con, CadenaFalsa([[], [11], [21], [31], [41]]), definitivo=1)
    # El evento 21 cambia de bloque, el 31 desaparece y la cadena es más corta.
    otra = [[], [11], [], [39, 21]]
    actualizar(con, CadenaFalsa(otra), definitivo=1)
    assert guardados(con) == esperados(otra, definitivo=1)


def test_si_el_nodo_va_con_retraso_no_se_pierde_nada(con: Conexion) -> None:
    cadena = [[], [11], [21], [31]]
    empezar(con)
    actualizar(con, CadenaFalsa(cadena), definitivo=3)
    atrasado = CadenaFalsa(cadena[:2])
    assert actualizar(con, atrasado, definitivo=1) == (3, 0)
    assert guardados(con) == esperados(cadena, definitivo=3)
    assert progreso.leer(con, "eventos.morpho") == 3


def test_un_nodo_parado_no_vale_y_se_pregunta_al_de_reserva(con: Conexion) -> None:
    cadena = [[], [11], [21], [31]]
    empezar(con)
    parado = CadenaFalsa(cadena[:2])  # se quedó en el bloque 1, y el 3 ya es definitivo
    with pytest.raises(RuntimeError, match="atrasado"):
        actualizar(con, parado, definitivo=3)
    assert progreso.leer(con, "eventos.morpho") == 0
    nodos = getlogs.NodosDeEventos([parado, CadenaFalsa(cadena)])
    assert directo.actualizar(con, nodos, FILTRO, 3, tramo=10) == (3, 3)
    assert guardados(con) == esperados(cadena, definitivo=3)


def test_si_falla_un_tramo_lo_provisional_sigue_entero(con: Conexion) -> None:
    cadena = [[], [11], [21], [31], [41], [51]]
    empezar(con)
    actualizar(con, CadenaFalsa(cadena), definitivo=1, tramo=2)
    nodo = CadenaFalsa(cadena)
    nodo.caer_tras = 1  # contesta el primer tramo y se cae
    with pytest.raises(RuntimeError, match="corte de red"):
        actualizar(con, nodo, definitivo=1, tramo=2)
    assert guardados(con) == esperados(cadena, definitivo=1)


def test_corte_a_mitad_y_reanudacion(con: Conexion) -> None:
    cadena = [[b] for b in range(50)]
    cadena[0] = []
    empezar(con)
    nodo = CadenaFalsa(cadena)
    nodo.caer_tras = 2
    with pytest.raises(RuntimeError, match="corte de red"):
        actualizar(con, nodo, definitivo=40)
    assert progreso.leer(con, "eventos.morpho") == 20  # dos tramos de 10 bloques
    nodo.caer_tras = None
    actualizar(con, nodo, definitivo=40)
    assert nodo.peticiones == [1, 11, 21, 31, 41]
    assert guardados(con) == esperados(cadena, definitivo=40)


def test_sin_el_historico_no_empieza(con: Conexion) -> None:
    progreso.anotar(con, "eventos.morpho", 5)  # falta el de Aave
    with pytest.raises(RuntimeError, match="Falta el histórico"):
        actualizar(con, CadenaFalsa([[]]), definitivo=0)


def test_el_protocolo_mas_adelantado_no_retrocede(con: Conexion) -> None:
    empezar(con, 3)
    progreso.anotar(con, "eventos.aave", 1)
    cadena = [[], [], [21], [31], [41]]
    actualizar(con, CadenaFalsa(cadena), definitivo=2, tramo=1)
    assert [progreso.leer(con, p) for p in directo.PROCESOS] == [3, 2]


def test_cargar_despues_el_historico_no_duplica(con: Conexion, tmp_path: Path) -> None:
    cadena = [[], [11], [21], [31]]
    empezar(con)
    actualizar(con, CadenaFalsa(cadena), definitivo=1)
    datos = tablas([(1, 0, 11), (2, 0, 21), (3, 0, 39)])  # el bloque 3 acabó siendo otro
    ruta = tmp_path / "eventos_0000000000_0000000003.parquet"
    pq.write_table(masiva.normalizar(datos.logs, datos.blocks), ruta)
    assert carga.cargar_archivo(con, "morpho", ruta) == (3, (2, 2))
    assert guardados(con) == esperados([[], [11], [21], [39]], definitivo=3)


@st.composite
def vueltas(draw: st.DrawFn) -> list[tuple[Cadena, int]]:
    """Cómo está la cadena, y cuál es el último bloque definitivo, en cada vuelta."""
    cadena: Cadena = [[]]
    definitivo = 0
    numero = 0
    estados = []
    for _ in range(draw(st.integers(1, 6))):
        # La red descarta algunos bloques (nunca definitivos) y añade otros.
        comun = draw(st.integers(definitivo + 1, len(cadena)))
        descartados = [e for bloque in cadena[comun:] for e in bloque]
        cadena = cadena[:comun]
        for cuantos in draw(st.lists(st.integers(0, 2), min_size=1, max_size=8)):
            bloque: list[int] = []
            for _ in range(cuantos):
                # Una transacción descartada suele volver a entrar en otro bloque.
                if draw(st.booleans()) and descartados:
                    bloque.append(descartados.pop())
                else:
                    numero += 1
                    bloque.append(numero)
            cadena.append(bloque)
        definitivo = draw(st.integers(definitivo, len(cadena) - 1))
        estados.append(([list(b) for b in cadena], definitivo))
    return estados


@settings(
    suppress_health_check=[HealthCheck.function_scoped_fixture], deadline=None, max_examples=40
)
@given(vueltas(), st.integers(1, 5))
def test_pase_lo_que_pase_se_guarda_la_cadena_buena(
    con: Conexion, estados: list[tuple[Cadena, int]], tramo: int
) -> None:
    with con.transaction(force_rollback=True):
        empezar(con)
        for cadena, definitivo in estados:
            actualizar(con, CadenaFalsa(cadena), definitivo, tramo)
            assert guardados(con) == esperados(cadena, definitivo)
            assert progreso.leer(con, "eventos.morpho") == definitivo


# ------------------------------------------------------------------------------------ las vueltas


DIA = 20_000 * 86_400  # las 00:00 UTC de un día
HORA = 3_600


class NodoFalso:
    """Solo sabe de bloques: cuál es el último definitivo y qué hora tiene cada uno."""

    def __init__(self) -> None:
        self.definitivo = 1
        self.marcas = {0: 0, 1: DIA}  # bloque → hora Unix; sin apuntar, la del anterior apuntado
        self.caido = False

    @property
    def ts(self) -> int:
        """La hora Unix del último bloque definitivo."""
        return self.marca(self.definitivo)

    @ts.setter
    def ts(self, hora: int) -> None:
        self.marcas[self.definitivo] = hora

    def marca(self, bloque: int) -> int:
        return self.marcas[max(b for b in self.marcas if b <= bloque)]

    def __call__(self, llamadas: Sequence[Llamada]) -> list[Respuesta]:
        assert [m for m, _ in llamadas] == ["eth_getBlockByNumber"]
        if self.caido:
            raise RuntimeError("Ningún nodo respondió")
        [(_, params)] = llamadas
        bloque = self.definitivo if params[0] == "finalized" else int(params[0], 16)
        return [{"result": {"number": hex(bloque), "timestamp": hex(self.marca(bloque))}}]


@pytest.fixture
def crear(
    con_confirmada: Conexion, url_bd: str, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., directo.Ingesta]:
    protocolo = SimpleNamespace(filtro=lambda _: FILTRO)
    monkeypatch.setattr(directo, "PROTOCOLOS", {"morpho": protocolo, "aave": protocolo})
    for funcion in ("leer_reservas", "leer_emodes", "guardar"):
        monkeypatch.setattr(f"vigia.indexer.aave_reservas.{funcion}", lambda *_: 0)
    monkeypatch.setattr("vigia.indexer.fiabilidad.revisar", lambda *_: [])
    # Las fotos tienen sus tests más abajo
    monkeypatch.setattr("vigia.indexer.fotografiar.tomar", lambda *_, **__: 0)
    empezar(con_confirmada)

    def nueva(
        cadena: Cadena,
        nodo: NodoFalso,
        reloj: Callable[[], float],
        fabrica: Callable[[], LlamarLote] | None = None,
        defillama: ClienteDefiLlama | None = None,
        pared: Callable[[], float] = lambda: 0.0,
    ) -> directo.Ingesta:
        eventos = getlogs.NodosDeEventos([CadenaFalsa(cadena)])
        return directo.Ingesta(url_bd, eventos, fabrica or (lambda: nodo), reloj, defillama, pared)

    return nueva


def test_si_el_nodo_falla_la_ingesta_sigue(
    crear: Callable[..., directo.Ingesta], con_confirmada: Conexion
) -> None:
    cadena, nodo, ahora = [[], [11], [21]], NodoFalso(), [0.0]
    ingesta = crear(cadena, nodo, lambda: ahora[0])
    ingesta.vuelta()
    assert guardados(con_confirmada) == esperados(cadena, definitivo=1)

    nodo.caido = True
    ahora[0] += directo.CADA_DEFINITIVO
    cadena.append([31])
    ingesta.vuelta()  # entran eventos nuevos, con el bloque definitivo de antes
    assert guardados(con_confirmada) == esperados(cadena, definitivo=1)

    nodo.caido, nodo.definitivo = False, 2
    ahora[0] += 60  # en la vuelta siguiente ya se le vuelve a preguntar
    ingesta.vuelta()
    assert guardados(con_confirmada) == esperados(cadena, definitivo=2)


def test_si_el_nodo_falla_al_empezar_da_error(crear: Callable[..., directo.Ingesta]) -> None:
    nodo = NodoFalso()
    nodo.caido = True
    with pytest.raises(RuntimeError, match="qué contratos seguir"):
        crear([[]], nodo, lambda: 0.0).vuelta()


def test_no_puede_haber_dos_ingestas_a_la_vez(
    crear: Callable[..., directo.Ingesta], con_confirmada: Conexion
) -> None:
    ingesta = crear([[], [11]], NodoFalso(), lambda: 0.0)
    con_confirmada.execute("SELECT pg_advisory_lock(%s)", (directo.CERROJO,))
    with pytest.raises(RuntimeError, match="otra ingesta"):
        ingesta.vuelta()
    con_confirmada.execute("SELECT pg_advisory_unlock(%s)", (directo.CERROJO,))
    ingesta.vuelta()  # y al acabar lo suelta: la siguiente también funciona
    ingesta.vuelta()


@pytest.mark.parametrize("fallo", [RuntimeError("DefiLlama no contesta"), ValueError("raro")])
def test_si_una_lectura_falla_se_espera_antes_de_repetirla(
    crear: Callable[..., directo.Ingesta],
    con_confirmada: Conexion,
    monkeypatch: pytest.MonkeyPatch,
    fallo: Exception,
) -> None:
    """Repetirla cada minuto gastaría las peticiones gratuitas. Y los eventos siguen entrando."""
    intentos, ahora = [], [0.0]

    def revisar(*_: object) -> list[object]:
        intentos.append(ahora[0])
        if len(intentos) == 1:
            raise fallo
        return []

    monkeypatch.setattr("vigia.indexer.fiabilidad.revisar", revisar)
    ingesta = crear([[], [11]], NodoFalso(), lambda: ahora[0])
    for _ in range(150):  # dos horas y media
        ingesta.vuelta()
        ahora[0] += 60
    assert intentos == [0, 3_600]
    assert progreso.leer(con_confirmada, "eventos.morpho") == 1
    assert progreso.leer(con_confirmada, progreso.REGLAS) == 1


def test_al_nodo_solo_se_le_pregunta_de_vez_en_cuando(
    crear: Callable[..., directo.Ingesta],
) -> None:
    nodo, ahora = NodoFalso(), [0.0]
    ingesta = crear([[]] * 8, nodo, lambda: ahora[0])
    ingesta.vuelta()
    nodo.definitivo = 7
    ahora[0] += directo.CADA_DEFINITIVO - 1
    ingesta.vuelta()
    assert ingesta.definitivo == 1
    ahora[0] += 1
    ingesta.vuelta()
    assert ingesta.definitivo == 7


def test_si_hay_contratos_nuevos_las_reglas_se_leen_enseguida(
    crear: Callable[..., directo.Ingesta], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un activo nuevo de Aave: su aToken tiene que estar en aave.reserves antes de sumar sus
    traspasos, sin esperar a la lectura de cada hora."""
    contratos, lecturas, ahora = dict(FILTRO), [], [0.0]
    protocolo = SimpleNamespace(filtro=lambda _: contratos)
    monkeypatch.setattr(directo, "PROTOCOLOS", {"aave": protocolo})

    def leer_reservas(*_: object) -> list[object]:
        lecturas.append(ahora[0])
        return []

    monkeypatch.setattr("vigia.indexer.aave_reservas.leer_reservas", leer_reservas)
    ingesta = crear([[], [], [], []], NodoFalso(), lambda: ahora[0])
    for _ in range(5):  # cinco minutos, con los mismos contratos
        ingesta.vuelta()
        ahora[0] += 60
    contratos[("0xcc",)] = ["0x02"]  # el aToken nuevo
    for _ in range(5):
        ingesta.vuelta()
        ahora[0] += 60
    assert lecturas == [0, directo.CADA_DEFINITIVO]


# -------------------------------------------------------------------------------------- las fotos


@pytest.fixture
def fotos_hechas(
    crear: Callable[..., directo.Ingesta], monkeypatch: pytest.MonkeyPatch
) -> list[float]:
    """Cambia la foto por una pequeña y apunta la deuda mínima de cada una.

    Guarda de verdad en la tabla, que es donde ``toca`` mira qué falta.
    """
    hechas: list[float] = []

    def tomar(
        con: Conexion, llamar: LlamarLote, minimo_usd: float, *_: object, **__: object
    ) -> int:
        hechas.append(minimo_usd)
        bloque = progreso.leer(con, morpho_posiciones.ESTADO)  # como la de verdad
        [r] = llamar([("eth_getBlockByNumber", [hex(bloque), False])])
        ts = int(r["result"]["timestamp"], 16)
        deudas = [500.0] if minimo_usd else [500.0, 5.0]  # la completa lleva además las pequeñas
        return fotografiar.guardar(
            con,
            [
                fotografiar.Foto(
                    "aave",
                    "pool",
                    f"0x{n}",
                    bloque,
                    ts,
                    fotos.Cifras(None, None, None, usd, 2.0),
                )
                for n, usd in enumerate(deudas)
            ],
        )

    monkeypatch.setattr("vigia.indexer.fotografiar.tomar", tomar)
    return hechas


def test_la_ingesta_hace_una_foto_por_hora_y_la_primera_del_dia_de_todas(
    crear: Callable[..., directo.Ingesta],
    fotos_hechas: list[float],
    con_confirmada: Conexion,
) -> None:
    nodo, ahora = NodoFalso(), [0.0]
    ingesta = crear([[]] * 8, nodo, lambda: ahora[0])
    horas = [22 * HORA, 22 * HORA + 600, 23 * HORA, 24 * HORA + 5]
    for bloque, desde_las_cero in enumerate(horas, start=1):
        nodo.definitivo, nodo.ts = bloque, DIA + desde_las_cero
        ingesta.vuelta()
        ahora[0] += directo.CADA_DEFINITIVO  # en la siguiente se vuelve a preguntar el bloque
    assert fotos_hechas == [0.0, 100.0, 0.0]
    assert progreso.leer(con_confirmada, progreso.FOTOS) == 4
    assert con_confirmada.execute("SELECT count(*) FROM positions_snapshot").fetchone() == (5,)


def test_reiniciar_la_ingesta_no_repite_la_foto_de_la_hora(
    crear: Callable[..., directo.Ingesta], fotos_hechas: list[float]
) -> None:
    nodo = NodoFalso()
    crear([[], []], nodo, lambda: 0.0).vuelta()
    crear([[], []], nodo, lambda: 0.0).vuelta()
    assert len(fotos_hechas) == 1


@pytest.mark.parametrize("fallo", [RuntimeError("DefiLlama no contesta"), ValueError("raro")])
def test_si_la_foto_falla_los_eventos_siguen_y_se_reintenta_cada_vez_mas_tarde(
    crear: Callable[..., directo.Ingesta],
    con_confirmada: Conexion,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fallo: Exception,
) -> None:
    """Cada intento gasta unidades de Alchemy: con un fallo largo, como mucho uno por hora."""
    intentos, ahora = [], [0.0]

    def tomar(*_: object, **__: object) -> int:
        intentos.append(ahora[0])
        raise fallo

    cadena = [[], [11]]
    ingesta = crear(cadena, NodoFalso(), lambda: ahora[0])
    monkeypatch.setattr("vigia.indexer.fotografiar.tomar", tomar)
    for _ in range(200):
        ingesta.vuelta()
        ahora[0] += 60
    assert intentos == [0, 300, 900, 2_100, 4_500, 8_100, 11_700]  # +5, 10, 20, 40, 60 y 60 min
    assert "se reintenta en 5 min" in caplog.text
    assert guardados(con_confirmada) == esperados(cadena, definitivo=1)
    assert progreso.leer(con_confirmada, progreso.FOTOS) == progreso.SIN_EMPEZAR


def test_tras_una_foto_que_sale_bien_el_reintento_vuelve_a_cinco_minutos(
    crear: Callable[..., directo.Ingesta], monkeypatch: pytest.MonkeyPatch
) -> None:
    sale_mal = [True, True, False, True, False]
    intentos, ahora = [], [0.0]

    def tomar(*_: object, **__: object) -> int:
        intentos.append(ahora[0])
        if sale_mal[len(intentos) - 1]:
            raise RuntimeError("corte")
        return 0

    nodo = NodoFalso()
    ingesta = crear([[], []], nodo, lambda: ahora[0])
    monkeypatch.setattr("vigia.indexer.fotografiar.tomar", tomar)
    for _ in range(30):
        nodo.ts = int(ahora[0]) // 1_200 * HORA  # una hora nueva cada 20 minutos de reloj
        ingesta.vuelta()
        ahora[0] += 60
    assert intentos == [0, 300, 900, 1_200, 1_500]


def test_la_foto_va_despues_de_sumar_los_saldos_y_revisar_los_mercados(
    crear: Callable[..., directo.Ingesta], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Antes, saldría con los saldos de la hora anterior, o sin mercados de Morpho."""
    pasos: list[tuple[object, ...]] = []

    def tomar(con: Conexion, *_: object, **__: object) -> int:
        estados = (morpho_posiciones.ESTADO, aave_posiciones.ESTADO)
        pasos.append(("foto", *(progreso.leer(con, p) for p in estados)))
        return 0

    def revisar(*_: object) -> list[object]:
        pasos.append(("revision",))
        return []

    nodo = NodoFalso()
    nodo.definitivo, nodo.marcas = 2, {0: 0, 2: DIA}  # las 00:00 empiezan en el bloque 2
    ingesta = crear([[], [11], [21]], nodo, lambda: 0.0)
    monkeypatch.setattr("vigia.indexer.fotografiar.tomar", tomar)
    monkeypatch.setattr("vigia.indexer.fiabilidad.revisar", revisar)
    ingesta.vuelta()
    assert pasos == [("revision",), ("foto", 2, 2)]


def test_si_fallan_los_contratos_la_hora_no_avanza_sin_su_bloque(
    crear: Callable[..., directo.Ingesta],
    fotos_hechas: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    falla = [False]

    def filtro(_: object) -> masiva.Filtro:
        if falla[0]:
            raise RuntimeError("corte")
        return FILTRO

    nodo, ahora = NodoFalso(), [0.0]
    ingesta = crear([[], [], []], nodo, lambda: ahora[0])
    protocolo = SimpleNamespace(filtro=filtro)
    monkeypatch.setattr(directo, "PROTOCOLOS", {"morpho": protocolo, "aave": protocolo})
    nodo.ts = DIA
    ingesta.vuelta()
    falla[0] = True
    nodo.definitivo, nodo.ts = 2, DIA + HORA
    ahora[0] += directo.CADA_DEFINITIVO
    ingesta.vuelta()
    assert len(fotos_hechas) == 1
    falla[0] = False
    ahora[0] += 60
    ingesta.vuelta()
    assert len(fotos_hechas) == 2


def test_una_segunda_ingesta_no_hace_fotos(
    crear: Callable[..., directo.Ingesta],
    fotos_hechas: list[float],
    con_confirmada: Conexion,
) -> None:
    ingesta = crear([[], []], NodoFalso(), lambda: 0.0)
    con_confirmada.execute("SELECT pg_advisory_lock(%s)", (directo.CERROJO,))
    with pytest.raises(RuntimeError, match="otra ingesta"):
        ingesta.vuelta()
    assert fotos_hechas == []


@pytest.mark.parametrize(
    ("fallo", "con_traza"), [(RuntimeError("corte"), False), (ValueError("raro"), True)]
)
def test_solo_un_fallo_no_previsto_deja_la_traza(
    crear: Callable[..., directo.Ingesta],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fallo: Exception,
    con_traza: bool,
) -> None:
    def tomar(*_: object, **__: object) -> int:
        raise fallo

    ingesta = crear([[], []], NodoFalso(), lambda: 0.0)
    monkeypatch.setattr("vigia.indexer.fotografiar.tomar", tomar)
    ingesta.vuelta()
    [aviso] = [r for r in caplog.records if "la foto" in r.getMessage()]
    assert bool(aviso.exc_info) is con_traza


def test_reiniciar_no_mueve_el_progreso_de_las_fotos(
    crear: Callable[..., directo.Ingesta],
    fotos_hechas: list[float],
    con_confirmada: Conexion,
) -> None:
    nodo = NodoFalso()
    crear([[], [], []], nodo, lambda: 0.0).vuelta()
    nodo.definitivo = 2
    crear([[], [], []], nodo, lambda: 0.0).vuelta()
    assert progreso.leer(con_confirmada, progreso.FOTOS) == 1


def test_si_falla_la_consulta_de_que_foto_toca_la_vuelta_no_falla(
    crear: Callable[..., directo.Ingesta],
    con_confirmada: Conexion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def toca(*_: object) -> float:
        raise RuntimeError("la consulta falla")

    ingesta = crear([[], []], NodoFalso(), lambda: 0.0)
    monkeypatch.setattr("vigia.indexer.fotografiar.toca", toca)
    ingesta.vuelta()
    assert progreso.FOTOS in {e.proceso for e in progreso.estados(con_confirmada)}  # y se vigila


def con_contratos_lentos(nodo: NodoFalso, lento: LlamarLote) -> Callable[[], LlamarLote]:
    """Da el bloque definitivo como ``nodo``, pero las lecturas de contratos van a ``lento``."""

    def llamar(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        return (lento if llamadas[0][0] == "eth_call" else nodo)(llamadas)

    return lambda: llamar


def test_una_foto_que_tarda_demasiado_se_deja(
    crear: Callable[..., directo.Ingesta],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Si no, con el nodo respondiendo mal podría pasar una hora sin que entraran eventos."""
    pedidas, ahora = [], [0.0]

    def nodo_lento(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        pedidas.append(ahora[0])
        ahora[0] += 100  # cada llamada tarda 100 s
        return [{"result": "0x"}]

    def tomar(con: Conexion, llamar: LlamarLote, *_: object, **__: object) -> int:
        for _vez in range(20):
            llamar([("eth_call", [])])
        return 0

    nodo = NodoFalso()
    ingesta = crear([[], []], nodo, lambda: ahora[0], con_contratos_lentos(nodo, nodo_lento))
    monkeypatch.setattr("vigia.indexer.fotografiar.tomar", tomar)
    ingesta.vuelta()
    assert pedidas == [0, 100, 200, 300]  # pasado el plazo no empieza ninguna más
    assert "más de 5 min" in caplog.text


@pytest.mark.parametrize("lectura", ["contratos", "reglas", "emodes", "mercados"])
def test_ninguna_lectura_retiene_los_eventos_mas_de_su_plazo(
    crear: Callable[..., directo.Ingesta],
    con_confirmada: Conexion,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    lectura: str,
) -> None:
    """Con el nodo respondiendo mal, cada una podría reintentar durante horas."""
    pedidas, ahora, lenta = [], [0.0], [False]

    def nodo_lento(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        pedidas.append(ahora[0])
        ahora[0] += 100
        return [{"result": "0x"}]

    def leer(llamar: LlamarLote, resultado: object, veces: int = 20) -> object:
        for _vez in range(veces if lenta[0] else 0):
            llamar([("eth_call", [])])
        return resultado

    nodo, cadena = NodoFalso(), [[], [11]]
    ingesta = crear(cadena, nodo, lambda: ahora[0], con_contratos_lentos(nodo, nodo_lento))
    if lectura == "contratos":
        protocolo = SimpleNamespace(filtro=lambda llamar: leer(llamar, FILTRO))
        monkeypatch.setattr(directo, "PROTOCOLOS", {"morpho": protocolo, "aave": protocolo})
    elif lectura == "reglas":
        monkeypatch.setattr(
            "vigia.indexer.aave_reservas.leer_reservas", lambda llamar, _: leer(llamar, [])
        )
    elif lectura == "emodes":  # las reservas gastan parte del plazo y los e-Modes, el resto
        monkeypatch.setattr(
            "vigia.indexer.aave_reservas.leer_reservas", lambda llamar, _: leer(llamar, [], 2)
        )
        monkeypatch.setattr(
            "vigia.indexer.aave_reservas.leer_emodes", lambda llamar, _: leer(llamar, [])
        )
    else:
        monkeypatch.setattr(
            "vigia.indexer.fiabilidad.revisar", lambda _con, llamar, _cliente: leer(llamar, [])
        )
    ingesta.vuelta()
    cortada = {"reglas": progreso.REGLAS, "emodes": progreso.REGLAS, "mercados": progreso.REVISION}
    if lectura in cortada:
        progreso.borrar(con_confirmada, cortada[lectura])
    lenta[0], ahora[0] = True, directo.CADA_REVISION  # ya toca repetir las tres lecturas
    cadena.append([21])
    ingesta.vuelta()
    assert pedidas == [directo.CADA_REVISION + s for s in (0, 100, 200, 300)]
    assert "más de 5 min" in caplog.text
    assert guardados(con_confirmada) == esperados(cadena, definitivo=1)
    if lectura in cortada:  # una lectura a medias no cuenta como hecha
        assert progreso.leer(con_confirmada, cortada[lectura]) == progreso.SIN_EMPEZAR


@pytest.mark.parametrize("lectura", ["foto", "mercados"])
def test_defillama_lento_tambien_se_corta_en_el_plazo(
    crear: Callable[..., directo.Ingesta],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    lectura: str,
) -> None:
    """La revisión de mercados le hace unas 40 peticiones seguidas: lenta, pasaría de media hora."""
    pedidas, ahora = [], [0.0]

    def responder(_: httpx.Request) -> httpx.Response:
        pedidas.append(ahora[0])
        ahora[0] += 100
        return httpx.Response(200, json={"coins": {}})

    def insiste(cliente: ClienteDefiLlama) -> list[object]:
        for _vez in range(20):
            cliente.pedir("/prices/current/x", {})
        return []

    if lectura == "foto":
        monkeypatch.setattr(
            "vigia.indexer.fotografiar.tomar", lambda _con, _llamar, _minimo, c, **__: insiste(c)
        )
    else:
        monkeypatch.setattr("vigia.indexer.fiabilidad.revisar", lambda _con, _llamar, c: insiste(c))
    cliente = ClienteDefiLlama(transport=httpx.MockTransport(responder))
    crear([[], []], NodoFalso(), lambda: ahora[0], defillama=cliente).vuelta()
    assert pedidas == [0, 100, 200, 300]
    assert "más de 5 min" in caplog.text


def test_sin_ninguna_foto_buena_el_healthcheck_tambien_avisa(
    crear: Callable[..., directo.Ingesta],
    con_confirmada: Conexion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def tomar(*_: object, **__: object) -> int:
        raise RuntimeError("corte")

    ahora = [0.0]
    ingesta = crear([[], []], NodoFalso(), lambda: ahora[0])
    monkeypatch.setattr("vigia.indexer.fotografiar.tomar", tomar)
    ingesta.vuelta()
    con_confirmada.execute(
        "UPDATE progress SET updated_at = now() - interval '3 hours' WHERE process = %s",
        (progreso.FOTOS,),
    )
    ahora[0] += directo.REINTENTO_FOTO
    ingesta.vuelta()  # otro intento fallido: no renueva el plazo
    parados = {e.proceso for e in progreso.estados(con_confirmada) if e.parado}
    assert parados == {progreso.FOTOS}


def test_una_llamada_que_acaba_pasado_el_plazo_no_tira_la_foto(
    crear: Callable[..., directo.Ingesta],
    con_confirmada: Conexion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ahora = [0.0]

    def nodo_lento(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        ahora[0] += 100
        return [{"result": "0x"}]

    def tomar(con: Conexion, llamar: LlamarLote, *_: object, **__: object) -> int:
        for _vez in range(4):  # la última empieza a los 300 s y acaba a los 400
            llamar([("eth_call", [])])
        return 0

    nodo = NodoFalso()
    ingesta = crear([[], []], nodo, lambda: ahora[0], con_contratos_lentos(nodo, nodo_lento))
    monkeypatch.setattr("vigia.indexer.fotografiar.tomar", tomar)
    ingesta.vuelta()
    assert progreso.leer(con_confirmada, progreso.FOTOS) == 1


def test_cada_lectura_pide_un_nodo_nuevo(
    crear: Callable[..., directo.Ingesta], fotos_hechas: list[float]
) -> None:
    """Así, tras un fallo del principal, la siguiente vuelve a probarlo."""
    nodo, ahora, pedidos = NodoFalso(), [0.0], []

    def fabrica() -> LlamarLote:
        pedidos.append(ahora[0])
        return nodo

    ingesta = crear([[], [], []], nodo, lambda: ahora[0], fabrica)
    ingesta.vuelta()
    # bloque definitivo, reglas, bloque de la hora, revisión de mercados y foto
    assert pedidos == [0] * 5
    nodo.definitivo, nodo.ts = 2, DIA + HORA
    ahora[0] += directo.CADA_DEFINITIVO
    ingesta.vuelta()
    assert pedidos == [0] * 5 + [directo.CADA_DEFINITIVO] * 3  # definitivo, bloque y foto


def test_la_ingesta_usa_defillama_con_sus_reintentos() -> None:
    """La revisión de mercados hace 40 peticiones seguidas: con menos reintentos, un «demasiadas
    peticiones» la tumbaría. Lo que tarda lo limita el plazo, no los reintentos."""
    nodo = NodoFalso()
    ingesta = directo.Ingesta("", getlogs.NodosDeEventos([nodo]), lambda: nodo)
    assert ingesta.defillama.reintentos == 5


# ----------------------------------------------------------------------- tras un parón del equipo


def saldos_en(con: Conexion) -> tuple[int, int]:
    estados = (morpho_posiciones.ESTADO, aave_posiciones.ESTADO)
    morpho, aave = (progreso.leer(con, estado) for estado in estados)
    return morpho, aave


@pytest.fixture
def parado_tres_horas(
    crear: Callable[..., directo.Ingesta],
    fotos_hechas: list[float],
    con_confirmada: Conexion,
) -> tuple[NodoFalso, list[list[int]]]:
    """Una foto a las 00 y después el equipo apagado hasta las 03: faltan la 01, la 02 y la 03.

    Las horas empiezan en los bloques 3, 5 y 7.
    """
    nodo = NodoFalso()
    cadena: list[list[int]] = [[] for _ in range(10)]
    crear(cadena, nodo, lambda: 0.0).vuelta()
    assert saldos_en(con_confirmada) == (1, 1)
    nodo.marcas |= {3: DIA + HORA + 1, 5: DIA + 2 * HORA + 2, 7: DIA + 3 * HORA + 3}
    nodo.marcas[9] = DIA + 3 * HORA + 500
    nodo.definitivo = 9
    fotos_hechas.clear()
    return nodo, cadena


def test_tras_un_paron_se_recupera_la_foto_de_cada_hora_en_su_primer_bloque(
    crear: Callable[..., directo.Ingesta],
    parado_tres_horas: tuple[NodoFalso, list[list[int]]],
    con_confirmada: Conexion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Y los mercados se revisan al acabar: antes, las horas pasadas saldrían filtradas con lo que
    se sabe hoy, justo las previas a las liquidaciones."""
    nodo, cadena = parado_tres_horas
    revisiones: list[int] = []

    def revisar(con: Conexion, *_: object) -> list[object]:
        revisiones.append(progreso.leer(con, morpho_posiciones.ESTADO))
        return []

    monkeypatch.setattr("vigia.indexer.fiabilidad.revisar", revisar)
    ingesta = crear(cadena, nodo, lambda: 0.0)  # al encender arranca de nuevo

    assert ingesta.vuelta() is True
    assert (saldos_en(con_confirmada), revisiones) == ((3, 3), [])
    assert ingesta.vuelta() is True
    assert (saldos_en(con_confirmada), revisiones) == ((5, 5), [])
    assert ingesta.vuelta() is False  # la de las 03 ya es la de la hora actual
    assert (saldos_en(con_confirmada), revisiones) == ((7, 7), [7])
    assert ingesta.vuelta() is False
    assert saldos_en(con_confirmada) == (9, 9)  # sin fotos pendientes, hasta los eventos
    momentos = con_confirmada.execute("SELECT DISTINCT ts FROM positions_snapshot ORDER BY ts")
    assert [int(t.timestamp()) - DIA for (t,) in momentos] == [
        0,
        HORA + 1,
        2 * HORA + 2,
        3 * HORA + 3,
    ]


def test_si_una_foto_atrasada_falla_los_saldos_la_esperan_y_el_bucle_descansa(
    crear: Callable[..., directo.Ingesta],
    parado_tres_horas: tuple[NodoFalso, list[list[int]]],
    con_confirmada: Conexion,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    nodo, cadena = parado_tres_horas
    ahora = [0.0]

    def tomar(*_: object, **__: object) -> int:
        raise RuntimeError("corte")

    monkeypatch.setattr("vigia.indexer.fotografiar.tomar", tomar)
    ingesta = crear(cadena, nodo, lambda: ahora[0])
    for _ in range(360):  # seis horas fallando
        assert ingesta.vuelta() is False
        assert saldos_en(con_confirmada) == (3, 3)
        ahora[0] += 60
    niveles = [r.levelname for r in caplog.records if "la foto" in r.getMessage()]
    assert niveles[: directo.FALLOS_GRAVES - 1] == ["WARNING"] * (directo.FALLOS_GRAVES - 1)
    assert set(niveles[directo.FALLOS_GRAVES - 1 :]) == {"ERROR"}


def test_si_no_se_sabe_el_bloque_de_la_hora_los_saldos_no_se_mueven(
    crear: Callable[..., directo.Ingesta],
    parado_tres_horas: tuple[NodoFalso, list[list[int]]],
    con_confirmada: Conexion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sumados más allá, ya no se podría hacer la foto de esa hora. Los eventos sí entran."""
    nodo, cadena = parado_tres_horas
    ahora = [0.0]
    buscar = bloques.primer_bloque_desde

    def falla(*_: object) -> int:
        raise RuntimeError("el nodo no contesta")

    monkeypatch.setattr(bloques, "primer_bloque_desde", falla)
    ingesta = crear(cadena, nodo, lambda: ahora[0])
    for _ in range(3):
        assert ingesta.vuelta() is False
        assert saldos_en(con_confirmada) == (1, 1)
        ahora[0] += 60
    assert progreso.leer(con_confirmada, "eventos.morpho") == 9
    monkeypatch.setattr(bloques, "primer_bloque_desde", buscar)
    ahora[0] += directo.REINTENTO_FOTO
    assert ingesta.vuelta() is True
    assert saldos_en(con_confirmada) == (3, 3)


def test_si_los_saldos_ya_han_pasado_una_hora_se_sigue_por_donde_estan(
    crear: Callable[..., directo.Ingesta],
    parado_tres_horas: tuple[NodoFalso, list[list[int]]],
    con_confirmada: Conexion,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Sin volver una y otra vez sobre la hora que ya no se puede hacer."""
    nodo, cadena = parado_tres_horas
    morpho_posiciones.avanzar(con_confirmada, 5)  # sumados a mano hasta las 02
    ingesta = crear(cadena, nodo, lambda: 0.0)
    assert ingesta.vuelta() is True
    assert saldos_en(con_confirmada) == (5, 5)
    assert "sin hacer: 1, desde la de las 04-10 01:00" in caplog.text
    assert ingesta.vuelta() is False
    assert saldos_en(con_confirmada) == (7, 7)


def test_al_despertar_de_una_suspension_se_pregunta_el_bloque_definitivo(
    crear: Callable[..., directo.Ingesta],
) -> None:
    """En suspensión el reloj monótono no corre, así que se mira también el de la pared."""
    nodo, pared = NodoFalso(), [1_000.0]
    ingesta = crear([[]] * 8, nodo, lambda: 0.0, pared=lambda: pared[0])
    ingesta.vuelta()
    nodo.definitivo = 7
    ingesta.vuelta()
    assert ingesta.definitivo == 1
    pared[0] += 12 * HORA
    ingesta.vuelta()
    assert ingesta.definitivo == 7


def test_un_bloque_definitivo_atrasado_no_se_salta_la_hora_que_espera(
    crear: Callable[..., directo.Ingesta],
    parado_tres_horas: tuple[NodoFalso, list[list[int]]],
    con_confirmada: Conexion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    nodo, cadena = parado_tres_horas
    ahora = [0.0]

    def tomar(*_: object, **__: object) -> int:
        raise RuntimeError("corte")

    monkeypatch.setattr("vigia.indexer.fotografiar.tomar", tomar)
    ingesta = crear(cadena, nodo, lambda: ahora[0])
    ingesta.vuelta()
    assert saldos_en(con_confirmada) == (3, 3)
    nodo.definitivo = 1  # contesta un nodo muy por detrás, de antes de la última foto
    ahora[0] += directo.CADA_DEFINITIVO
    ingesta.vuelta()
    assert (ingesta.definitivo, saldos_en(con_confirmada)) == (1, (3, 3))


@pytest.mark.parametrize(
    ("definitivo_al_minuto", "ahora_al_minuto", "vieja"),
    [(0, 18, False), (50, 70, True), (0, 180, False)],
)
def test_al_encender_la_foto_de_la_hora_en_curso_no_da_la_ingesta_por_parada(
    crear: Callable[..., directo.Ingesta],
    monkeypatch: pytest.MonkeyPatch,
    definitivo_al_minuto: int,
    ahora_al_minuto: int,
    vieja: bool,
) -> None:
    """Con más de una hora encima, ``tomar`` apuntaría un error. Al encender no lo es; con el
    bloque definitivo igual de atrasado (el tercer caso), sí."""
    nodo = NodoFalso()
    nodo.definitivo, nodo.marcas[2] = 2, DIA + definitivo_al_minuto * 60
    avisadas: list[object] = []

    def tomar(*_: object, atrasada: bool, **__: object) -> int:
        avisadas.append(atrasada)
        return 0

    ahora = DIA + ahora_al_minuto * 60
    ingesta = crear([[], [], []], nodo, lambda: 0.0, pared=lambda: ahora)
    monkeypatch.setattr("vigia.indexer.fotografiar.tomar", tomar)
    ingesta.vuelta()
    assert avisadas == [vieja]


def test_tras_una_suspension_los_mercados_se_revisan_al_acabar_de_recuperar(
    crear: Callable[..., directo.Ingesta],
    con_confirmada: Conexion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sin reiniciar la ingesta. En suspensión el reloj monótono no corre: si la revisión solo
    mirara ese, con el portátil despierto unas horas al día se haría cada varios días."""
    revisiones: list[int] = []

    def revisar(con: Conexion, *_: object) -> list[object]:
        revisiones.append(progreso.leer(con, morpho_posiciones.ESTADO))
        return []

    monkeypatch.setattr("vigia.indexer.fiabilidad.revisar", revisar)
    nodo, pared = NodoFalso(), [float(DIA)]
    cadena: list[list[int]] = [[] for _ in range(10)]
    ingesta = crear(cadena, nodo, lambda: 0.0, pared=lambda: pared[0])
    ingesta.vuelta()
    nodo.marcas |= {3: DIA + HORA + 1, 5: DIA + 2 * HORA + 2, 7: DIA + 3 * HORA + 3}
    nodo.definitivo, nodo.caido = 9, True
    pared[0] += directo.CADA_REVISION
    ingesta.vuelta()  # al despertar, sin bloque definitivo nuevo no se sabe qué falta
    assert revisiones == [1]
    nodo.caido = False
    pared[0] += directo.CADA_DEFINITIVO
    assert [ingesta.vuelta() for _ in range(3)] == [True, True, False]
    assert revisiones == [1, 7]


def test_sin_ningun_saldo_sumado_no_se_revisan_los_mercados(
    crear: Callable[..., directo.Ingesta],
    con_confirmada: Conexion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Saldrían todos «de fiar», también los que están en quiebra, y así un día entero."""
    revisiones: list[int] = []

    def revisar(*_: object) -> list[object]:
        revisiones.append(1)
        return []

    def falla(*_: object) -> int:
        raise RuntimeError("demasiadas peticiones")

    monkeypatch.setattr("vigia.indexer.fiabilidad.revisar", revisar)
    monkeypatch.setattr(bloques, "primer_bloque_desde", falla)
    crear([[], []], NodoFalso(), lambda: 0.0).vuelta()
    assert saldos_en(con_confirmada) == (progreso.SIN_EMPEZAR, progreso.SIN_EMPEZAR)
    assert revisiones == []
