"""ETL diario de depósitos y obligaciones del sistema financiero (planillas depAAAA.xls del BCRA).

Cada planilla trae el año entero, y el BCRA rectifica días ya publicados con frecuencia (ver
hoja Observaciones): cada corrida relee el año en curso completo, y en enero también el
anterior. `--all` carga desde config.ANIO_DESDE (2000) hasta hoy.

Por año: baja, parsea las tres hojas (ver `source.py`), controla la identidad total ML+ME = ML
+ ME x tipo de cambio en cada sector y día (si no cierra, el año no se carga: es la señal de
columnas corridas), actualiza el catálogo y carga.

Carga como embi: lee el último snapshot de las claves del rango de fechas del año, compara en
memoria (`db._changed`) y manda nuevas y cambiadas por un solo `bulk_insert` (~100.000 filas
por año: `insert_if_changed` serían 100.000 SELECT+COMMIT, y además no escribe NULL). Una
celda que se vació dentro del rango del año releído entra como snapshot con valor NULL.

Sin X-13: son saldos diarios.

Flags:
  --all          todos los años desde 2000.
  --anio AAAA    un año (repetible).
  --force        insertar snapshot aunque no haya cambiado.
"""
from __future__ import annotations

import argparse
import datetime as dt
import time

from etl.core import db, report
from . import config, source


def anios_a_correr(*, vacia: bool, todo: bool, anios: list[int] | None,
                   hoy: dt.date) -> list[int]:
    if anios:
        return sorted(set(anios))
    if vacia or todo:
        return list(range(config.ANIO_DESDE, hoy.year + 1))
    return [hoy.year - 1, hoy.year] if hoy.month == 1 else [hoy.year]


def _previos(conn, desde: dt.date, hasta: dt.date) -> dict[tuple[str, dt.date], float | None]:
    with conn.cursor() as cur:
        cur.execute(f"select distinct on (serie, date) serie, date, valor from {config.TABLE} "
                    f"where estado = %s and date between %s and %s "
                    f"order by serie, date, ingested_at desc", (config.ESTADO, desde, hasta))
        return {(s, f): (None if v is None else float(v)) for s, f, v in cur.fetchall()}


def comparar(datos: dict[str, dict[dt.date, float]],
             previos: dict[tuple[str, dt.date], float | None], *, force: bool = False):
    """(filas (serie, fecha, valor) nuevas, cambiadas o borradas, conteo por status).

    Misma semántica que `db.insert_if_changed` (append-only, dedup contra el último snapshot de
    la clave), pero en memoria y para un solo `bulk_insert`. Además, una clave de `previos` con
    valor vigente no nulo que la planilla ya no trae (celda vacía) entra como snapshot con valor
    NULL ("borrado"): si no, el valor viejo quedaría vigente para siempre. `previos` tiene que
    venir acotado al rango de fechas de una planilla parseada entera (ver `procesar_anio`).
    """
    filas, cuenta = [], {"nuevo": 0, "actualizado": 0, "sin_cambios": 0, "borrado": 0}
    for serie in sorted(datos):
        for f in sorted(datos[serie]):
            v = datos[serie][f]
            if (serie, f) not in previos:
                cuenta["nuevo"] += 1
            elif force or db._changed({"valor": previos[(serie, f)]}, {"valor": v},
                                      ["valor"], 1e-6):
                cuenta["actualizado"] += 1
            else:
                cuenta["sin_cambios"] += 1
                continue
            filas.append((serie, f, v))
    for (serie, f), v in sorted(previos.items()):
        # Serie entera vacía en esta lectura: no es un borrado de celdas sino una falla de
        # la fuente (respuesta vacía, código renombrado); no se marca, la informa el run.
        if not datos.get(serie):
            continue
        if v is not None and f not in datos.get(serie, {}):
            cuenta["borrado"] += 1
            filas.append((serie, f, None))
    return filas, cuenta


def actualizar_catalogo(conn, catalogo: dict[str, dict], anio: int, hojas: dict[str, str]):
    """Upsert de las series con datos en el año. El rótulo, la moneda y la unidad sólo se pisan
    con los de un año igual o más nuevo (el rótulo vigente es el de la planilla más reciente
    en la que la columna tiene datos)."""
    filas = [(cod, c["sector"], hojas[c["sector"]], c["moneda"], c["unidad"], c["rotulo"],
              c["columna"], anio)
             for cod, c in sorted(catalogo.items()) if c["con_datos"]]
    with conn.cursor() as cur:
        cur.executemany(
            f"""insert into {config.CATALOG_TABLE}
                  (serie, sector, hoja, moneda, unidad, rotulo, columna, anio_rotulo,
                   actualizado_at)
                values (%s,%s,%s,%s,%s,%s,%s,%s, now())
                on conflict (serie) do update set
                  sector = excluded.sector, hoja = excluded.hoja, moneda = excluded.moneda,
                  unidad = excluded.unidad,
                  rotulo = coalesce(excluded.rotulo, {config.CATALOG_TABLE}.rotulo),
                  columna = excluded.columna, anio_rotulo = excluded.anio_rotulo,
                  actualizado_at = now()
                where excluded.anio_rotulo >= {config.CATALOG_TABLE}.anio_rotulo""", filas)
    conn.commit()


def procesar_anio(conn, anio: int, *, rep, force: bool, hoy: dt.date) -> None:
    u = source.url(anio)
    try:
        hojas = source.parse(source.bajar(anio))
    except source.NoPublicado:
        if anio == hoy.year and hoy.month == 1:
            rep.info(f"{anio}: {u} todavía no publicado (404)")
        else:
            rep.error(f"{anio}: {u} no existe (404)")
        return
    except Exception as e:  # noqa: BLE001 — descarga o parseo: falla del año, sigue el resto
        rep.error(f"{anio}: {type(e).__name__}: {e}")
        return

    malos = {s: source.identidad(d, tc, s) for s, (d, _, tc) in hojas.items()}
    malos = {s: m for s, m in malos.items() if m}
    if malos:
        for s, m in malos.items():
            rep.error(f"{anio} {s}: total ML+ME no cierra con ML + ME x TC en {len(m)} días "
                      f"({'; '.join(m[:3])}): el año no se carga")
        return

    datos = {cod: serie for d, _, _ in hojas.values() for cod, serie in d.items() if serie}
    fechas = sorted({f for s in datos.values() for f in s})
    if not fechas:
        rep.error(f"{anio}: la planilla no trae fechas")
        return
    for _, cat, _ in hojas.values():
        actualizar_catalogo(conn, cat, anio, {v: k for k, v in config.HOJAS.items()})

    previos = _previos(conn, fechas[0], fechas[-1])
    vacias = sorted({c for c, _ in previos if not datos.get(c)})
    if vacias:
        rep.error(f"{anio}: {len(vacias)} series con datos en la base vinieron vacías en la "
                  f"planilla: {vacias[:10]}; no se marcan como borradas")
    filas, cuenta = comparar(datos, previos, force=force)
    db.bulk_insert(conn, table=config.TABLE,
                   cols=["serie", "date", "valor", "estado", "fuente"],
                   rows=[(s, f, v, config.ESTADO, u) for s, f, v in filas])
    for status, n in cuenta.items():
        if status == "borrado":
            rep.sumar("desaparecidas", n)
            continue
        for _ in range(n):
            rep.tally(status)
    rep.info(f"{anio}: {len(fechas)} días {fechas[0]}..{fechas[-1]}, {len(datos)} series | "
             f"nuevos={cuenta['nuevo']} actualizados={cuenta['actualizado']} "
             f"sin_cambios={cuenta['sin_cambios']} borrados={cuenta['borrado']}")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="etl bcra_depositos",
                                 description="Depósitos y obligaciones diarios (BCRA depAAAA.xls)")
    ap.add_argument("--all", action="store_true",
                    help=f"todos los años desde {config.ANIO_DESDE}")
    ap.add_argument("--anio", type=int, action="append", metavar="AAAA", help="un año (repetible)")
    ap.add_argument("--force", action="store_true", help="insertar aunque no cambie")
    args = ap.parse_args(argv)
    hoy = dt.date.today()
    if args.anio and any(a < config.ANIO_DESDE or a > hoy.year for a in args.anio):
        ap.error(f"--anio fuera de rango ({config.ANIO_DESDE}..{hoy.year})")

    rep = report.Report("bcra_depositos", "run")
    conn = db.get_conn()
    try:
        vacia = db.last_date(conn, table=config.TABLE) is None
        anios = anios_a_correr(vacia=vacia, todo=args.all, anios=args.anio, hoy=hoy)
        rep.info(f"años: {anios[0]}..{anios[-1]} ({len(anios)})")
        for n, anio in enumerate(anios):
            if n:
                time.sleep(config.PAUSA)
            procesar_anio(conn, anio, rep=rep, force=args.force, hoy=hoy)
        rep.summary()
    finally:
        conn.close()


if __name__ == "__main__":
    main()
