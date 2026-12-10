#!/usr/bin/env bash
# Wrapper de cron para el scraper de cauciones de BYMA (binario fuera de este repo).
#
# Corre /home/jmt/data/apps/scraperCauciones, agrega TODO su output (stdout + stderr) a
# /home/jmt/data/cron.log como antes y, si la corrida no cargo filas, repite el final por
# stderr. Igual que run_etl.sh: cron solo mailea al MAILTO cuando el job escribe algo, asi que
# stderr queda libre para el aviso.
#
# Cuenta como falla:
#   - exit code != 0 (incluye el corte por TIEMPO_MAX: el 16 y 17-nov-2026 el binario quedo
#     colgado en la conexion a open.bymadata.com.ar y no dejo ni error ni "Finalizado");
#   - salida sin "Inserting <n> rows into cauciones": "Response is empty" (6, 9 y 10-nov-2026)
#     sale con exit 0 y no carga nada.
# Es AVISO, no falla (exit 0, pero igual manda el mail con otro rotulo):
#   - "Inserting 0 rows into cauciones": la corrida anduvo pero no cargo nada. Puede ser un dia
#     sin operaciones; tampoco es exito, asi que se avisa para revisarlo.
# Un feriado argentino L-V tambien avisa (BYMA no publica): es esperable.
#
#   cron: 30 18 * * 1-5 /home/jmt/dev/downloader/scripts/run_cauciones.sh

set -uo pipefail

BIN=/home/jmt/data/apps/scraperCauciones
LOG=/home/jmt/data/cron.log
TIEMPO_MAX=600   # segundos; una corrida normal tarda ~12 s
COLA=20          # lineas finales que se mandan por mail cuando falla
OK_PATRON='Inserting [1-9][0-9]* rows into cauciones'
CERO_PATRON='Inserting 0+ rows into cauciones'

tmp=$(mktemp) || { echo "run_cauciones.sh: no se pudo crear el archivo temporal" >&2; exit 2; }
trap 'rm -f "$tmp"' EXIT

timeout --kill-after=30 "$TIEMPO_MAX" "$BIN" >"$tmp" 2>&1
rc=$?
cat "$tmp" >>"$LOG"

motivo=""
if [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; then
    motivo="cortado tras ${TIEMPO_MAX}s (exit $rc)"
elif [ "$rc" -ne 0 ]; then
    motivo="exit $rc"
elif grep -Eq "$OK_PATRON" "$tmp"; then
    :
elif grep -Eq "$CERO_PATRON" "$tmp"; then
    {
        echo "CAUCIONES AVISO (corrio pero cargo 0 filas; puede ser un dia sin operaciones) -- $(date '+%F %T %Z')"
        echo "--- ultimas $COLA lineas ---"
        tail -n "$COLA" "$tmp"
    } | tee -a "$LOG" >&2
    exit 0
else
    motivo="no cargo filas"
fi

if [ -n "$motivo" ]; then
    {
        echo "CAUCIONES FALLO ($motivo) -- $(date '+%F %T %Z')"
        echo "--- ultimas $COLA lineas ---"
        tail -n "$COLA" "$tmp"
    } | tee -a "$LOG" >&2
    exit 1
fi
