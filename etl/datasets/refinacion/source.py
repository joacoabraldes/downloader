"""Fuente Superset (Secretaría de Energía): insumos procesados por las refinerías.

Mismo servidor y mismo mecanismo que `ventas_combustibles` —POST a `/api/v1/chart/data` con un
`query_context` propio, porque ningún chart guardado abre el desagregado por concepto sin
truncarlo— pero contra el **dataset 73** (dashboard 96, "Productos procesados (m3)").

    POST /api/v1/chart/data     columns = [indice_tiempo, concepto]

Un solo request trae los 36 conceptos por mes desde 2010-01 (~370 KB).

## El nombre del dashboard miente: son INSUMOS

"Productos procesados" suena a salida y es entrada. Lo que sale de la refinería vive en el
dataset 74 (dashboard 97, "Subproductos obtenidos"). La forma de no confundirlos es mirar los
conceptos: acá dicen `Cuenca Neuquina - Neuquen (Medanito)` y `Biodiesel`; allá, `Gasoil Grado 2
(Común)`.

## Las trampas, las mismas que en ventas_combustibles

1. **El mes en curso viene con `0.0`**, no ausente: `parse` descarta los meses cuyo total es 0.
2. **Nombres con errores de tipeo** en la fuente (`Santa Cruz - On  Shore` con espacio doble,
   `Tierra l Fuego` sin el "de"), así que el match va por nombre normalizado.

Y una propia: la fuente trae `cantidadtoneladas` además de `cantidadm3` para los mismos
conceptos. **Sólo se pide m3.** Mezclar dos medidas de lo mismo en la columna `valor` es la
trampa que ventas_combustibles ya tiene y que acá se evita de entrada.

La columna `rectificado` del dataset vale `False` en las 7.200 filas al 2026-08. Se la deja
afuera: una bandera que nunca se prendió no aporta, y si algún día se prende va a cambiar valores
que el modelo append-only ya captura como snapshot nuevo.

Concepto desconocido: se ingesta igual con un slug derivado (perder el dato es peor) y `run.py`
lo reporta como falla, para que la corrida salga con código != 0. Un concepto de crudo sin
clasificar quedaría fuera de `crudo_procesado` y lo subestimaría en silencio.

El certificado TLS del host está incompleto: va con `verify=False`, igual que ADEFA.

Ruta: desde el 2026-11-20 la IP del server no completa el TCP contra este host, pero por un
proxy argentino sí. El POST va primero directo con timeout de conexión corto y, si el camino
falla, rota por la lista AR (`etl.core.proxies.Rutas`). `RUTAS.ultima` dice qué ruta sirvió.

## Respaldo: el zip de argentina.gob.ar

Desde fines de 2026-11 el host Superset devuelve 503 en todas las rutas, incluso por proxy.
Mismo patrón que `ventas_combustibles`: `get_insumos` prueba Superset (con presupuesto corto) y,
ante CUALQUIER falla, baja `ZIP_URL` (directo, sin proxy, ~1 MB). Si fallan las dos, el error
nombra las dos causas (`FuentesAgotadas`). `ultima_fuente` dice cuál sirvió y es la URL que va
a la columna `fuente`.

El zip trae `TD_cargas_y_subproductos_obtenidos.xlsx` con DOS pivot caches: uno de subproductos
obtenidos (la salida, no sirve) y el de insumos ("ProductosProcesados", ~120 mil registros) con
los campos anio, mes, empresa, refineria, concepto, cantidadm3, cantidadtoneladas,
observaciones y rectificado. Los dos tienen anio/mes/concepto/cantidadm3, así que el cache se
elige por un conjunto de campos que sólo tiene el de insumos (`_CAMPOS_ZIP`, con `rectificado`),
nunca por número (ver `etl.core.pivot_cache`). Los conceptos se escriben igual que en Superset
(con los mismos errores de tipeo) y pasan por el mismo catálogo.

Sumar `cantidadm3` por (anio, mes, concepto) coincide EXACTO con Superset en 2943 de 2952 celdas
2020-01..2026-09; las 9 que no son de 2026-10, una versión más nueva en el zip. Suma simple, sin
doble conteo: al 2026-12 `rectificado` vale '0' en todos los registros y no hay dos registros
con el mismo (anio, mes, empresa, refinería, concepto). Si una rectificación algún día entra
como fila NUEVA al lado de la original, la suma la contaría dos veces: por eso una clave
repetida corta con `FormatoInesperado` en vez de sumarse. `observaciones` es texto libre de la
empresa ("Planta sin producción.", aclaraciones sobre "Otros productos") y no afecta la suma.

Cobertura del zip: **2020-01** en adelante. Igual que en ventas, el último mes pasa además un
control de VOLUMEN (`_ultimo_mes_bajo`): el crudo procesado contra el mismo mes del año anterior
(o la mediana de los 3 previos). Por debajo de `UMBRAL_VOLUMEN` se descarta como incompleto.

Tiempo, peor caso: Superset PRESUPUESTO_SUPERSET 180 s + desborde (12 s + 120 s) + lista de
proxies (~40 s) -> ~6 min; zip PRESUPUESTO_ZIP 180 s + desborde (15 s + 60 s) -> ~4,5 min.
"""
from __future__ import annotations

import collections
import csv
import dataclasses
import datetime as dt
import io
import json
import re
import statistics
import unicodedata

import requests

from etl.core import http, pivot_cache, proxies
from . import config

BASE = "https://estadisticas.energia.gob.ar"
API_DATA = f"{BASE}/api/v1/chart/data"
HEADERS = {"User-Agent": "Mozilla/5.0 (refinacion ETL)",
           "Content-Type": "application/json"}
TIMEOUT = 120  # de lectura; la conexión usa el timeout corto de `RUTAS`

# Superset tiene respaldo (el zip): presupuesto total corto y a lo sumo 2 intentos, para que el
# zip arranque en minutos y no después de rotar proxies colgados. Mismos números que ventas.
PRESUPUESTO_SUPERSET = 180
REINTENTOS_SUPERSET = 2

# Directo primero, después proxies AR (ver `etl.core.proxies.Rutas`).
RUTAS = proxies.rutas_ar("refinacion", presupuesto=PRESUPUESTO_SUPERSET)

INICIO = dt.date(2010, 1, 1)

# Respaldo cuando Superset no responde (ver docstring).
ZIP_URL = ("https://www.argentina.gob.ar/sites/default/files/"
           "td_cargas_y_subproductos_obtenidos_1.zip")
# (conexión, lectura). ~1 MB desde un host que responde rápido: el tope lo pone PRESUPUESTO_ZIP.
ZIP_TIMEOUT = (15, 60)
ZIP_REINTENTOS = 3
PRESUPUESTO_ZIP = 180
INICIO_ZIP = dt.date(2020, 1, 1)  # primer mes con registros en el zip

# Control de volumen del último mes del zip: se descarta si el crudo procesado queda por debajo
# de este cociente contra el mismo mes del año anterior (o contra la mediana de los 3 previos).
# En el zip real (2021-01..2026-10) el cociente interanual mínimo del crudo fue 0,897
# (2025-05); contra la mediana de 3 meses, 0,80 (2025-02), sin contar abril de 2020 (0,60,
# cuarentena). 0,75 deja margen para una parada de planta genuina y sí detecta un mes cargado
# a medias; un faltante chico (5-10%) NO lo detecta.
UMBRAL_VOLUMEN = 0.75
# Fracción máxima de registros con cantidad o concepto vacíos. En el zip real no hay ninguno.
MAX_OMITIDOS = 0.01

# Campos del pivot cache de insumos. `rectificado` (y `refineria`) no están en el de
# subproductos: es lo que hace única la elección. empresa y refinería van para detectar claves
# repetidas (ver docstring).
_CAMPOS_ZIP = ("anio", "mes", "empresa", "refineria", "concepto", "cantidadm3", "rectificado")

FUENTE_SUPERSET = API_DATA
FUENTE_ZIP = ZIP_URL
NOMBRES = {FUENTE_SUPERSET: "Superset Sec. Energia", FUENTE_ZIP: "zip argentina.gob.ar"}

# Qué fuente sirvió en la última llamada a `get_insumos` y, si hubo que caer al zip, por qué
# falló Superset (ya sanitizado). `lectura_zip` trae contadores y control del zip (o None).
ultima_fuente: str | None = None
falla_superset: str | None = None
lectura_zip: "LecturaZip | None" = None


class FormatoInesperado(RuntimeError):
    """La respuesta no tiene la forma que espera el parser. No se adivina: se corta."""


class FuentesAgotadas(RuntimeError):
    """Fallaron Superset y el zip de respaldo. El mensaje nombra las dos causas."""


@dataclasses.dataclass
class ControlVolumen:
    """Resultado del control de volumen del último mes del zip."""
    mes: dt.date
    cociente: float       # crudo procesado del mes / referencia
    referencia: str       # "2025-10" o "mediana 2026-07..2026-09"
    descartado: bool


@dataclasses.dataclass
class LecturaZip:
    """Lo que devuelve `leer_zip`: los datos más lo que `run.py` tiene que dejar en el log."""
    meses: dict[dt.date, dict[str, float]]
    desconocidos: set[str]
    registros: int        # registros leídos del pivot cache
    omitidos: int         # registros con cantidad o concepto vacíos (no suman)
    rectificados: int     # registros con rectificado distinto de '0' (suman: no hay repetidos)
    control: ControlVolumen | None


def _norm(s: str) -> str:
    """Minúsculas sin acentos y sin espacios dobles (la fuente tiene ambos errores)."""
    s = unicodedata.normalize("NFKD", (s or "").strip())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip().lower()


def _slug(nombre: str) -> str:
    """Slug de respaldo para un concepto que no está en el catálogo."""
    return re.sub(r"[^a-z0-9]+", "_", _norm(nombre)).strip("_")[:60] or "desconocido"


def query_context() -> dict:
    """El `query_context` del POST. Explícito y en un solo lugar para poder auditarlo."""
    return {
        "datasource": {"id": config.DATASOURCE_ID, "type": "table"},
        "queries": [{
            "columns": ["indice_tiempo", "concepto"],
            "metrics": [{
                "aggregate": "SUM",
                "column": {"column_name": config.METRICA},
                "expressionType": "SIMPLE",
                "label": "v",
            }],
            "row_limit": 200000,
            "orderby": [],
        }],
        "result_format": "csv",
        "result_type": "full",
    }


def _incompletos(meses: dict[dt.date, dict[str, float]]) -> list[dt.date]:
    """Meses con menos de la mitad de los conceptos con dato que un mes típico.

    Mismo criterio que `ventas_combustibles.source._incompletos`: un filtro por "total == 0" deja
    pasar el mes en curso cuando trae UN concepto con carga parcial (pasó en ventas, 2026-09).
    """
    con_dato = {f: sum(1 for v in d.values() if v != 0) for f, d in meses.items()}
    if not con_dato:
        return []
    tipico = statistics.median(con_dato.values())
    return [f for f, n in con_dato.items() if n == 0 or n < tipico / 2]


def parse(texto: str) -> tuple[dict[dt.date, dict[str, float]], set[str]]:
    """CSV del POST -> ({mes: {serie: valor}}, {conceptos fuera del catálogo})."""
    reader = csv.DictReader(io.StringIO(texto))
    faltan = {"indice_tiempo", "concepto", "v"} - set(reader.fieldnames or [])
    if faltan:
        raise FormatoInesperado(f"faltan columnas en la respuesta: {sorted(faltan)}")

    meses: dict[dt.date, dict[str, float]] = {}
    desconocidos: set[str] = set()
    for fila in reader:
        m = re.match(r"(\d{4})-(\d{2})", (fila["indice_tiempo"] or "").strip())
        if not m:
            raise FormatoInesperado(f"indice_tiempo inesperado: {fila['indice_tiempo']!r}")
        serie = _serie(fila["concepto"], desconocidos)
        crudo = (fila["v"] or "").strip()
        if crudo == "":
            continue
        meses.setdefault(dt.date(int(m.group(1)), int(m.group(2)), 1), {})[serie] = float(crudo)
    return _sin_placeholders(meses), desconocidos


def _serie(concepto: str, desconocidos: set[str]) -> str:
    """Serie del catálogo para `concepto`; si no está, slug de respaldo y se anota el nombre."""
    entrada = config.CATALOGO.get(_norm(concepto))
    if entrada:
        return entrada[0]
    desconocidos.add(concepto)
    return _slug(concepto)


def _sin_placeholders(meses: dict[dt.date, dict[str, float]]) -> dict[dt.date, dict[str, float]]:
    """El mes en curso llega en cero o casi (a veces con un concepto cargado a medias): es un
    placeholder, no un dato. Ver `_incompletos`. Vale para las dos fuentes."""
    for f in _incompletos(meses):
        del meses[f]
    if not meses:
        raise FormatoInesperado("la respuesta no trae ningún mes con datos")
    return meses


def _volumen(conceptos: dict[str, float]) -> float:
    """Crudo procesado del mes: la magnitud que se sigue (ver config)."""
    return sum(v for s, v in conceptos.items() if config.TIPO_POR_SERIE.get(s) == "crudo")


def _ultimo_mes_bajo(meses: dict[dt.date, dict[str, float]]) -> ControlVolumen | None:
    """Control de volumen del último mes (ver UMBRAL_VOLUMEN). None si no hay referencia.

    Referencia: el mismo mes del año anterior (la serie tiene estacionalidad y paradas de
    planta programadas); si el zip no lo trae, la mediana de los 3 meses previos. Mismo
    criterio que `ventas_combustibles.source._ultimo_mes_bajo`.
    """
    ultimo = max(meses)
    previo = ultimo.replace(year=ultimo.year - 1)
    if previo in meses and _volumen(meses[previo]) > 0:
        ref, nombre = _volumen(meses[previo]), f"{previo:%Y-%m}"
    else:
        anteriores = sorted(f for f in meses if f < ultimo)[-3:]
        if len(anteriores) < 3:
            return None
        ref = statistics.median(_volumen(meses[f]) for f in anteriores)
        nombre = f"mediana {anteriores[0]:%Y-%m}..{anteriores[-1]:%Y-%m}"
        if ref <= 0:
            return None
    cociente = _volumen(meses[ultimo]) / ref
    return ControlVolumen(ultimo, cociente, nombre, cociente < UMBRAL_VOLUMEN)


def leer_zip(contenido: bytes) -> LecturaZip:
    """Zip (o .xlsx) de argentina.gob.ar -> datos + contadores + control de volumen.

    Suma `cantidadm3` por (anio, mes, concepto) sobre el pivot cache de insumos, recorrido en
    streaming con `etl.core.pivot_cache.registros`. Corta si una clave (anio, mes, empresa,
    refinería, concepto) aparece dos veces: sumarla sería doble conteo.
    """
    sumas: dict[tuple[dt.date, str], float] = collections.defaultdict(float)
    desconocidos: set[str] = set()
    vistos: set[tuple] = set()
    leidos = omitidos = rectificados = 0
    for anio, mes, empresa, refineria, concepto, m3, rectificado in pivot_cache.registros(
            contenido, _CAMPOS_ZIP, error=FormatoInesperado):
        leidos += 1
        try:
            fecha = dt.date(int(float(anio)), int(float(mes)), 1)
        except (TypeError, ValueError):
            raise FormatoInesperado(f"anio/mes inesperado: {anio!r}/{mes!r}")
        clave = (fecha, empresa, refineria, concepto)
        if clave in vistos:
            raise FormatoInesperado(
                f"registro repetido en el pivot cache: {fecha:%Y-%m} {empresa!r} {refineria!r} "
                f"{concepto!r} (¿rectificación como fila nueva?). Sumarlo sería doble conteo.")
        vistos.add(clave)
        if (rectificado or "0").strip().lower() not in ("0", "false"):
            rectificados += 1
        if m3 is None or concepto is None:
            omitidos += 1
            continue
        sumas[(fecha, _serie(concepto, desconocidos))] += float(m3)

    if leidos and omitidos / leidos > MAX_OMITIDOS:
        raise FormatoInesperado(
            f"{omitidos} de {leidos} registros del pivot cache sin cantidad o concepto "
            f"(más del {MAX_OMITIDOS:.0%}): el formato cambió")

    meses: dict[dt.date, dict[str, float]] = {}
    for (fecha, serie), v in sumas.items():
        meses.setdefault(fecha, {})[serie] = v
    meses = _sin_placeholders(meses)
    control = _ultimo_mes_bajo(meses)
    if control is not None and control.descartado:
        del meses[control.mes]
        if not meses:
            raise FormatoInesperado("la respuesta no trae ningún mes con datos")
    return LecturaZip(meses, desconocidos, leidos, omitidos, rectificados, control)


def _post_con_reintentos() -> requests.Response:
    """POST con la política de reintentos de `etl.core.http` (la aplica `Rutas.fetch`), pero
    con presupuesto corto y 2 intentos: hay respaldo, así que no conviene insistir. Cada intento
    va por la primera ruta que responda: directo o, si el camino falla, proxies AR."""
    return RUTAS.fetch("POST", API_DATA, headers=HEADERS, data=json.dumps(query_context()),
                       timeout=TIMEOUT, verify=False, reintentos=REINTENTOS_SUPERSET,
                       presupuesto=PRESUPUESTO_SUPERSET)


def get_insumos_superset() -> tuple[dict[dt.date, dict[str, float]], set[str]]:
    """Baja y parsea la serie completa de Superset (2010-01 → último mes publicado)."""
    resp = _post_con_reintentos()
    resp.encoding = "utf-8"
    return parse(resp.text)


def get_insumos_zip() -> tuple[dict[dt.date, dict[str, float]], set[str]]:
    """Baja y parsea el zip de respaldo (2020-01 → último mes publicado). Va directo: el host
    de argentina.gob.ar responde desde la IP del server y tiene el certificado completo.
    Deja los contadores y el control de volumen en `lectura_zip`."""
    global lectura_zip
    resp = http.fetch(ZIP_URL, timeout=ZIP_TIMEOUT, reintentos=ZIP_REINTENTOS,
                      presupuesto=PRESUPUESTO_ZIP)
    lectura_zip = leer_zip(resp.content)
    return lectura_zip.meses, lectura_zip.desconocidos


def get_insumos() -> tuple[dict[dt.date, dict[str, float]], set[str]]:
    """Superset primero; ante cualquier falla, el zip. Si fallan las dos, `FuentesAgotadas`.

    Deja en `ultima_fuente` la URL de la fuente que sirvió y en `falla_superset` por qué hubo
    que caer al zip (None si Superset respondió). Los mensajes pasan por `RUTAS.sanitize`
    porque el error de Superset puede traer la URL del proxy con credenciales.
    """
    global ultima_fuente, falla_superset, lectura_zip
    ultima_fuente = falla_superset = lectura_zip = None
    try:
        datos = get_insumos_superset()
        ultima_fuente = FUENTE_SUPERSET
        return datos
    except Exception as e:
        falla_superset = RUTAS.sanitize(f"{type(e).__name__}: {e}")
    try:
        datos = get_insumos_zip()
    except Exception as e:
        falla_zip = RUTAS.sanitize(f"{type(e).__name__}: {e}")
        raise FuentesAgotadas(f"fallaron las dos fuentes — Superset: {falla_superset} | "
                              f"zip: {falla_zip}") from e
    ultima_fuente = FUENTE_ZIP
    return datos
