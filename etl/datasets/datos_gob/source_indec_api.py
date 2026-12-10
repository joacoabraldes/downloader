"""Fuente: API REST del INDEC (`api.indec.gob.ar/v1`).

Primaria de las series que lista `config.SERIES_INDEC_API`: `ipc_nacional` desde el 2026-11-02 y
las 7 `ipim_*` (endpoint `sipm_precios_mayoristas`) desde el 2026-11-13. Detrás de `ipc_nacional`
quedan, en ese orden, el CSV del INDEC (`source_csv.py`) y la API de series de tiempo de
datos.gob.ar (`source.py`); las `ipim_*` no tienen respaldo. Por qué, con la comparación contra lo guardado, en config.py.

Qué es: un PostgREST. Cada endpoint es una tabla larga (una fila por clasificador, código, región,
mes y tipo de indicador) y se filtra por query string con la sintaxis de PostgREST:

  GET /v1/ipc_nacional?codigo=eq.0&region=eq.Nacional&tipo_de_indicador=eq.Indice
      &order=periodo.asc&limit=1000&offset=0
  Authorization: Bearer <INDEC_API_TOKEN>

  [{"clasificador": "IPC", "codigo": "0", "periodo": "202609", "anio": 2026, "mes": 9,
    "tipo_de_indicador": "Indice", "region": "Nacional", "valor": 12514.1508, ...}, ...]

Lo que hay que contemplar:

1. **Token obligatorio.** Sin `Authorization` devuelve 401. El token es `INDEC_API_TOKEN` del
   entorno (lo define el crontab, como las POSTGRES_*). Si falta, run.py saltea esta fuente con un
   aviso y la serie sale del CSV: no es una falla. El token nunca se loguea ni va a `fuente`: se
   le sacan los espacios de los bordes, se rechaza si trae espacios o caracteres de control en
   el medio (`token`), y los errores salen por `describir_error`, que no lo incluye.
2. **Está en BETA.** `indice_salarios` figura en el OpenAPI (`/api/openapi?v=2`) y devuelve 404
   PGRST205. Se espera que el esquema cambie, así que la respuesta se valida estricto y cualquier
   cosa rara es ValueError: la corrida la registra como falla y la serie cae al CSV.
3. **Pagina con `limit`/`offset`.** `Prefer: count=exact` hace que mande `Content-Range: 0-99/118`
   con el total. Se pagina hasta juntar el total, y si al final no coincide, falla. El `order`
   es obligatorio: sin él, `offset` sobre una tabla sin orden puede repetir o saltear filas.

Las validaciones de forma son las mismas que las del cuadro largo del CSV (`get_cuadro_largo`):
columnas presentes, un solo valor por mes y, si la config lo pide, el valor del mes base.
"""
from __future__ import annotations

import datetime as dt
import os
from urllib.parse import urlencode

import requests

from etl.core import http

ENV_TOKEN = "INDEC_API_TOKEN"
TIMEOUT = 60
PAGINA = 1000          # pedido por página; si el servidor topea menos, manda el Content-Range
MAX_PAGINAS = 50       # cortafuegos contra un Content-Range que no cierra
# 401/403 NO se reintentan: son token vencido o sin permiso, no un corte por volumen.
REINTENTABLES = http.REINTENTABLES - {403}

ANIO_MIN = 1900
# Una página de error o un filtro que dejó de matchear no deben pasar por serie válida.
MIN_FILAS = 24


def _anio_max() -> int:
    return dt.date.today().year + 1


def token() -> str | None:
    """Token del entorno sin espacios en los bordes, o None si no está (o está vacío).

    ValueError si adentro trae espacios, caracteres de control o no-ASCII. Un `\r` o `\n` hace
    que requests levante `InvalidHeader` con el header COMPLETO (`'Bearer <token>'`) en el
    mensaje, y ese mensaje terminaría en stdout, en `etl_control_ejecucion.fallas` y en el mail
    del cron. Por eso se rechaza antes de armar el request, y el error no incluye el valor.
    """
    tok = (os.environ.get(ENV_TOKEN) or "").strip()
    if not tok:
        return None
    if not tok.isascii() or any(c.isspace() or not c.isprintable() for c in tok):
        raise ValueError(f"{ENV_TOKEN} trae espacios, caracteres de control o no-ASCII en el "
                         f"medio (el valor no se muestra); revisar el crontab")
    return tok


def describir_error(e: BaseException) -> str:
    """Texto de un error de esta fuente apto para el log, la base y el mail: sin el token.

    De un error de red/HTTP sólo va el tipo y el status (`HTTPError 401`): su mensaje puede traer
    headers del request. El resto (los ValueError de la validación, que llevan la URL sin token y
    a lo sumo un pedazo del cuerpo) va con el token tachado por si apareciera.
    """
    if isinstance(e, requests.RequestException):   # antes que ValueError: InvalidHeader es las dos
        status = getattr(getattr(e, "response", None), "status_code", None)
        return type(e).__name__ + (f" {status}" if isinstance(status, int) else "")
    texto = f"{type(e).__name__}: {e}"
    crudo = os.environ.get(ENV_TOKEN) or ""
    for secreto in {crudo, crudo.strip()} - {""}:
        texto = texto.replace(secreto, "***")
    return texto


def url_consulta(base: str, endpoint: str, filtros: dict[str, str]) -> str:
    """URL legible de la consulta, SIN token ni paginación. Es lo que se guarda en `fuente`."""
    return f"{base}/{endpoint}?" + urlencode({k: f"eq.{v}" for k, v in filtros.items()})


def _total(content_range: str | None) -> int | None:
    """`0-99/118` -> 118. `*/0` -> 0. Sin header o con total `*` -> None."""
    if not content_range or "/" not in content_range:
        return None
    total = content_range.rsplit("/", 1)[1].strip()
    return int(total) if total.isdigit() else None


def _bajar(url: str, tok: str) -> list[dict]:
    """Todas las filas de `url` paginando con limit/offset. ValueError si la forma no es la esperada."""
    headers = {**http.HEADERS, "Authorization": f"Bearer {tok}", "Accept": "application/json",
               "Prefer": "count=exact"}
    filas: list[dict] = []
    total = None
    for _ in range(MAX_PAGINAS):
        resp = http.fetch(f"{url}&{urlencode({'limit': PAGINA, 'offset': len(filas)})}",
                          timeout=TIMEOUT, headers=headers, reintentables=REINTENTABLES)
        cuerpo = resp.json()
        if not isinstance(cuerpo, list):
            # PostgREST devuelve los errores como objeto ({"code": "PGRST...", "message": ...}).
            raise ValueError(f"{url}: se esperaba una lista de filas y vino "
                             f"{type(cuerpo).__name__}: {str(cuerpo)[:200]}")
        if total is None:
            total = _total(resp.headers.get("Content-Range"))
        filas.extend(cuerpo)
        if not cuerpo or (total is not None and len(filas) >= total):
            break
    else:
        raise ValueError(f"{url}: más de {MAX_PAGINAS} páginas sin completar el total ({total})")
    if total is not None and len(filas) != total:
        raise ValueError(f"{url}: el Content-Range dice {total} filas y llegaron {len(filas)}")
    return filas


def _parse_periodo(texto) -> dt.date | None:
    """`'202609'` -> date(2026, 9, 1)."""
    t = str(texto).strip()
    if len(t) != 6 or not t.isdigit():
        return None
    try:
        return dt.date(int(t[:4]), int(t[4:]), 1)
    except ValueError:
        return None


def get_cuadro(cuadro: dict) -> tuple[dict[str, list], list[str]]:
    """Baja una consulta de la API y devuelve ({serie: [(mes, valor)]}, descartes).

    Mismo contrato que `source_csv.leer_cuadro`, para pasar por `run._cargar_cuadros`. `cuadro`
    es una entrada de `config.SERIES_INDEC_API`: `base_url`, `endpoint`, `filtros`, `columnas`
    (campo de la respuesta -> serie nuestra; hoy siempre `{"valor": <serie>}`) y opcional `base`
    = (mes, valor) a validar.

    Sin token levanta RuntimeError: run.py lo chequea antes y no debería llegar acá sin él.
    """
    tok = token()
    if not tok:
        raise RuntimeError(f"{ENV_TOKEN} no está en el entorno")
    filtros = cuadro["filtros"]
    url = (url_consulta(cuadro["base_url"], cuadro["endpoint"], filtros)
           + "&" + urlencode({"order": "periodo.asc"}))
    filas = _bajar(url, tok)

    (campo, serie), = cuadro["columnas"].items()
    requeridas = ("periodo", campo, *filtros)
    por_mes: dict[dt.date, float] = {}
    descartes: list[str] = []
    for fila in filas:
        if not isinstance(fila, dict):
            raise ValueError(f"{url}: fila que no es un objeto: {str(fila)[:200]}")
        faltantes = [c for c in requeridas if c not in fila]
        if faltantes:
            raise ValueError(f"{url}: campo(s) ausente(s) {', '.join(faltantes)}. "
                             f"Campos recibidos: {sorted(fila)}")
        # El filtro lo aplica el servidor; se verifica igual. Si la API dejara de aplicarlo (o
        # cambiara el significado de un campo), se cargarían otras regiones u otros indicadores.
        distintos = {c: fila[c] for c, v in filtros.items() if str(fila[c]) != v}
        if distintos:
            raise ValueError(f"{url}: fila fuera del filtro {distintos} (periodo "
                             f"{fila['periodo']}): la API no aplicó el filtro")
        fecha = _parse_periodo(fila["periodo"])
        if fecha is None:
            raise ValueError(f"{url}: período ilegible {fila['periodo']!r}")
        if not (ANIO_MIN <= fecha.year <= _anio_max()):
            descartes.append(f"{serie}: fecha fuera de rango {fecha}")
            continue
        if {"anio", "mes"} <= fila.keys() and (fila["anio"], fila["mes"]) != (fecha.year,
                                                                             fecha.month):
            raise ValueError(f"{url}: período {fila['periodo']} no cuadra con anio/mes "
                             f"{fila['anio']}/{fila['mes']}")
        valor = fila[campo]
        if valor is None:
            descartes.append(f"{serie}: {fecha:%Y-%m} sin valor (valor_null="
                             f"{fila.get('valor_null')!r})")
            continue
        if isinstance(valor, bool) or not isinstance(valor, (int, float)):
            raise ValueError(f"{url}: {serie} {fecha:%Y-%m} valor no numérico {valor!r}")
        if fecha in por_mes:
            raise ValueError(f"{url}: {serie} trae dos valores para {fecha:%Y-%m}")
        por_mes[fecha] = float(valor)

    if por_mes and len(por_mes) < MIN_FILAS:
        raise ValueError(f"{url} devolvió {len(por_mes)} meses (mínimo {MIN_FILAS})")

    base = cuadro.get("base")
    if base and por_mes:
        mes_base, valor_base = dt.date.fromisoformat(base[0]), base[1]
        en_base = por_mes.get(mes_base)
        if en_base is None or abs(en_base - valor_base) > 1e-6:
            raise ValueError(f"{url}: {serie} vale {en_base} en {mes_base:%Y-%m}, se esperaba "
                             f"{valor_base} (¿cambió la base?)")

    # Vacío NO es error acá: lo decide run.py (`_fuente_vacia`), según la serie tenga historia.
    return {serie: sorted(por_mes.items())}, descartes


if __name__ == "__main__":  # smoke test (necesita INDEC_API_TOKEN en el entorno)
    from . import config
    for nombre, cuadro in config.SERIES_INDEC_API.items():
        series, desc = get_cuadro(cuadro)
        print(f"[{nombre}] {cuadro['url']} descartes={len(desc)}")
        for serie, filas in series.items():
            rango = f"{filas[0][0]}..{filas[-1][0]}  ult={filas[-1][1]}" if filas else "(vacia)"
            print(f"  {serie:24} {len(filas):>4}  {rango}")
