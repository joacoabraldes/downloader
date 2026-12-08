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
        for mod in (refi, ventas):
            with self.subTest(mod=mod.__name__):
                rutas = mock.Mock()
                with mock.patch.object(mod, "RUTAS", rutas):
                    mod._post_con_reintentos()
                rutas.fetch.assert_called_once_with(
                    "POST", mod.API_DATA, headers=mod.HEADERS,
                    data=json.dumps(mod.query_context()), timeout=mod.TIMEOUT, verify=False)

    def test_get_hidrocarburos(self):
        rutas = mock.Mock()
        rutas.fetch.return_value = mock.Mock(text="indice_tiempo,Shale Oil\n2026-07,1000\n")
        with mock.patch.object(hidro, "RUTAS", rutas):
            datos = hidro.get_serie("petroleo")
        rutas.fetch.assert_called_once_with("GET", hidro.chart_url("petroleo"),
                                            headers=hidro.HEADERS, timeout=hidro.TIMEOUT,
                                            verify=False)
        self.assertEqual(len(datos), 1)

    def test_instancias_por_dataset(self):
        self.assertEqual(hidro.RUTAS.nombre, "hidrocarburos")
        self.assertEqual(refi.RUTAS.nombre, "refinacion")
        self.assertEqual(ventas.RUTAS.nombre, "ventas_combustibles")


if __name__ == "__main__":
    unittest.main()
