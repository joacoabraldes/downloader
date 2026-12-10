"""Fuentes de la planilla IRFCL: PDF mensual del BCRA (principal) y API SDMX del FMI (respaldo).

## Principal: el PDF del BCRA

    https://www.bcra.gob.ar/archivos/Pdfs/PublicacionesEstadisticas/tempMMAA.pdf

MM es el mes y AA el año en dos dígitos. Un mes que no existe devuelve un 404 real (con cuerpo
HTML). Se valida `status == 200` y que el cuerpo empiece con `%PDF`. Se usa desde 2007-12: antes
el layout es incompatible (ver `config.INICIO_PDF`).

La fecha se toma de la URL (último día del mes calendario), no del encabezado del PDF, que varía
("31/10/26", "Diciembre 2007").

### Parseo: por rótulo, nunca por posición

Página 1, sección I.A. Cada valor se ubica por el rótulo de su línea ("(3) DEG", "—volumen en
millones de oro fino en onzas troy", ...). La columna se decide contra los encabezados
"Autoridades" y "Gobierno" de la misma página: un número es de Autoridades Monetarias si su borde
derecho cae entre el comienzo de "Autoridades" y el centro de "Gobierno". Los números van
alineados a la derecha bajo cada encabezado; medido en 2001, 2007 y 2026, el margen contra la
columna de Gobierno Central es de más de 20 puntos. Una celda vacía en Autoridades Monetarias
NO toma el valor de Gobierno Central.

### Separador decimal por número

Hasta 2018 el PDF viene en formato US ("65,785.76") y en 2026 en formato ES ("48.565,45"). Se
decide número por número: si después del último separador hay exactamente 2 dígitos, ese es el
decimal; con 3, es de miles; cualquier otra cosa es formato inesperado.

### Ruta

Directo con `etl.core.http`. Si el camino falla (red, no HTTP), el resto de la corrida va por
`RUTAS` (directo con timeout corto y, si no, proxies AR), con presupuesto de tiempo, como
refinacion. Un 404 por cualquiera de las dos vías es `NoPublicado`.

## Respaldo: API IRFCL del FMI

    https://api.imf.org/external/sdmx/3.0/data/dataflow/IMF.STA/IRFCL/+/ARG.<IND>.S1X.M

Header `Accept: application/vnd.sdmx.data+json;version=2.0.0`, sin login. Un request por
indicador; esa URL exacta es la `fuente` de la fila. Los valores vienen en UNIDADES (USD y onzas
troy) aunque el atributo SCALE diga 6: se dividen por 1e6 y se redondean a 2 decimales, igual
que el PDF. Sector S1X (autoridades monetarias).

## Precio del oro para validar: PCPS del FMI

    https://api.imf.org/external/sdmx/3.0/data/dataflow/IMF.RES/PCPS/+/G001.PGOLD.USD.M

Promedio mensual en USD por onza troy. Sólo valida, no se guarda.
"""
from __future__ import annotations

import calendar
import datetime as dt
import io
import re
import unicodedata

import requests

from etl.core import http, proxies
from . import config

URL_PDF = "https://www.bcra.gob.ar/archivos/Pdfs/PublicacionesEstadisticas/temp{mm:02d}{aa:02d}.pdf"
HEADERS_PDF = {"User-Agent": "Mozilla/5.0 (irfcl ETL)"}
TIMEOUT_PDF = (12, 60)        # (conexión, lectura) del intento directo
REINTENTOS_PDF = 2
PRESUPUESTO_DIRECTO = 90      # tope de reloj del intento directo por PDF
PRESUPUESTO_RUTAS = 180       # tope de reloj por PDF cuando hay que pasar por RUTAS

RUTAS = proxies.rutas_ar("irfcl", presupuesto=PRESUPUESTO_RUTAS)

URL_FMI = ("https://api.imf.org/external/sdmx/3.0/data/dataflow/IMF.STA/IRFCL/+/"
           "ARG.{ind}.S1X.M?dimensionAtObservation=TIME_PERIOD")
URL_PCPS = ("https://api.imf.org/external/sdmx/3.0/data/dataflow/IMF.RES/PCPS/+/"
            "G001.PGOLD.USD.M?dimensionAtObservation=TIME_PERIOD")
HEADERS_FMI = {"User-Agent": "downloader-etl/1.0",
               "Accept": "application/vnd.sdmx.data+json;version=2.0.0"}
TIMEOUT_FMI = (15, 60)
REINTENTOS_FMI = 3
PRESUPUESTO_FMI = 120

# Rótulos de la sección I.A (texto normalizado: minúsculas, sin acentos, espacios simples). Se
# buscan al comienzo de la línea, ignorando guiones y signos iniciales.
ROTULOS = {
    "irfcl_total":   r"a\.\s*activos de reserva oficiales",
    "irfcl_divisas": r"\(1\)\s*reservas en moneda extranjera",
    "irfcl_pos_fmi": r"\(2\)\s*posicion de reserva",
    "irfcl_deg":     r"\(3\)\s*deg\b",
    "irfcl_oro_usd": r"\(4\)\s*oro\b",
    "irfcl_oro_oz":  r"volumen\b.*onzas\s+troy",
    "irfcl_otros":   r"\(5\)\s*otros activos de reserva",
}
# Fin de la sección I.A: lo que sigue (I.B, página 2) no se lee.
FIN_SECCION = r"b\.\s*otros activos en moneda extranjera"

_NUM_RE = re.compile(r"^-?[\d.,]*\d$")
_TOL_LINEA = 3.0  # puntos: palabras con `top` a esta distancia son de la misma línea


class FormatoInesperado(RuntimeError):
    """El documento no tiene la forma que espera el parser. No se adivina: se corta."""


class NoPublicado(Exception):
    """El BCRA devolvió 404: el mes no existe (todavía)."""


# -- fechas ------------------------------------------------------------------------------------

def fin_de_mes(mes: dt.date) -> dt.date:
    return dt.date(mes.year, mes.month, calendar.monthrange(mes.year, mes.month)[1])


def url_pdf(mes: dt.date) -> str:
    return URL_PDF.format(mm=mes.month, aa=mes.year % 100)


def url_fmi(serie: str) -> str:
    return URL_FMI.format(ind=config.INDICADOR_FMI[serie])


# -- números -----------------------------------------------------------------------------------

def numero(texto: str) -> float:
    """Número del PDF con el separador decimal decidido por número (ver docstring del módulo).

    "65,785.76" y "65.785,76" -> 65785.76; "1,98" -> 1.98; "1,467" -> 1467; "0" -> 0.
    """
    s = texto.strip()
    if not _NUM_RE.match(s):
        raise FormatoInesperado(f"no es un número: {texto!r}")
    ultimo = max(s.rfind("."), s.rfind(","))
    if ultimo == -1:
        return float(s)
    cola = s[ultimo + 1:]
    if len(cola) == 2:
        sep_dec = s[ultimo]
        entero = s[:ultimo]
        if sep_dec in entero:
            raise FormatoInesperado(f"separador decimal repetido: {texto!r}")
        entero = _sin_miles(entero, texto)
        return float(f"{entero}.{cola}")
    if len(cola) == 3:
        return float(_sin_miles(s, texto))
    raise FormatoInesperado(f"separador ambiguo (ni 2 ni 3 dígitos al final): {texto!r}")


def _sin_miles(s: str, original: str) -> str:
    """Saca los separadores de miles, controlando que agrupen de a 3 con un solo carácter."""
    signo = "-" if s.startswith("-") else ""
    cuerpo = s[len(signo):]
    seps = set(re.findall(r"[.,]", cuerpo))
    if len(seps) > 1:
        raise FormatoInesperado(f"separadores de miles mezclados: {original!r}")
    if seps:
        grupos = re.split(r"[.,]", cuerpo)
        if not grupos[0] or len(grupos[0]) > 3 or any(len(g) != 3 for g in grupos[1:]):
            raise FormatoInesperado(f"agrupación de miles inválida: {original!r}")
    return signo + re.sub(r"[.,]", "", cuerpo)


# -- parseo del PDF ----------------------------------------------------------------------------

def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip().lower()


def _lineas(palabras: list[dict]) -> list[list[dict]]:
    """Agrupa palabras (dicts de pdfplumber: text, x0, x1, top) en líneas por `top`."""
    lineas: list[list[dict]] = []
    for w in sorted(palabras, key=lambda w: (w["top"], w["x0"])):
        if lineas and abs(w["top"] - lineas[-1][0]["top"]) <= _TOL_LINEA:
            lineas[-1].append(w)
        else:
            lineas.append([w])
    return [sorted(ln, key=lambda w: w["x0"]) for ln in lineas]


def _encabezado(palabras: list[dict], arriba: str, abajo: str) -> dict:
    """Palabra `arriba` del encabezado de columna, apilada sobre `abajo` ("Autoridades" sobre
    "Monetarias"). El apilado es lo que la distingue del subtítulo de la planilla ("...las
    autoridades monetarias y otras entidades del gobierno central..."), donde las dos palabras
    van en la misma línea. Si hay varias, la primera de la página."""
    debajo = [w for w in palabras if _norm(w["text"]) == abajo]
    candidatas = [
        w for w in palabras if _norm(w["text"]) == arriba
        and any(0 < b["top"] - w["top"] < 15 and abs(b["x0"] - w["x0"]) < 15 for b in debajo)
    ]
    if not candidatas:
        raise FormatoInesperado(f"no se encontró el encabezado {arriba!r}/{abajo!r} en la "
                                "página 1")
    return min(candidatas, key=lambda w: (w["top"], w["x0"]))


def parse_palabras(palabras: list[dict]) -> dict[str, float]:
    """{serie: valor} de la sección I.A, columna Autoridades Monetarias.

    `palabras` es `page.extract_words()` de la página 1 (o un fixture con la misma forma). Cada
    rótulo tiene que aparecer exactamente una vez; una serie sin número en la columna es
    FormatoInesperado (no hay serie opcional en I.A: el BCRA publica 0,00 cuando no hay saldo).
    """
    autoridades = _encabezado(palabras, "autoridades", "monetarias")
    gobierno = _encabezado(palabras, "gobierno", "central")
    col_izq = autoridades["x0"]
    col_der = (gobierno["x0"] + gobierno["x1"]) / 2
    if col_der <= col_izq:
        raise FormatoInesperado("encabezados de columna en orden inesperado")

    encontrados: dict[str, float | None] = {}
    en_seccion = False
    for linea in _lineas(palabras):
        if linea[0]["top"] <= autoridades["top"] + _TOL_LINEA:
            continue  # títulos y encabezados
        rotulo = _norm(" ".join(w["text"] for w in linea if w["x1"] <= col_izq))
        rotulo = re.sub(r"^[^a-z0-9(]+", "", rotulo)  # guiones y rayas iniciales
        if re.match(FIN_SECCION, rotulo):
            break
        if re.match(ROTULOS["irfcl_total"], rotulo):
            en_seccion = True
        if not en_seccion:
            continue
        serie = next((s for s, pat in ROTULOS.items() if re.match(pat, rotulo)), None)
        if serie is None:
            continue
        if serie in encontrados:
            raise FormatoInesperado(f"rótulo repetido en I.A: {serie} ({rotulo!r})")
        nums = [w["text"] for w in linea
                if col_izq < w["x1"] < col_der and _NUM_RE.match(w["text"])]
        if len(nums) > 1:
            raise FormatoInesperado(f"más de un número en Autoridades Monetarias para {serie}: "
                                    f"{nums}")
        encontrados[serie] = numero(nums[0]) if nums else None

    faltan = [s for s in config.CODIGOS if s not in encontrados]
    if faltan:
        raise FormatoInesperado(f"rótulos no encontrados en I.A: {faltan}")
    vacias = [s for s in config.CODIGOS if encontrados[s] is None]
    if vacias:
        raise FormatoInesperado(f"sin valor en Autoridades Monetarias: {vacias}")
    if encontrados["irfcl_oro_oz"] is not None:
        orden = list(encontrados)
        if not orden.index("irfcl_oro_usd") < orden.index("irfcl_oro_oz") < orden.index(
                "irfcl_otros"):
            raise FormatoInesperado("la línea de volumen no está entre (4) y (5)")
    return {s: encontrados[s] for s in config.CODIGOS}


def parse_pdf(blob: bytes) -> dict[str, float]:
    import pdfplumber  # import perezoso: los tests de parseo no lo necesitan

    try:
        with pdfplumber.open(io.BytesIO(blob)) as pdf:
            if not pdf.pages:
                raise FormatoInesperado("PDF sin páginas")
            palabras = pdf.pages[0].extract_words()
    except FormatoInesperado:
        raise
    except Exception as e:  # PDF corrupto o truncado
        raise FormatoInesperado(f"no se pudo abrir el PDF: {type(e).__name__}: {e}") from e
    return parse_palabras(palabras)


# -- descarga del PDF --------------------------------------------------------------------------

# Si el directo falló por red una vez, el resto de la corrida va por RUTAS.
_directo_caido = False


def _validar_pdf(resp, url: str) -> bytes:
    if resp.status_code != 200:
        raise FormatoInesperado(f"HTTP {resp.status_code} para {url}")
    cuerpo = resp.content or b""
    if not cuerpo.startswith(b"%PDF"):
        raise FormatoInesperado(f"la respuesta de {url} no es un PDF ({cuerpo[:15]!r})")
    return cuerpo


def _es_404(e: Exception) -> bool:
    resp = getattr(e, "response", None)
    return resp is not None and resp.status_code == 404


def bajar_pdf(url: str) -> bytes:
    """Bytes del PDF. `NoPublicado` si el BCRA devuelve 404; otra excepción si falla."""
    global _directo_caido
    if not _directo_caido:
        try:
            resp = http.fetch(url, headers=HEADERS_PDF, timeout=TIMEOUT_PDF, verify=False,
                              reintentos=REINTENTOS_PDF, presupuesto=PRESUPUESTO_DIRECTO)
        except requests.HTTPError as e:
            if _es_404(e):
                raise NoPublicado(url) from None
            raise
        except http.ERRORES_DE_RED as e:
            _directo_caido = True
            print(f"  irfcl: directo falló ({type(e).__name__}); paso a rutas AR")
        else:
            return _validar_pdf(resp, url)
    try:
        resp = RUTAS.fetch("GET", url, headers=HEADERS_PDF, timeout=TIMEOUT_PDF[1],
                           verify=False, reintentos=REINTENTOS_PDF,
                           presupuesto=PRESUPUESTO_RUTAS)
    except requests.HTTPError as e:
        if _es_404(e):
            raise NoPublicado(url) from None
        raise RuntimeError(RUTAS.sanitize(e)) from None
    except requests.RequestException as e:
        raise RuntimeError(RUTAS.sanitize(f"{type(e).__name__}: {e}")) from None
    return _validar_pdf(resp, url)


# -- FMI (SDMX-JSON 2.0) -----------------------------------------------------------------------

def _periodo(texto: str) -> dt.date:
    m = re.fullmatch(r"(\d{4})-M(\d{2})", texto)
    if not m:
        raise FormatoInesperado(f"TIME_PERIOD inesperado: {texto!r}")
    return dt.date(int(m.group(1)), int(m.group(2)), 1)


def parse_sdmx(obj: dict, clave: list[str]) -> dict[dt.date, float]:
    """{primer día del mes: valor crudo} de la serie cuyas dimensiones son `clave`.

    `clave` es la lista de ids de las dimensiones de serie, en orden (p.ej. ["ARG",
    "IRFCLDT1_IRFCL65_USD", "S1X", "M"]). Si la serie no está, FormatoInesperado.
    """
    try:
        data = obj["data"]
        est = data["structures"][0]["dimensions"]
        dims = est["series"]
        obs_dim = est["observation"][0]["values"]
        series = data["dataSets"][0].get("series") or {}
    except (KeyError, IndexError, TypeError) as e:
        raise FormatoInesperado(f"respuesta SDMX sin la estructura esperada ({e!r})") from None
    for k, s in series.items():
        idx = [int(x) for x in k.split(":")]
        ids = [dims[i]["values"][j]["id"] for i, j in enumerate(idx)]
        if ids != clave:
            continue
        out: dict[dt.date, float] = {}
        for pos, valores in (s.get("observations") or {}).items():
            crudo = valores[0] if valores else None
            if crudo is None or crudo == "":
                continue
            out[_periodo(obs_dim[int(pos)]["value"])] = float(crudo)
        return out
    raise FormatoInesperado(f"la respuesta no trae la serie {'.'.join(clave)}")


def _get_json(url: str) -> dict:
    resp = http.fetch(url, headers=HEADERS_FMI, timeout=TIMEOUT_FMI, reintentos=REINTENTOS_FMI,
                      presupuesto=PRESUPUESTO_FMI)
    try:
        return resp.json()
    except ValueError as e:
        raise FormatoInesperado(f"la respuesta de {url} no es JSON") from e


def get_fmi() -> tuple[dict[dt.date, dict[str, float]], dict[str, str]]:
    """({fin de mes: {serie: valor}}, {serie: url}) de la API IRFCL, ya en millones (2 dec).

    Una serie que falla corta todo (`FormatoInesperado` o el error de red): un mes del FMI sin
    alguna serie no pasaría la validación de suma de todos modos.
    """
    meses: dict[dt.date, dict[str, float]] = {}
    urls: dict[str, str] = {}
    for serie in config.CODIGOS:
        url = url_fmi(serie)
        clave = ["ARG", config.INDICADOR_FMI[serie], "S1X", "M"]
        for mes, v in parse_sdmx(_get_json(url), clave).items():
            meses.setdefault(fin_de_mes(mes), {})[serie] = round(v / 1e6, 2)
        urls[serie] = url
    return meses, urls


def get_pgold() -> dict[dt.date, float]:
    """{fin de mes: precio promedio del oro en USD/oz} (PCPS del FMI)."""
    datos = parse_sdmx(_get_json(URL_PCPS), ["G001", "PGOLD", "USD", "M"])
    return {fin_de_mes(m): v for m, v in datos.items()}
