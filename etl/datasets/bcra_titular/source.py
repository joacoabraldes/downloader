"""Fuente: API "Estadísticas Monetarias" v4.0 del BCRA (sin login).

    Catálogo:  GET {URL_API}?limit=1000&offset=N
    Serie:     GET {URL_API}/{id}?desde=AAAA-MM-DD&hasta=AAAA-MM-DD&limit=3000&offset=N

La API devuelve 403 al User-Agent por defecto de requests: se manda
"Mozilla/5.0 (bcra_titular ETL)", como reservas_pasivos. Pausa de `config.PAUSA` s entre
requests (son ~121 en una corrida).

La fecha de cada dato ya viene como último día del mes ("2026-09-30"); se valida que lo sea.

Controles (ver `validar_*`), todos antes de insertar:
  - catálogo: cada id 199..318 existe, con la categoría, moneda y descripción que dice la grilla
    de `config`. Si el BCRA reordena la grilla, la corrida falla sin cargar nada.
  - escala: el id 209 del último mes leído en el rango plausible en ARS millones.
  - sumas: total = cuenta corriente + caja de ahorro + plazo fijo + otros para la
    administración central (210 ML, 230 ME), desde 2000-01 (±TOL_SUMA). Un mes que no cierra
    no se carga.
"""
from __future__ import annotations

import calendar
import datetime as dt
import re
import time
import unicodedata

from etl.core import http
from . import config

HEADERS = {"User-Agent": "Mozilla/5.0 (bcra_titular ETL)"}
TIMEOUT = (15, 60)
PRESUPUESTO = 120


class FormatoInesperado(RuntimeError):
    """La respuesta de la API no tiene la forma esperada. No se adivina: se corta."""


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip().lower()


def fin_de_mes(f: dt.date) -> dt.date:
    return dt.date(f.year, f.month, calendar.monthrange(f.year, f.month)[1])


def url_serie(id_variable: int) -> str:
    return f"{config.URL_API}/{id_variable}"


def _get(url: str, params: dict) -> dict:
    resp = http.fetch(_con_params(url, params), headers=HEADERS, timeout=TIMEOUT,
                      presupuesto=PRESUPUESTO)
    try:
        return resp.json()
    except ValueError as e:
        raise FormatoInesperado(f"la respuesta de {url} no es JSON") from e


def _con_params(url: str, params: dict) -> str:
    return url + "?" + "&".join(f"{k}={v}" for k, v in params.items())


def get_catalogo(dormir=time.sleep) -> dict[int, dict]:
    """{idVariable: registro del catálogo} de todas las variables monetarias (paginado)."""
    out: dict[int, dict] = {}
    offset = 0
    while True:
        obj = _get(config.URL_API, {"limit": 1000, "offset": offset})
        res = obj.get("results")
        if not isinstance(res, list):
            raise FormatoInesperado("catálogo sin 'results'")
        for r in res:
            out[int(r["idVariable"])] = r
        if len(res) < 1000:
            return out
        offset += 1000
        dormir(config.PAUSA)


def parse_serie(obj: dict, id_variable: int) -> dict[dt.date, float]:
    """{fin de mes: valor} de la respuesta de /monetarias/{id}."""
    try:
        res = obj["results"]
    except (KeyError, TypeError):
        raise FormatoInesperado(f"id {id_variable}: respuesta sin 'results'") from None
    out: dict[dt.date, float] = {}
    for r in res:
        if int(r.get("idVariable", -1)) != id_variable:
            raise FormatoInesperado(f"id {id_variable}: la respuesta trae otro idVariable "
                                    f"({r.get('idVariable')})")
        for d in r.get("detalle") or []:
            f = dt.date.fromisoformat(d["fecha"])
            if f != fin_de_mes(f):
                raise FormatoInesperado(f"id {id_variable}: fecha {f} no es fin de mes")
            if d.get("valor") is None:
                continue
            out[f] = float(d["valor"])
    return out


def get_serie(id_variable: int, desde: dt.date, hasta: dt.date,
              dormir=time.sleep) -> dict[dt.date, float]:
    """Serie completa en [desde, hasta], paginando de a `config.LIMITE`."""
    out: dict[dt.date, float] = {}
    offset = 0
    while True:
        obj = _get(url_serie(id_variable), {"desde": desde.isoformat(),
                                            "hasta": hasta.isoformat(),
                                            "limit": config.LIMITE, "offset": offset})
        pagina = parse_serie(obj, id_variable)
        out.update(pagina)
        if len(pagina) < config.LIMITE:
            return out
        offset += config.LIMITE
        dormir(config.PAUSA)


# -- validaciones -----------------------------------------------------------------------------

def validar_catalogo(catalogo: dict[int, dict]) -> list[str]:
    """Errores de la grilla contra el catálogo de la API (lista vacía = ok)."""
    errores = []
    grilla = config.grilla()
    for i in config.IDS:
        r = catalogo.get(i)
        if r is None:
            errores.append(f"id {i}: no está en el catálogo de la API")
            continue
        g = grilla[i]
        b = config.BLOQUES[g["bloque"]]
        t = config.TITULARES[g["offset"]]
        desc = norm(r.get("descripcion", ""))
        if r.get("categoria") != config.CATEGORIA[g["concepto"]]:
            errores.append(f"id {i}: categoría {r.get('categoria')!r}, se esperaba "
                           f"{config.CATEGORIA[g['concepto']]!r}")
        if r.get("moneda") != g["moneda"]:
            errores.append(f"id {i}: moneda {r.get('moneda')!r}, se esperaba {g['moneda']!r}")
        if r.get("periodicidad") != "M":
            errores.append(f"id {i}: periodicidad {r.get('periodicidad')!r}, se esperaba 'M'")
        if not re.search(b[4], desc):
            errores.append(f"id {i}: descripción {r.get('descripcion')!r} no es del tipo "
                           f"{b[3] or b[1]!r}")
        if not re.search(t[2], desc):
            errores.append(f"id {i}: descripción {r.get('descripcion')!r} no es del titular "
                           f"{t[0]!r}")
    return errores


def validar_escala(datos: dict[int, dict[dt.date, float]]) -> str | None:
    """Error si el id de escala del último mes leído cae fuera del rango plausible."""
    serie = datos.get(config.ID_ESCALA) or {}
    if not serie:
        return (f"escala: id {config.ID_ESCALA} vino vacío; la API no devolvió datos")
    f = max(serie)
    v = serie[f]
    if not (config.ESCALA_MIN <= v <= config.ESCALA_MAX):
        return (f"escala: id {config.ID_ESCALA} al {f} = {v:,.0f}, fuera de "
                f"[{config.ESCALA_MIN:,.0f}, {config.ESCALA_MAX:,.0f}] ARS millones: ¿cambió "
                "la unidad de la API?")
    return None


def validar_sumas(datos: dict[int, dict[dt.date, float]]) -> dict[dt.date, list[str]]:
    """{mes: [diferencias]} de los meses (>= SUMA_DESDE) donde total != suma de tipos.

    Sólo compara cuando están el total y los 4 componentes de ese mes; un componente ausente
    con el total presente también es error (desde 2000-01 todos se publican).
    """
    malos: dict[dt.date, list[str]] = {}
    for tot, comps in config.SUMAS.items():
        for f, v in (datos.get(tot) or {}).items():
            if f < config.SUMA_DESDE:
                continue
            vals = [(datos.get(c) or {}).get(f) for c in comps]
            if any(x is None for x in vals):
                faltan = [c for c, x in zip(comps, vals) if x is None]
                malos.setdefault(f, []).append(f"id {tot}: faltan componentes {faltan}")
                continue
            dif = v - sum(vals)
            if abs(dif) > config.TOL_SUMA + 1e-9:
                malos.setdefault(f, []).append(
                    f"id {tot} = {v:,.0f} != {'+'.join(map(str, comps))} = "
                    f"{sum(vals):,.0f} (dif {dif:,.0f})")
    return malos
