"""Tests offline de `etl.core.proxies.Rutas` (directo -> proxies AR) y de su uso en los ETLs de
estadisticas.energia.gob.ar. Sin red: la sesión HTTP y la carga de la lista son mocks.

Las credenciales son inventadas; el punto es verificar que nunca salgan en un mensaje.
"""
from __future__ import annotations

import json
import unittest
from unittest import mock

import requests

from etl.core import http, proxies
from etl.datasets.hidrocarburos import source as hidro
from etl.datasets.refinacion import source as refi
from etl.datasets.ventas_combustibles import source as ventas

USER, PASS = "usuarioprueba", "clavesecreta"
HOSTS = ["10.0.0.1:1111", "10.0.0.2:2222", "10.0.0.3:3333"]
PROXIES = [f"http://{USER}:{PASS}@{h}" for h in HOSTS]
URL = "https://estadisticas.energia.gob.ar/api/v1/chart/data"


def _resp(status=200, text="ok"):
    r = mock.Mock(status_code=status, text=text)
    # Con presupuesto, `Rutas` baja el cuerpo en streaming (`iter_content`).
    r.iter_content = mock.Mock(side_effect=lambda n: iter([text.encode()]))
    if status >= 400:
        r.raise_for_status = mock.Mock(side_effect=requests.exceptions.HTTPError(f"{status}"))
    else:
        r.raise_for_status = mock.Mock()
    return r


def _rutas(side_effect, urls=PROXIES, **kw):
    """Rutas con sesión mock. `side_effect(proxy_url | None)` -> Response o raise (None =
    directo)."""
    session = mock.Mock()

    def request(method, url, timeout, proxies=None, **kw2):
        return side_effect(proxies["https"] if proxies else None)

    session.request.side_effect = request
    loader = mock.Mock(return_value=proxies.ProxyList(list(urls), {USER, PASS}))
    logs = []
    rutas = proxies.Rutas("prueba", loader, session=session, log=logs.append, **kw)
    return rutas, session, loader, logs


def _usadas(session):
    out = []
    for c in session.request.call_args_list:
        p = c.kwargs.get("proxies")
        out.append(proxies.proxy_label(p["https"]) if p else "directo")
    return out


def _timeout(_proxy):
    raise requests.exceptions.ConnectTimeout(
        f"HTTPSConnectionPool: Max retries exceeded (Caused by ProxyError("
        f"'http://{USER}:{PASS}@10.0.0.9:9'))")


class RutasTest(unittest.TestCase):
    def test_directo_sano_no_baja_la_lista(self):
        rutas, session, loader, _ = _rutas(lambda p: _resp())
        rutas.request("GET", URL, timeout=90)
        self.assertEqual(_usadas(session), ["directo"])
        self.assertEqual(rutas.ultima, "directo")
        loader.assert_not_called()
        # Conexión con el timeout corto, lectura con el del caller.
        self.assertEqual(session.request.call_args.kwargs["timeout"], (12, 90))

    def test_directo_caido_rota_proxies_hasta_el_primero_que_responde(self):
        def side(p):
            if p is None or p == PROXIES[0]:
                raise requests.exceptions.ConnectTimeout("timeout")
            return _resp()

        rutas, session, loader, logs = _rutas(side)
        rutas.request("POST", URL, timeout=120, data="{}")
        self.assertEqual(_usadas(session), ["directo", "10.0.0.1:1111", "10.0.0.2:2222"])
        self.assertEqual(rutas.ultima, "proxy 10.0.0.2:2222")
        self.assertTrue(rutas.directo_caido)
        # La siguiente request ya no prueba el directo y arranca por el proxy que respondió.
        rutas.request("POST", URL, timeout=120, data="{}")
        self.assertEqual(_usadas(session)[3:], ["10.0.0.2:2222"])
        loader.assert_called_once()
        self.assertEqual(rutas.servidas, [("POST", URL, "proxy 10.0.0.2:2222")] * 2)
        for ln in logs:
            self.assertNotIn(PASS, ln)
            self.assertNotIn(USER, ln)

    def test_respuesta_del_sitio_no_cambia_de_ruta(self):
        rutas, session, _, _ = _rutas(lambda p: _resp(503))
        resp = rutas.request("GET", URL, timeout=90)
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(_usadas(session), ["directo"])

    def test_rechazo_del_proxy_pasa_al_siguiente(self):
        def side(p):
            if p is None:
                raise requests.exceptions.ConnectionError("no route")
            if p == PROXIES[0]:
                return _resp(407)
            if p == PROXIES[1]:
                return _resp(403, text='{"error":"client_connect_invalid_ip"}')
            return _resp()

        rutas, session, _, _ = _rutas(side)
        rutas.request("GET", URL, timeout=90)
        self.assertEqual(rutas.ultima, "proxy 10.0.0.3:3333")

    def test_todo_caido_error_sin_credenciales_y_rota_en_la_siguiente(self):
        rutas, session, _, _ = _rutas(_timeout, max_proxies=2)
        with self.assertRaises(proxies.RutasAgotadas) as cm:
            rutas.request("GET", URL, timeout=90)
        msg = str(cm.exception)
        self.assertNotIn(PASS, msg)
        self.assertNotIn(USER, msg)
        self.assertIn("10.0.0.1:1111", msg)
        self.assertEqual(_usadas(session), ["directo", "10.0.0.1:1111", "10.0.0.2:2222"])
        with self.assertRaises(proxies.RutasAgotadas):
            rutas.request("GET", URL, timeout=90)
        # Arranca por el que no se probó, sin volver al directo.
        self.assertEqual(_usadas(session)[3:], ["10.0.0.3:3333", "10.0.0.1:1111"])
        self.assertIsInstance(cm.exception, requests.exceptions.ConnectionError)

    def test_sanitize_tapa_credenciales_de_un_error_crudo(self):
        rutas, _, _, _ = _rutas(_timeout)
        with self.assertRaises(proxies.RutasAgotadas):
            rutas.request("GET", URL, timeout=90)
        crudo = f"ProxyError('http://{USER}:{PASS}@10.0.0.1:1111')"
        limpio = rutas.sanitize(crudo)
        self.assertNotIn(PASS, limpio)
        self.assertNotIn(USER, limpio)
        self.assertIn("10.0.0.1:1111", limpio)

    def test_sin_proxies_sigue_intentando_directo(self):
        def side(p):
            raise requests.exceptions.ConnectTimeout("timeout")

        rutas, session, _, _ = _rutas(side, urls=[])
        for _ in range(2):
            with self.assertRaises(proxies.RutasAgotadas):
                rutas.request("GET", URL, timeout=90)
        self.assertFalse(rutas.directo_caido)
        self.assertEqual(_usadas(session), ["directo", "directo"])

    def test_lista_no_disponible(self):
        session = mock.Mock()
        session.request.side_effect = requests.exceptions.ConnectTimeout("timeout")
        loader = mock.Mock(side_effect=proxies.ProxiesAgotados("sin caché"))
        rutas = proxies.Rutas("prueba", loader, session=session, log=lambda m: None)
        with self.assertRaises(proxies.RutasAgotadas) as cm:
            rutas.request("GET", URL, timeout=90)
        self.assertIn("sin caché", str(cm.exception))

    def test_fetch_reintenta_con_la_politica_de_http(self):
        respuestas = iter([_resp(503), _resp(200)])
        rutas, session, _, _ = _rutas(lambda p: next(respuestas))
        with mock.patch.object(proxies.time, "sleep") as sleep:
            resp = rutas.fetch("GET", URL, timeout=90)
        self.assertEqual(resp.status_code, 200)
        sleep.assert_called_once_with(http.ESPERA_BASE)

    def test_fetch_rota_proxies_entre_intentos(self):
        def side(p):
            if p in (None, PROXIES[0], PROXIES[1]):
                raise requests.exceptions.ConnectTimeout("timeout")
            return _resp()

        rutas, session, _, _ = _rutas(side, max_proxies=1)
        with mock.patch.object(proxies.time, "sleep"):
            rutas.fetch("GET", URL, timeout=90)
        self.assertEqual(_usadas(session),
                         ["directo", "10.0.0.1:1111", "10.0.0.2:2222", "10.0.0.3:3333"])
        self.assertEqual(rutas.ultima, "proxy 10.0.0.3:3333")

    def test_fetch_ultimo_intento_propaga(self):
        rutas, _, _, _ = _rutas(_timeout, urls=[])
        with mock.patch.object(proxies.time, "sleep"), \
             self.assertRaises(proxies.RutasAgotadas):
            rutas.fetch("GET", URL, timeout=90)


class Reloj:
    """Reloj falso: `time.monotonic` devuelve `t`; `time.sleep` y cada request lo avanzan. Así
    se prueba el presupuesto sin esperar de verdad."""

    def __init__(self):
        self.t = 1000.0
        self.esperas: list[tuple[float, float]] = []  # (momento, segundos)

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.esperas.append((self.t, s))
        self.t += s

    def instalar(self, test):
        for nombre in ("monotonic", "sleep"):
            p = mock.patch.object(proxies.time, nombre, getattr(self, nombre))
            p.start()
            test.addCleanup(p.stop)


class PresupuestoTest(unittest.TestCase):
    def setUp(self):
        self.reloj = Reloj()
        self.reloj.instalar(self)

    def _colgado(self, segundos):
        """Ruta que tarda `segundos` (lo que deja el timeout) y falla por timeout."""
        def side(p):
            self.reloj.t += segundos
            raise requests.exceptions.ReadTimeout(
                f"Read timed out (Caused by ProxyError('http://{USER}:{PASS}@10.0.0.9:9'))")
        return side

    def test_se_agota_entre_rutas_y_reintentos(self):
        rutas, session, _, _ = _rutas(self._colgado(100), presupuesto=600)
        inicio = self.reloj.t
        with self.assertRaises(proxies.PresupuestoAgotado) as cm:
            rutas.fetch("GET", URL, timeout=90)
        e = cm.exception
        # Sigue siendo lo que los callers ya atrapan.
        self.assertIsInstance(e, proxies.RutasAgotadas)
        self.assertIsInstance(e, requests.exceptions.ConnectionError)
        self.assertIsInstance(e, http.PresupuestoAgotado)
        self.assertIn("presupuesto", str(e))
        self.assertNotIn(PASS, str(e))
        self.assertNotIn(USER, str(e))
        # Sin tope: 4 intentos x hasta 6 rutas x 100 s. Con tope, no arranca una ruta pasado el
        # deadline: a lo sumo se pasa lo que tarda la última que arrancó a tiempo.
        self.assertLessEqual(self.reloj.t - inicio, 600 + 100)
        self.assertLess(session.request.call_count, 4 * 6)

    def test_la_espera_nunca_pasa_el_deadline(self):
        # Cada ruta falla rápido (1 s): las esperas de backoff (5, 10, 20) son lo que consume.
        rutas, _, _, _ = _rutas(self._colgado(1), urls=[], presupuesto=20)
        inicio = self.reloj.t
        with self.assertRaises(proxies.PresupuestoAgotado) as cm:
            rutas.fetch("GET", URL, timeout=90, reintentos=10)
        for momento, s in self.reloj.esperas:
            self.assertLessEqual(momento + s, inicio + 20)
        # t=1 falla, duerme 5; t=7 falla, duerme 10; t=18 falla y la espera de 20 no entra en
        # los 2 s que quedan: corta sin dormirla.
        self.assertEqual([s for _, s in self.reloj.esperas], [5.0, 10.0])
        self.assertIn("no alcanza para esperar", str(cm.exception))

    def test_timeouts_recortados_a_lo_que_queda(self):
        vistos = []
        respuestas = iter([_resp(503), _resp(200)])
        rutas, session, _, _ = _rutas(lambda p: next(respuestas), urls=[], presupuesto=30)

        def request(method, url, timeout, **kw):
            vistos.append(timeout)
            self.reloj.t += 20
            return next(respuestas)
        session.request.side_effect = request
        with self.assertRaises(proxies.PresupuestoAgotado):
            rutas.fetch("GET", URL, timeout=90)
        # Primer intento: conexión 12, lectura recortada a 30. Tras 20 s y 5 de espera quedan
        # 5: el segundo intento va con los dos timeouts recortados a 5, y su cuerpo llega pasado
        # el deadline.
        self.assertEqual(vistos, [(12, 30), (5, 5)])

    def test_cuerpo_que_gotea_corta_en_el_deadline(self):
        resp = _resp(200)
        cerrado = []
        resp.close = lambda: cerrado.append(True)

        def gotea(n):
            while True:
                self.reloj.t += 50  # cada lectura cumple el timeout de socket, pero no termina
                yield b"x"
        resp.iter_content = mock.Mock(side_effect=gotea)
        rutas, session, _, _ = _rutas(lambda p: resp, presupuesto=180)
        inicio = self.reloj.t
        with self.assertRaises(proxies.PresupuestoAgotado) as cm:
            rutas.fetch("GET", URL, timeout=90)
        self.assertTrue(cerrado)
        self.assertLessEqual(self.reloj.t - inicio, 180 + 50)
        self.assertTrue(session.request.call_args.kwargs["stream"])
        self.assertIn("bajando el cuerpo", str(cm.exception))

    def test_cuerpo_completo_queda_cargado(self):
        resp = requests.Response()
        resp.status_code = 200
        resp.raw = __import__("io").BytesIO(b"a,b\n1,2\n")
        rutas, _, _, _ = _rutas(lambda p: resp)
        self.assertEqual(rutas.fetch("GET", URL, timeout=90).text, "a,b\n1,2\n")


class HttpPresupuestoTest(unittest.TestCase):
    """El mismo tope en `etl.core.http.fetch` (lo usa el zip de ventas)."""

    def setUp(self):
        self.reloj = Reloj()
        self.reloj.instalar(self)

    def test_sin_presupuesto_no_cambia_nada(self):
        with mock.patch.object(http.requests, "get", return_value=_resp(200)) as get:
            http.fetch(URL, timeout=60)
        self.assertNotIn("stream", get.call_args.kwargs)
        self.assertEqual(get.call_args.kwargs["timeout"], 60)

    def test_se_agota_y_la_espera_no_pasa_el_deadline(self):
        def get(url, timeout, **kw):
            self.reloj.t += 50
            raise requests.exceptions.ConnectTimeout("timeout")
        inicio = self.reloj.t
        with mock.patch.object(http.requests, "get", side_effect=get) as g, \
                self.assertRaises(http.PresupuestoAgotado):
            http.fetch(URL, timeout=(15, 60), presupuesto=100, reintentos=4)
        for momento, s in self.reloj.esperas:
            self.assertLessEqual(momento + s, inicio + 100)
        self.assertLessEqual(self.reloj.t - inicio, 100 + 60)
        self.assertTrue(g.call_args.kwargs["stream"])
        self.assertIsInstance(http.PresupuestoAgotado("x"), requests.exceptions.ConnectionError)


class GoteoLocalTest(unittest.TestCase):
    """Servidor en 127.0.0.1 (sin red externa) que manda Content-Length y gotea un byte cada
    0,1 s: cada lectura cumple el timeout de socket, así que sólo el presupuesto lo corta.
    Fija que el cuerpo se lea de a una lectura (`raw.read1`): con `iter_content(64K)` la
    descarga bloqueaba hasta juntar el bloque, pasando de largo el deadline."""

    def _servidor(self):
        import socket
        import threading
        import time as _time
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        self.addCleanup(srv.close)

        def servir():
            c, _ = srv.accept()
            c.recv(65536)
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
            try:
                for _ in range(50):
                    c.sendall(b"x")
                    _time.sleep(0.1)
            except OSError:
                pass
            c.close()
        threading.Thread(target=servir, daemon=True).start()
        return f"http://127.0.0.1:{srv.getsockname()[1]}/"

    def test_goteo_corta_en_el_presupuesto(self):
        import time as _time
        url = self._servidor()
        t0 = _time.monotonic()
        with self.assertRaises(http.PresupuestoAgotado):
            http.fetch(url, timeout=(2, 1), presupuesto=0.8, reintentos=1)
        self.assertLess(_time.monotonic() - t0, 2.5)


class CacheSinVariableTest(unittest.TestCase):
    def test_sin_variable_usa_la_cache_si_se_pide(self):
        lista_txt = f"1.1.1.1:80:{USER}:{PASS}\n"
        with mock.patch.object(proxies, "read_cache", return_value=lista_txt):
            lista = proxies.load_webshare_proxies(None, prefixes=[], nombre="x",
                                                  cache_sin_url=True, log=lambda m: None)
            self.assertEqual([proxies.proxy_label(u) for u in lista.urls], ["1.1.1.1:80"])
            self.assertIn(PASS, lista.secrets)
            vacia = proxies.load_webshare_proxies(None, prefixes=[], nombre="x",
                                                  log=lambda m: None)
            self.assertEqual(vacia.urls, [])


class FuentesEnergiaTest(unittest.TestCase):
    """Los tres ETLs mandan su request por `RUTAS.fetch` con el mismo método, cuerpo, headers y
    verify=False que antes."""

    def test_post_refinacion_y_ventas(self):
        # Los dos tienen respaldo (el zip): presupuesto corto y 2 intentos.
        extras = {mod: {"reintentos": mod.REINTENTOS_SUPERSET,
                        "presupuesto": mod.PRESUPUESTO_SUPERSET} for mod in (refi, ventas)}
        for mod in (refi, ventas):
            with self.subTest(mod=mod.__name__):
                rutas = mock.Mock()
                with mock.patch.object(mod, "RUTAS", rutas):
                    mod._post_con_reintentos()
                rutas.fetch.assert_called_once_with(
                    "POST", mod.API_DATA, headers=mod.HEADERS,
                    data=json.dumps(mod.query_context()), timeout=mod.TIMEOUT, verify=False,
                    **extras[mod])

    def test_presupuestos_por_dataset(self):
        self.assertEqual(refi.RUTAS.presupuesto, refi.PRESUPUESTO_SUPERSET)
        self.assertLessEqual(refi.PRESUPUESTO_SUPERSET, 3 * 60)
        self.assertLessEqual(refi.REINTENTOS_SUPERSET, 2)
        self.assertEqual(hidro.RUTAS.presupuesto, hidro.PRESUPUESTO)
        self.assertEqual(ventas.RUTAS.presupuesto, ventas.PRESUPUESTO_SUPERSET)
        self.assertLessEqual(ventas.PRESUPUESTO_SUPERSET, 3 * 60)
        self.assertLessEqual(ventas.REINTENTOS_SUPERSET, 2)

    def test_get_hidrocarburos(self):
        rutas = mock.Mock()
        rutas.fetch.return_value = mock.Mock(text=(
            "indice_tiempo,cuenca_austral,cuenca_gsj,cuenca_neuquina,cuenca_noroeste,"
            "cuenca_cuyana,total,total_diario,shale,tight,part_no_conv,kbbl_diario\n"
            "2026-07,1,1,1,1,1,5,0,1,1,0,0\n"))
        url = "https://datos.energia.gob.ar/x/serie.csv"
        with mock.patch.object(hidro, "RUTAS", rutas):
            datos = hidro.get_serie("petroleo", url)
        rutas.fetch.assert_called_once_with("GET", url, headers=hidro.HEADERS,
                                            timeout=hidro.TIMEOUT)
        self.assertEqual(len(datos), 1)

    def test_instancias_por_dataset(self):
        self.assertEqual(hidro.RUTAS.nombre, "hidrocarburos")
        self.assertEqual(refi.RUTAS.nombre, "refinacion")
        self.assertEqual(ventas.RUTAS.nombre, "ventas_combustibles")


if __name__ == "__main__":
    unittest.main()
