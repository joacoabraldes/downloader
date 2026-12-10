"""ETL mensual de la planilla IRFCL del BCRA (reservas internacionales a fin de mes).

Fuentes (ver `source.py`):
  - Principal: PDF `tempMMAA.pdf` del BCRA, desde 2007-12.
  - Respaldo FMI (API IRFCL), en dos casos:
      a) el PDF de un mes falla (descarga, 404 o parseo) o no pasa algún control, y el FMI
         tiene ese mes y pasa todos los controles;
      b) la historia de 2000-09 a 2007-11 (sólo con `--all` o `--month`).
    Las dos vías están envueltas por separado: si el FMI no responde, los meses que salen del
    PDF se cargan igual, y al revés.

Flujo: se juntan los candidatos (todos los meses de la corrida), se validan (`validar.py`) y
recién después se insertan. Validar al final permite comparar el volumen de oro de cada mes con
sus dos vecinos aunque el vecino siguiente sea de la misma corrida (un salto aislado se confirma
contra el FMI, ver `validar.volumen`). Un mes que no pasa algún
control NO se publica y queda como `rep.error` (la corrida sale con código 1 y la salud lo
marca como FALLA).

Corrida por defecto: relee los últimos RELECTURA meses ya publicados (revisiones del BCRA) y
sigue con los siguientes hasta el primer 404. Pausa >= 3 s entre requests al BCRA.

Modelo append-only con `insert_if_changed`: una revisión del BCRA entra como snapshot nuevo sin
pisar el anterior. Sin interpolación: un mes faltante no tiene fila; un 0,00 publicado se guarda.
Sin X-13: son stocks.

Flags:
  --all          backfill completo: historia FMI 2000-09..2007-11 + PDFs desde 2007-12.
  --month AAAA-MM  un solo mes (antes de 2007-12, del FMI).
  --relectura N  meses ya publicados que se releen (default: config.RELECTURA).
  --force        insertar snapshot aunque no haya cambiado.
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import time

import urllib3

from etl.core import db, report
from . import config, source, validar


@dataclasses.dataclass
class Candidato:
    valores: dict[str, float | None]
    fuentes: dict[str, str]       # serie -> URL exacta (PDF o FMI por indicador)
    origen: str                   # "pdf" | "fmi"


class Fmi:
    """Respaldo FMI con carga perezosa y memoria del error: si la API falla, la corrida sigue
    con los PDFs y cada mes que necesitaba el respaldo queda como error propio."""

    def __init__(self, loader=None, log=print):
        self._loader = loader or source.get_fmi
        self._datos = None
        self._urls: dict[str, str] = {}
        self.error: str | None = None
        self._log = log

    def _cargar(self) -> bool:
        if self._datos is None and self.error is None:
            try:
                self._datos, self._urls = self._loader()
            except Exception as e:  # noqa: BLE001 — cualquier falla del FMI deja vivo al PDF
                self.error = f"{type(e).__name__}: {e}"
                self._log(f"FMI no disponible: {self.error}")
        return self._datos is not None

    def mes(self, fecha: dt.date) -> Candidato | None:
        if not self._cargar():
            return None
        valores = self._datos.get(fecha)
        if not valores:
            return None
        return Candidato(dict(valores), {s: self._urls[s] for s in valores}, "fmi")


def _meses(desde: dt.date, hasta: dt.date) -> list[dt.date]:
    """Fines de mes de `desde` a `hasta` inclusive."""
    out, y, m = [], desde.year, desde.month
    while (y, m) <= (hasta.year, hasta.month):
        out.append(source.fin_de_mes(dt.date(y, m, 1)))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _restar_meses(f: dt.date, n: int) -> dt.date:
    y, m = f.year, f.month - n
    while m < 1:
        y, m = y - 1, m + 12
    return source.fin_de_mes(dt.date(y, m, 1))


def planificar(*, ultimo: dt.date | None, hoy: dt.date, todo: bool = False,
               mes: dt.date | None = None, relectura: int = config.RELECTURA
               ) -> tuple[list[dt.date], list[dt.date]]:
    """(meses de historia FMI, meses de PDF) a procesar.

    Los meses de PDF terminan en el mes anterior a `hoy` (el mes en curso no puede estar
    publicado); el loop además corta en el primer 404 que el FMI no cubra.
    """
    tope = _restar_meses(source.fin_de_mes(hoy), 1)
    ini_pdf = source.fin_de_mes(config.INICIO_PDF)
    if mes is not None:
        f = source.fin_de_mes(mes)
        return ([f], []) if f < ini_pdf else ([], [f])
    if todo or ultimo is None:
        hist = _meses(config.INICIO_FMI, _restar_meses(ini_pdf, 1))
        return hist, _meses(ini_pdf, tope)
    desde = max(_restar_meses(ultimo, relectura - 1), ini_pdf)
    return [], _meses(desde, tope)


def recolectar(meses_hist: list[dt.date], meses_pdf: list[dt.date], *, fmi: Fmi, rep,
               bajar=None, parsear=None, dormir=time.sleep
               ) -> tuple[dict[dt.date, Candidato], dict[dt.date, list[str]]]:
    """Baja y parsea cada mes. Devuelve (candidatos, rechazados {fecha: [motivos]})."""
    bajar = bajar or source.bajar_pdf
    parsear = parsear or source.parse_pdf
    candidatos: dict[dt.date, Candidato] = {}
    rechazados: dict[dt.date, list[str]] = {}

    for fecha in meses_hist:
        c = fmi.mes(fecha)
        if c is None:
            motivo = (f"FMI no disponible ({fmi.error})" if fmi.error
                      else "el FMI no tiene el mes")
            rechazados[fecha] = [motivo]
        else:
            candidatos[fecha] = c

    for i, fecha in enumerate(meses_pdf):
        if i:
            dormir(config.PAUSA_BCRA)
        url = source.url_pdf(fecha)
        try:
            valores = parsear(bajar(url))
        except source.NoPublicado:
            c = fmi.mes(fecha)
            if c is not None:
                rep.info(f"{fecha:%Y-%m}  PDF 404 ({url}); uso el FMI")
                candidatos[fecha] = c
                continue
            if fecha >= _restar_meses(meses_pdf[-1], 2):
                # Rezago normal de publicación (4 a 6 semanas): el mes todavía no salió.
                rep.info(f"{fecha:%Y-%m}  no publicado (404): fin de la corrida")
                break
            # Un 404 en un mes viejo no es rezago: falta un dato y el FMI no lo cubre.
            extra = f"; FMI no disponible ({fmi.error})" if fmi.error else \
                "; el FMI no tiene el mes"
            rechazados[fecha] = [f"PDF no publicado (404, {url}){extra}"]
            continue
        except Exception as e:  # noqa: BLE001 — descarga o parseo: probar el FMI
            falla = f"{type(e).__name__}: {e}"
            c = fmi.mes(fecha)
            if c is not None:
                rep.info(f"{fecha:%Y-%m}  PDF falló ({falla}); uso el FMI")
                candidatos[fecha] = c
            else:
                extra = f"; FMI no disponible ({fmi.error})" if fmi.error else \
                    "; el FMI no tiene el mes"
                rechazados[fecha] = [f"PDF falló ({falla}){extra}"]
            continue
        candidatos[fecha] = Candidato(valores, {s: url for s in valores}, "pdf")
    return candidatos, rechazados


def _validar_uno(fecha: dt.date, c: Candidato, *, vecinos, serie_246, serie_274, pgold,
                 fmi: Fmi | None) -> tuple[list[str], dict[str, validar.Resultado]]:
    """(errores, resultados por control) de un candidato."""
    v = c.valores
    r = validar.completo(v)
    if r.estado == "error":
        return [r.texto], {}
    vec = dict(vecinos)
    vec[fecha] = v["irfcl_oro_oz"]
    resultados = {
        "suma": validar.suma(v),
        "246": validar.contra_246(fecha, v["irfcl_total"], serie_246, serie_274),
        "volumen": validar.volumen(fecha, v["irfcl_oro_oz"], vec,
                                   confirmar=_confirmador(c, fmi)),
        "precio": validar.precio(fecha, v["irfcl_oro_usd"], v["irfcl_oro_oz"], pgold),
    }
    return [f"{k}: {r.texto}" for k, r in resultados.items() if r.estado == "error"], resultados


def validar_candidatos(candidatos: dict[dt.date, Candidato], *,
                       cargados: dict[dt.date, dict[str, float]],
                       serie_246: list[tuple[dt.date, float]],
                       pgold: dict[dt.date, float] | None, rep, fmi: Fmi | None = None,
                       serie_274: dict[dt.date, float] | None = None
                       ) -> tuple[dict[dt.date, Candidato], dict[dt.date, list[str]],
                                  dict[dt.date, float]]:
    """(aceptados, rechazados, desvíos de precio de los aceptados).

    `fmi` confirma (o no) los saltos aislados de volumen de los meses que salen del PDF (ver
    `validar.volumen`); un mes que ya viene del FMI se confirma a sí mismo.

    Respaldo por validación: si un mes del PDF no pasa algún control, se prueba el mismo mes
    del FMI con los mismos controles. Si pasa todos, se carga el del FMI (fuente = URL del FMI)
    y queda un `rep.info` con el motivo del rechazo del PDF; si no pasa o el FMI no tiene el
    mes, el mes queda rechazado con los motivos de las dos fuentes.
    """
    vecinos = {f: v["irfcl_oro_oz"] for f, v in cargados.items()
               if v.get("irfcl_oro_oz") is not None}
    vecinos.update({f: c.valores["irfcl_oro_oz"] for f, c in candidatos.items()
                    if c.valores.get("irfcl_oro_oz") is not None})
    aceptados: dict[dt.date, Candidato] = {}
    rechazados: dict[dt.date, list[str]] = {}
    desvios: dict[dt.date, float] = {}
    saltados_246 = []
    saltados_precio = []
    ctx = dict(vecinos=vecinos, serie_246=serie_246, serie_274=serie_274, pgold=pgold, fmi=fmi)
    for fecha in sorted(candidatos):
        c = candidatos[fecha]
        errores, resultados = _validar_uno(fecha, c, **ctx)
        if errores and c.origen == "pdf" and fmi is not None:
            alt = fmi.mes(fecha)
            if alt is None:
                errores = errores + ["respaldo FMI: " + (f"no disponible ({fmi.error})"
                                                         if fmi.error else "no tiene el mes")]
            else:
                err_fmi, res_fmi = _validar_uno(fecha, alt, **ctx)
                if err_fmi:
                    errores = errores + [f"respaldo FMI también falla: {e}" for e in err_fmi]
                else:
                    rep.info(f"{fecha:%Y-%m}  PDF rechazado ({' | '.join(errores)}); "
                             "uso el FMI, que pasa todos los controles")
                    c, errores, resultados = alt, [], res_fmi
        if not resultados:
            rechazados[fecha] = errores
            continue
        if resultados["246"].estado == "saltado":
            saltados_246.append((fecha, resultados["246"].texto))
        if resultados["precio"].estado == "saltado":
            saltados_precio.append((fecha, resultados["precio"].texto))
        if errores:
            rechazados[fecha] = errores
            continue
        aceptados[fecha] = c
        if resultados["246"].texto.startswith("246+274"):
            rep.info(f"{fecha:%Y-%m}  {resultados['246'].texto}")
        if resultados["precio"].desvio is not None:
            desvios[fecha] = resultados["precio"].desvio
    for nombre, saltados in (("serie 246", saltados_246), ("precio PGOLD", saltados_precio)):
        if saltados:
            meses = ", ".join(f"{f:%Y-%m}" for f, _ in saltados[:6])
            mas = f" y {len(saltados) - 6} más" if len(saltados) > 6 else ""
            rep.info(f"control {nombre} salteado en {len(saltados)} mes(es) ({meses}{mas}): "
                     f"{saltados[0][1]}")
    return aceptados, rechazados, desvios


def _confirmador(c: Candidato, fmi: Fmi | None):
    """Función fecha -> volumen del FMI (None si no hay) para `validar.volumen`."""
    if c.origen == "fmi":
        return lambda fecha: c.valores.get("irfcl_oro_oz")
    if fmi is None:
        return None

    def confirmar(fecha):
        otro = fmi.mes(fecha)
        return None if otro is None else otro.valores.get("irfcl_oro_oz")
    return confirmar


def _cargados(conn) -> dict[dt.date, dict[str, float]]:
    out: dict[dt.date, dict[str, float]] = {}
    with conn.cursor() as cur:
        cur.execute(f"select serie, date, valor from {config.ACTUAL_VIEW}")
        for serie, fecha, valor in cur.fetchall():
            out.setdefault(fecha, {})[serie] = None if valor is None else float(valor)
    return out


def _serie_274(conn) -> dict[dt.date, float]:
    """Asignaciones DEG 2009 (cd_serie 274), sólo en la ventana de config.VENTANA_DEG_2009."""
    desde, hasta = config.VENTANA_DEG_2009
    with conn.cursor() as cur:
        cur.execute("select date, valor from etl_reservas_pasivos_actual "
                    "where cd_serie = %s and valor is not null and date between %s and %s",
                    (config.SERIE_274, desde - dt.timedelta(days=config.MAX_DIAS_246), hasta))
        return {f: float(v) for f, v in cur.fetchall()}


def _serie_246(conn) -> list[tuple[dt.date, float]]:
    with conn.cursor() as cur:
        cur.execute("select date, valor from etl_reservas_pasivos_actual "
                    "where cd_serie = %s and valor is not null order by date",
                    (config.SERIE_246,))
        return [(f, float(v)) for f, v in cur.fetchall()]


def _mes(texto: str) -> dt.date:
    try:
        return dt.datetime.strptime(texto, "%Y-%m").date()
    except ValueError:
        raise argparse.ArgumentTypeError(f"mes inválido {texto!r}: se espera AAAA-MM") from None


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="etl irfcl",
                                 description="ETL IRFCL del BCRA (reservas a fin de mes)")
    ap.add_argument("--all", action="store_true",
                    help="backfill: historia FMI 2000-09..2007-11 + PDFs desde 2007-12")
    ap.add_argument("--month", type=_mes, metavar="AAAA-MM", help="un solo mes")
    ap.add_argument("--relectura", type=int, default=config.RELECTURA, metavar="N",
                    help=f"meses ya publicados a releer (default: {config.RELECTURA})")
    ap.add_argument("--force", action="store_true", help="insertar aunque no cambie")
    args = ap.parse_args(argv)
    if args.relectura < 1:
        ap.error("--relectura tiene que ser >= 1")
    urllib3.disable_warnings()  # cert de bcra.gob.ar (verify=False)

    rep = report.Report("irfcl", "run")
    conn = db.get_conn()
    try:
        cargados = _cargados(conn)
        serie_246 = _serie_246(conn)
        serie_274 = _serie_274(conn)
        ultimo = max(cargados) if cargados else None
        if ultimo is None and not args.all and args.month is None:
            rep.info("tabla vacía: corre como --all")
        hist, pdf = planificar(ultimo=ultimo, hoy=dt.date.today(), todo=args.all,
                               mes=args.month, relectura=args.relectura)
        rango = (f"historia FMI {hist[0]:%Y-%m}..{hist[-1]:%Y-%m}, " if hist else "") + \
            (f"PDF {pdf[0]:%Y-%m}..(hasta {pdf[-1]:%Y-%m} o el primer 404)" if pdf else "")
        rep.info(f"meses: {rango} | serie 246 desde "
                 f"{serie_246[0][0] if serie_246 else 'nunca'}")

        fmi = Fmi(log=rep.info)
        candidatos, rechazados = recolectar(hist, pdf, fmi=fmi, rep=rep)

        try:
            pgold = source.get_pgold()
        except Exception as e:  # noqa: BLE001 — sin PGOLD se saltea el control de precio
            pgold = None
            rep.info(f"PGOLD no disponible ({type(e).__name__}: {e}): control de precio "
                     "salteado")

        aceptados, rech_val, desvios = validar_candidatos(
            candidatos, cargados=cargados, serie_246=serie_246, pgold=pgold, rep=rep, fmi=fmi,
            serie_274=serie_274)
        rechazados.update(rech_val)

        for fecha in sorted(aceptados):
            c = aceptados[fecha]
            estados = []
            for serie in config.CODIGOS:
                status = db.insert_if_changed(
                    conn, table=config.TABLE, key_cols=config.KEY_COLS,
                    key_vals=[serie, fecha], value_cols=config.VALUE_COLS,
                    row={"valor": c.valores[serie]}, estado=config.ESTADO,
                    fuente=c.fuentes[serie], force=args.force)
                rep.tally(status)
                estados.append(status)
            resumen = "sin_cambios" if set(estados) == {"sin_cambios"} else \
                ",".join(sorted(set(estados)))
            rep.info(f"{fecha:%Y-%m}  {c.origen}  total={c.valores['irfcl_total']:,.2f}  "
                     f"oro_oz={c.valores['irfcl_oro_oz']}  -> {resumen}")

        for fecha in sorted(rechazados):
            rep.error(f"{fecha:%Y-%m} no se publica: {' | '.join(rechazados[fecha])}")

        if desvios:
            f_max = max(desvios, key=lambda f: abs(desvios[f]))
            rep.info(f"precio implícito vs PGOLD: desvío máximo {desvios[f_max]:+.2%} "
                     f"({f_max:%Y-%m}) en {len(desvios)} meses; tolerancia "
                     f"±{config.TOL_PRECIO:.0%}")
        origenes = {}
        for c in aceptados.values():
            origenes[c.origen] = origenes.get(c.origen, 0) + 1
        rep.info(f"aceptados: {len(aceptados)} ({origenes}) | rechazados: {len(rechazados)}")
        rep.summary()
    finally:
        conn.close()


if __name__ == "__main__":
    main()
