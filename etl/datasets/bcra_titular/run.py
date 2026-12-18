"""ETL mensual: préstamos y depósitos del sector público por tipo de titular (API del BCRA).

Flujo:
  1. Baja el catálogo de la API y lo valida contra la grilla de `config` (si no cierra, no se
     carga nada). Actualiza `etl_bcra_titular_series` con lo que dice la API.
  2. Baja las 120 series (199..318) en la ventana de la corrida: historia completa si la tabla
     está vacía o con `--all`; si no, los últimos `--relectura` meses (revisiones del BCRA).
  3. Valida escala (id 209) y sumas (total = tipos, desde 2000-01). Un mes que no cierra no se
     carga y queda como `rep.error`.
  4. Inserta. Backfill (tabla vacía): `bulk_insert` en una transacción. Incremental:
     comparación en memoria contra el último snapshot de cada clave y `bulk_insert` de nuevas y
     cambiadas (como embi: `insert_if_changed` haría ~5.000 SELECT+COMMIT por corrida y no
     escribe NULL). Un mes de la ventana que la API dejó de devolver entra con valor NULL.

Append-only: una revisión del BCRA entra como snapshot nuevo sin pisar el anterior. Sin X-13
(son saldos, la mayoría con ceros e intermitentes).

Flags:
  --all            historia completa (desde 1989-12).
  --relectura N    meses hacia atrás a releer en incremental (default: config.RELECTURA_MESES).
  --force          insertar snapshot aunque no haya cambiado.
"""
from __future__ import annotations

import argparse
import datetime as dt
import time

from etl.core import db, report
from . import config, source


def _restar_meses(f: dt.date, n: int) -> dt.date:
    y, m = f.year, f.month - n
    while m < 1:
        y, m = y - 1, m + 12
    return dt.date(y, m, 1)


def ventana(*, vacia: bool, todo: bool, hoy: dt.date, relectura: int) -> tuple[dt.date, dt.date]:
    """(desde, hasta) de la corrida. hasta = fin del mes en curso."""
    hasta = source.fin_de_mes(hoy)
    if vacia or todo:
        return config.INICIO, hasta
    return _restar_meses(hoy, relectura), hasta


def filas_a_cargar(datos: dict[int, dict[dt.date, float]],
                   previos: dict[tuple[int, dt.date], float | None], *, force: bool = False,
                   excluir: set[dt.date] | frozenset = frozenset()
                   ) -> tuple[list[tuple[int, dt.date, float | None]], dict[str, int]]:
    """(filas nuevas, cambiadas o borradas, conteo por status) contra el último snapshot.

    Misma semántica que `db.insert_if_changed` (append-only, dedup por clave), en memoria. Una
    clave de `previos` con valor vigente no nulo que la API ya no devuelve entra con valor NULL
    ("borrado"), salvo los meses de `excluir` (no se cargan: no cerraron las sumas). `previos`
    tiene que venir acotado a la ventana pedida, con las 120 series bajadas enteras.
    """
    filas, cuenta = [], {"nuevo": 0, "actualizado": 0, "sin_cambios": 0, "borrado": 0}
    for i in sorted(datos):
        for f in sorted(datos[i]):
            v = datos[i][f]
            clave = (i, f)
            if clave not in previos:
                cuenta["nuevo"] += 1
            elif force or db._changed({"valor": previos[clave]}, {"valor": v}, ["valor"], 1e-6):
                cuenta["actualizado"] += 1
            else:
                cuenta["sin_cambios"] += 1
                continue
            filas.append((i, f, v))
    for (i, f), v in sorted(previos.items()):
        # Serie entera vacía en esta lectura: no es un borrado de celdas sino una falla de
        # la fuente (respuesta vacía, código renombrado); no se marca, la informa el run.
        if not datos.get(i):
            continue
        if v is not None and f not in excluir and f not in datos.get(i, {}):
            cuenta["borrado"] += 1
            filas.append((i, f, None))
    return filas, cuenta


def _previos(conn, desde: dt.date, hasta: dt.date) -> dict[tuple[int, dt.date], float | None]:
    with conn.cursor() as cur:
        cur.execute(f"select distinct on (id_variable, date) id_variable, date, valor "
                    f"from {config.TABLE} where estado = %s and date between %s and %s "
                    f"order by id_variable, date, ingested_at desc",
                    (config.ESTADO, desde, hasta))
        return {(i, f): (None if v is None else float(v)) for i, f, v in cur.fetchall()}


def actualizar_catalogo(conn, catalogo: dict[int, dict]) -> None:
    grilla = config.grilla()
    filas = []
    for i in config.IDS:
        g, r = grilla[i], catalogo[i]
        filas.append((i, r.get("descripcion"), r.get("categoria"), r.get("tipoSerie"),
                      r.get("periodicidad"), g["concepto"], g["moneda"], config.UNIDAD,
                      r.get("unidadExpresion"), g["titular"], g["titular_nombre"],
                      g["tipo_deposito"], r.get("primerFechaInformada"),
                      r.get("ultFechaInformada"), g["orden"]))
    with conn.cursor() as cur:
        cur.executemany(
            f"""insert into {config.CATALOG_TABLE} (id_variable, descripcion, categoria,
                  tipo_serie, periodicidad, concepto, moneda, unidad, unidad_api, titular,
                  titular_nombre, tipo_deposito, primer_fecha, ult_fecha_api, orden,
                  actualizado_at)
                values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, now())
                on conflict (id_variable) do update set
                  descripcion = excluded.descripcion, categoria = excluded.categoria,
                  tipo_serie = excluded.tipo_serie, periodicidad = excluded.periodicidad,
                  concepto = excluded.concepto, moneda = excluded.moneda,
                  unidad = excluded.unidad, unidad_api = excluded.unidad_api,
                  titular = excluded.titular, titular_nombre = excluded.titular_nombre,
                  tipo_deposito = excluded.tipo_deposito, primer_fecha = excluded.primer_fecha,
                  ult_fecha_api = excluded.ult_fecha_api, orden = excluded.orden,
                  actualizado_at = now()""", filas)
    conn.commit()


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="etl bcra_titular",
                                 description="Préstamos y depósitos del sector público por "
                                             "tipo de titular (API BCRA, mensual)")
    ap.add_argument("--all", action="store_true", help="historia completa (desde 1989-12)")
    ap.add_argument("--relectura", type=int, default=config.RELECTURA_MESES, metavar="N",
                    help=f"meses a releer en incremental (default: {config.RELECTURA_MESES})")
    ap.add_argument("--force", action="store_true", help="insertar aunque no cambie")
    args = ap.parse_args(argv)
    if args.relectura < 1:
        ap.error("--relectura tiene que ser >= 1")

    rep = report.Report("bcra_titular", "run")
    conn = db.get_conn()
    try:
        try:
            catalogo = source.get_catalogo()
        except Exception as e:  # noqa: BLE001
            rep.error(f"catálogo de la API: {type(e).__name__}: {e}")
            rep.summary()
            return
        errores = source.validar_catalogo(catalogo)
        if errores:
            for e in errores:
                rep.error(f"catálogo: {e}")
            rep.error("la grilla 199..318 no coincide con la API: no se carga nada")
            rep.summary()
            return
        actualizar_catalogo(conn, catalogo)

        vacia = db.last_date(conn, table=config.TABLE) is None
        desde, hasta = ventana(vacia=vacia, todo=args.all, hoy=dt.date.today(),
                               relectura=args.relectura)
        rep.info(f"ventana {desde}..{hasta} ({'historia completa' if vacia or args.all else 'incremental'})")

        datos: dict[int, dict[dt.date, float]] = {}
        for n, i in enumerate(config.IDS):
            time.sleep(config.PAUSA)
            try:
                datos[i] = source.get_serie(i, desde, hasta)
            except Exception as e:  # noqa: BLE001
                rep.error(f"id {i}: {type(e).__name__}: {e}")
        if len(datos) < len(config.IDS):
            rep.error(f"faltan {len(config.IDS) - len(datos)} series: no se carga nada "
                      "(las sumas no se pueden controlar)")
            rep.summary()
            return

        escala = source.validar_escala(datos)
        if escala:
            rep.error(escala + ": no se carga nada")
            rep.summary()
            return

        malos = source.validar_sumas(datos)
        for f in sorted(malos):
            rep.error(f"{f:%Y-%m} no se carga: {' | '.join(malos[f][:4])}"
                      + (f" (y {len(malos[f]) - 4} más)" if len(malos[f]) > 4 else ""))
        datos = {i: {f: v for f, v in s.items() if f not in malos} for i, s in datos.items()}

        previos = {} if vacia else _previos(conn, desde, hasta)
        vacias = sorted({i for i, _ in previos if not datos.get(i)})
        if vacias:
            rep.error(f"{len(vacias)} series vinieron vacías y tenían datos en la ventana: "
                      f"{vacias[:10]}; no se marcan como borradas")
        filas, cuenta = filas_a_cargar(datos, previos, force=args.force, excluir=set(malos))
        rows = [(i, f, v, config.ESTADO, source.url_serie(i)) for i, f, v in filas]
        db.bulk_insert(conn, table=config.TABLE,
                       cols=["id_variable", "date", "valor", "estado", "fuente"], rows=rows)
        for status, n in cuenta.items():
            if status == "borrado":
                rep.sumar("desaparecidas", n)
                continue
            for _ in range(n):
                rep.tally(status)
        fechas = sorted({f for s in datos.values() for f in s})
        if fechas:
            ult = fechas[-1]
            rep.info(f"meses leídos {fechas[0]:%Y-%m}..{ult:%Y-%m} | id 209 al {ult}: "
                     f"{datos[209].get(ult, float('nan')):,.0f} ARS millones")
        rep.summary()
    finally:
        conn.close()


if __name__ == "__main__":
    main()
