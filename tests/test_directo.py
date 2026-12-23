"""Tests de la ingesta en directo, con una cadena inventada que a veces se reorganiza."""

from collections.abc import Callable, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from vigia import progreso
from vigia.bd import Conexion
from vigia.indexer import carga, directo, getlogs, masiva
from vigia.rpc import Llamada, Respuesta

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


class NodoFalso:
    """Solo sabe cuál es el último bloque definitivo."""

    def __init__(self) -> None:
        self.definitivo = 1
        self.caido = False

    def __call__(self, llamadas: Sequence[Llamada]) -> list[Respuesta]:
        assert [m for m, _ in llamadas] == ["eth_getBlockByNumber"]
        if self.caido:
            raise RuntimeError("Ningún nodo respondió")
        return [{"result": {"number": hex(self.definitivo), "timestamp": "0x1"}}]


@pytest.fixture
def crear(
    con_confirmada: Conexion, url_bd: str, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., directo.Ingesta]:
    protocolo = SimpleNamespace(filtro=lambda _: FILTRO)
    monkeypatch.setattr(directo, "PROTOCOLOS", {"morpho": protocolo, "aave": protocolo})
    for funcion in ("leer_reservas", "leer_emodes", "guardar"):
        monkeypatch.setattr(f"vigia.indexer.aave_reservas.{funcion}", lambda *_: 0)
    monkeypatch.setattr("vigia.indexer.fiabilidad.revisar", lambda *_: [])
    empezar(con_confirmada)

    def nueva(cadena: Cadena, nodo: NodoFalso, reloj: Callable[[], float]) -> directo.Ingesta:
        eventos = getlogs.NodosDeEventos([CadenaFalsa(cadena)])
        return directo.Ingesta(url_bd, eventos, nodo, reloj)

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
