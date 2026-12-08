"""Fuente Superset (Secretaría de Energía): ventas de derivados al mercado interno.

Sale del mismo servidor que `hidrocarburos` —`estadisticas.energia.gob.ar`, Apache Superset con
la API REST abierta— pero por un camino distinto: acá NO alcanza un chart guardado.

## Por qué POST y no el CSV de un chart

Los charts de los dashboards 4, 5 y 6 traen el TOTAL del mes, sin abrir por producto (el único
que abre, el `slice=31`, es una tabla con `row_limit` y llega truncada). El desagregado se pide
con un `query_context` propio:

    POST /api/v1/chart/data      columns = [indice_tiempo, producto, unidad]

El endpoint acepta la consulta sin login ni CSRF, igual que el GET. Un solo request trae los 51
productos por mes desde 2010-01 (~380 KB), así que no hay endpoint "por mes" ni hace falta: el
incremental filtra en memoria.

## Las tres trampas de este dataset

1. **El mes en curso viene con `0.0`, no ausente.** La fila del mes corriente existe con cero en
   (casi) todos los productos; a veces uno trae una carga parcial. Un ETL ingenuo carga eso como
   dato. Por eso `parse` descarta los meses con menos de la mitad de los productos con dato que
   un mes típico: no es información, es el placeholder.

2. **Hay CRUDO adentro del dataset de ventas.** 15 de los 51 productos son petróleo por cuenca.
   Se ingestan igual (son un dato) pero el catálogo los marca `tipo='crudo'` y quedan fuera de
   todos los totales. Ver `config.py` y `schema.sql`.

3. **Tres unidades conviven en la misma columna `cantidad`**: (m3), (Ton) y (miles/m3). La
   unidad viene como columna aparte del dataset y se guarda en la dimensión; los totales del
   schema filtran por ella. Sumar la columna sin mirar `unidad` mezcla metros cúbicos con
   toneladas — que es exactamente el error que cometí la primera vez que miré esta fuente.

## Producto desconocido: se ingesta Y se avisa

A diferencia de `hidrocarburos`, acá un producto nuevo NO corta la corrida: se guarda igual con
su slug derivado, porque perder el dato es peor. Pero `run.py` lo registra como falla para que la
corrida salga con código != 0. Un refinado nuevo sin clasificar quedaría fuera de los totales y
los subestimaría en silencio, que es lo que no se ve mirando el número.

El certificado TLS del host está incompleto: va con `verify=False`, igual que ADEFA.

Ruta: desde el 2026-11-20 la IP del server no completa el TCP contra este host, pero por un
proxy argentino sí. El POST va primero directo con timeout de conexión corto y, si el camino
falla, rota por la lista AR (`etl.core.proxies.Rutas`). `RUTAS.ultima` dice qué ruta sirvió.

## Respaldo: el zip de argentina.gob.ar

Desde fines de 2026-11 el host Superset devuelve 503 de Apache en todas las rutas, incluso por
proxy. `get_ventas` prueba primero Superset y, ante CUALQUIER falla de ese camino, baja
`ZIP_URL` (directo, sin proxy, ~6 MB). Si las dos fallan, el error nombra las dos causas.
`ultima_fuente` dice cuál sirvió (es la URL que va a la columna `fuente`).

El zip trae `TD_Ventas_mercado.xlsx`. La hoja visible es una tabla dinámica de UN mes: no sirve.
El dato está en el pivot cache: `pivotCacheDefinition` lista los campos (anio, mes, empresa,
tipo/subtipo de comercialización, producto, unidad, provincia, cantidad, país) con su dominio en
`sharedItems`, y `pivotCacheRecords` trae ~1,46 M registros (`<x v="i"/>` = índice al dominio
del campo, `<n>`/`<s>` = valor literal). El XML de registros pesa ~160 MB descomprimido: se lee
en streaming con `iterparse`, nunca entero. Sumando `cantidad` por (anio, mes, producto) coincide
EXACTO con Superset en los 51 productos (verificado 2025-01..2026-09).

Dos salvedades: los registros empiezan en **2020-01** (el dominio de `anio` dice 2010, pero no
hay registros anteriores: no creerle) y el último mes puede llegar parcial (en 2026-10 traía
~10% menos registros). Por eso al zip se le aplica el mismo filtro de placeholder (`_incompletos`)
que a Superset, y los productos fuera del catálogo van al mismo conjunto de desconocidos.

El filtro de placeholder CUENTA productos con dato: un último mes con los 51 productos pero cada
uno cargado a medias lo pasa. Por eso, sólo para el zip, el último mes pasa además un control de
VOLUMEN (`_ultimo_mes_bajo`): el total de refinados en m3 contra el mismo mes del año anterior
(la serie es estacional: febrero corto, verano/invierno). Si queda por debajo de
`UMBRAL_VOLUMEN`, se descarta como incompleto (no se guarda como `definitivo`) y `run.py` lo
anota. Los registros con cantidad o producto vacíos se cuentan (`LecturaZip.omitidos`); si
pasan de `MAX_OMITIDOS` del total, el formato cambió y se corta.

## Tiempo: peor caso acotado

El cron no tiene timeout externo, así que cada pata tiene un presupuesto total de reloj (ver
`etl.core.http` y `etl.core.proxies.Rutas`): intentos, esperas y descarga del cuerpo, con el
cuerpo leído en streaming porque el timeout de lectura de requests es por lectura del socket.
Ahora que hay respaldo, Superset va con presupuesto corto para que el zip arranque rápido.

  - Superset: PRESUPUESTO_SUPERSET 180 s + desborde de una conexión (12 s) y una lectura
    (90 s) + bajar la lista de proxies (~40 s)          -> ~5,4 min
  - zip: PRESUPUESTO_ZIP 360 s + desborde de una conexión (15 s) y una lectura (60 s)
                                                        -> ~7,3 min
  - parse del zip (~1,46 M registros, CPU)              -> ~0,5-1 min

Peor caso de `get_ventas` cuando todo se cuelga: ~14 min (antes: ~45 min sólo en Superset, sin
contar un servidor que gotea bytes, que no tenía tope).
"""
from __future__ import annotations

import collections
import dataclasses
import datetime as dt
import csv
import io
import json
import re
import statistics
import unicodedata
import zipfile
from xml.etree.ElementTree import iterparse, fromstring

import requests

from etl.core import http, proxies
from . import config

BASE = "https://estadisticas.energia.gob.ar"
API_DATA = f"{BASE}/api/v1/chart/data"
HEADERS = {"User-Agent": "Mozilla/5.0 (ventas combustibles ETL)",
           "Content-Type": "application/json"}
TIMEOUT = 90  # de lectura; la conexión usa el timeout corto de `RUTAS`

# Superset tiene respaldo (el zip): presupuesto total corto y a lo sumo 2 intentos, para que el
# zip arranque en minutos y no después de rotar proxies colgados (ver "Tiempo" arriba).
PRESUPUESTO_SUPERSET = 180
REINTENTOS_SUPERSET = 2

# Directo primero, después proxies AR (ver `etl.core.proxies.Rutas`).
RUTAS = proxies.rutas_ar("ventas_combustibles", presupuesto=PRESUPUESTO_SUPERSET)

# Primer mes que cubre la fuente.
INICIO = dt.date(2010, 1, 1)

# Respaldo cuando Superset no responde (ver docstring). Primer mes con registros en el zip.
ZIP_URL = "https://www.argentina.gob.ar/sites/default/files/td_ventas_mercado_1.zip"
# (conexión, lectura). El zip pesa ~6 MB y el host responde rápido desde el server: el tope
# total lo pone PRESUPUESTO_ZIP, no la suma de timeouts por intento.
ZIP_TIMEOUT = (15, 60)
ZIP_REINTENTOS = 3
PRESUPUESTO_ZIP = 360
INICIO_ZIP = dt.date(2020, 1, 1)

# Control de volumen del último mes del zip (ver docstring): se descarta si el total de
# refinados en m3 queda por debajo de este cociente contra el mismo mes del año anterior (o,
# si el zip no lo trae, contra la mediana de los 3 meses previos). En el zip real, 2021-01 ..
# 2026-10, el cociente interanual mínimo fue 0,861 (2021-02 contra el febrero pre-pandemia) y
# desde 2022 el mínimo es 0,894 (2024-03); contra la mediana de 3 meses, 0,892 (2024-02).
# 0,75 deja ~11 puntos de margen bajo el peor mes real: no descarta caídas genuinas como las de
# 2024 y sí un mes cargado a medias. Un faltante chico (5-10%) NO lo detecta: es el costo de no
# tirar datos buenos.
UMBRAL_VOLUMEN = 0.75
# Fracción máxima de registros del pivot cache con cantidad o producto vacíos. En el zip real
# no hay ninguno; más del 1% es otro formato, no ruido.
MAX_OMITIDOS = 0.01

# Series que suman al control de volumen: refinados en m3 (sin crudo, sin toneladas ni gas).
_SERIES_VOLUMEN = frozenset(s for s, unidad, tipo, _ in config.CATALOGO.values()
                            if tipo == "refinado" and unidad == "(m3)")

FUENTE_SUPERSET = API_DATA
FUENTE_ZIP = ZIP_URL
NOMBRES = {FUENTE_SUPERSET: "Superset Sec. Energia", FUENTE_ZIP: "zip argentina.gob.ar"}

# Qué fuente sirvió en la última llamada a `get_ventas` (FUENTE_SUPERSET o FUENTE_ZIP) y, si
# hubo que caer al zip, por qué falló Superset (ya sanitizado). `lectura_zip` trae los
# contadores y el control de volumen del zip cuando sirvió él (None si sirvió Superset).
ultima_fuente: str | None = None
falla_superset: str | None = None
lectura_zip: "LecturaZip | None" = None

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_CAMPOS_ZIP = ("anio", "mes", "producto", "cantidad")

# Sufijo de unidad pegado al nombre del producto ('Fueloil(Ton)'), que se saca antes de
# normalizar: la unidad ya viene en su propia columna y repetirla en el nombre sólo estorba.
_SUFIJO = re.compile(r"\((?:m3|Ton|miles/m3)\)\s*$", re.IGNORECASE)


class FormatoInesperado(RuntimeError):
    """La respuesta no tiene la forma que espera el parser. No se adivina: se corta."""


class FuentesAgotadas(RuntimeError):
    """Fallaron Superset y el zip de respaldo. El mensaje nombra las dos causas."""


@dataclasses.dataclass
class ControlVolumen:
    """Resultado del control de volumen del último mes del zip."""
    mes: dt.date
    cociente: float       # volumen m3 del mes / referencia
    referencia: str       # "2025-10" o "mediana 2026-07..2026-09"
    descartado: bool


@dataclasses.dataclass
class LecturaZip:
    """Lo que devuelve `leer_zip`: los datos más lo que `run.py` tiene que dejar en el log."""
    meses: dict[dt.date, dict[str, float]]
    desconocidos: set[str]
    registros: int        # registros `<r>` leídos del pivot cache
    omitidos: int         # registros con cantidad o producto vacíos (no suman)
    control: ControlVolumen | None


def _norm(s: str) -> str:
    """Nombre de producto normalizado: sin sufijo de unidad, sin acentos, sin espacios dobles.

    Se normaliza porque la fuente escribe con errores que un match exacto no perdona:
    'Gasoil Grado 3 (Ultra) (m3)' tiene un espacio de más, 'Santa Cruz - On  Shore' tiene un
    espacio doble y 'Tierra l Fuego' le come el "de".
    """
    s = _SUFIJO.sub("", (s or "").strip())
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip().lower()


def _slug(nombre: str) -> str:
    """Slug de respaldo para un producto que no está en el catálogo."""
    return re.sub(r"[^a-z0-9]+", "_", _norm(nombre)).strip("_")[:60] or "desconocido"


def query_context() -> dict:
    """El `query_context` del POST. Explícito y en un solo lugar para poder auditarlo."""
    return {
        "datasource": {"id": config.DATASOURCE_ID, "type": "table"},
        "queries": [{
            "columns": ["indice_tiempo", "producto", "unidad"],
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
    """Meses que son placeholder: menos de la mitad de los productos con dato que un mes típico.

    El mes en curso no siempre llega TODO en cero: en 2026-09 vino con 32 productos en 0 y
    `gasoil_g2_comun` con 1.290 m3 (una carga parcial). Un filtro por "total == 0" lo dejaba
    pasar y la serie mostraba caídas de casi 100% en gasoil, nafta y asfaltos. Se compara
    contra la mediana de productos con dato del resto de la historia, no contra un número fijo,
    porque el catálogo cambia (el crudo desaparece en 2025).
    """
    con_dato = {f: sum(1 for v in d.values() if v != 0) for f, d in meses.items()}
    if not con_dato:
        return []
    tipico = statistics.median(con_dato.values())
    return [f for f, n in con_dato.items() if n == 0 or n < tipico / 2]


def parse(texto: str) -> tuple[dict[dt.date, dict[str, float]], set[str]]:
    """CSV del POST -> ({mes: {serie: valor}}, {productos que no están en el catálogo}).

    Descarta los meses placeholder (ver `_incompletos`): la fuente publica el mes en curso en
    cero o casi, y guardar eso sería inventar un derrumbe del consumo.
    """
    reader = csv.DictReader(io.StringIO(texto))
    faltan = {"indice_tiempo", "producto", "unidad", "v"} - set(reader.fieldnames or [])
    if faltan:
        raise FormatoInesperado(f"faltan columnas en la respuesta: {sorted(faltan)}")

    meses: dict[dt.date, dict[str, float]] = {}
    desconocidos: set[str] = set()
    for fila in reader:
        m = re.match(r"(\d{4})-(\d{2})", (fila["indice_tiempo"] or "").strip())
        if not m:
            raise FormatoInesperado(f"indice_tiempo inesperado: {fila['indice_tiempo']!r}")
        fecha = dt.date(int(m.group(1)), int(m.group(2)), 1)
        serie = _serie(fila["producto"], desconocidos)
        crudo = (fila["v"] or "").strip()
        if crudo == "":
            continue
        meses.setdefault(fecha, {})[serie] = float(crudo)
    return _sin_placeholders(meses), desconocidos


def _serie(producto: str, desconocidos: set[str]) -> str:
    """Serie del catálogo para `producto`; si no está, slug de respaldo y se anota el nombre."""
    entrada = config.CATALOGO.get(_norm(producto))
    if entrada:
        return entrada[0]
    desconocidos.add(producto)
    return _slug(producto)


def _sin_placeholders(meses: dict[dt.date, dict[str, float]]) -> dict[dt.date, dict[str, float]]:
    """Saca los meses placeholder (ver `_incompletos`); vale para las dos fuentes."""
    for f in _incompletos(meses):
        del meses[f]
    if not meses:
        raise FormatoInesperado("la respuesta no trae ningún mes con datos")
    return meses


def _valor(el) -> str | None:
    """Valor de un ítem del pivot cache (`<n>`, `<s>`, `<d>`, `<b>`, `<e>`); `<m/>` = None."""
    return None if el.tag == _NS + "m" else el.get("v")


def _abrir_xlsx(contenido: bytes) -> zipfile.ZipFile:
    """El zip de descarga trae un único .xlsx adentro; se acepta también el .xlsx pelado."""
    z = zipfile.ZipFile(io.BytesIO(contenido))
    if any(n.startswith("xl/") for n in z.namelist()):
        return z
    xlsx = [n for n in z.namelist() if n.lower().endswith(".xlsx")]
    if len(xlsx) != 1:
        raise FormatoInesperado(f"el zip no trae un único .xlsx: {z.namelist()}")
    return zipfile.ZipFile(io.BytesIO(z.read(xlsx[0])))


def _pivot_cache(x: zipfile.ZipFile) -> tuple[list[str], list[list[str | None]], str]:
    """(nombres de campo, dominio de cada campo, nombre del XML de registros).

    Se elige el pivot cache que tenga los campos que hacen falta, en vez de fijar el `1`.
    El XML de registros lleva el mismo número que la definición (convención de Excel).
    """
    defs = sorted(n for n in x.namelist()
                  if re.fullmatch(r"xl/pivotCache/pivotCacheDefinition\d+\.xml", n))
    for nombre in defs:
        raiz = fromstring(x.read(nombre))
        campos = raiz.findall(f"{_NS}cacheFields/{_NS}cacheField")
        nombres = [c.get("name") for c in campos]
        if set(_CAMPOS_ZIP) <= set(nombres):
            dominios = [[_valor(it) for it in c.iterfind(f"{_NS}sharedItems/*")]
                        for c in campos]
            registros = nombre.replace("Definition", "Records")
            if registros not in x.namelist():
                raise FormatoInesperado(f"falta {registros} en el xlsx")
            return nombres, dominios, registros
    raise FormatoInesperado(f"ningún pivot cache trae los campos {_CAMPOS_ZIP}")


def _volumen(productos: dict[str, float]) -> float:
    return sum(v for serie, v in productos.items() if serie in _SERIES_VOLUMEN)


def _ultimo_mes_bajo(meses: dict[dt.date, dict[str, float]]) -> ControlVolumen | None:
    """Control de volumen del último mes (ver UMBRAL_VOLUMEN). None si no hay referencia.

    Referencia: el mismo mes del año anterior, porque la serie es estacional (febrero tiene
    ~10% menos que enero y marzo sin que falte nada; una mediana de meses previos lo
    confundiría con un faltante). Si el zip no trae ese mes, la mediana de los 3 previos.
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

    Suma `cantidad` por (anio, mes, producto) recorriendo el pivot cache en streaming: el XML de
    registros pesa ~160 MB y cargarlo entero es lo que no hay que hacer. Tampoco alcanza con
    vaciar cada `<r>` (`el.clear()`): el elemento vacío sigue colgado de la raíz y con ~1,46 M
    registros eso son ~140 MB de pico. Se toma la raíz en el primer evento y se la vacía después
    de cada registro, así la memoria queda plana.
    """
    x = _abrir_xlsx(contenido)
    nombres, dominios, registros = _pivot_cache(x)
    ia, im, ip, iq = (nombres.index(n) for n in _CAMPOS_ZIP)
    necesarios = {ia, im, ip, iq}
    tag_r = _NS + "r"

    sumas: dict[tuple[dt.date, str], float] = collections.defaultdict(float)
    desconocidos: set[str] = set()
    leidos = omitidos = 0
    with x.open(registros) as f:
        eventos = iterparse(f, events=("start", "end"))
        _, raiz = next(eventos)
        for evento, el in eventos:
            if evento != "end" or el.tag != tag_r:
                continue
            vals: dict[int, str | None] = {}
            for i, c in enumerate(el):
                if i not in necesarios:
                    continue
                if c.tag == _NS + "x":
                    vals[i] = dominios[i][int(c.get("v"))]
                else:
                    vals[i] = _valor(c)
            raiz.clear()  # suelta este <r> (y los anteriores): memoria plana
            leidos += 1
            if len(vals) != len(necesarios):
                raise FormatoInesperado(f"registro del pivot cache con campos de menos: {vals}")
            try:
                fecha = dt.date(int(float(vals[ia])), int(float(vals[im])), 1)
            except (TypeError, ValueError):
                raise FormatoInesperado(f"anio/mes inesperado: {vals[ia]!r}/{vals[im]!r}")
            if vals[iq] is None or vals[ip] is None:
                omitidos += 1
                continue
            sumas[(fecha, _serie(vals[ip], desconocidos))] += float(vals[iq])

    if leidos and omitidos / leidos > MAX_OMITIDOS:
        raise FormatoInesperado(
            f"{omitidos} de {leidos} registros del pivot cache sin cantidad o producto "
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
    return LecturaZip(meses, desconocidos, leidos, omitidos, control)


def parse_zip(contenido: bytes) -> tuple[dict[dt.date, dict[str, float]], set[str]]:
    """Zip (o .xlsx) de argentina.gob.ar -> misma forma que `parse` (ver `leer_zip`)."""
    lectura = leer_zip(contenido)
    return lectura.meses, lectura.desconocidos


def _post_con_reintentos() -> requests.Response:
    """POST con la política de reintentos de `etl.core.http` (la aplica `Rutas.fetch`), pero
    con presupuesto corto y 2 intentos: hay respaldo, así que no conviene insistir. Cada intento
    va por la primera ruta que responda: directo o, si el camino falla, proxies AR."""
    return RUTAS.fetch("POST", API_DATA, headers=HEADERS, data=json.dumps(query_context()),
                       timeout=TIMEOUT, verify=False, reintentos=REINTENTOS_SUPERSET,
                       presupuesto=PRESUPUESTO_SUPERSET)


def get_ventas_superset() -> tuple[dict[dt.date, dict[str, float]], set[str]]:
    """Baja y parsea la serie completa de Superset (2010-01 → último mes publicado)."""
    resp = _post_con_reintentos()
    resp.encoding = "utf-8"
    return parse(resp.text)


def get_ventas_zip() -> tuple[dict[dt.date, dict[str, float]], set[str]]:
    """Baja y parsea el zip de respaldo (2020-01 → último mes publicado). Va directo: el host
    de argentina.gob.ar responde desde la IP del server y tiene el certificado completo.
    Deja los contadores y el control de volumen en `lectura_zip`."""
    global lectura_zip
    resp = http.fetch(ZIP_URL, timeout=ZIP_TIMEOUT, reintentos=ZIP_REINTENTOS,
                      presupuesto=PRESUPUESTO_ZIP)
    lectura_zip = leer_zip(resp.content)
    return lectura_zip.meses, lectura_zip.desconocidos


def get_ventas() -> tuple[dict[dt.date, dict[str, float]], set[str]]:
    """Superset primero; ante cualquier falla, el zip. Si fallan las dos, `FuentesAgotadas`.

    Deja en `ultima_fuente` la URL de la fuente que sirvió y en `falla_superset` por qué hubo
    que caer al zip (None si Superset respondió). Los mensajes pasan por `RUTAS.sanitize`
    porque el error de Superset puede traer la URL del proxy con credenciales.
    """
    global ultima_fuente, falla_superset, lectura_zip
    ultima_fuente = falla_superset = lectura_zip = None
    try:
        datos = get_ventas_superset()
        ultima_fuente = FUENTE_SUPERSET
        return datos
    except Exception as e:
        falla_superset = RUTAS.sanitize(f"{type(e).__name__}: {e}")
    try:
        datos = get_ventas_zip()
    except Exception as e:
        falla_zip = RUTAS.sanitize(f"{type(e).__name__}: {e}")
        raise FuentesAgotadas(f"fallaron las dos fuentes — Superset: {falla_superset} | "
                              f"zip: {falla_zip}") from e
    ultima_fuente = FUENTE_ZIP
    return datos
