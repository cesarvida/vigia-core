---
name: inicio
description: Empieza una sesión de Vigía leyendo el estado y la tarea en curso de Notion
disable-model-invocation: true
---
Estado del repositorio:
!`git status --short`

1. Lee CLAUDE.md y ../vigia-ml/docs/ESTADO.md.
2. Con el MCP de Notion, busca en «Tareas» la primera tarea (por Orden) con Estado distinto de «Hecha».
   Lee «Qué hacer», «Hecho cuando…», «Secciones del PDF», «Siguiente paso» y «Notas».
   Lee en ../vigia-ml/docs/plan/ las secciones del plan que indica «Secciones del PDF».
3. Comprueba en «Sesiones» que hay una sesión abierta (sin Fin) de esa tarea. Si no la hay,
   créala tú (Nombre «Txx · Sesión n», Tarea, Inicio = ahora, Modelo). No hay botones ▶/■:
   el cronómetro lo llevan /inicio y /cierre.
4. Ejecuta `uv run pytest -q` y dime si algo falla.
5. Resume en 5 líneas dónde lo dejamos y propón un plan de pasos de 20-40 minutos.
   No escribas código hasta que lo apruebe.
