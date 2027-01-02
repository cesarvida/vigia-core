# Vigía · vigia-core

[![CI](https://github.com/cesarvida/vigia-core/actions/workflows/ci.yml/badge.svg)](https://github.com/cesarvida/vigia-core/actions/workflows/ci.yml)
[![Licencia: MIT](https://img.shields.io/badge/licencia-MIT-blue.svg)](LICENSE)

**Vigía mide, predice y explica el riesgo de liquidación de cada préstamo en los protocolos de crédito on-chain**, para que quien presta o pide prestado actúe antes de perder dinero.

Este repositorio es el núcleo abierto: el indexador de eventos y el motor de riesgo determinista. Empieza por **Morpho Blue** y **Aave V3** en la red **Base**.

> Estado: en construcción (fase 1, datos on-chain). Ya funcionan el histórico y la ingesta en directo de Morpho Blue y Aave V3 en Base, y la reconstrucción de las posiciones de Morpho y de Aave (con sus garantías y su e-Mode), que coinciden con los contratos en todos los mercados y activos, y el factor de salud de cada posición, igual a la unidad que el de la cadena. La ingesta en directo hace además una foto del HF cada hora. También están el precio cada 5 minutos y la volatilidad de las 17 garantías que más deuda han respaldado desde enero de 2025. Y el motor de riesgo calcula ya lo lejos que está una posición de liquidarse y la probabilidad de referencia de que llegue en unas horas, y prueba la cartera entera ante caídas de precios: cuánta deuda se podría liquidar y cuánta se perdería, también si no hay quien compre la garantía. Falta todo lo que viene después.

## Alcance

Qué hará `vigia-core`:

- **Indexador**: leer todos los eventos de Morpho Blue y Aave V3 en Base, reconstruir las posiciones y guardar fotos periódicas de su factor de salud (HF).
- **Motor de riesgo**: HF, distancia a la liquidación, probabilidad de referencia (primer paso de un movimiento browniano geométrico), estrés de −5 % a −40 %, deuda en riesgo y deuda incobrable esperada.
- **API y servidor MCP**: consultar esas métricas desde otras aplicaciones y desde agentes de IA.
- **Alertas**: avisos por Telegram, email o webhook cuando una posición o un mercado cruza un umbral.

Qué **no** es Vigía:

- No es un bot liquidador ni participa en subastas de MEV.
- No custodia fondos, no firma transacciones y no guarda claves privadas: **solo lee la blockchain**.
- No da recomendaciones personalizadas de inversión; da información y herramientas.

## Hoja de ruta

| Fase | Resultado |
|---|---|
| 0 · Cimientos | Repositorio con CI y base de datos; cifras del análisis inicial reproducidas |
| 1 · Datos on-chain | Indexador de Morpho Blue y Aave V3 en Base y fotos del HF de las posiciones (cada hora, las de 100 $ o más) |
| 2 · Motor de riesgo | Motor de estrés y deuda en riesgo; radar público con el estado de los mercados de Base |
| 3 · Machine learning | Probabilidad calibrada de liquidación a 24 y 72 h que mejora la referencia analítica |
| 4 · Agente, MCP, alertas y API | Alertas, servidor MCP y API |
| 5 · Lanzamiento | Primeros usuarios |
| 6 · Escala | Más redes (Ethereum) y protocolos |

## Arranque rápido

Requisitos: [uv](https://docs.astral.sh/uv/), Python 3.12 (uv lo instala) y Docker.

```bash
uv sync                            # entorno y dependencias
uv run pytest -q                   # tests que no necesitan base de datos

cp .env.example .env               # y cambia la contraseña de la base de datos
docker compose up -d --wait        # PostgreSQL 16 + TimescaleDB
uv run --env-file .env python scripts/migrar.py   # crea el esquema o lo pone al día
uv run --env-file .env pytest -q   # todos los tests (usan otra base de datos, aparte)
```

Calidad del código (también en CI y en pre-commit):

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run pre-commit install          # una vez, para revisar antes de cada commit
```

## Cargar los datos

Necesitas unos 40 GB de disco y, en `.env`, una clave gratuita de [Alchemy](https://www.alchemy.com/). Para descargar el histórico hace falta además un token de [Envio HyperSync](https://docs.envio.dev/docs/HyperSync/overview) (los gratuitos duran 14 días). La ingesta en directo no lo usa: pide los eventos nuevos con `eth_getLogs` a nodos públicos sin clave ([ADR-003](docs/adr/0003-eventos-con-eth-getlogs.md)). Todos los pasos se pueden cortar: al repetirlos siguen donde iban.

| Paso | Comando (`uv run --env-file .env python …`) | Tarda |
|---|---|---|
| 1. Probar las claves y los nodos | `scripts/comprobar_claves.py` | segundos |
| 2. Descargar el histórico a Parquet (67 millones de eventos, 2,5 GB) | `scripts/descargar_eventos.py morpho` y `… aave` | 3 h y 5 h |
| 3. Pasarlo a PostgreSQL (29 GB) | `scripts/cargar_eventos.py morpho` y `… aave` | 1 h |
| 4. Seguir en directo | `scripts/ingesta.py` | no termina nunca |

El paso 4 también funciona como servicio, junto con un informe de calidad de cada día y una copia de seguridad diaria:

```bash
docker compose --profile directo up -d --build
docker compose --profile directo ps     # ¿sale «healthy»?
docker logs -f vigia-ingesta            # qué está haciendo (y vigia-calidad, los informes)
```

`--build` vuelve a crear los servicios cuyo código haya cambiado. Para actualizar solo los informes, sin tocar la ingesta: `docker compose --profile directo up -d --build calidad`. Los avisos van aparte, con [su propia orden](#avisos-al-operador).

El equipo no tiene que estar siempre encendido: al volver, la ingesta descarga los eventos que faltan y hace, por orden, la foto de cada hora perdida (unos 10 minutos por día parado). Para las horas pasadas el nodo tiene que guardar el estado antiguo, como el de Alchemy ([ADR-004](docs/adr/0004-recuperar-las-fotos-perdidas.md)). Docker tiene que estar en marcha; `scripts/estado.py` dice por dónde va. Los informes de calidad que falten se hacen después, también por orden ([ADR-005](docs/adr/0005-informes-de-calidad-diarios.md)).

Con los datos dentro:

| Para qué | Comando |
|---|---|
| Saber hasta dónde llegan los datos | `scripts/estado.py` |
| Comprobar que en un tramo de horas no falta ninguna foto ni ningún evento | `scripts/comprobar_ingesta.py --desde 2026-12-26T00:00Z` |
| Informes de calidad guardados: qué días cuadran y cuáles no | `scripts/informe_calidad.py` |
| El de un día: nuestros eventos explican, a la unidad, lo que cambió en los contratos y son los mismos que dan otros nodos; no falta ninguna foto, sus cifras son posibles y su deuda y su HF son los de los contratos. Avisa de los oráculos parados lejos del mercado | `scripts/informe_calidad.py 2026-12-26` (con `--repetir`, lo hace otra vez) |
| Posiciones de Morpho en un bloque, comparadas con el contrato | `scripts/posiciones_morpho.py [bloque]` |
| Posiciones de Aave en un bloque (saldos, garantías y e-Mode), comparadas con el contrato | `scripts/posiciones_aave.py [bloque]` |
| Examen del factor de salud: 200 posiciones al azar, Vigía frente a la cadena | `scripts/examen_hf.py [bloque]` |
| Cuántas posiciones con deuda hay, por tamaño y por factor de salud | `scripts/contar_posiciones.py` |
| Qué mercados de Morpho son de fiar y cuánto deben | `scripts/revisar_mercados.py` |
| Los 10 colaterales con más deuda de cada trimestre desde enero de 2025, incluidos los que ya no se usan (unos 10 minutos) | `scripts/colaterales.py` |
| Velas de 5 minutos de Coinbase y Binance desde enero de 2025, sin cuenta (unos 10 minutos la primera vez; después sigue por donde iba) | `scripts/velas.py` |
| Tipo de cambio, hora a hora, de las garantías que no cotizan en esas bolsas (wstETH, LBTC…) y qué precio en dólares sale. Sin cuenta; necesita los eventos de Aave (una media hora la primera vez; después sigue por donde iba) | `scripts/tasas.py` |
| Cuánto se mueve cada garantía: la volatilidad de ahora, la habitual y la máxima desde enero de 2025 | `scripts/volatilidad.py` |
| Prueba de estrés: cuánta deuda se podría liquidar y cuánta se perdería si caen los precios, en los 20 mercados de Morpho con más deuda y en Aave, con cinco escenarios y la liquidez de los DEX (menos de un minuto) | `scripts/estres.py` |
| Reglas de riesgo de Aave | `scripts/reservas_aave.py` |
| Avisos por Telegram si algo se para y cuando se arregla, y un resumen al día (no termina nunca) | `scripts/avisos.py` |
| Usuarios de la base de datos que solo pueden leer | `scripts/usuarios.py` |

### Avisos al operador

`scripts/avisos.py` escribe por Telegram si se para la ingesta, faltan fotos, informes o la copia del día, la copia no sale del ordenador, o no contesta la base de datos. Apagar o suspender el equipo no es una avería: solo cuenta el tiempo que está despierto y, para lo que necesita Internet, con conexión ([ADR-006](docs/adr/0006-avisos-al-operador.md)). Para ponerlo en marcha:

1. Crea un bot con [@BotFather](https://t.me/BotFather), pon su clave en `TELEGRAM_BOT_TOKEN` (`.env`) y escríbele cualquier cosa.
2. Inventa una contraseña y ponla en `AVISOS_DB_PASSWORD`: es la del usuario con el que leerá la base de datos, que no puede cambiar nada.
3. Desde la raíz del repositorio, pregunta el número de tu conversación con el bot y copia en `.env` la línea que salga (`TELEGRAM_CHAT_ID=…`):

```bash
uv run --env-file .env python scripts/avisos.py --chats
```

4. Con las tres variables puestas:

```bash
uv run --env-file .env python scripts/avisos.py --probar   # envía un mensaje de prueba
uv run --env-file .env python scripts/usuarios.py          # crea el usuario que solo lee
docker compose --profile avisos up -d --build avisos       # el servicio, que no termina nunca
docker logs vigia-avisos                                   # si algo falla, aquí dice por qué
```

Para actualizar el servicio, repite la orden de `docker compose`: `--profile directo` no lo toca.

### Panel de salud

Un panel de [Grafana](https://grafana.com/oss/grafana/) enseña de un vistazo cuánto hace del último evento y de la última foto, si queda alguna por recuperar, por dónde va cada proceso y los informes de calidad. Lee con el mismo usuario que los avisos (pasos 2 y 4 de arriba):

```bash
docker compose --profile panel up -d grafana
```

Se abre en <http://127.0.0.1:3000>, solo desde este ordenador, sin contraseña y sin poder escribir datos. El panel está en `grafana/paneles/salud.json`; si lo cambias, `docker restart vigia-grafana`. Las copias no salen aquí, porque no están en la base de datos: su estado va en el resumen diario de los avisos.

### Copias de seguridad

El servicio `copias` guarda una al día en `data/copias` y conserva las 14 últimas. No incluye los eventos ni los precios, que se pueden volver a descargar. Para recuperar una, siempre en una base de datos nueva:

```bash
docker compose --profile directo exec copias sh /db/restaurar.sh vigia_2026-12-09.dump vigia_nueva
```

Después hay que poner el nombre nuevo en `.env` (`POSTGRES_DB` y `DATABASE_URL`) y repetir los pasos 3 y 4 de [Cargar los datos](#cargar-los-datos). Los precios se recuperan con `scripts/velas.py` y, cuando ya estén los eventos, con `scripts/tasas.py`. Si usas los avisos, repite también `scripts/usuarios.py` y `docker compose --profile avisos up -d avisos`: hasta entonces miran la base de datos antigua. Igual con el panel: `docker compose --profile panel up -d grafana`.

Una copia en el mismo disco no protege si se rompe el disco. El servicio `nube` sube cada copia, cifrada, a otro sitio, y solo envía lo nuevo ([ADR-007](docs/adr/0007-copias-cifradas-fuera.md)). Con [Backblaze B2](https://www.backblaze.com/cloud-storage) (10 GB gratis):

1. Crea un *bucket* privado con «Keep only the last version of the file», y una clave (*application key*) de lectura y escritura solo para él.
2. En `.env`, rellena `B2_KEY_ID`, `B2_APP_KEY`, `RESTIC_REPOSITORY` y `RESTIC_PASSWORD`, cada una en una sola línea y sin espacios. **Guarda la contraseña también fuera del equipo: sin ella no se puede abrir ninguna copia.**
3. Ponlo en marcha y mira que salga «Subida vigia_….dump»:

```bash
docker compose --profile nube up -d nube
docker logs -f vigia-nube
```

Si usas los avisos, vuelve a crearlos para que vigilen también esto: `docker compose --profile avisos up -d --build avisos`.

Para recuperarla en un equipo nuevo, copia `.env.example` a `.env`, pon una contraseña para la base de datos y las cuatro variables del almacén. **Hazlo antes de arrancar los servicios `directo` y `nube`**: si no, harían y subirían una copia de la base de datos vacía. En Windows, con Git Bash:

```bash
bash scripts/recuperar_copia.sh vigia_nueva             # la última
bash scripts/recuperar_copia.sh vigia_nueva 455dc933    # otra, de las que salen con la orden de abajo
docker compose --profile nube run --rm --entrypoint restic nube snapshots --no-lock
```

## Estructura

```
src/vigia/
├── indexer/       eventos, mercados y posiciones de cada protocolo
│   ├── masiva.py      descarga del histórico
│   ├── directo.py     ingesta en directo
│   ├── getlogs.py     eventos nuevos, con eth_getLogs
│   └── …
├── risk/          factor de salud, fotos, volatilidad, probabilidad de liquidación y estrés
├── calidad/       controles de los datos, con un informe por día
├── rpc.py         lectura de la blockchain (con multicall.py)
├── colaterales.py  las garantías con más deuda de cada trimestre
├── precios.py     precios en dólares, de hoy o de otra fecha (DefiLlama)
├── velas.py       precios de 5 minutos de Coinbase y Binance
├── tasas.py       tipos de cambio que publican los contratos
├── cotizaciones.py  precio en dólares de cada garantía, cada 5 minutos
├── cartera.py     todas las posiciones con deuda, para la prueba de estrés
├── escenarios.py  cuánto cae cada activo en cada escenario
├── liquidez.py    cuánta garantía compran los DEX sin hundir el precio
├── vigilante.py   qué se vigila y cuándo se avisa al operador
├── alerts/        envío de mensajes (Telegram)
└── migraciones.py puesta al día del esquema
scripts/           programas que se ejecutan a mano o como servicio
db/
├── migrations/    cambios del esquema, por orden: cada uno se aplica una vez
├── views/         vistas que traducen los eventos
└── copias/        copias de seguridad
grafana/           panel de salud: de dónde lee y qué enseña
docs/adr/          decisiones de arquitectura y sus motivos
tests/
```

Las carpetas `api` y `mcp` de `src/vigia` todavía están vacías.

## Licencia

[MIT](LICENSE).
