"""ETL incremental de ventas de derivados al mercado interno (Sec. Energía -> Supabase).

Un solo POST trae los 51 productos por mes desde 2010-01, así que se baja una vez y la ventana
de meses se aplica en memoria (ver `source.py`). Si Superset falla, la serie sale del zip de
argentina.gob.ar (desde 2020-01) y la columna `fuente` guarda esa URL.

Los totales (`gasoil_mas_nafta`, `gasoil`, `nafta`, ...) NO se guardan como filas: se derivan en
la vista `etl_ventas_combustibles_totales`, que es lo que permite redefinir un total sin backfill.

Al final, sólo si hubo datos nuevos, desestacionaliza `gasoil`, `nafta`, `glp` y `asfaltos`
(X-13) leyendo de la vista `_actual`, que une el grano con esos totales derivados.
`gasoil_mas_nafta` NO se ajusta directo: se deriva sumando las dos componentes ajustadas, porque
tienen estacionalidad opuesta y el ajuste directo del agregado rompería la identidad.
`asfaltos` es el único producto suelto que se ajusta, porque ningún agregado lo representa
(ver `etl/series_desest.toml` y `schema.sql`).

Flags:
  --month YYYY-MM        procesar solo ese mes
  --months-back N        últimos N meses a revisar (override de la ventana auto)
  --all                  procesar todos los meses que trae la fuente (backfill inicial)
  --force                insertar snapshot aunque no haya cambiado
  --no-desest            saltear la desestacionalización X-13
  --x13-out DIR          guardar la salida completa de X-13 en DIR

Para recalcular la desest SIN bajar nada: `python -m etl redesest ventas_combustibles`.
"""
from __future__ import annotations

import argparse
import datetime as dt

import urllib3

from etl.core import db, desest_params, report, seasonal, window
from . import config, source

# Largo máximo del motivo de la caída de Superset en el log: un error de requests con la cadena
# de causas (y varios proxies) puede ocupar pantallas.
MAX_MOTIVO = 300


def _recortar(texto: str, n: int = MAX_MOTIVO) -> str:
    return texto if len(texto) <= n else texto[:n - 1] + "…"


def _guardar(conn, rep, fecha, productos, fuente, *, force: bool) -> None:
    """Snapshotea los productos del mes.

    Se imprime UNA línea por mes con el total en m3 (la magnitud que se sigue) y los 51
    productos se cuentan con `tally`: con `--all` son 199 meses x 51 series y una línea por
    serie dejaría el log inservible. Los contadores del `resumen [...]` los incluyen igual.
    """
    for serie, valor in sorted(productos.items()):
        rep.tally(db.insert_if_changed(
            conn, table=config.TABLE, key_cols=config.KEY_COLS,
            key_vals=[serie, fecha], value_cols=config.VALUE_COLS,
            row={"valor": float(valor)},
            estado="definitivo", fuente=fuente, force=force,
        ))
    m3 = sum(v for s, v in productos.items()
             if config.UNIDAD_POR_SERIE.get(s) == "(m3)")
    rep.info(f"{fecha:%Y-%m}  productos={len(productos)}  total_m3={m3:,.0f}".replace(",", "."))


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(
        prog="etl ventas_combustibles",
        description="ETL de ventas de derivados al mercado interno (Sec. Energía)")
    ap.add_argument("--month", help="mes puntual YYYY-MM (ignora --months-back)")
    ap.add_argument("--months-back", type=int,
                    help="últimos N meses a revisar (override de la ventana auto)")
    ap.add_argument("--all", action="store_true",
                    help="procesar todos los meses que trae la fuente (backfill inicial)")
    ap.add_argument("--force", action="store_true", help="insertar aunque no cambie")
    ap.add_argument("--no-desest", action="store_true",
                    help="saltear la desestacionalización X-13")
    ap.add_argument("--x13-out", metavar="DIR",
                    help="guardar la salida de X-13 (html/factores/diagnósticos) en DIR")
    args = ap.parse_args(argv)
    urllib3.disable_warnings()  # cert incompleto de estadisticas.energia.gob.ar (verify=False)

    conn = db.get_conn()
    try:
        rep = report.Report("ventas_combustibles", "run")
        try:
            datos, desconocidos = source.get_ventas()
        except Exception as e:
            rep.error(f"no se pudo leer la fuente: {source.RUTAS.sanitize(e)}")
            rep.summary()
            return
        fuente = source.ultima_fuente
        descartado = None
        if fuente == source.FUENTE_ZIP:
            # El zip trae el mismo dato (verificado exacto): servir de él NO es falla. Se deja
            # constancia de por qué cayó Superset para que se vea en el log. `falla_superset`
            # ya viene sanitizado; se recorta DESPUÉS, para no cortar un secreto a la mitad.
            rep.info(f"Superset no respondió ({_recortar(source.falla_superset or '')}); "
                     "sirvió el zip de respaldo")
            lz = source.lectura_zip
            if lz is not None:
                rep.info(f"zip: {lz.registros:,} registros, {lz.omitidos:,} omitidos sin "
                         f"cantidad o producto".replace(",", "."))
                c = lz.control
                if c is not None:
                    detalle = (f"volumen m3 refinados al {c.cociente:.1%} de {c.referencia} "
                               f"(umbral {source.UMBRAL_VOLUMEN:.0%})")
                    if c.descartado:
                        # No es falla: el mes vuelve a entrar cuando el zip lo traiga completo.
                        descartado = c.mes
                        rep.note(f"{c.mes:%Y-%m}", f"descartado por incompleto: {detalle}")
                    else:
                        rep.info(f"último mes del zip {c.mes:%Y-%m}: {detalle}")
        else:
            rep.info(f"ruta: {source.RUTAS.ultima}")

        # Un producto que no está en el catálogo SE GUARDA igual (perder el dato es peor) pero
        # se reporta como falla: si es un refinado nuevo, hasta que se lo clasifique queda fuera
        # de los totales y los subestima en silencio.
        for p in sorted(desconocidos):
            rep.error(f"producto fuera del catálogo: {p!r} — sumarlo a config.CATALOGO y al "
                      f"seed de la dimensión, o va a quedar fuera de los totales")

        if args.all:
            hoy = dt.date.today()
            months = window.month_range(min(datos), dt.date(hoy.year, hoy.month, 1))
        else:
            months = window.target_months(conn, table=config.TABLE, month=args.month,
                                          months_back=args.months_back)
        rep.info(f"fuente: {source.NOMBRES[fuente]} | la fuente trae {len(datos)} meses "
                 f"({min(datos):%Y-%m}..{max(datos):%Y-%m}) | ventana: "
                 f"{months[0]:%Y-%m}..{months[-1]:%Y-%m}")

        # El zip arranca en 2020: antes de eso no es "no publicado", la fuente no llega.
        inicio = source.INICIO_ZIP if fuente == source.FUENTE_ZIP else source.INICIO
        for fecha in months:
            productos = datos.get(fecha)
            if not productos:
                # Antes del inicio no es "no publicado", es que la fuente no llega hasta ahí.
                # El mes descartado por volumen ya quedó anotado arriba.
                if fecha >= inicio and fecha != descartado:
                    rep.note(f"{fecha:%Y-%m}", "no publicado")
                continue
            _guardar(conn, rep, fecha, productos, fuente, force=args.force)
        rep.summary()

        if args.no_desest:
            pass
        elif not rep.changed:
            print("sin datos nuevos: no se desestacionaliza")
        else:
            seasonal.run_desest(conn, "ventas_combustibles",
                                desest_params.build_jobs("ventas_combustibles",
                                                         keep_dir=args.x13_out))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
