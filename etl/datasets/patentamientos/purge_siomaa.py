"""Paso 2 del cambio de fuente: borra las filas de SIOMAA, con backup previo. Va DESPUÉS de
`load-history`.

Orden (README *La fuente de patentamientos*):
  1. `python -m etl patentamientos load-history`
  2. `python -m etl.datasets.patentamientos.purge_siomaa --yes`   (este módulo)
  3. `python -m etl redesest patentamientos`, sólo si este paso lo pide al terminar (queda
     alguna desest anterior a la serie DNRPA, ver `run.desest_previa_dnrpa`)

Rompe a propósito la regla append-only del repo, por eso:
  - "DNRPA" son las dos fuentes (`config.FUENTES_DNRPA`): agregado (total_mercado) y microdato
    (detalle, y el total_mercado viejo, que se conserva como historia).
  - SE NIEGA a correr (con o sin `--yes`) si:
    a. total_mercado (agregado) no cubre sin huecos de `config.HISTORY_START` a su último mes, o
       el detalle (microdato) al suyo (un purge antes de load-history dejaría la tabla sin
       observados);
    b. hay en _actual alguna fila vigente que no es de la fuente DNRPA esperada, salvo las de
       detalle posteriores al último mes del microdato (`run.es_purgable`): load-history no
       terminó;
    c. hay observados de total_mercado de otra fuente POSTERIORES al último mes del agregado
       (borrarlos acortaría el total: esperar a que la DNRPA publique ese mes y correr
       load-history o run). En el DETALLE, en cambio, los de otra fuente posteriores al último
       mes del microdato SÍ se borran: la serie de detalle termina antes, y está aceptado.
  - Sin `--yes` sólo muestra qué borraría.
  - Con `--yes`, en UNA transacción: bloquea la tabla (LOCK ... IN EXCLUSIVE MODE, sólo
    lectura para los demás; espera el lock como mucho `LOCK_TIMEOUT` y si no, aborta), vuelve a chequear a/b/c, vuelca TODA la tabla a
    `~/data/etls/backups/etl_patentamientos_<AAAAMMDD_HHMMSS>.csv` (o `--backup-dir`), verifica
    la cantidad de filas del archivo y recién ahí borra:
      - observados cuya fuente no es DNRPA (SIOMAA: NULL y 'definitivo');
      - desestacionalizadas de (serie, fecha) sin observado DNRPA.
    Backup y borrado ven el mismo snapshot: nada puede escribir en el medio.

Restaurar el backup (repone las filas borradas, ids incluidos, sin tocar las escritas después
del purge): el comando sale impreso al terminar; ver `restore_command`.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import sys

import psycopg2.errors

from etl.core import db
from . import config, run

BACKUP_DIR = os.path.expanduser("~/data/etls/backups")
# Espera máxima del LOCK: si otra corrida (el cron) tiene la tabla, mejor abortar y reintentar
# que quedar colgado bloqueando lecturas detrás de la cola del lock.
LOCK_TIMEOUT = "30s"

# Parámetros de las consultas: las dos fuentes DNRPA.
PARAMS = {"micro": config.FUENTE_MICRO, "agregado": config.FUENTE_AGREGADO}
WHERE_OBS = ("estado is distinct from 'desestacionalizado' "
             "and fuente is distinct from %(micro)s and fuente is distinct from %(agregado)s")
WHERE_DESEST = (
    "estado = 'desestacionalizado' and not exists ("
    f" select 1 from {config.TABLE} o where o.serie = t.serie and o.date = t.date"
    "  and o.estado is distinct from 'desestacionalizado'"
    "  and o.fuente in (%(micro)s, %(agregado)s))"
)


class Rechazo(RuntimeError):
    """El estado de la tabla no permite purgar sin perder datos."""


def restore_command(path: str) -> str:
    """Comando psql que repone desde el CSV del backup SÓLO las filas que faltan en la tabla.

    No borra nada: las filas escritas después del purge (cron, redesest) se quedan. Del backup
    entra cada fila cuyo `id` no está en la tabla (anti-join por la clave primaria). Si una desest
    borrada choca con una desest nueva de la misma (serie, mes) (unique index parcial), queda la
    nueva: `on conflict do nothing`. Las SIOMAA repuestas no vuelven a ser vigentes en _actual,
    porque los 'definitivo' DNRPA son más nuevos.

    `id` es GENERATED ALWAYS: COPY no puede escribirlo, así que se pasa por una tabla temporal
    (`on commit drop`: no queda nada al terminar, ni si falla) y se inserta con OVERRIDING SYSTEM
    VALUE para conservar los ids. La secuencia de identidad no se toca y no hace falta: todos
    los ids del backup los emitió ella, así que ya va por delante de todos.

    La conexión sigue la misma prioridad que `db.get_conn`: DATABASE_URL si está; si no, PG*
    y, de respaldo, POSTGRES_* (lo que hay en el shell del operador y en el crontab). La
    contraseña se lee del entorno al ejecutar: el texto impreso sólo trae `$PGPASSWORD` /
    `$POSTGRES_PASSWORD`, nunca el valor. ON_ERROR_STOP corta en el primer error y, como todo va
    en una transacción, no deja nada a medias.
    """
    conexion = (
        'PGHOST="${PGHOST:-$POSTGRES_HOST}" '
        'PGPORT="${PGPORT:-${POSTGRES_PORT:-5432}}" '
        'PGUSER="${PGUSER:-${POSTGRES_USER:-postgres}}" '
        'PGDATABASE="${PGDATABASE:-${POSTGRES_DB:-postgres}}" '
        'PGPASSWORD="${PGPASSWORD:-$POSTGRES_PASSWORD}" '
        'psql -v ON_ERROR_STOP=1 ${DATABASE_URL:+"$DATABASE_URL"}'
    )
    return (
        f"{conexion} <<'SQL'\n"
        "begin;\n"
        f"create temp table r (like {config.TABLE}) on commit drop;\n"
        f"\\copy r from '{path}' with csv header\n"
        f"insert into {config.TABLE} overriding system value\n"
        f"  select r.* from r where not exists "
        f"(select 1 from {config.TABLE} t where t.id = r.id)\n"
        f"  on conflict do nothing;\n"
        "commit;\n"
        "SQL"
    )


def check_preconditions(conn) -> list[str]:
    """Motivos para NO purgar (lista vacía = se puede). Ver a/b/c en el docstring."""
    motivos = []
    cob = run.coverage_gaps(run.dnrpa_months(conn))
    if cob.vacia:
        return ["no hay filas DNRPA de total_mercado (agregado) o del detalle (microdato): "
                "correr primero `python -m etl patentamientos load-history`"]
    for serie, meses in cob.faltan.items():
        motivos.append(f"{serie}: faltan meses DNRPA {run._meses(meses)} (load-history incompleto)")
    vigentes = [f for f in run.vigentes_otra_fuente(conn) if not run.es_purgable(f, cob)]
    with conn.cursor() as cur:
        cur.execute(f"select date from {config.TABLE} t where {WHERE_OBS} "
                    f"and serie = %(total)s and date > %(ultimo)s",
                    {**PARAMS, "total": config.MAIN_SERIE, "ultimo": cob.ultimo_total})
        posteriores = {r[0] for r in cur.fetchall()}
    if vigentes:
        motivos.append(f"{len(vigentes)} filas vigentes en _actual no son de la fuente DNRPA "
                       f"esperada ({run._meses({f[1] for f in vigentes})}) (load-history no "
                       f"terminó)")
    if posteriores:
        motivos.append(f"hay observados de total_mercado de otra fuente después del último mes "
                       f"del agregado ({cob.ultimo_total:%Y-%m}): {run._meses(posteriores)}; "
                       f"borrarlos acortaría el total. Esperar a que la DNRPA los publique y "
                       f"recargar")
    return motivos


def _count(cur, where) -> list:
    cur.execute(f"select coalesce(estado, 'NULL'), fuente, count(*), min(date), max(date) "
                f"from {config.TABLE} t where {where} group by 1, 2 order by 1, 2", PARAMS)
    return cur.fetchall()


def _fsync_dir(directory: str) -> None:
    """fsync del directorio: sin esto, un corte de luz puede perder el archivo recién creado."""
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def backup(cur, directory: str) -> str:
    """Vuelca la tabla entera a CSV, en la transacción de `cur`, y verifica las filas.

    El archivo y su directorio quedan con fsync antes de volver: `purge` hace el commit del
    DELETE recién después, así que un corte en el medio no deja el borrado sin su backup.
    """
    directory = os.path.abspath(directory)  # el restore usa \copy, relativo al cwd del cliente
    if "'" in directory:
        raise ValueError(f"directorio de backup con comilla simple, no se puede citar en psql: "
                         f"{directory}")
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory,
                        f"{config.TABLE}_{dt.datetime.now():%Y%m%d_%H%M%S}.csv")
    with open(path, "w", encoding="utf-8", newline="") as f:
        cur.copy_expert(f"copy (select * from {config.TABLE} order by id) to stdout "
                        f"with csv header", f)
        f.flush()
        os.fsync(f.fileno())  # el backup tiene que estar en disco antes del commit del DELETE
    _fsync_dir(directory)     # y también su entrada en el directorio
    cur.execute(f"select count(*) from {config.TABLE}")
    n_db = cur.fetchone()[0]
    with open(path, encoding="utf-8") as f:
        n_csv = sum(1 for _ in f) - 1
    if n_csv != n_db:  # un valor con salto de línea rompería esta cuenta: acá no hay
        raise RuntimeError(f"backup incompleto: {n_csv} filas en {path}, {n_db} en la tabla")
    return path


def desest_fuera_de_ajuste(cur) -> int:
    """Desest que no sale de un ajuste sobre la serie DNRPA (ver `run.DESEST_PREVIA_SQL`).

    Si queda alguna, la desest vigente no es (toda) del ajuste DNRPA y hay que correr
    `python -m etl redesest patentamientos`. Es la misma marca que usa la guarda de `run`.
    """
    return len(run.desest_previa_dnrpa(cur))


def purge(conn, backup_dir: str) -> tuple[str, int, int, int]:
    """Lock + rechequeo + backup + borrado en una transacción.

    Devuelve (csv, observados borrados, desest borradas, desest de otro ajuste que quedan).
    """
    with conn.cursor() as cur:
        cur.execute(f"set local lock_timeout = '{LOCK_TIMEOUT}'")
        try:
            cur.execute(f"lock table {config.TABLE} in exclusive mode")
        except psycopg2.errors.LockNotAvailable:
            raise Rechazo(f"no se obtuvo el lock de {config.TABLE} en {LOCK_TIMEOUT} (¿corre "
                          f"el cron o un redesest?): no se tocó nada, reintentar") from None
        motivos = check_preconditions(conn)
        if motivos:
            raise Rechazo("; ".join(motivos))
        path = backup(cur, backup_dir)
        cur.execute(f"delete from {config.TABLE} t where {WHERE_OBS}", PARAMS)
        n_obs = cur.rowcount
        cur.execute(f"delete from {config.TABLE} t where {WHERE_DESEST}", PARAMS)
        n_des = cur.rowcount
        n_viejas = desest_fuera_de_ajuste(cur)
    conn.commit()
    return path, n_obs, n_des, n_viejas


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="purge_siomaa", description=__doc__.splitlines()[0])
    ap.add_argument("--yes", action="store_true", help="hacer el backup y borrar")
    ap.add_argument("--backup-dir", default=BACKUP_DIR)
    args = ap.parse_args(argv)

    conn = db.get_conn()
    try:
        print("[patentamientos / purge_siomaa]")
        motivos = check_preconditions(conn)
        if motivos:
            for m in motivos:
                print(f"  NO: {m}", file=sys.stderr)
            print("ERROR purge_siomaa: se niega a borrar (orden: load-history -> purge_siomaa)",
                  file=sys.stderr)
            sys.exit(1)
        with conn.cursor() as cur:
            obs, desest = _count(cur, WHERE_OBS), _count(cur, WHERE_DESEST)
        conn.rollback()  # cierra la transacción de lectura antes del lock
        for titulo, filas in (("observados no DNRPA", obs), ("desest sin observado DNRPA", desest)):
            print(f"  {titulo}: {sum(r[2] for r in filas)} filas")
            for estado, fuente, n, d0, d1 in filas:
                print(f"    {estado:18} {fuente!s:55} {n:5}  {d0:%Y-%m}..{d1:%Y-%m}")
        if not obs and not desest:
            print("  nada para borrar")
            return
        if not args.yes:
            print("  (simulación: agregar --yes para hacer el backup y borrar)")
            return
        path, n_obs, n_des, n_viejas = purge(conn, args.backup_dir)
        print(f"  backup: {path}")
        print(f"  borrados: {n_obs} observados, {n_des} desest")
        print(f"  para deshacer:\n{restore_command(path)}")
        if n_viejas:
            print(f"  siguiente paso: python -m etl redesest patentamientos ({n_viejas} desest "
                  f"anteriores a la serie DNRPA)")
        else:
            print("  la desest vigente es toda del ajuste DNRPA: no hace falta redesest")
    except Rechazo as e:
        conn.rollback()
        print(f"ERROR purge_siomaa: se niega a borrar: {e}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        conn.rollback()
        print(f"ERROR purge_siomaa: {e}", file=sys.stderr)
        sys.exit(1)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
