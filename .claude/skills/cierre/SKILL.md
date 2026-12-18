---
name: cierre
description: Cierra la sesión de Vigía y deja Notion, el repositorio y el plan al día
disable-model-invocation: true
---
1. Resume lo hecho en 2-5 líneas (qué, archivos y commits). Comprueba que pasan pytest, ruff (check y format --check) y mypy, como en la CI; haz commit.
2. En Notion, en la sesión abierta de la tarea en curso: rellena «Qué hice», «Modelo» y «Commits».
   Pon Fin = ahora, salvo que te diga otra hora (por ejemplo, si paré antes).
3. En la tarea: actualiza «Siguiente paso» y «Notas». Si se cumple «Hecho cuando…», pon Estado = Hecha
   y dime cuál es la siguiente.
4. Si la tarea va por más de 1,5 veces sus horas estimadas, propón nuevas estimaciones para lo que
   queda de su fase y anótalas.
5. Si algo de lo hecho cambia el plan (decisión, herramienta, cifra o estimación): edita ../vigia-ml/docs/plan/,
   sube VERSION en ../vigia-ml/docs/plan/pdf/lib.py, añade una fila al Anexo E (../vigia-ml/docs/plan/pdf/part6.py)
   y regenera el PDF con el comando de ../vigia-ml/CLAUDE.md. Si es mejor dejarlo para después, apúntalo en
   «Cambios pendientes del plan» de ../vigia-ml/docs/ESTADO.md.
6. Actualiza ../vigia-ml/docs/ESTADO.md: fase, tarea, horas acumuladas según Notion y bloqueos.
   Haz commit en vigia-ml también.
6c. Guía (../vigia-ml/docs/GUIA.md), para que yo pueda repasar el proyecto entero:
   - Haz antes commit de todo lo demás y ejecuta `uv run python ../vigia-ml/docs/revisar_guia.py`:
     dice qué archivos faltan en la guía y cuáles han cambiado desde la última vez.
   - Explica cada archivo nuevo (qué hace, cómo encaja, en qué tarea nació, con su enlace) y corrige
     lo que diga de los que han cambiado. Pon al día también el glosario, el flujo de datos, las
     tareas, los servicios, las cifras clave y «Última actualización», y añade una fila al
     «Historial de la guía».
   - Termina con `uv run python ../vigia-ml/docs/revisar_guia.py --anotar` (apunta los commits
     revisados y vuelve a comprobar): no debe avisar de nada. Haz commit en vigia-ml.
7. «Aprendido»: hazme tres preguntas concretas sobre lo hecho en esta sesión:
   - qué me costó entender o qué se rompió;
   - que explique con mis palabras su idea clave (por ejemplo, en T05: qué es un saldo escalado y por qué se redondea);
   - qué haría distinto la próxima vez.
   Guarda mis respuestas tal cual en «Aprendido» de la sesión. No escribas un borrador tuyo ni copies el
   de otra sesión: si no contesto, déjalo vacío y apúntalo en «Pendiente manual» de ../vigia-ml/docs/ESTADO.md.
8. Dime a qué hora ha quedado el Fin de la sesión.
