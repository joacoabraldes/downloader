"""Proxies de salida AR (Webshare): carga de la lista, failover y redacción de credenciales.

Por qué existe: algunos hosts no llegan desde la IP del server (datacenter GCP). `afcp.info`
la bloquea (cemento) y `estadisticas.energia.gob.ar` no completa ni el TCP desde ahí desde el
2026-11-20 (hidrocarburos, refinacion, ventas_combustibles), pero los dos responden por un
proxy argentino. La regla es ROTAR los proxies disponibles, no concluir "IP bloqueada, esperar".

## La lista

NO está en el repo: la variable de entorno WEBSHARE_AR_LIST_URL (definida en el crontab) es una
URL de descarga cuyo path lleva un token secreto. Devuelve texto plano, un proxy por línea:
`ip:puerto:usuario:contraseña`. Se baja una vez por corrida, recién cuando hace falta el primer
proxy, y se guarda en una caché local (0600) que se usa si la descarga falla.

Cada dataset puede filtrar la lista por prefijos de host (cemento: `proxies.txt`, los rangos
que llegan a afcp.info). Sin prefijos no se filtra.

## Dos formas de usarla

  - cemento: sólo proxies (la IP directa está bloqueada), con su propio pool que además
    inspecciona redirects de afcp.info (`etl/datasets/cemento/source.py`).
  - `Rutas`: directo primero con timeout de conexión corto y, si el camino falla, failover por
    la lista. Es lo que usan los ETLs de `estadisticas.energia.gob.ar`.

## Credenciales

Los mensajes de excepción de requests incluyen la URL del proxy con `usuario:pass`. Nada sale
a logs, excepciones ni reportes sin pasar por `sanitize`; para identificar un proxy se usa
`proxy_label` (host:puerto).
"""
from __future__ import annotations

import os
import random
import re
import tempfile
import time
from urllib.parse import quote, unquote, urlsplit

import requests

from etl.core import http  # http no depende de este módulo: no hay ciclo

LIST_URL_ENV = "WEBSHARE_AR_LIST_URL"
LIST_TIMEOUT = 20
CACHE_FILE = os.path.join(os.path.expanduser("~"), ".cache", "downloader", "webshare_ar.txt")
LIST_HEADERS = {"User-Agent": "downloader-etl/1.0"}

# Fallas atribuibles al camino (proxy o red), no al sitio. ProxyError y SSLError heredan de
# ConnectionError; ConnectTimeout y ReadTimeout, de Timeout.
ERRORES_DE_PROXY = (requests.exceptions.ConnectionError, requests.exceptions.Timeout)
# Por HTTPS el proxy rechaza el CONNECT (407, 5xx) con ProxyError, sin Response. El 407 como
# Response sólo llega por HTTP plano; se trata igual por las dudas.
STATUS_DE_PROXY = frozenset({407})
# El proxy contesta 403 con este código cuando no puede conectar al destino: falla del camino,
# se pasa al siguiente proxy.
MARCA_RECHAZO = "client_connect_invalid_ip"

_USERINFO_RE = re.compile(r"(?<=://)[^/\s@]+@")
_MIN_SECRETO = 4          # no destrozar el mensaje con un secreto trivial
_MIN_SEGMENTO_TOKEN = 16  # segmentos del path de la URL de la lista que se tratan como token


class ProxiesAgotados(requests.exceptions.ConnectionError):
    """Ningún proxy respondió (o no hay lista de proxies). El mensaje viene sin credenciales."""


def parse_proxy_prefixes(text: str) -> list[str]:
    """Un prefijo de host por línea; ignora líneas vacías y comentarios `#` (enteros o al final)."""
    prefijos = []
    for ln in text.splitlines():
        ln = ln.split("#", 1)[0].strip()
        if ln:
            prefijos.append(ln)
    return prefijos


def load_proxy_prefixes(path: str) -> list[str]:
    """Prefijos del archivo `path`; lista vacía si el archivo no está."""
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


def sanitize(text, proxy_urls=(), secrets=()) -> str:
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


def load_webshare_proxies(list_url: str | None, *, prefixes: list[str], nombre: str,
                          cache_path: str = CACHE_FILE, http_get=None, rng=None,
                          headers: dict | None = None, cache_sin_url: bool = False,
                          log=print) -> ProxyList:
    """Baja la lista de Webshare (o usa la caché si la descarga falla), la filtra por prefijo
    y la mezcla. `nombre` es el dataset, para los logs.

    Sin `list_url`: lista vacía (conexión directa), salvo `cache_sin_url=True`, que usa la caché
    si existe (corridas a mano fuera del cron, donde la variable no está definida).

    Si hay `list_url` pero no se pudo obtener la lista, o no queda ningún proxy tras el filtro,
    levanta ProxiesAgotados: la corrida espera salir por proxy."""
    if not list_url:
        cache = read_cache(cache_path) if cache_sin_url else None
        if cache is None:
            return ProxyList([], set())
        secretos: set[str] = set()
        todas = parse_proxy_list(cache)
        for u in todas:
            secretos.update(proxy_secrets(u))
        urls = filter_by_prefix(todas, prefixes)
        (rng or random).shuffle(urls)
        log(f"{nombre}: {len(urls)} proxies de {len(todas)} (caché, sin {LIST_URL_ENV})")
        return ProxyList(urls, secretos)

    secretos = list_url_secrets(list_url)
    http_get = http_get or requests.get
    filtro = "filtrados por prefijo" if prefixes else "sin filtro de prefijo"

    def filtrar(texto):
        todas = parse_proxy_list(texto)
        for u in todas:
            secretos.update(proxy_secrets(u))
        return todas, filter_by_prefix(todas, prefixes)

    todas, urls, origen = [], [], "descarga"
    try:
        resp = http_get(list_url, timeout=LIST_TIMEOUT, headers=headers or LIST_HEADERS)
        resp.raise_for_status()
        if not parse_proxy_list(resp.text):
            raise ValueError("la lista descargada no trae ningún proxy válido")
        texto = resp.text
    except Exception as e:  # red, HTTP, contenido inválido: probar la caché
        log(f"{nombre}: no se pudo bajar la lista de proxies ({sanitize(e, secrets=secretos)}); "
            "uso la caché")
    else:
        todas, urls = filtrar(texto)
        if urls:
            try:
                write_cache(texto, cache_path)
            except OSError as e:
                log(f"{nombre}: no se pudo escribir la caché de proxies ({type(e).__name__})")
        else:
            # Lista válida pero sin proxies de los rangos permitidos: no pisar una caché útil.
            log(f"{nombre}: ningún proxy de la descarga ({len(todas)}) coincide con los "
                "prefijos; uso la caché")
    if not urls:
        cache = read_cache(cache_path)
        if cache is None:
            raise ProxiesAgotados(
                f"sin proxies utilizables: la descarga de {LIST_URL_ENV} falló o no trae proxies "
                "de los prefijos permitidos, y no hay caché")
        todas, urls = filtrar(cache)
        origen = "caché"
    (rng or random).shuffle(urls)
    log(f"{nombre}: {len(urls)} proxies de {len(todas)} ({origen}, {filtro})")
    if not urls:
        raise ProxiesAgotados(
            f"ningún proxy de la lista ({origen}) coincide con los prefijos permitidos")
    return ProxyList(urls, secretos)


def es_rechazo_de_proxy(resp) -> bool:
    """La Response la generó el proxy (no el sitio): 407, o 403 client_connect_invalid_ip."""
    if resp.status_code in STATUS_DE_PROXY:
        return True
    return resp.status_code == 403 and MARCA_RECHAZO in (resp.text or "")


DIRECTO = "directo"

# Presupuesto total por defecto de `Rutas.fetch`, en segundos. Lo usa refinacion (hidrocarburos
# pasa uno propio por serie), que NO tiene fuente de respaldo: tiene que alcanzar para aguantar
# un corte transitorio (backoff 5+10+20 s, el directo muerto que cae en 12 s de conexión y
# varios proxies con lecturas de hasta 90-120 s) sin dejar colgada la corrida del cron, que no
# tiene timeout externo. 10 min = unas 4-5 lecturas lentas completas más el backoff, o decenas
# de proxies muertos que fallan en la conexión; una corrida sana tarda segundos. Antes no había
# tope: un proxy que acepta el TCP y se cuelga podía quemar ~45 min antes de fallar.
PRESUPUESTO = 10 * 60


class RutasAgotadas(requests.exceptions.ConnectionError):
    """Ni la conexión directa ni los proxies probados respondieron. Mensaje sin credenciales.

    Hereda de ConnectionError: para la política de reintentos de `etl.core.http` es una falla
    de red transitoria (el próximo intento rota a proxies que todavía no se probaron)."""


class PresupuestoAgotado(RutasAgotadas, http.PresupuestoAgotado):
    """Se acabó el presupuesto total de `Rutas.fetch` (todas las rutas y todos los reintentos).
    Es RutasAgotadas (y por lo tanto ConnectionError): los `except` de los callers siguen
    andando. Mensaje sin credenciales."""


class Rutas:
    """Directo primero y, si el camino falla, failover por la lista de proxies AR.

    - Directo: timeout de conexión corto (`connect_timeout`) para que una ruta muerta no queme
      90-120 s por intento. Si falla por red y HAY proxies, queda descartado para el resto de
      la corrida: las requests siguientes van directo a los proxies. Sin proxies (no hay lista)
      se sigue intentando directo, que es la única ruta.
    - Proxies: en orden aleatorio (lo mezcla la carga), circular, hasta `max_proxies` por
      request. El primero que responde queda fijo; la request siguiente arranca por él.
    - Una Response del SITIO (200, 404, 5xx) termina la request sin cambiar de ruta: los
      reintentos por status son de `fetch`, no de acá. Sólo un rechazo del PROXY (407, 403
      client_connect_invalid_ip) pasa al siguiente.

    `loader` es un callable sin argumentos que devuelve un ProxyList; se llama recién cuando el
    directo falla (una corrida con el directo sano no baja la lista).

    `servidas` registra (método, url, ruta) por cada request que obtuvo respuesta; `ultima` es
    la ruta de la última. La ruta es `"directo"` o `"proxy host:puerto"`, nunca credenciales.

    `presupuesto` es el tope TOTAL de reloj de cada `fetch` (todas las rutas, reintentos,
    esperas y descarga del cuerpo); al agotarse levanta PresupuestoAgotado. Los timeouts de
    cada intento se recortan a lo que queda y el cuerpo se baja en streaming mirando el reloj,
    porque el timeout de lectura de requests es por lectura del socket, no total. Desborde
    máximo sobre el deadline: una espera de conexión + una de lectura (ya recortadas), más la
    descarga de la lista de proxies si justo toca bajarla (2 x LIST_TIMEOUT).
    """

    def __init__(self, nombre: str, loader, *, session=None, connect_timeout: float = 12,
                 max_proxies: int = 5, presupuesto: float = PRESUPUESTO, log=print):
        self.nombre = nombre
        self.session = session if session is not None else requests.Session()
        self.connect_timeout = connect_timeout
        self.max_proxies = max_proxies
        self.presupuesto = presupuesto
        self.log = log
        self._loader = loader
        self._lista: ProxyList | None = None
        self._error_lista: Exception | None = None
        self.directo_caido = False
        self.actual = 0
        self._fijo = False
        self.servidas: list[tuple[str, str, str]] = []
        self.ultima: str | None = None

    # -- lista ---------------------------------------------------------------------------

    def _proxies(self) -> list[str]:
        if self._lista is None and self._error_lista is None:
            try:
                self._lista = self._loader()
            except ProxiesAgotados as e:
                self._error_lista = e
            else:
                if not self._lista.urls:
                    self._error_lista = ProxiesAgotados(
                        f"sin lista de proxies ({LIST_URL_ENV} no definida y sin caché)")
        return self._lista.urls if self._lista is not None else []

    @property
    def secrets(self) -> set[str]:
        secretos = list_url_secrets(os.environ.get(LIST_URL_ENV))
        if self._lista is not None:
            secretos |= self._lista.secrets
        return secretos

    def sanitize(self, text) -> str:
        urls = self._lista.urls if self._lista is not None else ()
        return sanitize(text, urls, self.secrets)

    # -- request -------------------------------------------------------------------------

    def _servida(self, method, url, ruta, resp):
        self.servidas.append((method, url, ruta))
        self.ultima = ruta
        return resp

    def _sin_presupuesto(self, url, fallas, deadline):
        """PresupuestoAgotado (sanitizado) si ya pasó el deadline; si no, no hace nada."""
        if deadline is not None and http.restante(deadline) <= 0:
            raise PresupuestoAgotado(self.sanitize(
                f"{self.nombre}: presupuesto de tiempo agotado para {url} antes de responder; "
                f"probadas: " + (", ".join(fallas) or "ninguna"))) from None

    def _intento(self, method, url, timeout, deadline, kw, proxy=None):
        """Una request por una ruta, con timeouts recortados al deadline y, si hay deadline,
        el cuerpo bajado en streaming con tope de reloj."""
        t = http.recortar_timeout((self.connect_timeout, timeout), deadline)
        extra = {} if proxy is None else {"proxies": {"http": proxy, "https": proxy}}
        if deadline is not None:
            extra["stream"] = True
        resp = self.session.request(method, url, timeout=t, **extra, **kw)
        if deadline is not None:
            try:
                http.leer_cuerpo(resp, deadline, contexto=f" de {url}")
            except http.PresupuestoAgotado as e:
                raise PresupuestoAgotado(self.sanitize(f"{self.nombre}: {e}")) from None
        return resp

    def request(self, method: str, url: str, *, timeout: float, deadline: float | None = None,
                **kw) -> requests.Response:
        """Una request por la primera ruta que responda. `timeout` es el de lectura; la conexión
        usa `connect_timeout`. `kw` va tal cual a `session.request` (headers, data, verify).

        `deadline` (reloj `time.monotonic`, opcional): no se arranca una ruta pasado el
        deadline, los timeouts se recortan a lo que queda y el cuerpo se baja con tope."""
        fallas = []
        if not self.directo_caido:
            self._sin_presupuesto(url, fallas, deadline)
            try:
                resp = self._intento(method, url, timeout, deadline, kw)
            except PresupuestoAgotado:
                raise
            except ERRORES_DE_PROXY as e:
                motivo = type(e).__name__
                fallas.append(f"{DIRECTO} ({motivo})")
                urls = self._proxies()
                if not urls:
                    detalle = self.sanitize(self._error_lista) if self._error_lista else ""
                    raise RutasAgotadas(self.sanitize(
                        f"{self.nombre}: {url} sin respuesta por {DIRECTO} ({motivo}) y sin "
                        f"proxies: {detalle}")) from None
                self.directo_caido = True
                self.log(f"{self.nombre}: {DIRECTO} falló ({motivo}); "
                         f"paso a {len(urls)} proxies AR")
            else:
                return self._servida(method, url, DIRECTO, resp)

        urls = self._proxies()
        n = len(urls)
        intentos = min(n, self.max_proxies)
        for k in range(intentos):
            i = (self.actual + k) % n
            proxy = urls[i]
            label = proxy_label(proxy)
            self._sin_presupuesto(url, fallas, deadline)
            try:
                resp = self._intento(method, url, timeout, deadline, kw, proxy=proxy)
            except PresupuestoAgotado:
                raise
            except ERRORES_DE_PROXY as e:
                motivo = type(e).__name__
            else:
                if not es_rechazo_de_proxy(resp):
                    if not self._fijo or i != self.actual:
                        self.log(f"{self.nombre}: proxy {label} responde; queda fijo")
                    self.actual, self._fijo = i, True
                    return self._servida(method, url, f"proxy {label}", resp)
                motivo = f"HTTP {resp.status_code}"
            fallas.append(f"{label} ({motivo})")
            if k < intentos - 1:
                self.log(f"{self.nombre}: proxy {label} falló ({motivo}); pruebo el siguiente")
        # La próxima request arranca por los que no se probaron, no por los mismos caídos.
        if n:
            self.actual = (self.actual + intentos) % n
        raise RutasAgotadas(self.sanitize(
            f"{self.nombre}: ninguna ruta respondió para {url} ({intentos} de {n} proxies "
            f"probados): " + ", ".join(fallas)))

    def fetch(self, method: str, url: str, *, timeout: float, reintentos: int | None = None,
              presupuesto: float | None = None, **kw) -> requests.Response:
        """`request` con la MISMA política de reintentos que `etl.core.http.fetch` (intentos,
        backoff y status reintentables se importan de ahí, no se copian). Devuelve la Response
        ya validada (`raise_for_status`); en el último intento la falla se propaga.

        `presupuesto` (segundos; default `self.presupuesto`) es el tope TOTAL de la llamada.
        Al agotarse levanta PresupuestoAgotado, que no se reintenta. El backoff nunca duerme
        más allá del deadline: si la espera no entra en lo que queda, corta ya."""
        reintentos = http.REINTENTOS if reintentos is None else reintentos
        presupuesto = self.presupuesto if presupuesto is None else presupuesto
        deadline = time.monotonic() + presupuesto
        espera = http.ESPERA_BASE
        for intento in range(reintentos):
            ultimo = intento == reintentos - 1
            try:
                resp = self.request(method, url, timeout=timeout, deadline=deadline, **kw)
            except PresupuestoAgotado:
                raise
            except http.ERRORES_DE_RED as e:
                if ultimo:
                    raise
                self._esperar(espera, deadline, url, presupuesto, intento + 1, e)
                espera *= 2
                continue
            if resp.status_code in http.REINTENTABLES and not ultimo:
                self._esperar(espera, deadline, url, presupuesto, intento + 1,
                              f"HTTP {resp.status_code}")
                espera *= 2
                continue
            resp.raise_for_status()
            return resp
        raise RuntimeError(f"inalcanzable: {url}")  # el loop sale por return o raise

    def _esperar(self, espera, deadline, url, presupuesto, intentos, falla) -> None:
        """Backoff acotado al deadline: si la espera no entra en lo que queda, dormir para
        después no tener tiempo de intentar no sirve; se corta con PresupuestoAgotado."""
        if http.restante(deadline) <= espera:
            raise PresupuestoAgotado(self.sanitize(
                f"{self.nombre}: presupuesto de {presupuesto:.0f} s agotado para {url} tras "
                f"{intentos} intento(s) (no alcanza para esperar {espera:.0f} s y reintentar); "
                f"última falla: {falla}")) from None
        time.sleep(espera)


def rutas_ar(nombre: str, *, prefixes: list[str] | None = None, **kw) -> Rutas:
    """Rutas directo -> proxies AR de Webshare, con la lista de WEBSHARE_AR_LIST_URL (o la caché
    si la variable no está definida). La lista se carga perezosamente."""
    def loader():
        return load_webshare_proxies(os.environ.get(LIST_URL_ENV), prefixes=prefixes or [],
                                     nombre=nombre, cache_sin_url=True)
    return Rutas(nombre, loader, **kw)
