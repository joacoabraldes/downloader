"""ETL incremental de insumos procesados por las refinerías (Sec. Energía -> Supabase).

Un solo POST trae los 36 conceptos por mes desde 2010-01, así que se baja una vez y la ventana
de meses se aplica en memoria (ver `source.py`). Si Superset no responde, sirve el zip de
argentina.gob.ar (2020-01 →, mismo dato): no es falla, queda anotado en el log y la URL del zip
va a la columna `fuente`.

Los agregados (`crudo_procesado`, `otros_insumos`, `total_procesado` y el crudo por cuenca) NO se
guardan como filas: se derivan en `etl_refinacion_totales` y aparecen en `etl_refinacion_actual`
marcados `tipo='agregado'`. Redefinir un agregado es editar una vista, no reingestar.

NO desestacionaliza: el dataset todavía no está en `etl/series_desest.toml`.

Flags:
  --month YYYY-MM        procesar solo ese mes
  --months-back N        últimos N meses a revisar (override de la ventana auto)
  --all                  procesar todos los meses que trae la fuente (backfill inicial)
  --force                insertar snapshot aunque no haya cambiado
"""
from __future__ import annotations

import argparse
import datetime as dt

import urllib3

from etl.core import db, report, window
from . import config, source

# Largo máximo del motivo de la caída de Superset en el log: un error de requests con la cadena
# de causas (y varios proxies) puede ocupar pantallas.
MAX_MOTIVO = 300


def _recortar(texto: str, n: int = MAX_MOTIVO) -> str:
    return texto if len(texto) <= n else texto[:n - 1] + "…"


def _guardar(conn, rep, fecha, conceptos, fuente, *, force: bool) -> None:
    """Snapshotea los conceptos del mes.

    Una línea por MES con el crudo procesado (la magnitud que se sigue); los 36 conceptos se
    cuentan con `tally`. Con `--all` son 199 x 36 y una línea por concepto haría ilegible el log.
    """
    for serie, valor in sorted(conceptos.items()):
        rep.tally(db.insert_if_changed(
            conn, table=config.TABLE, key_cols=config.KEY_COLS,
            key_vals=[serie, fecha], value_cols=config.VALUE_COLS,
            row={"valor": float(valor)},
            estado="definitivo", fuente=fuente, force=force,
        ))
    crudo = sum(v for s, v in conceptos.items() if config.TIPO_POR_SERIE.get(s) == "crudo")
    total = sum(conceptos.values())
    rep.info(f"{fecha:%Y-%m}  conceptos={len(conceptos)}  crudo={crudo:,.0f} "
             f"({crudo / total * 100:.1f}% del total)".replace(",", "."))


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(
        prog="etl refinacion",
        description="ETL de insumos procesados por las refinerias (Sec. Energía)")
    ap.add_argument("--month", help="mes puntual YYYY-MM (ignora --months-back)")
    ap.add_argument("--months-back", type=int,
                    help="últimos N meses a revisar (override de la ventana auto)")
    ap.add_argument("--all", action="store_true",
                    help="procesar todos los meses que trae la fuente (backfill inicial)")
    ap.add_argument("--force", action="store_true", help="insertar aunque no cambie")
    args = ap.parse_args(argv)
    urllib3.disable_warnings()  # cert incompleto de estadisticas.energia.gob.ar (verify=False)

    conn = db.get_conn()
    try:
        rep = report.Report("refinacion", "run")
        try:
            datos, desconocidos = source.get_insumos()
        except Exception as e:
            rep.error(f"no se pudo leer la fuente: {source.RUTAS.sanitize(e)}")
            rep.summary()
            return
        fuente = source.ultima_fuente
        descartado = None
        if fuente == source.FUENTE_ZIP:
            # El zip trae el mismo dato (verificado exacto): servir de él NO es falla. Se deja
            # constancia de por qué cayó Superset. `falla_superset` ya viene sanitizado; se
            # recorta DESPUÉS, para no cortar un secreto a la mitad.
            rep.info(f"Superset no respondió ({_recortar(source.falla_superset or '')}); "
                     "sirvió el zip de respaldo")
            lz = source.lectura_zip
            if lz is not None:
                rep.info(f"zip: {lz.registros:_} registros, {lz.omitidos:_} omitidos sin "
                         f"cantidad o concepto, {lz.rectificados:_} rectificados"
                         .replace("_", "."))
                c = lz.control
                if c is not None:
                    detalle = (f"crudo procesado al {c.cociente:.1%} de {c.referencia} "
                               f"(umbral {source.UMBRAL_VOLUMEN:.0%})")
                    if c.descartado:
                        # No es falla: el mes vuelve a entrar cuando el zip lo traiga completo.
                        descartado = c.mes
                        rep.note(f"{c.mes:%Y-%m}", f"descartado por incompleto: {detalle}")
                    else:
                        rep.info(f"último mes del zip {c.mes:%Y-%m}: {detalle}")
        else:
            rep.info(f"ruta: {source.RUTAS.ultima}")

        # Un concepto fuera del catálogo SE GUARDA igual (perder el dato es peor) pero se reporta
        # como falla: si es crudo, hasta clasificarlo queda fuera de `crudo_procesado` y lo
        # subestima en silencio.
        for c in sorted(desconocidos):
            rep.error(f"concepto fuera del catálogo: {c!r} — sumarlo a config.CATALOGO y al seed "
                      f"de la dimensión, o va a quedar fuera de los agregados")

        if args.all:
            hoy = dt.date.today()
            months = window.month_range(min(datos), dt.date(hoy.year, hoy.month, 1))
        else:
            months = window.target_months(conn, table=config.TABLE, month=args.month,
                                          months_back=args.months_back)
        rep.info(f"fuente: {source.NOMBRES[fuente]} (insumos a refineria) | la fuente trae "
                 f"{len(datos)} meses ({min(datos):%Y-%m}..{max(datos):%Y-%m}) | ventana: "
                 f"{months[0]:%Y-%m}..{months[-1]:%Y-%m}")

        # El zip arranca en 2020: antes de eso no es "no publicado", la fuente no llega.
        inicio = source.INICIO_ZIP if fuente == source.FUENTE_ZIP else source.INICIO
        for fecha in months:
            conceptos = datos.get(fecha)
            if not conceptos:
                # El mes descartado por volumen ya quedó anotado arriba.
                if fecha >= inicio and fecha != descartado:
                    rep.note(f"{fecha:%Y-%m}", "no publicado")
                continue
            _guardar(conn, rep, fecha, conceptos, fuente, force=args.force)
        rep.summary()
    finally:
        conn.close()


if __name__ == "__main__":
    main()
