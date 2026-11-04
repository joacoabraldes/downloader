"""Tests offline del failover de proxies de cemento. Sin red y sin base: la sesión HTTP y la
descarga de la lista son mocks.

Las credenciales, el token y la URL de la lista son inventados; el punto es verificar que nunca
salgan en un mensaje.
"""
from __future__ import annotations

import datetime as dt
import os
import random
import stat
import tempfile
import unittest
from unittest import mock

import requests

from etl.datasets.cemento import run, source

USER, PASS = "usuarioprueba", "clavesecreta"
TOKEN = "tok3nSuperSecretoDePrueba1234567890"
LIST_URL = f"https://proxy.example.test/api/v2/proxy/list/download/{TOKEN}/AR/any/username/direct/-/"
HOSTS = ["10.0.0.1:1111", "10.0.0.2:2222", "10.0.0.3:3333"]
PROXIES = [f"http://{USER}:{PASS}@{h}" for h in HOSTS]
PROXY0 = PROXIES[0]
URL = "https://afcp.info/ESTADISTICAS/x.html"
LISTA = (f"104.239.73.10:6001:{USER}:{PASS}\n"
         f"104.239.73.11:6002:{USER}:{PASS}\n"
         f"23.26.71.145:5628:{USER}:{PASS}\n")


def _resp(status=200, text="<html></html>", headers=None):
    r = mock.Mock(status_code=status, text=text, apparent_encoding="utf-8", encoding=None)
    r.headers = headers or {}
    r.raise_for_status = mock.Mock()
    return r


def _pool(side_effect, urls=PROXIES):
    """Pool sobre `urls` con una sesión mock. `side_effect(proxy_url)` -> Response o raise."""
    session = mock.Mock()

    def get(url, timeout, proxies, headers, allow_redirects):
        return side_effect(proxies["https"])

    session.get.side_effect = get
    logs = []
    pool = source.ProxyPool(urls, session=session, log=logs.append)
    return pool, session, logs


def _proxies_usados(session):
    return [source.proxy_label(c.kwargs["proxies"]["https"]) for c in session.get.call_args_list]


class _CacheTmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = os.path.join(self.tmp.name, "downloader", "webshare_ar.txt")
        self.logs = []

    def load(self, http_get, prefixes=("104.239.73.",)):
        return source.load_webshare_proxies(LIST_URL, prefixes=list(prefixes),
                                            cache_path=self.cache, http_get=http_get,
                                            rng=random.Random(0), log=self.logs.append)


class ParseoTest(unittest.TestCase):
    def test_lista_de_cuatro_campos(self):
        texto = ("1.1.1.1:80:usr:pwd\n\n   \n# comentario\nroto\n2.2.2.2:xx:u:p\n"
                 "3.3.3.3:81::p\n4.4.4.4:82:us@r:p@ss:w/rd\n")
        self.assertEqual(source.parse_proxy_list(texto), [
            "http://usr:pwd@1.1.1.1:80",
            "http://us%40r:p%40ss%3Aw%2Frd@4.4.4.4:82",
        ])

    def test_filtro_por_prefijo(self):
        urls = source.parse_proxy_list(LISTA)
        self.assertEqual([source.proxy_label(u) for u in
                          source.filter_by_prefix(urls, ["104.239.73."])],
                         ["104.239.73.10:6001", "104.239.73.11:6002"])
        self.assertEqual(source.filter_by_prefix(urls, []), urls)

    def test_prefijos_ignoran_comentarios_y_vacias(self):
        texto = "# encabezado\n\n104.239.73.\n   \n10.0.   # otro rango\n#3.3.\n"
        self.assertEqual(source.parse_proxy_prefixes(texto), ["104.239.73.", "10.0."])

    def test_archivo_del_repo_solo_trae_prefijos(self):
        # La lista se edita a mano: no se fija su contenido, sólo que no lleve credenciales.
        prefijos = source.load_proxy_prefixes()
        self.assertTrue(prefijos)
        for p in prefijos:
            self.assertNotIn("@", p)                 # nada de usuario:pass en el repo
            self.assertNotIn("://", p)
            self.assertRegex(p, r"^[\d.]+$")

    def test_label_sin_credenciales(self):
        self.assertEqual(source.proxy_label(PROXY0), "10.0.0.1:1111")


class CargaListaTest(_CacheTmp):
    def test_descarga_filtra_mezcla_y_cachea(self):
        http_get = mock.Mock(return_value=_resp(text=LISTA))
        lista = self.load(http_get)
        self.assertEqual(sorted(source.proxy_label(u) for u in lista.urls),
                         ["104.239.73.10:6001", "104.239.73.11:6002"])
        http_get.assert_called_once()
        self.assertEqual(http_get.call_args.kwargs["timeout"], source.LIST_TIMEOUT)
        with open(self.cache, encoding="utf-8") as f:
            self.assertEqual(f.read(), LISTA)
        self.assertIn(PASS, lista.secrets)
        self.assertIn(USER, lista.secrets)

    def test_cache_con_permisos_0600_y_dir_0700(self):
        self.load(mock.Mock(return_value=_resp(text=LISTA)))
        self.assertEqual(stat.S_IMODE(os.stat(self.cache).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(self.cache)).st_mode), 0o700)
        # Sin temporales sueltos tras el rename atómico.
        self.assertEqual(os.listdir(os.path.dirname(self.cache)), ["webshare_ar.txt"])

    def test_falla_la_descarga_usa_la_cache(self):
        source.write_cache(LISTA, self.cache)
        err = requests.exceptions.ConnectionError(f"Max retries exceeded with url: {LIST_URL}")
        lista = self.load(mock.Mock(side_effect=err))
        self.assertEqual(len(lista.urls), 2)
        self.assertTrue(any("caché" in ln for ln in self.logs))
        for ln in self.logs:
            self.assertNotIn(TOKEN, ln)
            self.assertNotIn(LIST_URL, ln)

    def test_descarga_invalida_no_pisa_la_cache(self):
        source.write_cache(LISTA, self.cache)
        lista = self.load(mock.Mock(return_value=_resp(text="<html>error</html>")))
        self.assertEqual(len(lista.urls), 2)
        with open(self.cache, encoding="utf-8") as f:
            self.assertEqual(f.read(), LISTA)

    def test_sin_descarga_ni_cache_error_claro(self):
        err = requests.exceptions.HTTPError(f"404 Client Error for url: {LIST_URL}")
        with self.assertRaises(source.ProxiesAgotados) as cm:
            self.load(mock.Mock(side_effect=err))
        self.assertIn(source.LIST_URL_ENV, str(cm.exception))
        self.assertNotIn(TOKEN, str(cm.exception))

    def test_ninguno_pasa_el_filtro(self):
        with self.assertRaises(source.ProxiesAgotados):
            self.load(mock.Mock(return_value=_resp(text=LISTA)), prefixes=["9.9.9."])
        self.assertFalse(os.path.exists(self.cache))   # no se cachea una lista inútil

    def test_descarga_sin_proxies_del_prefijo_no_pisa_la_cache(self):
        source.write_cache(LISTA, self.cache)
        otra = f"23.26.71.145:5628:{USER}:{PASS}\n"
        lista = self.load(mock.Mock(return_value=_resp(text=otra)))
        self.assertEqual(sorted(source.proxy_label(u) for u in lista.urls),
                         ["104.239.73.10:6001", "104.239.73.11:6002"])
        with open(self.cache, encoding="utf-8") as f:
            self.assertEqual(f.read(), LISTA)

    def test_sin_variable_conexion_directa(self):
        http_get = mock.Mock()
        lista = source.load_webshare_proxies(None, prefixes=[], cache_path=self.cache,
                                             http_get=http_get)
        self.assertEqual(lista.urls, [])
        http_get.assert_not_called()

    def test_pool_perezoso_carga_una_vez(self):
        loader = mock.Mock(return_value=source.ProxyList([PROXY0], {PASS}))
        session = mock.Mock()
        session.get.return_value = _resp()
        pool = source.ProxyPool(loader, session=session, log=lambda m: None)
        loader.assert_not_called()                  # nada se baja al importar/crear
        pool.get(URL)
        pool.get(URL)
        loader.assert_called_once()

    def test_pool_perezoso_no_reintenta_la_descarga_fallida(self):
        loader = mock.Mock(side_effect=source.ProxiesAgotados("sin lista"))
        pool = source.ProxyPool(loader, session=mock.Mock(), log=lambda m: None)
        for _ in range(2):
            with self.assertRaises(source.ProxiesAgotados):
                pool.get(URL)
        loader.assert_called_once()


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

    def test_timeouts_por_intento(self):
        pool, session, _ = _pool(lambda p: _resp())
        pool.get(URL)
        self.assertEqual(session.get.call_args.kwargs["timeout"],
                         (source.CONNECT_TIMEOUT, source.TIMEOUT))
        self.assertEqual(source.CONNECT_TIMEOUT, 10)
        self.assertEqual(source.TIMEOUT, 30)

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
        for label in HOSTS:
            self.assertIn(label, msg)

    def test_tope_de_cinco_proxies_por_request(self):
        urls = [f"http://{USER}:{PASS}@10.1.0.{i}:80" for i in range(12)]

        def side(proxy):
            raise requests.exceptions.SSLError("handshake")

        pool, session, _ = _pool(side, urls=urls)
        with self.assertRaises(source.ProxiesAgotados) as cm:
            pool.get(URL)
        self.assertEqual(source.MAX_PROXIES_POR_REQUEST, 5)
        self.assertEqual(session.get.call_count, 5)
        self.assertIn("5 de 12", str(cm.exception))
        # La request siguiente no repite los 5 caídos: arranca por el índice 5.
        self.assertEqual(pool.actual, 5)
        with self.assertRaises(source.ProxiesAgotados):
            pool.get(URL)
        self.assertEqual(_proxies_usados(session)[5], "10.1.0.5:80")
        self.assertEqual(session.get.call_count, 10)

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
        session.get.assert_called_once_with(URL, timeout=source.TIMEOUT,
                                            headers=source.HEADERS, allow_redirects=False)


class UserAgentYRedirectTest(unittest.TestCase):
    def test_user_agent_propio_con_proxy_y_directo(self):
        self.assertEqual(source.HEADERS, {"User-Agent": "downloader-etl/1.0"})
        self.assertEqual(source.SESSION.headers["User-Agent"], "downloader-etl/1.0")
        pool, session, _ = _pool(lambda p: _resp())
        pool.get(URL)
        self.assertEqual(session.get.call_args.kwargs["headers"]["User-Agent"],
                         "downloader-etl/1.0")
        directo = mock.Mock()
        directo.get.return_value = _resp()
        source.ProxyPool([], session=directo).get(URL)
        self.assertEqual(directo.get.call_args.kwargs["headers"]["User-Agent"],
                         "downloader-etl/1.0")

    def test_redirect_a_0000_es_error_y_no_cambia_de_proxy(self):
        pool, session, logs = _pool(
            lambda p: _resp(302, headers={"Location": "http://0.0.0.0"}))
        with self.assertRaises(source.ClienteRechazado) as cm:
            pool.get(URL)
        self.assertEqual(session.get.call_count, 1)  # ni siguió el redirect ni probó otro proxy
        self.assertEqual(pool.actual, 0)
        self.assertNotIsInstance(cm.exception, requests.exceptions.ConnectionError)
        msg = str(cm.exception)
        self.assertIn("0.0.0.0", msg)
        self.assertIn("10.0.0.1:1111", msg)
        self.assertNotIn(PASS, msg)
        self.assertNotIn(USER, msg)

    def test_403_client_connect_invalid_ip_cambia_de_proxy(self):
        pool, session, _ = _pool(
            lambda p: _resp(403, text="client_connect_invalid_ip") if "10.0.0.1" in p else _resp())
        self.assertEqual(pool.get(URL).status_code, 200)
        self.assertEqual(_proxies_usados(session), ["10.0.0.1:1111", "10.0.0.2:2222"])
        self.assertEqual(pool.actual, 1)

    def test_403_client_connect_invalid_ip_en_todos_agota(self):
        pool, session, _ = _pool(lambda p: _resp(403, text="client_connect_invalid_ip"))
        with self.assertRaises(source.ProxiesAgotados) as cm:
            pool.get(URL)
        self.assertEqual(session.get.call_count, 3)
        self.assertIn("client_connect_invalid_ip", str(cm.exception))

    def test_403_comun_del_sitio_no_cambia_de_proxy(self):
        pool, session, _ = _pool(lambda p: _resp(403, text="Forbidden"))
        self.assertEqual(pool.get(URL).status_code, 403)
        self.assertEqual(session.get.call_count, 1)

    def test_redirect_a_hosts_no_ruteables_es_error(self):
        for loc in ("http://localhost/", "http://127.0.0.1/x", "http://127.8.9.10",
                    "http://[::]/", "http://[::1]:8080/"):
            with self.subTest(loc=loc):
                pool, session, _ = _pool(lambda p, loc=loc: _resp(302, headers={"Location": loc}))
                with self.assertRaises(source.ClienteRechazado):
                    pool.get(URL)
                self.assertEqual(session.get.call_count, 1)

    def test_redirect_normal_se_sigue_por_el_mismo_proxy(self):
        respuestas = iter([_resp(301, headers={"Location": "/ESTADISTICAS/y.html"}), _resp()])
        pool, session, _ = _pool(lambda p: next(respuestas))
        self.assertEqual(pool.get(URL).status_code, 200)
        llamadas = session.get.call_args_list
        self.assertEqual(llamadas[1].args[0], "https://afcp.info/ESTADISTICAS/y.html")
        self.assertEqual(_proxies_usados(session), ["10.0.0.1:1111", "10.0.0.1:1111"])


class SanitizeTest(unittest.TestCase):
    def test_tapa_userinfo_y_secretos_sueltos(self):
        texto = f"ProxyError('{PROXY0}') y además {PASS} suelto, usuario {USER}"
        limpio = source.sanitize(texto, [PROXY0])
        self.assertNotIn(PASS, limpio)
        self.assertNotIn(USER, limpio)
        self.assertIn("10.0.0.1:1111", limpio)

    def test_clave_con_arroba_sin_codificar(self):
        url = "http://usr1:p@ssw0rd@10.0.0.9:9999"
        msg = source.sanitize(f"ProxyError('{url}') falló, clave p@ssw0rd", [url])
        self.assertNotIn("ssw0rd", msg)
        self.assertNotIn("usr1", msg)

    def test_tapa_token_y_url_de_la_lista(self):
        secretos = source.list_url_secrets(LIST_URL)
        for texto in (f"404 Client Error for url: {LIST_URL}",
                      f"falló el path /api/v2/proxy/list/download/{TOKEN}/AR/any/",
                      f"token {TOKEN} suelto"):
            limpio = source.sanitize(texto, secrets=secretos)
            self.assertNotIn(TOKEN, limpio)
        # Las palabras cortas del path no se tapan sueltas: el mensaje sigue legible.
        self.assertIn("ningún proxy", source.sanitize("ningún proxy respondió", secrets=secretos))

    def test_sanitize_error_usa_secretos_del_pool_y_de_la_url(self):
        pool = source.ProxyPool(lambda: source.ProxyList([PROXY0], {USER, PASS}),
                                session=mock.Mock(), log=lambda m: None)
        pool._cargar()
        with mock.patch.object(source, "_POOL", pool), \
             mock.patch.dict(os.environ, {source.LIST_URL_ENV: LIST_URL}):
            limpio = source.sanitize_error(Exception(f"{LIST_URL} {USER} {PASS} {PROXY0}"))
        for secreto in (TOKEN, USER, PASS):
            self.assertNotIn(secreto, limpio)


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

    def test_cliente_rechazado_una_falla_por_mes(self):
        err = source.ClienteRechazado("afcp.info rechazó al cliente (HTTP 302 a 0.0.0.0)")
        rep = mock.Mock()
        with mock.patch.object(source, "get_provisorio", side_effect=err), \
             mock.patch.object(source, "get_definitivo") as definitivo:
            run.process_month(None, rep, dt.date(2026, 10, 1), force=False)
        definitivo.assert_not_called()
        self.assertIn("0.0.0.0", rep.note.call_args.args[1])
        self.assertTrue(rep.note.call_args.kwargs["failure"])

    def test_error_generico_sanitizado(self):
        err = requests.exceptions.ConnectionError(f"falló {PROXY0}")
        rep = mock.Mock()
        with mock.patch.object(source, "get_provisorio", side_effect=err), \
             mock.patch.object(source, "get_definitivo", return_value=(None, URL)):
            run.process_month(None, rep, dt.date(2026, 10, 1), force=False)
        texto = rep.note.call_args_list[0].args[1]
        self.assertNotIn(PASS, texto)
        self.assertNotIn(USER, texto)


if __name__ == "__main__":
    unittest.main()
