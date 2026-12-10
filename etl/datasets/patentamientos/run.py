"""ETL incremental de patentamientos 4W (DNRPA: agregado + microdatos).

Regla de fuentes (README *La fuente de patentamientos*):
  - `total_mercado` = agregado de inscripciones iniciales de la DNRPA (total país), en TODO el
    histórico, con `fuente = config.FUENTE_AGREGADO`;
  - las 6 series de detalle = microdatos clasificados con el mapeo, `fuente = config.FUENTE_MICRO`.
  Un mes que está en el agregado y todavía no en el microdato carga sólo total_mercado; el
  detalle de ese mes es "no publicado", no una falla.

Cada corrida:
  1. descubre por la API de CKAN el agregado y los recursos de microdatos (si uno de los dos
     falla, el otro se carga igual y la corrida falla);
  2. total_mercado: snapshotea todos los meses del agregado desde `config.HISTORY_START` (el
     agregado es un solo CSV con todo el histórico: así una revisión vieja también entra);
  3. detalle: relee el año corriente y el anterior (más cualquier ZIP viejo que CKAN marque como
     modificado hace poco, ver `years_to_read`): la DNRPA rehace archivos ya publicados;
  4. cuenta y clasifica las filas con `mapping.toml` / `mapping_types.csv`;
  5. controla cada mes del detalle contra el agregado (conteo de filas y brecha del detalle) y
     contra el umbral de tipos desconocidos;
  6. snapshotea con `insert_if_changed` (estado='definitivo', `fuente` fija por recurso y en
     `parametros` la URL del recurso, y en el detalle la versión del mapeo). Una revisión de la
     DNRPA queda como snapshot nuevo; si nada cambió, no se escribe nada;
  7. si hubo datos nuevos o revisados, desestacionaliza (X-13): cada serie hasta su último mes.

Rezago: el agregado sale ~2 días después del cierre del mes; el microdato ~1 semana, y llegó a
tardar 5-10 semanas. Un mes que todavía no está es "no publicado" (no falla); un mes que falta
ANTES del último publicado del mismo recurso es un hueco y sí falla.

El histórico completo (2018-01 en adelante) se recarga con
`python -m etl patentamientos load-history` (ver load_history.py).

Flags:
  --force        insertar snapshot aunque no haya cambiado
  --no-desest    saltear la desestacionalización X-13
  --x13-out DIR  guardar la salida completa de X-13 en DIR
"""
from __future__ import annotations

import argparse
import datetime as dt
from dataclasses import dataclass, field

import pandas as pd
from psycopg2.extras import Json

from etl.core import db, desest_params, report, seasonal, window
from . import config, mapping, source


@dataclass
class MonthPlan:
    month: dt.date
    load: bool
    series: dict | None = None
    parametros: dict | None = None
    avisos: list = field(default_factory=list)   # líneas informativas
    errores: list = field(default_factory=list)  # motivos de falla (el mes no se carga)


def _parse_iso(texto: str) -> dt.date | None:
    try:
        return dt.datetime.fromisoformat(texto[:19]).date()
    except (TypeError, ValueError):
        return None


def years_to_read(resources, today: dt.date, *, history: bool) -> list[int]:
    """Años de microdatos a leer.

    - history: todos desde `config.HISTORY_START`.
    - incremental: el año corriente y el anterior SIEMPRE. El anterior porque la DNRPA lo
      revisa durante el año siguiente (2024 rehecho en mar-2025; 2025 rehecho en oct-2026), y
      porque en enero el último mes publicado es del año anterior. Además, cualquier ZIP anual
      que CKAN marque como modificado en los últimos `config.REVISION_DIAS` días.
    """
    disponibles = {r.year for r in resources}
    if history:
        return sorted(y for y in disponibles if y >= config.HISTORY_START.year)
    years = {today.year, today.year - 1}
    limite = today - dt.timedelta(days=config.REVISION_DIAS)
    for r in resources:
        mod = _parse_iso(r.last_modified)
        if r.kind == "zip" and mod and mod >= limite:
            years.add(r.year)
    return sorted(y for y in years if y in disponibles and y >= config.HISTORY_START.year)


def _in_period(r: source.Resource, month: dt.date) -> bool:
    """El mes cae en el período propio del recurso: su año (ZIP) o su año y mes (CSV)."""
    if month.year != r.year:
        return False
    return r.month is None or month.month == r.month


def collect(resources, years, *, fetch=source.download):
    """(claves agregadas, {mes: Resource de origen}, {archivo: filas fuera de período}).

    Por año se lee el ZIP y, si hay CSVs mensuales del mismo año, cada uno reemplaza a su mes
    del ZIP cuando el ZIP no lo trae o cuando el CSV es más nuevo (según CKAN).

    De cada recurso sólo cuentan las filas cuyo mes (`tramite_fecha`) cae en su propio período
    y es >= `config.HISTORY_START`. Una fila de otro mes no se suma a ese mes: el mes ya tiene
    su archivo, y sumarla dos veces (o a medias, si el otro archivo no se leyó) rompería el
    conteo. Las descartadas se devuelven para informarlas; en los archivos 2018-01..2026-09 son
    cero.
    """
    por_mes: dict[dt.date, tuple[pd.DataFrame, source.Resource]] = {}
    fuera: dict[str, int] = {}
    for year in years:
        delanio = [r for r in resources if r.year == year]
        for r in sorted(delanio, key=lambda r: (r.kind != "zip", r.month or 0)):
            nombre = r.url.rsplit("/", 1)[-1]
            df = source.read_microdata(fetch(r.url), r.kind, origen=nombre)
            for month, grupo in df.groupby("month"):
                if not _in_period(r, month) or month < config.HISTORY_START:
                    fuera[nombre] = fuera.get(nombre, 0) + int(grupo["n"].sum())
                    continue
                previo = por_mes.get(month)
                if previo is None or (r.kind == "csv" and r.last_modified > previo[1].last_modified):
                    por_mes[month] = (grupo, r)
    if not por_mes:
        return pd.DataFrame(columns=source.KEY_COLS + ["n"]), {}, fuera
    counts = pd.concat([g for g, _ in por_mes.values()], ignore_index=True)
    return counts, {m: r for m, (_, r) in por_mes.items()}, fuera


def build_plan(results: dict, origen: dict, agg: dict, m: mapping.Mapping) -> list[MonthPlan]:
    """Decide mes por mes si se carga el DETALLE, con los controles de desconocidos y del agregado.

    `agg` es el agregado ({mes: total}) o {} si no se pudo bajar (cada mes queda con aviso).
    """
    plan = []
    for month in sorted(results):
        res = results[month]
        p = MonthPlan(month=month, load=True)
        # 1) Desconocidos: siempre a la vista; por encima del umbral, el mes no se carga.
        for tipo, clave, n, ej in res.detalle_desconocidos:
            txt = "/".join(clave) if isinstance(clave, tuple) else clave
            p.avisos.append(f"desconocido ({tipo}) {txt!r}: {n} filas [{ej}]")
        umbral = m.umbral(res.filas)
        if res.desconocidas > umbral:
            p.errores.append(
                f"{res.desconocidas} filas de tipo/trámite desconocido (umbral {umbral:.0f}): "
                f"agregarlas a mapping_types.csv / mapping.toml y subir la versión")
        # 2) Control del conteo contra el agregado de la DNRPA.
        total_agg = agg.get(month)
        desvio = None
        if total_agg is None:
            p.avisos.append("sin dato en el agregado DNRPA para controlar el conteo")
        else:
            desvio = res.filas / total_agg - 1 if total_agg else float("inf")
            tope = config.AGG_EXCEPCIONES.get(month, config.AGG_FALLA)
            if abs(desvio) > tope:
                p.errores.append(f"filas {res.filas} vs agregado DNRPA {total_agg} "
                                 f"({desvio:+.2%}, tope {tope:.1%})")
            elif month in config.AGG_EXCEPCIONES and abs(desvio) > config.AGG_FALLA:
                p.avisos.append(f"desvío conocido vs agregado DNRPA {desvio:+.2%} "
                                f"(excepción medida, tope {tope:.1%})")
            elif abs(desvio) > config.AGG_AVISO:
                p.avisos.append(f"AVISO filas {res.filas} vs agregado DNRPA {total_agg} "
                                f"({desvio:+.2%})")
        # 3) Brecha del detalle (suma de segmentos) contra el agregado: no es error de conteo
        #    (lo de arriba) sino los tipos excluidos; sólo se avisa fuera de la banda medida.
        p.series = res.series()
        total_detalle = p.series[config.MAIN_SERIE]
        brecha = None
        if total_agg and total_detalle:
            brecha = total_agg / total_detalle - 1
            if (not config.BRECHA_MIN <= brecha <= config.BRECHA_MAX
                    and month not in config.AGG_EXCEPCIONES):
                p.avisos.append(f"AVISO brecha detalle vs agregado {brecha:+.2%} (suma de "
                                f"segmentos {total_detalle}, agregado {total_agg}; banda medida "
                                f"{config.BRECHA_MIN:+.1%}..{config.BRECHA_MAX:+.1%})")
        p.load = not p.errores
        r = origen[month]
        p.parametros = {
            "url": r.url, "recurso": r.name, "recurso_modificado": r.last_modified,
            "mapeo_version": m.version, "filas": res.filas, "excluidas": res.excluidas,
            "desconocidas": res.desconocidas, "agregado_dnrpa": total_agg,
            "desvio_agregado": None if desvio is None else round(desvio, 6),
            "total_detalle": total_detalle,
            "brecha_agregado": None if brecha is None else round(brecha, 6),
        }
        plan.append(p)
    return plan


def missing_months(published, first: dt.date, last: dt.date, years=None):
    """(no_publicados, huecos) entre `first` y `last` (inclusive) que no están en `published`.

    Un mes posterior al último publicado todavía no salió (no publicado). Uno anterior es un
    hueco: la DNRPA lo publicó alguna vez y ya no está, o el archivo vino incompleto.

    `years`: si se pasa, sólo se controlan los meses de esos años (los que se leyeron). El
    incremental lee años salteados (p.ej. 2021 por un ZIP rehecho, más 2025 y 2026): los meses
    de 2022-2024 no se leyeron, y no por eso faltan.
    """
    published = set(published)
    ultimo = max(published) if published else None
    no_pub, huecos = [], []
    if first > last:
        return no_pub, huecos
    for d in window.month_range(first, last):
        if d in published or (years is not None and d.year not in years):
            continue
        (huecos if ultimo and d < ultimo else no_pub).append(d)
    return no_pub, huecos


def vigentes_otra_fuente(conn) -> list:
    """(serie, date, fuente) vigentes en _actual cuya fuente NO es la esperada para la serie.

    Esperada = `config.fuente_esperada`: agregado para total_mercado, microdato para el detalle.
    Incluye SIOMAA y también un total_mercado vigente del microdato (anterior a esta regla).
    """
    with conn.cursor() as cur:
        cur.execute(f"select serie, date, fuente from {config.ACTUAL_VIEW} "
                    f"where fuente is distinct from {config.fuente_esperada_sql()} "
                    f"order by date, serie")
        return cur.fetchall()


def _keys_otra_fuente(conn) -> set:
    """(serie, date) cuya fila vigente en _actual no es de la fuente DNRPA esperada.

    Para esas claves se fuerza el insert: si el valor nuevo coincidiera con el vigente,
    insert_if_changed diría "sin_cambios" y la fila vigente seguiría con la fuente vieja.
    """
    return {(s, d) for s, d, _ in vigentes_otra_fuente(conn)}


def dnrpa_months(conn) -> dict[str, set]:
    """{serie: meses con al menos un snapshot observado de SU fuente DNRPA} (cualquier ingested_at).

    total_mercado cuenta sólo filas del agregado; el detalle, sólo filas del microdato. Un
    total_mercado del microdato (regla vieja) no cubre nada.
    """
    with conn.cursor() as cur:
        cur.execute(f"select distinct serie, date from {config.TABLE} "
                    f"where estado = %s and fuente = {config.fuente_esperada_sql()}",
                    (config.ESTADO,))
        out: dict[str, set] = {}
        for serie, d in cur.fetchall():
            out.setdefault(serie, set()).add(d)
        return out


@dataclass
class Cobertura:
    """Cobertura DNRPA por serie: cada recurso tiene su propio último mes."""
    ultimo_total: dt.date | None      # último mes de total_mercado (agregado)
    ultimo_detalle: dt.date | None    # último mes del detalle (microdato)
    faltan: dict                      # {serie: [meses faltantes]}

    @property
    def vacia(self) -> bool:
        return self.ultimo_total is None or self.ultimo_detalle is None


def coverage_gaps(months: dict[str, set], start: dt.date = config.HISTORY_START) -> Cobertura:
    """Huecos de cada serie de `start` al último mes de SU recurso.

    total_mercado se controla hasta su último mes del agregado; las 6 de detalle, hasta el último
    mes del microdato (el mismo para las 6). Que el detalle termine antes que el total NO es un
    hueco: el microdato sale después que el agregado. Sin filas de alguno de los dos recursos,
    `vacia` (el llamador lo trata como "falta load-history").
    """
    total = months.get(config.MAIN_SERIE, set())
    detalle = set().union(*(months.get(s, set()) for s in config.DETALLE))
    ultimo_total = max(total) if total else None
    ultimo_detalle = max(detalle) if detalle else None
    faltan = {}
    for serie in config.SERIES:
        ultimo = ultimo_total if serie == config.MAIN_SERIE else ultimo_detalle
        if ultimo is None:
            continue
        f = sorted(set(window.month_range(start, ultimo)) - months.get(serie, set()))
        if f:
            faltan[serie] = f
    return Cobertura(ultimo_total, ultimo_detalle, faltan)


def es_purgable(fila, cob: Cobertura) -> bool:
    """Una fila vigente de otra fuente que purge_siomaa puede borrar sin dejar hueco.

    Sólo una serie de DETALLE, de una fuente que no es la DNRPA (SIOMAA), posterior al último mes
    del microdato: el detalle termina antes y está bien. total_mercado nunca se acorta.
    """
    serie, date, fuente = fila
    return (serie in config.DETALLE and fuente not in config.FUENTES_DNRPA
            and cob.ultimo_detalle is not None and date > cob.ultimo_detalle)


# Desest que NO sale de un ajuste sobre la serie DNRPA: la fila de (serie, mes) es más vieja que
# el primer snapshot de la fuente DNRPA esperada de ese mes (agregado para total_mercado,
# microdato para el detalle), o el mes no tiene ningún observado de esa fuente. X-13 lee
# `_actual` y su UPSERT reescribe `ingested_at` de todas las fechas que ajusta, así que una
# desest posterior al primer snapshot de su mes se calculó con ese mes ya DNRPA en `_actual`. Las
# del ajuste SIOMAA son anteriores a load-history, y las de total_mercado ajustadas sobre el
# microdato son anteriores a su primer snapshot del agregado. No depende de `start` del cuadro
# X-13 (series_desest.toml): cambiarlo y correr redesest no dispara la guarda. Es `<` estricto: un
# `run` que inserta el mes y lo desestacionaliza en la misma transacción deja los dos con el
# mismo now(). Una revisión posterior de la DNRPA no mueve el primer snapshot, así que un X-13
# fallido después de una revisión no traba la guarda.
DESEST_PREVIA_SQL = (
    f"select d.date from {config.TABLE} d where d.estado = 'desestacionalizado' "
    f"and d.ingested_at < coalesce((select min(o.ingested_at) from {config.TABLE} o "
    f"where o.serie = d.serie and o.date = d.date and o.estado = %s "
    f"and o.fuente = {config.fuente_esperada_sql('o.serie')}), 'infinity')"
)


def desest_previa_dnrpa(cur) -> list:
    """Fechas (una por fila) de desest que no salen de un ajuste DNRPA (ver DESEST_PREVIA_SQL)."""
    cur.execute(DESEST_PREVIA_SQL, (config.ESTADO,))
    return [r[0] for r in cur.fetchall()]


def _meses(fechas, n=6) -> str:
    fechas = sorted(fechas)
    txt = ", ".join(f"{d:%Y-%m}" for d in fechas[:n])
    return txt + (f" ... ({len(fechas)})" if len(fechas) > n else "")


def guard_problems(conn) -> list[str]:
    """Motivos por los que el histórico vigente todavía NO es una serie DNRPA completa.

    Lista vacía = se puede cargar el incremental. Se exige:
      1. total_mercado del agregado sin huecos de `config.HISTORY_START` a su último mes, y las 6
         de detalle del microdato sin huecos de `config.HISTORY_START` al último mes del
         microdato (un load-history que quedó a medias no pasa). Que el detalle termine antes
         que el total está bien;
      2. ninguna fila vigente en _actual que no sea de la fuente DNRPA esperada de su serie, en
         NINGUNA fecha (igual que load-history y purge_siomaa). Un detalle SIOMAA posterior al
         último mes del microdato también bloquea, pero se resuelve con purge_siomaa (el detalle
         queda más corto); un total_mercado de otra fuente, con load-history;
      3. ninguna desest anterior a la serie DNRPA (`desest_previa_dnrpa`): la vigente tiene que
         venir de un X-13 corrido con el mes ya DNRPA en _actual (load-history o redesest).
    Sin esto, cargar sólo la ventana del incremental dejaría la serie con dos fuentes y un salto
    de nivel en el medio, y X-13 lo ajustaría así.
    """
    problemas = []
    cob = coverage_gaps(dnrpa_months(conn))
    if cob.vacia:
        falta = [n for n, u in (("total_mercado del agregado", cob.ultimo_total),
                                ("detalle del microdato", cob.ultimo_detalle)) if u is None]
        return [f"no hay filas DNRPA de {' ni de '.join(falta)}: falta "
                f"`python -m etl patentamientos load-history`"]
    for serie, meses in cob.faltan.items():
        problemas.append(f"{serie}: faltan meses DNRPA {_meses(meses)}")
    otras = vigentes_otra_fuente(conn)
    purgables = [f for f in otras if es_purgable(f, cob)]
    resto = [f for f in otras if not es_purgable(f, cob)]
    with conn.cursor() as cur:
        viejas = desest_previa_dnrpa(cur)
    if resto:
        problemas.append(f"{len(resto)} filas vigentes en _actual que no son de la fuente DNRPA "
                         f"esperada ({_meses({f[1] for f in resto})})")
    if purgables:
        problemas.append(f"{len(purgables)} filas de detalle de otra fuente después del último "
                         f"mes del microdato ({cob.ultimo_detalle:%Y-%m}): falta `python -m "
                         f"etl.datasets.patentamientos.purge_siomaa --yes` "
                         f"({_meses({f[1] for f in purgables})})")
    if viejas:
        problemas.append(f"{len(viejas)} filas desest anteriores a la serie DNRPA (falta "
                         f"`python -m etl redesest patentamientos`) ({_meses(set(viejas))})")
    return problemas


def run_desest(conn, rep, *, keep_dir=None) -> list[dict]:
    """X-13 de las 7 series. En este dataset un salteo por huecos o serie corta es FALLA.

    Cada serie se ajusta hasta su propio último mes (el job filtra por `serie`): total_mercado
    hasta el último mes del agregado, el detalle hasta el último del microdato. Que el detalle
    sea más corto no es un salteo ni una falla.

    El núcleo trata los huecos como salteo por diseño, pero acá significa que la serie DNRPA
    quedó incompleta, y entonces la desest vieja seguiría vigente para esas fechas sin aviso. El
    salteo por falta de X-13 (`X13PATH`) sigue siendo un salteo, como en el resto del repo.
    """
    resultados = []
    for tag, kwargs in desest_params.build_jobs("patentamientos", keep_dir=keep_dir):
        try:
            res = seasonal.deseasonalize(conn, **kwargs)
        except Exception as e:  # DB caída, etc. -> el reporte lo cuenta como falla
            res = {"tag": tag, "status": "error", "n": 0, "mode": None, "reason": str(e),
                   "outdir": None}
        resultados.append(res)
    seasonal.run_desest(conn, "patentamientos", [], extra=resultados)
    for res in resultados:
        motivo = res.get("reason") or ""
        if res["status"] == "skipped" and ("huecos" in motivo or "serie corta" in motivo):
            rep.error(f"desest {res['tag']} salteada ({motivo}): la serie DNRPA está incompleta")
    return resultados


def load_total(conn, rep, agg: dict, agg_res: source.Resource, *, mes_actual: dt.date,
               forzar: set, force: bool, verbose: bool) -> None:
    """total_mercado desde el agregado: todos sus meses desde `config.HISTORY_START`.

    Se snapshotea el histórico entero en cada corrida (un CSV, ~100 meses): una revisión vieja
    de la DNRPA entra sola y, si nada cambió, `insert_if_changed` no escribe. Un mes que falta
    antes del último del agregado es hueco (falla); después, no publicado.
    """
    params = {"url": agg_res.url, "recurso": agg_res.name,
              "recurso_modificado": agg_res.last_modified}
    meses = sorted(d for d in agg if config.HISTORY_START <= d < mes_actual)
    for d in sorted(d for d in agg if d >= mes_actual):
        rep.info(f"{d:%Y-%m}: mes en curso en el agregado, se ignora")
    cambios = 0
    for d in meses:
        valor = float(agg[d])
        status = db.insert_if_changed(
            conn, table=config.TABLE, key_cols=config.KEY_COLS,
            key_vals=[config.MAIN_SERIE, d], value_cols=config.VALUE_COLS,
            row={"valor": valor}, estado=config.ESTADO, fuente=config.FUENTE_AGREGADO,
            force=force or (config.MAIN_SERIE, d) in forzar,
            extra={"parametros": Json(params)},
        )
        cambios += status in ("nuevo", "actualizado")
        if verbose and status != "sin_cambios":
            rep.item(f"{d:%Y-%m} {config.MAIN_SERIE:17}", status, valor=valor)
        else:
            rep.tally(status)
    if meses:
        rep.info(f"total_mercado (agregado): {meses[0]:%Y-%m}..{meses[-1]:%Y-%m}, "
                 f"{len(meses)} meses, cambios={cambios}")
    no_pub, huecos = missing_months(meses, config.HISTORY_START,
                                    window.add_months(mes_actual, -1))
    for d in huecos:
        rep.note(d, "total_mercado: falta en el agregado (hueco antes de su último mes)",
                 status="saltado", failure=True)
    for d in no_pub:
        rep.note(d, "total_mercado: no publicado en el agregado")


def ingest(conn, rep, *, history: bool, force: bool = False, today: dt.date | None = None,
           fetch_package=source.fetch_package, fetch=source.download,
           verbose: bool = True) -> list[MonthPlan] | None:
    """Baja, controla y carga. Devuelve el plan del detalle, o None si no se pudo cargar nada.

    Agregado y microdatos son independientes: si uno falla (red, API, formato) es falla de la
    corrida, pero el otro se carga igual. Sin agregado, el control del detalle queda con aviso.
    """
    today = today or dt.date.today()
    mes_actual = today.replace(day=1)
    ultimo_cerrado = window.add_months(mes_actual, -1)
    forzar = _keys_otra_fuente(conn)

    # 1) Agregado -> total_mercado (y control del detalle).
    agg: dict = {}
    try:
        agg_res = source.aggregate_resource(fetch_package(source.AGG_PACKAGE))
        agg = source.read_aggregate(fetch(agg_res.url))
    except Exception as e:  # red caída, API o archivo con otra forma
        rep.error(f"agregado DNRPA ({source.AGG_PACKAGE}): {e}. total_mercado no se cargó")
        agg_res = None
    if agg_res is not None:
        rep.info(f"total_mercado: DNRPA agregado {agg_res.url.rsplit('/', 1)[-1]}")
        load_total(conn, rep, agg, agg_res, mes_actual=mes_actual, forzar=forzar,
                   force=force, verbose=verbose)

    # 2) Microdatos -> las 6 series de detalle.
    try:
        m = mapping.load()
    except (OSError, mapping.MappingError) as e:
        rep.error(f"mapeo: {e}. El detalle no se cargó")
        return None if agg_res is None else []
    try:
        resources = source.micro_resources(fetch_package(source.MICRO_PACKAGE))
    except Exception as e:
        rep.error(f"microdatos DNRPA ({source.MICRO_PACKAGE}): {e}. El detalle no se cargó")
        return None if agg_res is None else []

    years = years_to_read(resources, today, history=history)
    if not history:
        # El incremental sólo controla huecos en los años leídos: si CKAN deja de listar el año
        # anterior (o el corriente, ya pasado el atraso máximo de ~10 semanas), nada lo vería.
        esperados = {today.year - 1} | ({today.year} if today.month >= 4 else set())
        for y in sorted(esperados - {r.year for r in resources}):
            rep.error(f"{y}: CKAN no lista microdatos de ese año ({source.MICRO_PACKAGE})")
    rep.info(f"detalle: DNRPA microdatos | mapeo {m.version} | años: "
             f"{', '.join(map(str, years)) or '-'}")
    try:
        counts, origen, fuera = collect(resources, years, fetch=fetch)
    except Exception as e:
        rep.error(f"bajando/leyendo microdatos: {e}")
        return None if agg_res is None else []
    for nombre, n in sorted(fuera.items()):
        rep.info(f"{nombre}: {n} filas fuera del período del archivo (o antes de "
                 f"{config.HISTORY_START:%Y-%m}), descartadas")

    en_curso = sorted(d for d in origen if d >= mes_actual)
    for d in en_curso:  # el mes en curso no puede estar completo
        rep.info(f"{d:%Y-%m}: mes en curso, se ignora")
    if en_curso:
        counts = counts[counts["month"] < mes_actual]
        origen = {d: r for d, r in origen.items() if d < mes_actual}

    results = mapping.classify(counts, m)
    plan = build_plan(results, origen, agg, m)

    # En el histórico se controla todo desde HISTORY_START (un año entero que falta en CKAN es
    # un hueco); en el incremental, sólo los años leídos, que pueden venir salteados.
    first = config.HISTORY_START if history else dt.date(min(years), 1, 1) if years else mes_actual
    no_pub, huecos = missing_months(results.keys(), first, ultimo_cerrado,
                                    years=None if history else set(years))

    for p in plan:
        for a in p.avisos:
            rep.info(f"{p.month:%Y-%m}  {a}")
        if not p.load:
            for e in p.errores:
                rep.note(p.month, f"detalle NO SE CARGA: {e}", status="saltado", failure=True)
            continue
        estados = []
        for serie in config.DETALLE:
            valor = float(p.series[serie])
            status = db.insert_if_changed(
                conn, table=config.TABLE, key_cols=config.KEY_COLS,
                key_vals=[serie, p.month], value_cols=config.VALUE_COLS,
                row={"valor": valor}, estado=config.ESTADO, fuente=config.FUENTE_MICRO,
                force=force or (serie, p.month) in forzar,
                extra={"parametros": Json(p.parametros)},
            )
            if verbose:
                rep.item(f"{p.month:%Y-%m} {serie:17}", status, valor=valor)
            else:
                rep.tally(status)
                estados.append(status)
        if not verbose:
            cambios = sum(s in ("nuevo", "actualizado") for s in estados)
            rep.info(f"{p.month:%Y-%m}  detalle (suma de segmentos)="
                     f"{p.series[config.MAIN_SERIE]}  agregado={p.parametros['agregado_dnrpa']}"
                     f"  cambios={cambios}/{len(config.DETALLE)}")
    for d in huecos:
        rep.note(d, "detalle: falta en los microdatos (hueco antes del último mes publicado)",
                 status="saltado", failure=True)
    for d in no_pub:
        rep.note(d, "detalle: no publicado en los microdatos"
                    + (" (total_mercado sí, del agregado)" if d in agg else ""))
    return plan


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="etl patentamientos",
                                 description="ETL patentamientos 4W (DNRPA: agregado + microdatos)")
    ap.add_argument("--force", action="store_true", help="insertar aunque no cambie")
    ap.add_argument("--no-desest", action="store_true",
                    help="saltear la desestacionalización X-13")
    ap.add_argument("--x13-out", metavar="DIR",
                    help="guardar la salida de X-13 (html/factores/diagnósticos) en DIR")
    args = ap.parse_args(argv)

    rep = report.Report("patentamientos", "run")
    conn = db.get_conn()
    try:
        problemas = guard_problems(conn)
        if problemas:
            for p in problemas:
                rep.info(p)
            rep.error("el histórico vigente todavía no es una serie DNRPA completa: primero "
                      "`python -m etl patentamientos load-history` y después `python -m "
                      "etl.datasets.patentamientos.purge_siomaa --yes` (ver README). "
                      "No se cargó nada.")
            rep.summary()
            return
        ingest(conn, rep, history=False, force=args.force)
        rep.summary()
        if args.no_desest:
            pass
        elif not rep.changed:
            print("sin datos nuevos: no se desestacionaliza")
        else:
            run_desest(conn, rep, keep_dir=args.x13_out)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
