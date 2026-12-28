#!/bin/sh
# Guarda fuera del ordenador la última copia de /copias, cifrada con restic.
# Uso: subir.sh (la última, aunque ya esté fuera) o subir.sh diaria (cada copia nueva, sin parar)
#
# El almacén va en RESTIC_REPOSITORY. restic cifra aquí, antes de enviar, con RESTIC_PASSWORD: sin
# esa contraseña nadie puede abrir las copias. Solo envía los trozos que el almacén aún no tiene.
set -eu
copias="${DIR_COPIAS:-/copias}" # otras carpetas solo las usan los tests
estado="${DIR_ESTADO:-/estado}" # aquí se apunta qué copia está ya fuera: lo leen los avisos

: "${RESTIC_REPOSITORY:?ponlo en .env}" "${RESTIC_PASSWORD:?ponla en .env}"
case "$RESTIC_REPOSITORY" in
  s3:*) : "${AWS_ACCESS_KEY_ID:?pon B2_KEY_ID en .env}" "${AWS_SECRET_ACCESS_KEY:?pon B2_APP_KEY en .env}" ;;
  /*) ;; # una carpeta: solo para los tests
  *) # restic lo tomaría por una carpeta de este contenedor, y la copia no saldría del ordenador
    echo "RESTIC_REPOSITORY tiene que ser s3:https://<endpoint>/<bucket>" >&2
    exit 1
    ;;
esac

ultima() {
  (cd "$copias" && ls vigia_????-??-??.dump 2>/dev/null) | sort | tail -n 1
}

# Tras un apagón queda en el almacén el bloqueo de un restic que ya no existe. Para saber si vive,
# restic manda SIGHUP a quien tenga ahora su número de proceso, y en un contenedor puede ser este
# mismo guion. Sin esta línea, lo mataría.
trap '' HUP

subida() {
  cat "$estado/subida" 2>/dev/null || true
}

# El almacén se crea la primera vez. Si ya se había subido algo y no aparece, no se crea otro vacío:
# parecería que todo va bien con las copias antiguas perdidas.
preparar() {
  codigo=0
  # Sin --no-lock, un bloqueo antiguo la haría fallar antes de llegar a unlock, y ya para siempre
  restic cat config --no-lock >/dev/null || codigo=$?
  [ "$codigo" -eq 10 ] || return "$codigo" # 10: no existe
  if [ -n "$(subida)" ]; then
    echo "El almacén ya no está. Si lo has cambiado a propósito, borra $estado/subida" >&2
    return 1
  fi
  restic init || {
    echo "Si se cortó mientras se creaba, vacía el bucket y se creará de nuevo" >&2
    return 1
  }
}

subir() {
  # La fecha es la hora en que acabó la copia, aunque se suba días después: si se rehace la de un día,
  # la última es la nueva. Se agrupan por equipo y no por ruta: el nombre cambia cada día, y si no,
  # forget no borraría nunca ninguna.
  preparar &&
    restic unlock --quiet && # bloqueos de un apagón. Si el número coincide, espera 30 minutos
    restic backup --quiet --host vigia --group-by host --time "$(date -r "$copias/$1" '+%F %T')" \
      "$copias/$1" &&
    restic check --quiet && # antes de borrar las antiguas
    restic forget --quiet --host vigia --group-by host \
      --keep-daily 14 --keep-weekly 8 --keep-monthly 12 --prune &&
    echo "$1" >"$estado/subida.tmp" &&
    mv "$estado/subida.tmp" "$estado/subida"
}

if [ "${1:-}" != diaria ]; then
  copia="$(ultima)"
  [ -n "$copia" ] || {
    echo "No hay ninguna copia en $copias" >&2
    exit 1
  }
  subir "$copia"
  exit
fi
# Cada 10 minutos, como copiar.sh: el rato que el equipo pasa suspendido no cuenta para sleep.
while true; do
  copia="$(ultima)"
  if [ -n "$copia" ] && [ "$copia" != "$(subida)" ]; then
    if subir "$copia"; then
      echo "$(date +%FT%T) Subida $copia"
    else
      echo "$(date +%FT%T) $copia NO SE HA SUBIDO: se volverá a intentar en 10 minutos" >&2
    fi
  fi
  sleep 600
done
