"""GET con reintentos y backoff contra las fuentes del Estado.

Por qué existe: los sitios .gob.ar fallan de DOS formas distintas y las dos son transitorias.

 1. Cortan por volumen y devuelven 403/429/5xx. En el backfill de `compras_granos`, tras ~700
    páginas seguidas el sitio empezó a devolver 403 en TODO, índices incluidos, y siguió
    bloqueando un buen rato.
 2. Directamente no completan el handshake y el request muere por timeout de conexión.

El caso 2 es el que se comía las corridas: la excepción se levanta ANTES de que exista una
`Response`, así que un reintento que sólo mira `status_code` ni se entera. El 2026-08-18 la
corrida de `granos` murió por eso (ConnectTimeout de 60s contra www.magyp.gob.ar) mientras
`compras_granos`, contra el MISMO host y dos horas antes, bajaba sus páginas sin problema.

El 404 NO se reintenta a propósito: es una página que no existe, no un corte. La distinción
importa aguas abajo — `compras_granos.load_history` usa el 404 para saltear semanas que el
índice linkea pero la fuente nunca publicó, y `automotriz.download_pdf` para saber que el
informe del mes todavía no salió.

En el último intento la falla se propaga tal cual (`ConnectTimeout`, `HTTPError`, lo que sea):
la corrida tiene que seguir fallando y mandando el mail cuando la fuente está realmente caída.

QUÉ NO PASA POR ACÁ, a propósito:

  - Los **probes HEAD** que preguntan "¿existe esta URL?" y tienen un camino alternativo cuando
    la respuesta es no (`automotriz.prensa_filename`, `leche._resolve_url`, `bovinos._resolver_xls`).
    Reintentar adentro de un barrido multiplica el peor caso por el largo del barrido:
    `automotriz.find_prensa` mira hasta 60 ids, y a 4 intentos x 90 s de timeout un caído de la
    fuente pasaría de ~2 minutos a ~6,6 horas. El barrido ya tolera que un id no conteste.

El default de `verify` es True a propósito, aunque casi todas las fuentes .gob.ar necesiten
False: si alguien agrega un call site y se olvida del parámetro, el error es quedarse corto de
permisivo, no aflojar TLS sin querer.

PRESUPUESTO TOTAL (`presupuesto`, opcional): el `timeout` de requests NO es un tope total. El de
lectura es por cada lectura del socket, así que un servidor que gotea bytes lo puede estirar sin
límite, y encima se multiplica por los reintentos. Con `presupuesto=N` la llamada entera
(intentos, esperas y descarga del cuerpo) corta a los N segundos de reloj monotónico con
`PresupuestoAgotado`. El cuerpo se baja en streaming, de a una lectura de socket por bloque
(`_bloques`), y se mira el reloj entre bloque y bloque: el desborde máximo es UNA espera de
socket (conexión + lectura, ya recortadas a lo que queda).
Sin `presupuesto` el comportamiento es el de siempre.
"""
from __future__ import annotations

import time

import requests
import urllib3

# Códigos que se reintentan: throttling y errores de servidor. El 403 entra acá porque es lo que
# devuelven estos sitios cuando cortan por volumen, no un problema de permisos.
REINTENTABLES = frozenset({403, 429, 500, 502, 503, 504})
REINTENTOS = 4
ESPERA_BASE = 5.0  # segundos; se duplica en cada intento (5, 10, 20)

HEADERS = {"User-Agent": "Mozilla/5.0"}

# ConnectTimeout hereda de las dos, y ReadTimeout de Timeout: entre ambas queda cubierto todo
# el fallo de red que no llega a producir una Response.
ERRORES_DE_RED = (requests.exceptions.ConnectionError, requests.exceptions.Timeout)

BLOQUE = 1 << 16  # bytes por lectura al bajar el cuerpo en streaming


class PresupuestoAgotado(requests.exceptions.ConnectionError):
    """Se acabó el presupuesto total de tiempo de la llamada (intentos + esperas + cuerpo).

    Hereda de ConnectionError para que los `except` de los callers la sigan atrapando como una
    falla de red; los loops de reintento la dejan pasar sin reintentar."""


def restante(deadline: float | None) -> float | None:
    """Segundos que quedan hasta `deadline` (reloj monotónico); None si no hay deadline."""
    return None if deadline is None else deadline - time.monotonic()


def recortar_timeout(timeout, deadline: float | None):
    """`timeout` (número o tupla conexión/lectura) recortado a lo que queda hasta `deadline`."""
    queda = restante(deadline)
    if queda is None:
        return timeout
    queda = max(queda, 0.001)
    if isinstance(timeout, tuple):
        return tuple(min(t, queda) for t in timeout)
    return min(timeout, queda)


def _bloques(resp):
    """Bloques del cuerpo tal como van llegando, con a lo sumo UNA lectura del socket por bloque.

    `iter_content(n)` no sirve para el tope: con Content-Length bloquea hasta juntar los n bytes
    (verificado con un servidor local que gotea 1 byte cada 0,2 s: iter_content(64K) siguió 20 s
    con un presupuesto de 3 s). `raw.read1` devuelve lo que haya tras una sola lectura, así que
    cada bloque espera como mucho el timeout de lectura. Las excepciones de urllib3 se traducen
    como lo hace requests en `iter_content`, para que los reintentos las vean como falla de red.
    Si `raw` no es una respuesta de urllib3 (mocks en los tests), se usa `iter_content`."""
    raw = getattr(resp, "raw", None)
    if not isinstance(raw, urllib3.response.BaseHTTPResponse):
        yield from resp.iter_content(BLOQUE)
        return
    try:
        while True:
            parte = raw.read1(BLOQUE, decode_content=True)
            if not parte:
                return
            yield parte
    except urllib3.exceptions.ProtocolError as e:
        raise requests.exceptions.ChunkedEncodingError(e) from e
    except urllib3.exceptions.DecodeError as e:
        raise requests.exceptions.ContentDecodingError(e) from e
    except urllib3.exceptions.ReadTimeoutError as e:
        raise requests.exceptions.ConnectionError(e) from e
    except urllib3.exceptions.SSLError as e:
        raise requests.exceptions.SSLError(e) from e


def leer_cuerpo(resp, deadline: float | None, *, contexto: str = ""):
    """Baja el cuerpo de una Response pedida con `stream=True` mirando el reloj entre bloques.

    Si pasa `deadline` cierra la conexión y levanta PresupuestoAgotado. Deja el cuerpo cargado
    como si la request no hubiera sido streaming (`resp.content` / `resp.text` funcionan)."""
    if deadline is None:
        resp.content  # noqa: B018 — carga el cuerpo de una vez, sin tope
        return resp
    partes = []
    try:
        for parte in _bloques(resp):
            partes.append(parte)
            if time.monotonic() > deadline:
                raise PresupuestoAgotado(
                    f"presupuesto de tiempo agotado bajando el cuerpo{contexto} "
                    f"({sum(map(len, partes)):,} bytes leídos)")
    except BaseException:
        resp.close()
        raise
    # Misma forma en que requests guarda el cuerpo de una request no streaming.
    resp._content = b"".join(partes)
    resp._content_consumed = True
    return resp


def fetch(
    url: str,
    *,
    timeout: int = 60,
    headers: dict | None = None,
    verify: bool = True,  # las fuentes con cert roto pasan verify=False explícito
    reintentos: int = REINTENTOS,
    espera_base: float = ESPERA_BASE,
    reintentables: frozenset = REINTENTABLES,
    data: dict | None = None,
    json_body: dict | None = None,
    presupuesto: float | None = None,
) -> requests.Response:
    """Baja `url` reintentando ante corte transitorio. Devuelve la Response ya validada.

    El encoding queda a cargo del caller: las páginas HTML de gov.ar declaran ISO-8859-1 y
    mandan Windows-1252 (`resp.encoding = resp.apparent_encoding`), pero por acá también pasan
    PDFs y planillas donde eso no aplica.

    Con `data` hace un POST de formulario en vez de un GET: `estimaciones_agricolas` baja su
    base completa respondiendo el form PHP de MAGyP (no hay URL de descarga directa). Un POST
    pesado se llama con `reintentos=1`: repetirlo en loop contra un host compartido es justo el
    patrón que termina en bloqueo.

    Con `json_body` hace un POST con cuerpo JSON (`bcba_pas`: consultas `querydata` del visor
    público de Power BI). `data` y `json_body` son excluyentes.

    Con `presupuesto` (segundos) la llamada entera tiene tope de reloj (ver docstring del
    módulo): al agotarse levanta PresupuestoAgotado, y una espera de backoff que no entra en lo
    que queda tampoco se duerme (se corta antes, sin pasarse del deadline).
    """
    if data is not None and json_body is not None:
        raise ValueError("fetch: data y json_body son excluyentes")
    deadline = None if presupuesto is None else time.monotonic() + presupuesto
    contexto = f" de {url}"
    extra = {} if deadline is None else {"stream": True}
    espera = espera_base
    falla = ""
    for intento in range(reintentos):
        ultimo = intento == reintentos - 1
        if deadline is not None and restante(deadline) <= 0:
            raise PresupuestoAgotado(f"presupuesto de {presupuesto:.0f} s agotado para {url} "
                                     f"tras {intento} intentos; última falla: {falla}")
        try:
            hdrs = headers if headers is not None else HEADERS
            t = recortar_timeout(timeout, deadline)
            if json_body is not None:
                resp = requests.post(url, json=json_body, timeout=t, verify=verify,
                                     headers=hdrs, **extra)
            elif data is None:
                resp = requests.get(url, timeout=t, verify=verify, headers=hdrs, **extra)
            else:
                resp = requests.post(url, data=data, timeout=t, verify=verify,
                                     headers=hdrs, **extra)
            if deadline is not None:
                leer_cuerpo(resp, deadline, contexto=contexto)
        except PresupuestoAgotado:
            raise
        except ERRORES_DE_RED as e:
            if ultimo:
                raise
            falla = type(e).__name__
            _esperar(espera, deadline, url, presupuesto, falla)
            espera *= 2
            continue
        if resp.status_code in reintentables and not ultimo:
            falla = f"HTTP {resp.status_code}"
            _esperar(espera, deadline, url, presupuesto, falla)
            espera *= 2
            continue
        resp.raise_for_status()
        return resp
    raise RuntimeError(f"inalcanzable: {url}")  # el loop siempre sale por return o raise


def _esperar(espera: float, deadline: float | None, url: str, presupuesto, falla: str) -> None:
    """Backoff que nunca se pasa del deadline: si la espera no entra en lo que queda, no tiene
    sentido dormir para después no tener tiempo de intentar; se corta ya."""
    queda = restante(deadline)
    if queda is not None and queda <= espera:
        raise PresupuestoAgotado(f"presupuesto de {presupuesto:.0f} s agotado para {url} (no "
                                 f"alcanza para esperar {espera:.0f} s y reintentar); última "
                                 f"falla: {falla}")
    time.sleep(espera)
