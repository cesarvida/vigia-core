#!/usr/bin/env bash
# Baja una copia cifrada del almacén y la recupera en una base de datos nueva: es lo que hay que hacer
# en un equipo nuevo. La CI lo prueba en cada cambio.
# Uso (desde la raíz de vigia-core; en Windows, con Git Bash):
#     bash scripts/recuperar_copia.sh <nombre de la base de datos nueva> [instantánea]
# Sin instantánea, la última. Del almacén solo lee.
set -euo pipefail
nueva="${1:?falta el nombre de la base de datos nueva}"
instantanea="${2:-latest}"
export MSYS_NO_PATHCONV=1 # sin esto, Git Bash cambia /copias por una ruta de Windows

# --no-lock: no deja nada escrito en el almacén, y así no estorba al servicio que sube las copias
nube() {
  docker compose --profile nube run --rm -T -v ./data/copias:/salida --entrypoint restic nube --no-lock "$@"
}

mkdir -p data/copias
copia=$(nube ls "$instantanea" | sed -n 's|^/copias/\(vigia_.*\.dump\)$|\1|p')
[ -n "$copia" ] || {
  echo "En «$instantanea» no hay ninguna copia de Vigía" >&2
  exit 1
}
echo "Bajando $copia"
nube restore "$instantanea:/copias" --target /salida --verify # --verify: relee lo que ha escrito

docker compose up -d --wait db
docker compose --profile directo run --rm -T --entrypoint sh copias /db/restaurar.sh "$copia" "$nueva"
