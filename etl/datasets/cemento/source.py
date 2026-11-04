"""Builders de URL y parsers para las estadísticas de despacho de cemento de AFCP.

El dato que nos interesa es el "Despacho Nacional - Del Mes" (toneladas), que
guardamos en miles de toneladas para igualar las unidades de la serie histórica
del xlsx (ej: 730644 toneladas -> 730.644).

Hay dos fuentes:
  - Provisorio: página de "Despacho Mensual" (texto preformateado).
  - Definitivo: página de "Datos Definitivos" (tablas HTML).

NOTA: los selectores/regex se afinan contra el HTML real. Las funciones de parsing
reciben el HTML como string para poder testearlas con fixtures.
"""
from __future__ import annotations

import ipaddress
import os
import random
import re
import tempfile
from urllib.parse import quote, unquote, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

load_dotenv()

BASE = "https://afcp.info/ESTADISTICAS"
# User-Agent propio y honesto. Con el UA por defecto de python-requests afcp.info responde
# `302 Location: http://0.0.0.0` (rechazo del cliente); con este responde 200. No usar un UA
# que se haga pasar por navegador.
HEADERS = {"User-Agent": "downloader-etl/1.0"}
TIMEOUT = 30  # timeout de lectura (y total en conexión directa)
# Timeout de conexión por proxy. Corto para que varios proxies caídos no sumen minutos.
CONNECT_TIMEOUT = 10
# Tope de proxies probados por request: con la lista entera caída, no sumar minutos por mes.
MAX_PROXIES_POR_REQUEST = 5
# Redirects que se siguen a mano (allow_redirects=False) para poder inspeccionar el destino.
MAX_REDIRECTS = 5

# Sesión compartida: reutiliza la conexión TCP/TLS (keep-alive) entre meses.
SESSION = requests.Session()
SESSION.headers.update(HEADERS)

# afcp.info bloquea la IP de salida del server (datacenter GCP), así que la VM no llega directo
# y hay que salir por un proxy (plan pago de Webshare).
#
# La lista de proxies NO está en el repo: la variable de entorno WEBSHARE_AR_LIST_URL (definida
# en el crontab) es una URL de descarga cuyo path lleva un token secreto. Devuelve texto plano,
# un proxy por línea: `ip:puerto:usuario:contraseña`. Se baja una vez por corrida, recién cuando
# hace falta el primer proxy, y se guarda en una caché local (0600) que se usa si la descarga
# falla. Sin la variable, conexión directa (uso local, fuera del server).
#
# `proxies.txt` (versionado) sólo lista PREFIJOS de host permitidos: de la lista bajada se
# quedan los proxies cuyos rangos llegan a afcp.info, en orden aleatorio por corrida.
#
# Failover: ante error de conexión, timeout o error del proxy se pasa al siguiente (hasta
# MAX_PROXIES_POR_REQUEST por request); el primero que responde queda fijo para la corrida.
# Una respuesta de AFCP (404, 5xx) NO cambia de proxy.
LIST_URL_ENV = "WEBSHARE_AR_LIST_URL"
LIST_TIMEOUT = 20
PROXIES_FILE = os.path.join(os.path.dirname(__file__), "proxies.txt")
CACHE_FILE = os.path.join(os.path.expanduser("~"), ".cache", "downloader", "webshare_ar.txt")

# Fallas atribuibles al camino (proxy o red), no a AFCP. ProxyError y SSLError heredan de
# ConnectionError; ConnectTimeout y ReadTimeout, de Timeout.
ERRORES_DE_PROXY = (requests.exceptions.ConnectionError, requests.exceptions.Timeout)
# Por HTTPS el proxy rechaza el CONNECT (407, 5xx) con ProxyError, sin Response. El 407 como
# Response sólo llega por HTTP plano; se trata igual por las dudas.
STATUS_DE_PROXY = frozenset({407})
# afcp.info rechaza al cliente (filtro por User-Agent) redirigiendo a http://0.0.0.0. Cualquier
# redirect a un host no ruteable (0.0.0.0, localhost, 127.0.0.0/8, ::) se trata igual.
HOST_RECHAZO = "0.0.0.0"
# El proxy contesta 403 con este código cuando no puede conectar al destino: falla del camino,
# se pasa al siguiente proxy.
MARCA_RECHAZO = "client_connect_invalid_ip"

_USERINFO_RE = re.compile(r"(?<=://)[^/\s@]+@")
_MIN_SECRETO = 4          # no destrozar el mensaje con un secreto trivial
_MIN_SEGMENTO_TOKEN = 16  # segmentos del path de la URL de la lista que se tratan como token


class ProxiesAgotados(requests.exceptions.ConnectionError):
    """Ningún proxy respondió (o no hay lista de proxies). El mensaje viene sin credenciales."""


class ClienteRechazado(requests.exceptions.RequestException):
    """afcp.info rechazó al cliente (redirect a 0.0.0.0 / 403 client_connect_invalid_ip).

    No es falla del proxy: cambiar de proxy no lo arregla. El mensaje viene sin credenciales."""


def parse_proxy_prefixes(text: str) -> list[str]:
    """Un prefijo de host por línea; ignora líneas vacías y comentarios `#` (enteros o al final)."""
    prefijos = []
    for ln in text.splitlines():
        ln = ln.split("#", 1)[0].strip()
        if ln:
            prefijos.append(ln)
    return prefijos


def load_proxy_prefixes(path: str = PROXIES_FILE) -> list[str]:
    """Prefijos de `proxies.txt`; lista vacía si el archivo no está."""
    try:
        with open(path, encoding="utf-8") as f:
            return parse_proxy_prefixes(f.read())
    except FileNotFoundError:
        return []


def parse_proxy_list(text: str) -> list[str]:
    """Lista de Webshare (`ip:puerto:usuario:contraseña` por línea) -> URLs
    `http://usuario:contraseña@ip:puerto`, con usuario y contraseña percent-encoded.
    Ignora líneas vacías, comentarios y líneas mal formadas. La contraseña puede traer `:`."""
    urls = []
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        partes = ln.split(":", 3)
        if len(partes) != 4:
            continue
        host, port, user, password = partes
        if not host or not port.isdigit() or not user or not password:
            continue
        urls.append(f"http://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}")
    return urls


def filter_by_prefix(urls: list[str], prefixes: list[str]) -> list[str]:
    """Proxies cuyo host empieza con alguno de los prefijos. Sin prefijos no se filtra."""
    if not prefixes:
        return list(urls)
    return [u for u in urls if proxy_label(u).startswith(tuple(prefixes))]


def proxy_label(proxy_url: str) -> str:
    """host:puerto del proxy, para los logs (nunca la URL: lleva credenciales)."""
    return urlsplit(proxy_url).netloc.rpartition("@")[2]


def proxy_secrets(proxy_url: str) -> set[str]:
    """Usuario, contraseña y userinfo del proxy, codificados y decodificados."""
    parts = urlsplit(proxy_url)
    userinfo = parts.netloc.rpartition("@")[0]
    user, _, password = userinfo.partition(":")
    return {s for s in (userinfo, unquote(userinfo), user, unquote(user), password,
                        unquote(password)) if s}


def list_url_secrets(list_url: str | None) -> set[str]:
    """Partes secretas de la URL de la lista: la URL entera, su path, su query y cada segmento
    del path con pinta de token (largo). Los segmentos cortos (`api`, `proxy`, ...) no se tapan
    para no destrozar los mensajes; el path completo sí."""
    if not list_url:
        return set()
    parts = urlsplit(list_url)
    secretos = {list_url, unquote(list_url), parts.path, unquote(parts.path), parts.query}
    secretos |= {seg for seg in parts.path.split("/") if len(seg) >= _MIN_SEGMENTO_TOKEN}
    return {s for s in secretos if s and s != "/"}


def sanitize(text: str, proxy_urls=(), secrets=()) -> str:
    """Saca credenciales de un texto (mensajes de excepción de requests incluyen la URL del
    proxy con `usuario:pass`, o la URL de la lista con su token). Tapa los secretos conocidos
    (de los proxies y los extra de `secrets`) y, después, todo userinfo de URL.

    Los secretos conocidos van ANTES que la regex: con una clave que trae `@` sin codificar,
    la regex corta en la primera `@` y dejaría a la vista el resto de la clave."""
    text = str(text)
    conocidos = set(secrets)
    for url in proxy_urls:
        conocidos |= proxy_secrets(url)
    for secreto in sorted(conocidos, key=len, reverse=True):
        if len(secreto) >= _MIN_SECRETO:
            text = text.replace(secreto, "***")
    return _USERINFO_RE.sub("***@", text)


def write_cache(text: str, path: str = CACHE_FILE) -> None:
    """Escribe la lista en la caché de forma atómica (temp + rename), archivo 0600, dir 0700."""
    d = os.path.dirname(path)
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".webshare_", suffix=".tmp")  # nace 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def read_cache(path: str = CACHE_FILE) -> str | None:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


class ProxyList:
    """Resultado de cargar la lista: URLs a probar y todos los secretos que hay que tapar."""

    def __init__(self, urls: list[str], secrets: set[str]):
        self.urls = urls
        self.secrets = secrets


def load_webshare_proxies(list_url: str | None, *, prefixes: list[str] | None = None,
                          cache_path: str = CACHE_FILE, http_get=None, rng=None,
                          log=print) -> ProxyList:
    """Baja la lista de Webshare (o usa la caché si la descarga falla), la filtra por prefijo
    y la mezcla. Sin `list_url` -> lista vacía (conexión directa).

    Si hay `list_url` pero no se pudo obtener la lista, o no queda ningún proxy tras el filtro,
    levanta ProxiesAgotados: la corrida espera salir por proxy y la conexión directa desde el
    server no llega (fallaría igual, con un error más confuso)."""
    if not list_url:
        return ProxyList([], set())
    secretos = list_url_secrets(list_url)
    prefixes = load_proxy_prefixes() if prefixes is None else prefixes
    http_get = http_get or requests.get

    def filtrar(texto):
        todas = parse_proxy_list(texto)
        for u in todas:
            secretos.update(proxy_secrets(u))
        return todas, filter_by_prefix(todas, prefixes)

    todas, urls, origen = [], [], "descarga"
    try:
        resp = http_get(list_url, timeout=LIST_TIMEOUT, headers=HEADERS)
        resp.raise_for_status()
        if not parse_proxy_list(resp.text):
            raise ValueError("la lista descargada no trae ningún proxy válido")
        texto = resp.text
    except Exception as e:  # red, HTTP, contenido inválido: probar la caché
        log(f"cemento: no se pudo bajar la lista de proxies ({sanitize(e, secrets=secretos)}); "
            "uso la caché")
    else:
        todas, urls = filtrar(texto)
        if urls:
            try:
                write_cache(texto, cache_path)
            except OSError as e:
                log(f"cemento: no se pudo escribir la caché de proxies ({type(e).__name__})")
        else:
            # Lista válida pero sin proxies de los rangos permitidos: no pisar una caché útil.
            log(f"cemento: ningún proxy de la descarga ({len(todas)}) coincide con los prefijos; "
                "uso la caché")
    if not urls:
        cache = read_cache(cache_path)
        if cache is None:
            raise ProxiesAgotados(
                f"sin proxies utilizables: la descarga de {LIST_URL_ENV} falló o no trae proxies "
                "de los prefijos de proxies.txt, y no hay caché")
        todas, urls = filtrar(cache)
        origen = "caché"
    (rng or random).shuffle(urls)
    log(f"cemento: {len(urls)} proxies de {len(todas)} ({origen}, filtrados por prefijo)")
    if not urls:
        raise ProxiesAgotados(
            f"ningún proxy de la lista ({origen}) coincide con los prefijos de proxies.txt")
    return ProxyList(urls, secretos)


def _host_no_ruteable(host: str | None) -> bool:
    """0.0.0.0, localhost, loopback (127.0.0.0/8, ::1) o no especificada (::)."""
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_unspecified or ip.is_loopback


class ProxyPool:
    """Lista de proxies con failover y proxy fijo una vez que uno responde.

    `urls` puede ser una lista o un callable sin argumentos que devuelve un ProxyList; en ese
    caso se carga perezosamente en el primer `get` (y una sola vez: si falla, el error se
    repite sin volver a bajar la lista)."""

    def __init__(self, urls=(), session=None, log=print):
        self.session = session if session is not None else SESSION
        self.log = log
        self.actual = 0  # índice del proxy en uso (el último que respondió)
        self.secrets: set[str] = set()
        self._loader = None
        self._error = None
        if callable(urls):
            self._loader, self.urls = urls, None
        else:
            self.urls = list(urls)

    def _cargar(self) -> list[str]:
        if self.urls is None:
            if self._error is None:
                try:
                    lista = self._loader()
                except ProxiesAgotados as e:
                    self._error = e
                else:
                    self.urls, self.secrets = list(lista.urls), set(lista.secrets)
            if self._error is not None:
                raise self._error
        return self.urls

    def known_urls(self) -> list[str]:
        """URLs ya cargadas (sin disparar la descarga), para sanitizar."""
        return self.urls or []

    def _get(self, url: str, **kw):
        """GET sin seguir redirects a ciegas: un redirect a 0.0.0.0 (o a otro host no ruteable)
        es el sitio rechazando al cliente -> ClienteRechazado. Otros redirects se siguen a mano,
        por el mismo camino."""
        for _ in range(MAX_REDIRECTS + 1):
            resp = self.session.get(url, headers=HEADERS, allow_redirects=False, **kw)
            location = resp.headers.get("Location") if 300 <= resp.status_code < 400 else None
            if not location:
                return resp
            destino = urljoin(url, location)
            host = urlsplit(destino).hostname
            if _host_no_ruteable(host):
                raise ClienteRechazado(f"afcp.info rechazó al cliente en {url} (HTTP "
                                       f"{resp.status_code} a {host}); revisar User-Agent")
            url = destino
        raise requests.exceptions.TooManyRedirects(f"más de {MAX_REDIRECTS} redirects: {url}")

    def get(self, url: str):
        """GET de `url`. Sin proxies: directo. Con proxies: el actual y, si falla el camino, los
        siguientes (en orden circular, hasta MAX_PROXIES_POR_REQUEST). Devuelve la Response de
        AFCP, sea cual sea su status; si ninguno responde, levanta ProxiesAgotados con un
        mensaje sin credenciales. Un redirect de rechazo del sitio levanta ClienteRechazado sin
        cambiar de proxy; un 403 client_connect_invalid_ip del proxy sí cambia."""
        urls = self._cargar()
        if not urls:
            return self._get(url, timeout=TIMEOUT)
        fallas = []
        n = len(urls)
        intentos = min(n, MAX_PROXIES_POR_REQUEST)
        for k in range(intentos):
            i = (self.actual + k) % n
            proxy = urls[i]
            label = proxy_label(proxy)
            try:
                resp = self._get(url, timeout=(CONNECT_TIMEOUT, TIMEOUT),
                                 proxies={"http": proxy, "https": proxy})
            except ClienteRechazado as e:
                raise ClienteRechazado(self.sanitize(f"{e} vía proxy {label}")) from None
            except ERRORES_DE_PROXY as e:
                motivo = type(e).__name__
            else:
                rechazo_proxy = (resp.status_code == 403
                                 and MARCA_RECHAZO in (resp.text or ""))
                if resp.status_code not in STATUS_DE_PROXY and not rechazo_proxy:
                    if i != self.actual:
                        self.log(f"cemento: proxy {label} responde; queda fijo para la corrida")
                        self.actual = i
                    return resp
                motivo = f"HTTP {resp.status_code}" + (f" {MARCA_RECHAZO}" if rechazo_proxy else "")
            fallas.append(f"{label} ({motivo})")
            if k < intentos - 1:
                self.log(f"cemento: proxy {label} falló ({motivo}); pruebo el siguiente")
        # La próxima request arranca por los que no se probaron, no por los mismos caídos.
        self.actual = (self.actual + intentos) % n
        msg = (f"ningún proxy respondió para {url} ({intentos} de {n} probados): "
               + ", ".join(fallas))
        raise ProxiesAgotados(self.sanitize(msg))

    def sanitize(self, text) -> str:
        return sanitize(text, self.known_urls(), self.secrets)


_POOL = ProxyPool(lambda: load_webshare_proxies(os.environ.get(LIST_URL_ENV)))


def sanitize_error(e) -> str:
    """Texto de una excepción apto para logs/reporte: sin credenciales de los proxies ni el
    token de la URL de la lista."""
    return sanitize(str(e), _POOL.known_urls(),
                    _POOL.secrets | list_url_secrets(os.environ.get(LIST_URL_ENV)))


MESES = {
    1: "Enero", 2: "Febrero", 3: "Marzo", 4: "Abril", 5: "Mayo", 6: "Junio",
    7: "Julio", 8: "Agosto", 9: "Septiembre", 10: "Octubre", 11: "Noviembre",
    12: "Diciembre",
}

# Número entero con separador de miles por puntos: "730.644", "3.041.356".
NUM_RE = re.compile(r"^\d{1,3}(\.\d{3})*$")


def url_provisorio(year: int, month: int) -> str:
    ym = f"{year:04d}{month:02d}"
    return f"{BASE}/DESPACHO-MENSUAL/P{ym}/P{ym}.html"


def url_definitivo(year: int, month: int) -> str:
    ym = f"{year:04d}{month:02d}"
    return f"{BASE}/DATOS-DEFINITIVOS/{ym}-ProDesp/estadistica02.html"


def fetch(url: str):
    """GET de la url. Devuelve el texto (HTML) o None si no existe (404) aún."""
    resp = _POOL.get(url)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    # Las páginas declaran ISO-8859-1 pero son Windows-1252.
    resp.encoding = resp.apparent_encoding or resp.encoding
    return resp.text


def _text_lines(html: str):
    """Texto de la página como lista de líneas no vacías."""
    text = BeautifulSoup(html, "lxml").get_text("\n")
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


def _value_as_shown(raw: str) -> float:
    """Valor tal como aparece en la tabla de AFCP.

    En estas páginas el "." es separador de miles. Un número con separador
    (ej. "730.432" = 730432 t) se interpreta como se ve, o sea en miles (730.432);
    un número sin separador (ej. "212") se deja tal cual (212). Así el dato queda
    idéntico al mostrado en la planilla."""
    digits = re.sub(r"[^\d]", "", raw)
    value = float(digits)
    if "." in raw:
        value /= 1000.0
    return round(value, 3)


def _collect_numbers(lines, start_idx, n):
    """Primeros n números desde start_idx, tal como se muestran en la tabla."""
    out = []
    for ln in lines[start_idx:]:
        if NUM_RE.match(ln):
            out.append(_value_as_shown(ln))
            if len(out) >= n:
                break
    return out


def _anchor_despacho(lines):
    """Índice de la primera fila 'Despacho Nacional' (encabezado de la tabla de
    Despacho de Cemento). Anclamos ahí para saltar el título de la página."""
    for i, ln in enumerate(lines):
        if re.search(r"despacho\s+nacional", ln, re.IGNORECASE):
            return i
    return 0


def _anchor_consumo(lines):
    """Índice donde empieza la tabla de Consumo del Mercado Interno. La fila de
    'Importaciones' (Propias) aparece en ambas páginas y marca esa sección."""
    for i, ln in enumerate(lines):
        if re.search(r"importaciones", ln, re.IGNORECASE):
            return i
    return len(lines)


def _find_label(lines, matcher, start):
    """Primera línea >= start que cumple matcher (la etiqueta de período)."""
    for i in range(start, len(lines)):
        if matcher(lines[i]):
            return i
    return None


def _extract_fields(lines, matcher):
    """Extrae los 4 valores 'Del Mes' (tal como se muestran) usando el matcher de la
    etiqueta de período. Tras cada etiqueta los números van en el orden
    [nacional_mes, nacional_acum, otro_mes, otro_acum, total_mes, total_acum], así que
    tomamos los índices 0 (nacional) y 2 (exportación / importaciones)."""
    desp_i = _find_label(lines, matcher, _anchor_despacho(lines))
    cons_i = _find_label(lines, matcher, _anchor_consumo(lines))
    desp = _collect_numbers(lines, desp_i + 1, 3) if desp_i is not None else []
    cons = _collect_numbers(lines, cons_i + 1, 3) if cons_i is not None else []

    def pick(seq, idx):
        return seq[idx] if len(seq) > idx else None

    fields = {
        "despacho_nacional": pick(desp, 0),
        "exportacion": pick(desp, 2),
        "consumo_despacho_nacional": pick(cons, 0),
        "importaciones_propias": pick(cons, 2),
    }
    # Si no encontramos ni el dato principal, el mes no está publicado en esa página.
    return fields if fields["despacho_nacional"] is not None else None


def parse_provisorio(html: str, year: int, month: int):
    """Dict con SOLO el Despacho Nacional de la página provisoria.

    Los campos adicionales (exportación, consumo, importaciones) se toman únicamente
    del definitivo; en el provisorio quedan en None. La fila del período se etiqueta
    como "<Mes> <Año>" (ej: "Abril 2026").
    """
    lines = _text_lines(html)
    label = f"{MESES[month]} {year}".lower()
    desp_i = _find_label(lines, lambda ln: ln.lower() == label, _anchor_despacho(lines))
    nums = _collect_numbers(lines, desp_i + 1, 1) if desp_i is not None else []
    if not nums:
        return None
    return {"despacho_nacional": nums[0], "exportacion": None,
            "consumo_despacho_nacional": None, "importaciones_propias": None}


def parse_definitivo(html: str, year: int, month: int):
    """Dict de campos (miles de tn) de la página definitiva.

    La página compara "Año <anterior>" vs "Año <actual>"; matcheamos la fila del año
    objetivo (por el año, no por la palabra "Año", para no depender de la 'ñ').
    """
    lines = _text_lines(html)
    target = str(year)

    def matcher(ln):
        # "Año 2026": termina en el año y no contiene otros dígitos.
        return ln.endswith(target) and re.sub(r"\D", "", ln) == target and len(ln) <= 14

    return _extract_fields(lines, matcher)


def get_provisorio(year: int, month: int):
    """Devuelve (dict_campos, url) del provisorio, o (None, url) si no está publicado."""
    url = url_provisorio(year, month)
    html = fetch(url)
    return (parse_provisorio(html, year, month) if html else None), url


def get_definitivo(year: int, month: int):
    """Devuelve (dict_campos, url) del definitivo, o (None, url) si no está publicado."""
    url = url_definitivo(year, month)
    html = fetch(url)
    return (parse_definitivo(html, year, month) if html else None), url
