"""ETL de la curva del Tesoro de EEUU (CSV anual de home.treasury.gov -> Postgres). Backfill = run.

Cada corrida baja el/los CSV del año y los compara completos contra la base, así que también
entran las revisiones de días ya cargados.

  - Incremental (sin flags): el año corriente; hasta el 10 de enero, también el anterior.
  - Backfill: `--desde AÑO` baja todos los años desde AÑO hasta el corriente (p.ej. 2020).
  - Un año puntual: `--anio AÑO`.

Carga igual que embi: se lee una vez el último snapshot de las claves del año, se compara en
memoria (`db._changed`, tolerancia 1e-6) y lo nuevo o cambiado va por un solo `bulk_insert` por
año (una transacción). Append-only: una revisión entra como snapshot nuevo, nunca se pisa.

Sin desestacionalización: es un precio de mercado diario.

Flags:
  --desde AÑO   backfill desde AÑO hasta el año corriente
  --anio AÑO    un solo año
  --force       insertar un snapshot de todas las claves aunque no hayan cambiado
"""
from __future__ import annotations

import argparse
import datetime as dt

from etl.core import db, report
from . import config, source

COLS = ["tenor", "fecha", "tasa", "estado", "fuente"]


def anios_a_bajar(hoy: dt.date, *, desde: int | None = None, anio: int | None = None) -> list[int]:
    """Años a bajar según los flags (ver docstring del módulo)."""
    if anio is not None:
        return [anio]
    if desde is not None:
        return list(range(desde, hoy.year + 1))
    if hoy.month == 1 and hoy.day <= config.DIA_ENERO_RELEE_ANIO_ANTERIOR:
        return [hoy.year - 1, hoy.year]
    return [hoy.year]


def _previos(conn, anio: int) -> dict[tuple, dict]:
    """Último snapshot de cada (tenor, fecha) del año: {(tenor, fecha): {"tasa": v}}."""
    sql = (f"select distinct on (tenor, fecha) tenor, fecha, tasa from {config.TABLE} "
           f"where fecha >= %s and fecha < %s order by tenor, fecha, ingested_at desc")
    with conn.cursor() as cur:
        cur.execute(sql, (dt.date(anio, 1, 1), dt.date(anio + 1, 1, 1)))
        return {(t, f): {"tasa": float(v) if v is not None else None} for t, f, v in cur}


def cargar(conn, d: source.Datos, rep: report.Report, *, force: bool = False) -> None:
    previos = _previos(conn, d.anio)
    lote: list[tuple] = []
    nuevos = actualizados = 0
    for (tenor, fecha), tasa in sorted(d.valores.items()):
        prev = previos.get((tenor, fecha))
        if prev is not None and not force and not db._changed(
                prev, {"tasa": float(tasa)}, config.VALUE_COLS, 1e-6):
            rep.tally("sin_cambios")
            continue
        lote.append((tenor, fecha, tasa, config.ESTADO, source.url(d.anio)))
        if prev is None:
            nuevos += 1
        else:
            actualizados += 1
    db.bulk_insert(conn, table=config.TABLE, cols=COLS, rows=lote)
    for _ in range(nuevos):
        rep.tally("nuevo")
    for _ in range(actualizados):
        rep.tally("actualizado")

    # Claves en la base que el CSV ya no trae: sólo se informa (la última fila sigue vigente).
    faltan = sorted(set(previos) - set(d.valores))
    if faltan:
        rep.sumar("desaparecidas", len(faltan))
        rep.info(f"{d.anio}: claves previas ausentes en el CSV: {len(faltan)} (ej.: {faltan[:5]})")


def _informe(d: source.Datos, rep: report.Report) -> None:
    """Una línea por tenor: último día y su tasa."""
    for tenor in config.TENORES:
        fechas = [f for t, f in d.valores if t == tenor]
        if not fechas:
            rep.info(f"  {tenor:>2} años  sin datos")
            continue
        u = max(fechas)
        rep.info(f"  {tenor:>2} años  {u}  {d.valores[(tenor, u)]:>6} %  ({len(fechas)} días)")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="etl ust",
                                 description="ETL de la curva par diaria del Tesoro de EEUU")
    grupo = ap.add_mutually_exclusive_group()
    grupo.add_argument("--desde", type=int, metavar="AÑO",
                       help=f"backfill desde AÑO hasta el corriente (p.ej. {config.ANIO_DESDE})")
    grupo.add_argument("--anio", type=int, metavar="AÑO", help="bajar un solo año")
    ap.add_argument("--force", action="store_true",
                    help="insertar snapshot de todas las claves aunque no cambien")
    args = ap.parse_args(argv)

    hoy = dt.date.today()
    anios = anios_a_bajar(hoy, desde=args.desde, anio=args.anio)
    rep = report.Report("ust", "run")
    conn = db.get_conn()
    try:
        for anio in anios:
            try:
                d = source.get_datos(anio)
            except source.FormatoInesperado as e:
                rep.error(f"{anio}: validación del CSV: {e} (no se cargó el año)")
                continue
            except Exception as e:  # noqa: BLE001 - red/HTTP: falla de la corrida
                rep.error(f"{anio}: bajando el CSV: {e}")
                continue
            if not d.valores:
                # Año nuevo antes de su primer día hábil publicado: legítimo sólo a principios
                # de enero del año corriente. En cualquier otro caso la fuente perdió datos.
                if anio == hoy.year and hoy.month == 1 and \
                        hoy.day <= config.DIA_ENERO_RELEE_ANIO_ANTERIOR:
                    rep.info(f"{anio}: el CSV todavía no trae datos")
                else:
                    rep.error(f"{anio}: el CSV vino vacío ({source.url(anio)})")
                continue
            f = d.fechas
            rep.info(f"{anio}: {f[0]}..{f[-1]} ({len(f)} días) | celdas vacías salteadas: "
                     f"{d.vacias}")
            _informe(d, rep)
            cargar(conn, d, rep, force=args.force)
    finally:
        rep.summary()
        conn.close()


if __name__ == "__main__":
    main()
