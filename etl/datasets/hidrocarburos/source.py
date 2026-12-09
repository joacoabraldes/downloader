"""Fuente CKAN de la Secretaría de Energía: producción mensual de petróleo y gas (Capítulo IV).

## Por qué CKAN (y no el Superset de antes)

Hasta noviembre de 2026 la serie salía del Superset de `estadisticas.energia.gob.ar` (charts
480/492). Desde ~2026-12-01 ese host responde 503 en todos los paths, y la Secretaría rehízo el
portal de datos abiertos en `datos.energia.gob.ar` (CKAN, datasets creados el 2026-11-16). Desde
el 2026-12-09 la ÚNICA fuente de este ETL es el CKAN; el código del Superset queda en la historia
de git.

Las dos fuentes NO clasifican igual el tipo de recurso. Contra el Superset, el CKAN da tight
sistemáticamente ~+2%, convencional ±2% y totales +0,2..0,7% en petróleo y -0,1..-0,5% en gas;
shale es idéntico. Por eso no se mezclan: la serie entera (2009→) se recargó desde el CKAN con
`python -m etl hidrocarburos --all --force` para que sea internamente consistente. Las filas del
Superset siguen en la tabla (append-only) pero la vista `_actual` muestra el último snapshot.

## Dataset y recursos

Dataset `produccion-de-petroleo-y-gas-por-pozo` (id e348442a-ba5d-4b02-a0fe-c37d72e7af1a). Sirven
dos recursos, uno por serie:

    petroleo  "Serie histórica de producción de petróleo por cuenca y sub tipo de recurso
               (Capítulo IV)"
    gas       "Serie histórica de producción de Gas Natural por cuenca y sub tipo de recurso
               (Capítulo IV)"

La URL de descarga termina en un sufijo que cambia con cada versión del archivo
(`..._capitulo_iv_168.csv`), así que NO se hardcodea: cada corrida la resuelve con
`/api/3/action/package_show` y busca el recurso por NOMBRE normalizado (sin tildes ni
mayúsculas). Si no hay exactamente un recurso por serie, corta con `RecursoAmbiguo`: elegir uno
al azar podría cargar otro archivo sin que nadie se entere.

## Formato

Una fila por mes (`indice_tiempo` = 'YYYY-MM'), una columna por cuenca, el total y los dos no
convencionales. Petróleo:

    indice_tiempo,cuenca_austral,cuenca_gsj,cuenca_neuquina,cuenca_noroeste,cuenca_cuyana,
    total,total_diario,shale,tight,part_no_conv,kbbl_diario

Gas: las mismas con el prefijo `produccion_gas_natural_` (`produccion_shale_gas`,
`produccion_tight_gas`, `participacion_no_convencional`). El archivo viene con BOM.

Convencional NO es una columna: se deriva como total - shale - tight. Las cuencas no se guardan
(no hay serie por cuenca en la tabla), pero se usan para validar: su suma tiene que dar el total
(`TOL_CUENCAS`). Las columnas derivadas (diario, participación, kbbl/día) se ignoran.

Si aparece una columna que el mapeo no conoce, o falta una esperada, `parse_csv` **corta** con
`FormatoInesperado` en vez de ignorarla. Una cuenca o un tipo de recurso nuevo cambia la
identidad total = convencional + shale + tight; ignorarlo dejaría un número plausible y
equivocado sin que nadie se entere. Mismo criterio que tenía el parser del Superset.

## UNIDADES

Las dos series vienen en m3 (petróleo) y miles de m3 (gas). Dividir por 1000 lleva a las
unidades en que se publica cada serie (y en que está la tabla):

    petroleo -> miles de m3          gas -> millones de m3 (mm3)

Verificado contra la base: 2009-2013 el total de gas coincide con el Superset y con el
histórico al 0,00% y el de petróleo queda +1,0..1,3%, la diferencia de clasificación de arriba,
no de escala.

## Cobertura: se carga desde 2009, aunque el archivo arranque en 2006

Los dos recursos arrancan en **2006-01**, pero se carga desde **2009-01** (`INICIO`), igual que
con el Superset; 1996-2008 queda con el histórico (ver `load_history.py`). Medido contra ese
histórico (compilación oficial, que en 2009-2013 coincide con el Superset al 0,000%):

    petróleo CKAN / histórico - 1   2006: -2,7%   2007: -3,2%   2008: -4,5%   2009: +1,0%
    gas      CKAN / histórico - 1   2006: +0,5%   2007: +0,3%   2008: +0,3%   2009: +0,0%

El petróleo del CKAN salta ~5,5 puntos contra la referencia entre 2008 y 2009: el tramo
2006-2008 no es consistente con el resto del archivo (el dato por pozo de esos años parece
incompleto, y por eso el Superset arrancaba en 2009). Empalmar en 2006 metía un escalón de
-6,2% en ene-2006 (contra -0,7% del histórico); empalmar en 2009 deja +1,0 punto en petróleo y
0,0 en gas. `parse_csv` igual lee 2006→ (la validación de columnas y cuencas cubre el archivo
entero); el recorte lo hace `get_serie`.

## Ruta: proxies AR

`datos.energia.gob.ar` no completa el TCP desde la IP del server (ConnectTimeout), pero por un
proxy argentino de Webshare responde (~14 s por request). Las tres requests de la corrida
(package_show y los dos CSV) van por `etl.core.proxies.Rutas`: directo con timeout de conexión
corto y, si falla, la lista AR. `RUTAS.ultima` dice qué ruta sirvió; `run.py` lo reporta. El
certificado del host es válido: no hace falta `verify=False`.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import re
import unicodedata

from etl.core import proxies

BASE = "https://datos.energia.gob.ar"
DATASET = "produccion-de-petroleo-y-gas-por-pozo"
PACKAGE_SHOW = f"{BASE}/api/3/action/package_show?id={DATASET}"
HEADERS = {"User-Agent": "Mozilla/5.0 (hidrocarburos ETL)"}
TIMEOUT = 90  # de lectura; la conexión usa el timeout corto de `RUTAS`

# Presupuesto total de reloj de CADA request (todas las rutas, reintentos y descarga). Son tres
# requests (package_show + 2 CSV de ~30 KB) y no hay fuente de respaldo: 5 min por request deja
# la corrida acotada a ~20 min en el peor caso. Una request sana tarda ~14 s por proxy.
PRESUPUESTO = 5 * 60

# Directo primero, después proxies AR. Una instancia por proceso: el directo caído y el proxy
# que respondió quedan fijos entre las tres requests.
RUTAS = proxies.rutas_ar("hidrocarburos", presupuesto=PRESUPUESTO)

# Lo que publica la fuente está en m3 (petróleo) y miles de m3 (gas). Dividir por esto deja
# petróleo en miles de m3 y gas en millones de m3.
ESCALA = 1000.0

# Primer mes que se carga. El archivo arranca en 2006-01, pero el petróleo de 2006-2008 no empalma
# con el resto (ver "Cobertura" en el docstring).
INICIO = dt.date(2009, 1, 1)

# Columna del índice temporal en el CSV (formato 'YYYY-MM').
COL_TIEMPO = "indice_tiempo"

# Tolerancia relativa entre la suma de las cuencas y el total. En el archivo de petróleo la
# diferencia llega a 6e-5 (redondeo); 0,1% deja margen y sigue detectando una cuenca de menos
# (la más chica, Cuyana, pesa ~1%).
TOL_CUENCAS = 1e-3


class FormatoInesperado(RuntimeError):
    """El CSV no tiene la forma que espera el parser. No se adivina: se corta."""


class RecursoAmbiguo(RuntimeError):
    """package_show no trae exactamente un recurso para la serie. No se elige al azar."""


# Nombre normalizado del recurso de cada serie (ver `_normalizar`). `sub ?tipo` por si lo
# escriben junto; el sufijo "(capitulo iv)" no se exige.
RECURSOS = {
    "petroleo": re.compile(
        r"^serie historica de produccion de petroleo por cuenca y sub ?tipo de recurso\b"),
    "gas": re.compile(
        r"^serie historica de produccion de gas natural por cuenca y sub ?tipo de recurso\b"),
}

# Columnas de cada CSV. `total`/`shale`/`tight` son las que se guardan; `cuencas` se usan sólo
# para validar el total; `ignoradas` son derivadas (diario, participación) y no aportan nada.
# Cualquier columna fuera de estas listas corta el parseo.
COLUMNAS = {
    "petroleo": {
        "total": "total",
        "shale": "shale",
        "tight": "tight",
        "cuencas": ("cuenca_austral", "cuenca_gsj", "cuenca_neuquina", "cuenca_noroeste",
                    "cuenca_cuyana"),
        "ignoradas": ("total_diario", "part_no_conv", "kbbl_diario"),
    },
    "gas": {
        "total": "produccion_gas_natural_total",
        "shale": "produccion_shale_gas",
        "tight": "produccion_tight_gas",
        "cuencas": tuple(f"produccion_gas_natural_cuenca_{c}"
                         for c in ("austral", "gsj", "neuquina", "noroeste", "cuyana")),
        "ignoradas": ("produccion_gas_natural_total_diario", "participacion_no_convencional"),
    },
}


def _normalizar(texto: str) -> str:
    """Minúsculas, sin tildes y con los espacios colapsados (los nombres traen '\\n' sueltos)."""
    sin_tildes = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode()
    return " ".join(sin_tildes.lower().split())


def resolver_recursos(package: dict) -> dict[str, str]:
    """`result` de package_show -> {serie: URL de descarga}. Corta si no hay uno por serie."""
    recursos = package.get("resources") or []
    out: dict[str, str] = {}
    for serie, rx in RECURSOS.items():
        hits = [r for r in recursos if rx.search(_normalizar(r.get("name", "")))]
        if len(hits) != 1:
            nombres = [r.get("name", "").strip() for r in hits]
            raise RecursoAmbiguo(
                f"{serie}: se esperaba 1 recurso en {DATASET} y hay {len(hits)} {nombres}. "
                f"Revisar el dataset y el patrón de RECURSOS en source.py.")
        url = (hits[0].get("url") or "").strip()
        if not url.lower().endswith(".csv"):
            raise RecursoAmbiguo(f"{serie}: el recurso no apunta a un CSV: {url!r}")
        out[serie] = url
    return out


def get_recursos() -> dict[str, str]:
    """package_show del dataset -> {serie: URL de descarga vigente}."""
    resp = RUTAS.fetch("GET", PACKAGE_SHOW, headers=HEADERS, timeout=TIMEOUT)
    datos = resp.json()
    if not datos.get("success") or not isinstance(datos.get("result"), dict):
        raise RecursoAmbiguo(f"package_show de {DATASET} sin éxito: {str(datos)[:200]}")
    return resolver_recursos(datos["result"])


def _mes(valor: str) -> dt.date:
    """'2026-07' -> date(2026, 7, 1). Corta si no tiene esa forma."""
    m = re.fullmatch(r"(\d{4})-(\d{2})", valor.strip())
    if not m:
        raise FormatoInesperado(f"{COL_TIEMPO} con formato inesperado: {valor!r}")
    return dt.date(int(m.group(1)), int(m.group(2)), 1)


def _numero(fila: dict, col: str) -> float | None:
    crudo = (fila.get(col) or "").strip()
    if crudo == "":
        return None
    try:
        return float(crudo)
    except ValueError:
        raise FormatoInesperado(f"{col} no numérico en {fila.get(COL_TIEMPO)!r}: {crudo!r}")


def _validar_columnas(serie: str, fieldnames) -> None:
    cols = COLUMNAS[serie]
    esperadas = {COL_TIEMPO, cols["total"], cols["shale"], cols["tight"],
                 *cols["cuencas"], *cols["ignoradas"]}
    presentes = set(fieldnames or [])
    nuevas, faltan = presentes - esperadas, esperadas - presentes
    if nuevas or faltan:
        raise FormatoInesperado(
            f"{serie}: columnas inesperadas en el CSV (nuevas: {sorted(nuevas)}, faltan: "
            f"{sorted(faltan)}). Si la fuente agregó una cuenca o un tipo de recurso, sumarlo a "
            f"COLUMNAS (y al CHECK de schema.sql si es una serie nueva); ignorarlo rompería la "
            f"identidad del total.")


def parse_csv(serie: str, texto: str) -> dict[dt.date, dict[str, float]]:
    """CSV del recurso -> {mes: {'total': x, 'convencional': y, 'shale': z, 'tight': w}}.

    Valores ya divididos por `ESCALA`; convencional = total - shale - tight. Un mes sin total
    se saltea; si falta shale o tight el mes queda sólo con el total (sin ellos convencional no
    se puede derivar, y 0 es un dato, "no informado" no).
    """
    cols = COLUMNAS[serie]
    reader = csv.DictReader(io.StringIO(texto.lstrip("﻿")))
    _validar_columnas(serie, reader.fieldnames)

    out: dict[dt.date, dict[str, float]] = {}
    for fila in reader:
        fecha = _mes(fila[COL_TIEMPO])
        if fecha in out:
            raise FormatoInesperado(f"{serie}: mes repetido en el CSV: {fecha:%Y-%m}")
        total = _numero(fila, cols["total"])
        if total is None:
            continue
        cuencas = [_numero(fila, c) for c in cols["cuencas"]]
        if all(v is not None for v in cuencas) and total:
            desvio = abs(sum(cuencas) - total) / abs(total)
            if desvio > TOL_CUENCAS:
                raise FormatoInesperado(
                    f"{serie} {fecha:%Y-%m}: la suma de cuencas difiere del total en "
                    f"{desvio:.3%} (tolerancia {TOL_CUENCAS:.1%})")
        datos = {"total": total / ESCALA}
        shale, tight = _numero(fila, cols["shale"]), _numero(fila, cols["tight"])
        if shale is not None and tight is not None:
            convencional = total - shale - tight
            if convencional < 0:
                raise FormatoInesperado(
                    f"{serie} {fecha:%Y-%m}: shale + tight superan al total "
                    f"({shale} + {tight} > {total})")
            datos.update(convencional=convencional / ESCALA, shale=shale / ESCALA,
                         tight=tight / ESCALA)
        out[fecha] = datos
    if not out:
        raise FormatoInesperado(f"{serie}: el CSV no trae ninguna fila con datos")
    return out


def get_serie(serie: str, url: str) -> dict[dt.date, dict[str, float]]:
    """Baja y parsea la serie desde `url` y devuelve los meses desde `INICIO` (2009-01).

    Un solo request trae todo el histórico (~30 KB), así que el incremental filtra en memoria
    (ver `run.py`).
    """
    resp = RUTAS.fetch("GET", url, headers=HEADERS, timeout=TIMEOUT)
    resp.encoding = "utf-8"
    return {f: v for f, v in parse_csv(serie, resp.text).items() if f >= INICIO}
