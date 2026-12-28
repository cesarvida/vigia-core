---
name: inicio
description: Empieza una sesión de Vigía leyendo el estado y la tarea en curso de Notion
disable-model-invocation: true
---
Estado del repositorio:
!`git status --short`

1. Lee ../vigia-ml/docs/ESTADO.md. CLAUDE.md no hace falta: se carga solo al abrir la sesión, con el de vigia-ml.
2. Con el MCP de Notion, busca en «Tareas» la primera tarea (por Orden) con Estado distinto de «Hecha».
   Lee «Qué hacer», «Hecho cuando…», «Secciones del PDF», «Siguiente paso» y «Notas».
   Lee en ../vigia-ml/docs/plan/ las secciones del plan que indica «Secciones del PDF».
3. Comprueba en «Sesiones» que hay una sesión abierta (sin Fin) de esa tarea. Si no la hay,
   créala tú (Nombre «Txx · Sesión n», Tarea, Inicio = ahora, Modelo). No hay botones ▶/■:
   el cronómetro lo llevan /inicio y /cierre.
4. Ejecuta `uv run --env-file .env pytest -q` (sin `--env-file`, los tests de la base de datos se
   saltan) y dime si algo falla.
5. Guía: ejecuta `uv run python ../vigia-ml/docs/revisar_guia.py`. Si avisa de algo (suelen ser
   cambios hechos fuera de una sesión), pon al día ../vigia-ml/docs/GUIA.md como en el paso 6c de
   /cierre.
6. Agentes: mira la tabla «El equipo» de ../vigia-ml/docs/conocimiento/agentes.md. A un agente le toca si no
   ha pasado nunca o si su última pasada tiene al menos su cadencia; al analista y al mentor, también
   si se ha cerrado una fase desde entonces. El auditor y el verificador no cuentan: van siempre que
   va otro. Si le toca a alguno, dímelo en una línea: quién, desde cuándo, y que lo lanzo yo
   escribiendo /revision en una sesión nueva abierta en vigia-ml. No lo lances tú. Si no le toca a
   ninguno, no digas nada.
7. Resume en 5 líneas dónde lo dejamos y propón un plan de pasos de 20-40 minutos. Dime también qué
   apartados de ../vigia-ml/docs/GUIA.md conviene repasar antes de empezar.
   No escribas código hasta que lo apruebe.
