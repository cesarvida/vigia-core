---
name: verify
description: "Comprobaciones antes de cada commit de código de Vigía: ruff, mypy, los tests de lo que cambia y, si toca riesgo, ingesta, base de datos o modelos, el agente revisor-vigia. La suite completa, antes de subir."
---
# Comprobar antes del commit

Claude Code ejecuta esta skill sola antes de cada commit de código. Si solo cambian documentos o tests, no salta.

1. **Siempre**, en vigia-core (si la sesión está abierta en vigia-ml, empieza con `cd ../vigia-core && `):
   - `uv run ruff check .`
   - `uv run ruff format --check .`
   - `uv run mypy`
   - los tests de los módulos que cambian: `uv run --env-file .env pytest -q tests/<archivo>`. Sin `--env-file`, los de la base de datos se saltan.

   Si el cambio está solo en vigia-ml, basta con ejecutar lo que se ha cambiado. Por ejemplo, el guardia de los agentes tiene su prueba: `uv run --no-project python .claude/hooks/guardia_agentes.py --probar`.
2. **Si el cambio toca el factor de salud o el riesgo, la ingesta, la base de datos o un modelo**, y `revisor-vigia` está disponible, pásale el diff y arregla lo grave antes del commit. Una vez por bloque de trabajo: no lo repitas sobre código que ya ha revisado.
3. **Antes de subir**, y antes de dar una tarea por hecha, la suite completa: `uv run --env-file .env pytest -q` (unos 4 minutos). `lanza-tests`, solo si la salida es larga o hay muchos fallos.

Si algo falla, no hagas el commit: arréglalo, o di qué falla y por qué.
