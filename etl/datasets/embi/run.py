"""ETL de spreads del EMBI Global Diversified (planilla del BCRD -> Postgres). Backfill = run.

La planilla trae TODA la historia (2007-10 -> ayer, ~19 series x ~4.750 días, ~1 MB), así que
cada corrida la baja entera y la compara completa contra la base: así también se captan las
revisiones de días viejos, sin ventana de relectura que calibrar.

Carga (mismo esquema que bcba_pas / estimaciones_agricolas): se lee UNA vez el último snapshot
de todas las claves, se compara en memoria (`db._changed`, tolerancia 1e-6) y se escribe sólo lo
nuevo o cambiado. Diferencia con esos dos: lo cambiado TAMBIÉN va por `bulk_insert`, junto con lo
nuevo, en una sola transacción. Ya se comparó contra el último snapshot, así que
`insert_if_changed` repetiría el SELECT para llegar a la misma respuesta, y con un commit por fila;
una revisión masiva de la planilla (p.ej. un cambio de redondeo) serían decenas de miles de
idas y vueltas a la base. Una sola transacción, además, deja la tabla con la planilla entera o
sin nada de esta corrida.

Modelo append-only: nunca se pisa un dato; una revisión entra como snapshot nuevo.

Sin desestacionalización: es un precio de mercado diario.

Flags:
  --force   insertar un snapshot de todas las claves aunque no hayan cambiado
"""
from __future__ import annotations

import argparse

from etl.core import db, report
from . import config, source

COLS = ["serie", "date", "valor", "estado", "fuente"]


def _previos(conn) -> dict[tuple, dict]:
    """Último snapshot de cada (serie, date): {(serie, date): {"valor": v}}."""
    sql = (f"select distinct on (serie, date) serie, date, valor from {config.TABLE} "
           f"where estado = %s order by serie, date, ingested_at desc")
    with conn.cursor() as cur:
        cur.execute(sql, (config.ESTADO,))
        return {(s, f): {"valor": float(v) if v is not None else None} for s, f, v in cur}


def cargar(conn, d: source.Datos, rep: report.Report, *, force: bool = False) -> None:
    previos = _previos(conn)
    rep.info(f"claves en la base: {len(previos)}")

    lote: list[tuple] = []
    nuevos = actualizados = 0
    for serie in config.SLUGS:
        for fecha, valor in sorted(d.valores.get(serie, {}).items()):
            prev = previos.get((serie, fecha))
            if prev is not None and not force and not db._changed(
                    prev, {"valor": valor}, config.VALUE_COLS, 1e-6):
                rep.tally("sin_cambios")
                continue
            lote.append((serie, fecha, valor, config.ESTADO, source.URL))
            if prev is None:
                nuevos += 1
            else:
                actualizados += 1
    db.bulk_insert(conn, table=config.TABLE, cols=COLS, rows=lote)
    for _ in range(nuevos):
        rep.tally("nuevo")
    for _ in range(actualizados):
        rep.tally("actualizado")

    # Claves en la base que la planilla ya no trae. Sólo se informa: la última fila sigue
    # vigente en `_actual` (append-only). Si son muchas, la planilla perdió historia.
    presentes = {(s, f) for s, serie in d.valores.items() for f in serie}
    faltan = sorted(set(previos) - presentes)
    if faltan:
        rep.sumar("desaparecidas", len(faltan))
        rep.info(f"claves previas ausentes en la planilla: {len(faltan)} (ej.: {faltan[:5]})")


def _informe_series(d: source.Datos, rep: report.Report) -> None:
    """Una línea por serie: último día y su valor. Es lo que se mira en el log."""
    for serie in config.SLUGS:
        datos = d.valores.get(serie)
        if not datos:
            rep.info(f"{serie:15} sin datos en la planilla")
            continue
        ultimo = max(datos)
        rep.info(f"{serie:15} {ultimo}  {datos[ultimo]:>9.2f} pb  ({len(datos)} días)")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="etl embi",
                                 description="ETL de spreads del EMBI Global Diversified (BCRD)")
    ap.add_argument("--force", action="store_true",
                    help="insertar snapshot de todas las claves aunque no cambien")
    args = ap.parse_args(argv)

    rep = report.Report("embi", "run")
    conn = db.get_conn()
    try:
        try:
            d = source.get_datos()
        except source.FormatoInesperado as e:
            rep.error(f"validación de la planilla: {e} (no se cargó nada)")
            return
        except Exception as e:  # noqa: BLE001 - red/HTTP/xlsx ilegible: falla de la corrida
            rep.error(f"bajando/parseando la planilla: {e}")
            return

        fechas = d.fechas
        rep.info(f"fuente: {source.URL} | series: {len(d.valores)} | "
                 f"fechas: {fechas[0]}..{fechas[-1]} ({len(fechas)}) | n/a salteadas: {d.na}")
        # Columna nueva: no se ingesta (no se adivina qué es) pero la corrida es falla, para
        # que llegue el mail y se la sume a config.SERIES a propósito. Las conocidas se cargan.
        for h in d.desconocidas:
            rep.error(f"columna nueva en la planilla: {h!r} -- no se ingesta. Sumarla a "
                      f"config.SERIES y al seed de etl_embi_series (o a config.IGNORADAS si es "
                      f"una derivada como RD-LATINO)")
        for fecha, h, texto in d.invalidas:
            rep.info(f"celda inválida salteada: {fecha} {h} = {texto!r}")
        _informe_series(d, rep)
        cargar(conn, d, rep, force=args.force)
    finally:
        rep.summary()
        conn.close()


if __name__ == "__main__":
    main()
