"""Recarga del histórico de patentamientos desde la DNRPA (2018-01 en adelante).

total_mercado sale del agregado DNRPA y las 6 de detalle de los microdatos (ver run.py).

Es el comando del cambio de fuente (SIOMAA -> DNRPA) y sirve igual para rehacer el histórico más
adelante, p.ej. después de cambiar el mapeo. Explícito e idempotente:

  python -m etl patentamientos load-history              # 2018-01 .. último mes publicado
  python -m etl patentamientos load-history --no-desest  # sólo observados

Orden del cambio de fuente (README *La fuente de patentamientos*):
  1. `load-history`  (este comando)
  2. `python -m etl.datasets.patentamientos.purge_siomaa --yes`  (se niega a correr antes de 1)
  3. `python -m etl redesest patentamientos`, sólo si el purge lo pide al terminar

Qué hace:
  1. Lo mismo que `run`, pero sobre TODOS los ZIP anuales desde 2018 (ver run.ingest); el
     agregado se carga entero siempre. Escribe con estado='definitivo' y la fuente de cada
     recurso (config.FUENTE_AGREGADO / config.FUENTE_MICRO): en la vista _actual eso le gana a
     las filas SIOMAA (NULL del backfill y 'definitivo' del mensual, ingestadas antes) y al
     total_mercado viejo del microdato. Una clave cuya fila vigente no es de la fuente esperada
     se inserta aunque el valor coincida (ver run._keys_otra_fuente).
  2. ANTES de X-13 controla y, sin desestacionalizar:
     - FALLA si algún mes no se pudo cargar;
     - FALLA si queda en _actual alguna fila vigente que no es de la fuente DNRPA esperada y
       purge_siomaa no puede borrar (p.ej. un total_mercado SIOMAA de un mes que el agregado
       todavía no trae: esperar a que salga y volver a correr);
     - FALLA si total_mercado (agregado) o el detalle (microdato) no cubren sin huecos de 2018-01
       a su propio último mes;
     - NO falla, pero no desestacionaliza, si sólo quedan detalles SIOMAA posteriores al último
       mes del microdato (`run.es_purgable`): el paso siguiente es purge_siomaa --yes y redesest.
  3. Desestacionaliza SIEMPRE (no sólo si hubo cambios): el ajuste se rehace sobre la serie
     DNRPA entera y el UPSERT pisa todas sus fechas. Un salteo por huecos es falla
     (run.run_desest).
  4. Después de X-13 falla si queda alguna desest que este ajuste no reescribió.
"""
from __future__ import annotations

import argparse

from etl.core import db, report, seasonal
from . import config, run


def non_dnrpa_current(conn) -> list:
    """(serie, date, fuente) vigentes en _actual que no son de la fuente DNRPA esperada."""
    return run.vigentes_otra_fuente(conn)


def stale_desest(conn, desde) -> list:
    """(serie, date) de _desest que no se reescribieron desde `desde` (ingested_at < desde)."""
    with conn.cursor() as cur:
        cur.execute("select serie, date from etl_patentamientos_desest "
                    "where ingested_at < %s order by date, serie", (desde,))
        return cur.fetchall()


def desest_cutoff(conn):
    """Marca de tiempo de la base a partir de la cual toda desest escrita cuenta como "nueva".

    Se toma con `now()` en una transacción propia, cerrada ANTES y DESPUÉS: el UPSERT de X-13
    escribe `ingested_at = now()` (inicio de SU transacción), y cada transacción posterior
    empieza después de ésta. Con `clock_timestamp()` dentro de una transacción ya abierta, la
    marca quedaba DESPUÉS del now() de esa misma transacción y todas las desest parecían
    viejas.
    """
    conn.commit()
    with conn.cursor() as cur:
        cur.execute("select now()")
        marca = cur.fetchone()[0]
    conn.commit()
    return marca


def _resumen(filas) -> str:
    fechas = sorted({f[1] for f in filas})
    txt = ", ".join(f"{d:%Y-%m}" for d in fechas[:6])
    return f"{len(filas)} filas, meses {txt}{' ...' if len(fechas) > 6 else ''}"


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="etl patentamientos load-history",
                                 description="Recarga el histórico desde la DNRPA (agregado + microdatos)")
    ap.add_argument("--force", action="store_true", help="re-insertar aunque no cambie")
    ap.add_argument("--no-desest", action="store_true",
                    help="no desestacionalizar (no controla las desest viejas)")
    ap.add_argument("--x13-out", metavar="DIR",
                    help="guardar la salida de X-13 (html/factores/diagnósticos) en DIR")
    args = ap.parse_args(argv)

    rep = report.Report("patentamientos", "load-history")
    conn = db.get_conn()
    try:
        fallas_antes = len(report.failures())
        plan = run.ingest(conn, rep, history=True, force=args.force, verbose=False)
        rep.summary()
        if plan is None:
            return
        if len(report.failures()) > fallas_antes:
            print("hubo meses sin cargar: no se desestacionaliza (corregir y volver a correr)")
            return

        # Controles ANTES de X-13: no se ajusta una serie que mezcla fuentes o tiene huecos.
        cob = run.coverage_gaps(run.dnrpa_months(conn))
        if cob.vacia or cob.faltan:
            detalle = ("; ".join(f"{s}: {run._meses(m)}" for s, m in cob.faltan.items())
                       or "sin filas de alguno de los dos recursos")
            rep.error(f"la serie DNRPA no cubre {config.HISTORY_START:%Y-%m}..último mes de cada "
                      f"recurso sin huecos ({detalle}). No se desestacionalizó.")
            return
        obs = non_dnrpa_current(conn)
        resto = [f for f in obs if not run.es_purgable(f, cob)]
        if resto:
            rep.error(f"siguen vigentes en _actual filas que no son de la fuente DNRPA esperada "
                      f"({_resumen(resto)}): esperar a que la DNRPA publique esos meses y volver "
                      f"a correr. No se desestacionalizó.")
            return
        if obs:
            print(f"quedan {_resumen(obs)} de detalle de otra fuente después del último mes del "
                  f"microdato ({cob.ultimo_detalle:%Y-%m}): no se desestacionaliza. Siguiente "
                  f"paso: `python -m etl.datasets.patentamientos.purge_siomaa --yes` (el detalle "
                  f"termina en {cob.ultimo_detalle:%Y-%m}) y `python -m etl redesest "
                  f"patentamientos`")
            return

        if args.no_desest:
            print("--no-desest: no se desestacionaliza ni se controlan las desest viejas")
            return
        if not seasonal.x13_available():
            rep.error("X-13 no disponible (X13PATH): la desest vieja quedaría sin reemplazar")
            return
        desde = desest_cutoff(conn)
        run.run_desest(conn, rep, keep_dir=args.x13_out)

        viejas = stale_desest(conn, desde)
        if viejas:
            rep.error(f"desest que este ajuste no reescribió ({_resumen(viejas)}): siguiente "
                      f"paso purge_siomaa --yes (borra las de fechas sin observado DNRPA) y "
                      f"`python -m etl redesest patentamientos`")
        else:
            print(f"control: _actual es 100% DNRPA (total_mercado del agregado "
                  f"{config.HISTORY_START:%Y-%m}..{cob.ultimo_total:%Y-%m}, detalle del "
                  f"microdato ..{cob.ultimo_detalle:%Y-%m}) y toda la desest es de este ajuste")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
