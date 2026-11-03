"""Tests offline del failover de proxies de cemento. Sin red y sin base: la sesión HTTP es un mock.

Las credenciales de prueba son inventadas; el punto es verificar que nunca salgan en un mensaje.
"""
from __future__ import annotations

import datetime as dt
import unittest
from unittest import mock

import requests

from etl.datasets.cemento import run, source

USER, PASS = "usuarioprueba", "clavesecreta"
ENV = f"http://{USER}:{PASS}@10.0.0.1:1111"
HOSTS = ["10.0.0.2:2222", "10.0.0.3:3333"]
URL = "https://afcp.info/ESTADISTICAS/x.html"


def _resp(status=200, text="<html></html>"):
    r = mock.Mock(status_code=status, text=text, apparent_encoding="utf-8", encoding=None)
    r.raise_for_status = mock.Mock()
    return r


def _pool(side_effect):
    """Pool sobre env + HOSTS con una sesión mock. `side_effect(proxy_url)` -> Response o raise."""
    session = mock.Mock()

    def get(url, timeout, proxies):
        return side_effect(proxies["https"])

    session.get.side_effect = get
    logs = []
    pool = source.ProxyPool(source.build_proxy_urls(ENV, HOSTS), session=session,
                            log=logs.append)
    return pool, session, logs


def _proxies_usados(session):
    return [source.proxy_label(c.kwargs["proxies"]["https"]) for c in session.get.call_args_list]


class ParseoTest(unittest.TestCase):
    def test_archivo_ignora_comentarios_y_vacias(self):
        text = "# encabezado\n\n1.1.1.1:80\n   \n2.2.2.2:81   # lento\n#3.3.3.3:82\n"
        self.assertEqual(source.parse_proxy_hosts(text), ["1.1.1.1:80", "2.2.2.2:81"])

    def test_archivo_del_repo_solo_trae_hosts(self):
        # La lista se edita a mano: no se fija su contenido, sólo que no lleve credenciales.
        hosts = source.load_proxy_hosts()
        self.assertTrue(hosts)
        for h in hosts:
            self.assertNotIn("@", h)                 # nada de usuario:pass en el repo
            self.assertNotIn("://", h)
            self.assertRegex(h, r":\d+$")

    def test_sanitize_clave_con_arroba_sin_codificar(self):
        url = "http://usr1:p@ssw0rd@10.0.0.9:9999"
        msg = source.sanitize(f"ProxyError('{url}') falló, clave p@ssw0rd", [url])
        self.assertNotIn("ssw0rd", msg)
        self.assertNotIn("usr1", msg)

    def test_credenciales_del_env_y_hosts_del_archivo_sin_duplicados(self):
        urls = source.build_proxy_urls(ENV, ["10.0.0.2:2222", "10.0.0.1:1111", "10.0.0.2:2222"])
        self.assertEqual(urls, [ENV, f"http://{USER}:{PASS}@10.0.0.2:2222"])

    def test_sin_env_no_hay_proxies(self):
        self.assertEqual(source.build_proxy_urls(None, HOSTS), [])
        self.assertEqual(source.build_proxy_urls("", HOSTS), [])

    def test_label_sin_credenciales(self):
        self.assertEqual(source.proxy_label(ENV), "10.0.0.1:1111")


class FailoverTest(unittest.TestCase):
    def test_timeout_pasa_al_siguiente_y_queda_fijo(self):
        def side(proxy):
            if "10.0.0.1" in proxy:
                raise requests.exceptions.ReadTimeout(
                    f"HTTPSConnectionPool: Read timed out via {proxy}")
            return _resp()

        pool, session, logs = _pool(side)
        pool.get(URL)
        pool.get(URL)
        self.assertEqual(_proxies_usados(session),
                         ["10.0.0.1:1111", "10.0.0.2:2222", "10.0.0.2:2222"])
        self.assertEqual(pool.actual, 1)
        self.assertTrue(logs)
        self.assertFalse(any(PASS in ln or USER in ln for ln in logs))

    def test_timeout_de_conexion_corto_por_intento(self):
        pool, session, _ = _pool(lambda p: _resp())
        pool.get(URL)
        self.assertEqual(session.get.call_args.kwargs["timeout"],
                         (source.CONNECT_TIMEOUT, source.TIMEOUT))

    def test_todos_fallan_error_sin_credenciales(self):
        def side(proxy):
            raise requests.exceptions.ProxyError(
                f"Unable to connect to proxy {proxy}: Tunnel connection failed: 407")

        pool, session, _ = _pool(side)
        with self.assertRaises(source.ProxiesAgotados) as cm:
            pool.get(URL)
        msg = str(cm.exception)
        self.assertEqual(session.get.call_count, 3)
        self.assertNotIn(PASS, msg)
        self.assertNotIn(USER, msg)
        for label in ("10.0.0.1:1111", "10.0.0.2:2222", "10.0.0.3:3333"):
            self.assertIn(label, msg)

    def test_407_como_respuesta_cambia_de_proxy(self):
        pool, session, _ = _pool(lambda p: _resp(407) if "10.0.0.1" in p else _resp())
        self.assertEqual(pool.get(URL).status_code, 200)
        self.assertEqual(pool.actual, 1)

    def test_404_del_sitio_no_cambia_de_proxy(self):
        pool, session, _ = _pool(lambda p: _resp(404))
        with mock.patch.object(source, "_POOL", pool):
            self.assertIsNone(source.fetch(URL))
        self.assertEqual(_proxies_usados(session), ["10.0.0.1:1111"])
        self.assertEqual(pool.actual, 0)

    def test_5xx_del_sitio_no_cambia_de_proxy(self):
        pool, session, _ = _pool(lambda p: _resp(503))
        self.assertEqual(pool.get(URL).status_code, 503)
        self.assertEqual(session.get.call_count, 1)

    def test_sin_proxies_conexion_directa(self):
        session = mock.Mock()
        session.get.return_value = _resp()
        source.ProxyPool([], session=session).get(URL)
        session.get.assert_called_once_with(URL, timeout=source.TIMEOUT)


class SanitizeTest(unittest.TestCase):
    def test_tapa_userinfo_y_secretos_sueltos(self):
        texto = f"ProxyError('{ENV}') y además {PASS} suelto"
        limpio = source.sanitize(texto, [ENV])
        self.assertNotIn(PASS, limpio)
        self.assertNotIn(USER, limpio)
        self.assertIn("10.0.0.1:1111", limpio)


class RunTest(unittest.TestCase):
    """process_month con los getters mockeados y un Report mock (no registra fallas reales)."""

    def setUp(self):
        p = mock.patch.object(run.db, "has_estado", return_value=False)
        p.start()
        self.addCleanup(p.stop)

    def test_proxies_agotados_una_falla_por_mes(self):
        err = source.ProxiesAgotados("ningún proxy respondió para x: 10.0.0.1:1111 (ReadTimeout)")
        rep = mock.Mock()
        with mock.patch.object(source, "get_provisorio", side_effect=err), \
             mock.patch.object(source, "get_definitivo") as definitivo:
            run.process_month(None, rep, dt.date(2026, 10, 1), force=False)
        definitivo.assert_not_called()
        rep.note.assert_called_once()
        self.assertTrue(rep.note.call_args.kwargs["failure"])

    def test_error_generico_sanitizado(self):
        err = requests.exceptions.ConnectionError(f"falló {ENV}")
        rep = mock.Mock()
        with mock.patch.object(source, "get_provisorio", side_effect=err), \
             mock.patch.object(source, "get_definitivo", return_value=(None, URL)):
            run.process_month(None, rep, dt.date(2026, 10, 1), force=False)
        texto = rep.note.call_args_list[0].args[1]
        self.assertNotIn(PASS, texto)
        self.assertNotIn(USER, texto)


if __name__ == "__main__":
    unittest.main()
