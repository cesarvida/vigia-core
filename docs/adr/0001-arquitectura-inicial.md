# ADR-001 · Arquitectura inicial de vigia-core

- **Estado:** aceptado
- **Fecha:** 2026-12-02
- **Alcance:** fases 0–2 (datos on-chain y motor de riesgo determinista)
- **Cambios:** el [ADR-002](0002-ingesta-y-esquema.md) modifica los puntos 3 y 6

## Contexto

Vigía mide el riesgo de liquidación de préstamos en **Morpho Blue** y **Aave V3** sobre **Base** (L2 de Ethereum, bloques de 0,2 s). Los dos protocolos liquidan de forma distinta:

| | Morpho Blue | Aave V3 |
|---|---|---|
| Estructura | Mercados aislados: un colateral y un token prestado por mercado | Pool común: todo el colateral del usuario respalda toda su deuda |
| Factor de salud | `colateral × precio × LLTV / deuda` | `Σ colateralᵢ × umbralᵢ / deuda total` (en USD) |
| Cuánto se liquida | Hasta el 100 % | 50 % si HF > 0,95 y el colateral y la deuda de esa reserva valen ≥ 2.000 $ cada uno; si no, 100 % |
| Premio del liquidador | `LIF = min(1,15; 1/(0,3·LLTV + 0,7))` | Bonus por activo de colateral, parte para el protocolo |
| Deuda incobrable | Se reconoce en la liquidación (`badDebtAssets`) y la absorben los prestamistas del mercado | Desde la v3.3, si el usuario se queda sin colateral, la deuda restante se quema y pasa a un déficit de la reserva (no va en `LiquidationCall`) |
| Parámetros | Fijos desde la creación del mercado | Los cambia la gobernanza; en e-Mode se usan los umbrales de la categoría |
| Precio | Oráculo propio de cada mercado | `AaveOracle` (Chainlink), en USD |
| Deuda | Participaciones (*shares*) que se revalorizan con el interés | Saldos escalados × índice de la reserva |

El proyecto lo desarrolla una persona con tiempo parcial y presupuesto casi nulo, así que la arquitectura tiene que ser sencilla de operar y barata.

## Decisión

1. **Solo lectura.** Vigía nunca firma transacciones ni guarda claves privadas. Las únicas credenciales son claves de API de lectura, en `.env`.
2. **Python 3.12 con uv**, paquete `vigia` en `src/` con los módulos `indexer`, `risk`, `api`, `mcp` y `alerts`. Calidad: ruff, mypy estricto, pytest y pre-commit, con CI en GitHub Actions.
3. **Dos fuentes de datos con papeles distintos:**
   - **Envio HyperSync** para el histórico de eventos (millones de logs en minutos, sin límite de rango).
   - **RPC de Alchemy** para tiempo real y para leer estado (posiciones, precios, parámetros) agrupando llamadas con Multicall3. `base-rpc.publicnode.com` hace de respaldo.
4. **PostgreSQL 16 + TimescaleDB** como almacén único, con Docker Compose. Los eventos on-chain se guardan tal cual en `events_raw` (inmutables). Posiciones, fotos del HF, precios y predicciones son derivados que se pueden recalcular.
5. **Idempotencia.** Cada evento se identifica por `(tx_hash, log_index)`, de modo que repetir una descarga no duplica datos. La columna `finalized` permite rehacer los bloques recientes si hay una reorganización de la cadena.
6. **Un adaptador por protocolo** detrás de una interfaz común (`positions()`, `health()`, `liquidations()`). Morpho y Aave se implementan por separado, y Aave V4 u otras redes se añaden sin tocar el motor de riesgo.
7. **Aritmética entera con el mismo redondeo que el contrato.** El factor de salud y los importes se calculan con enteros (WAD = 10¹⁸; precios de oráculo de Morpho escalados a 10³⁶; moneda base de Aave con 8 decimales). Los decimales de coma flotante se usan solo en analítica y modelos, nunca para decidir si una posición es liquidable.
8. **Parámetros de riesgo leídos de la cadena** (LLTV, umbrales, bonus, oráculos, categoría e-Mode del usuario en Aave) y guardados con su bloque. No se escriben fijos en el código.
9. **El precio para decidir si una posición es liquidable es el del oráculo del protocolo**, no el de mercado. Los precios de mercado (DEX, agregadores) se usan para volatilidad y escenarios de estrés.
10. **La deuda incluye el interés acumulado hasta el bloque del cálculo.** En Morpho se convierten las participaciones a activos aplicando el interés desde la última actualización del mercado; en Aave se multiplica el saldo escalado por el índice vigente. Sin esto, la deuda sale menor y el HF, mayor de lo real.
11. **Distancia a la liquidación según el protocolo.** En Morpho, fórmula cerrada: `1 − 1/HF` de caída del precio del colateral medido en el token prestado, sin contar el interés futuro. En Aave, escenarios de estrés por activo, porque con varios colaterales no existe un único porcentaje.

## Alternativas descartadas

| Alternativa | Por qué no |
|---|---|
| `eth_getLogs` por rangos para el histórico | Lento, con límites de rango y mucho más consumo de unidades de cómputo |
| Indexador alojado en Envio (HyperIndex) | Queremos el indexador en Python dentro del repo, auditable y sin depender de su alojamiento |
| ClickHouse | Más potente para analítica, pero más difícil de operar para una sola persona |
| Calcular el HF con `float` | Un HF de 1,0001 podría salir «sano» cuando el contrato ya lo considera liquidable |
| Calcular el HF con precios de mercado | El contrato liquida con su oráculo; si el oráculo va retrasado o tiene otra fuente, el HF no coincidiría |
| Un modelo de datos común que trate Aave como mercados aislados | Rompe la lógica de cartera cruzada y el close factor de Aave |

## Consecuencias

- **A favor:** una sola máquina y un solo comando (`docker compose up`); datos brutos que permiten rehacer cualquier cálculo; añadir protocolos no obliga a reescribir el motor de riesgo; los cálculos coinciden con los del contrato.
- **En contra:** dependemos de los planes gratuitos de Envio y Alchemy y de sus límites; hay que mantener dos adaptadores con lógicas distintas; el estrés de Aave cuesta más cálculo que la fórmula de Morpho.
- **Se revisará** al cerrar la fase 1 (consumo real de CU, tamaño de la base de datos) o si cambia algún protocolo (por ejemplo, migración a Aave V4).
