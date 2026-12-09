# Vigía · vigia-core

[![CI](https://github.com/cesarvida/vigia-core/actions/workflows/ci.yml/badge.svg)](https://github.com/cesarvida/vigia-core/actions/workflows/ci.yml)
[![Licencia: MIT](https://img.shields.io/badge/licencia-MIT-blue.svg)](LICENSE)

**Vigía mide, predice y explica el riesgo de liquidación de cada préstamo en los protocolos de crédito on-chain**, para que quien presta o pide prestado actúe antes de perder dinero.

Este repositorio es el núcleo abierto: el indexador de eventos y el motor de riesgo determinista. Empieza por **Morpho Blue** y **Aave V3** en la red **Base**.

> Estado: en construcción (fase 1, datos on-chain). El indexador ya descarga, guarda y traduce el histórico de Morpho Blue y Aave V3 en Base. Todavía no hay nada que usar en producción.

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
| 1 · Datos on-chain | Indexador de Morpho Blue y Aave V3 en Base y fotos horarias del HF de todas las posiciones |
| 2 · Motor de riesgo | Motor de estrés y deuda en riesgo; radar público con el estado de los mercados de Base |
| 3 · Machine learning | Probabilidad calibrada de liquidación a 24 y 72 h que mejora la referencia analítica |
| 4 · Agente, MCP, alertas y API | Alertas, servidor MCP y API |
| 5 · Lanzamiento | Primeros usuarios |
| 6 · Escala | Más redes (Ethereum) y protocolos |

## Arranque rápido

Requisitos: [uv](https://docs.astral.sh/uv/), Python 3.12 (uv lo instala) y Docker.

```bash
uv sync                       # entorno y dependencias
cp .env.example .env          # y cambia la contraseña de la base de datos
docker compose up -d --wait   # PostgreSQL 16 + TimescaleDB
uv run --env-file .env python scripts/migrar.py   # crea el esquema o lo pone al día
uv run pytest -q              # tests
uv run --env-file .env pytest -q   # también los que usan la base de datos (crean otra aparte)
```

Calidad del código (también en CI y en pre-commit):

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run pre-commit install     # una vez, para revisar antes de cada commit
```

## Estructura

```
src/vigia/
├── indexer/   lectura de eventos (histórico y tiempo real)
├── risk/      factor de salud, distancia, probabilidad y estrés
├── api/       API HTTP
├── mcp/       servidor MCP
└── alerts/    alertas
db/
├── migrations/ cambios del esquema, por orden: cada uno se aplica una vez
└── views/      vistas que traducen los eventos
tests/
```

## Licencia

[MIT](LICENSE).
