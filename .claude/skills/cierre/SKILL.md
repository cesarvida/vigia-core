---
name: cierre
description: Cierra la sesión de Vigía y deja Notion, el repositorio y el plan al día
disable-model-invocation: true
---
1. Resume lo hecho en 2-5 líneas (qué, archivos y commits). Comprueba que pasan pytest, ruff y mypy; haz commit.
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
7. Pregúntame qué he aprendido y guárdalo con mis palabras en «Aprendido».
8. Dime a qué hora ha quedado el Fin de la sesión.
