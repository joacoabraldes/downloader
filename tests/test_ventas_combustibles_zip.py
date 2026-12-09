"""Tests offline del respaldo zip de `ventas_combustibles` (pivot cache de argentina.gob.ar) y
de la caída Superset -> zip en `get_ventas`. Sin red: Superset y `http.fetch` son mocks y el
xlsx es sintético, armado acá con la misma estructura que el real.

Las credenciales del proxy son inventadas; el punto es verificar que nunca salgan en un mensaje.
"""
from __future__ import annotations

import datetime as dt
import io
import unittest
import zipfile
from unittest import mock

import requests

from etl.core import pivot_cache, proxies
from etl.datasets.ventas_combustibles import config, run, source

NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
USER, PASS = "usuarioprueba", "clavesecreta"
PROXY = f"http://{USER}:{PASS}@10.0.0.9:9"

# Productos reales del catálogo (con el sufijo de unidad, como vienen en la fuente).
_POR_SERIE = {v[0]: k for k, v in config.CATALOGO.items()}


def _producto(serie: str) -> str:
    return _POR_SERIE[serie]


def _xlsx(registros, *, anios=(2010, 2024, 2025), meses=(1, 2, 3),
          productos=("gasoil_g2_comun", "nafta_g2_super", "nafta_g1_comun", "nafta_g3_ultra"),
          extra_productos=()) -> bytes:
    """xlsx mínimo con pivot cache. `registros` = [(anio, mes, producto, cantidad)], donde
    anio/mes/producto son VALORES (se traducen a índice `<x>`) y cantidad va literal `<n>`
    (None -> `<m/>`). Se suma un campo `empresa` delante para que los índices no coincidan
    con la posición de los campos que se leen."""
    prods = [_producto(p) for p in productos] + list(extra_productos)
    dom = {
        "empresa": ['<s v="YPF"/>'],
        "anio": [f'<n v="{a}"/>' for a in anios],
        "mes": [f'<n v="{m}"/>' for m in meses],
        "producto": [f'<s v="{p}"/>' for p in prods],
    }
    campos = "".join(
        f'<cacheField name="{n}"><sharedItems count="{len(v)}">{"".join(v)}</sharedItems>'
        f'</cacheField>' for n, v in dom.items())
    campos += '<cacheField name="cantidad"><sharedItems containsNumber="1"/></cacheField>'
    definicion = (f'<?xml version="1.0"?><pivotCacheDefinition {NS}>'
                  f'<cacheFields count="5">{campos}</cacheFields></pivotCacheDefinition>')
    filas = []
    for a, m, p, q in registros:
        nombre = _producto(p) if p in _POR_SERIE else p
        cant = '<m/>' if q is None else f'<n v="{q}"/>'
        filas.append(f'<r><x v="0"/><x v="{anios.index(a)}"/><x v="{meses.index(m)}"/>'
                     f'<x v="{prods.index(nombre)}"/>{cant}</r>')
    recs = (f'<?xml version="1.0"?><pivotCacheRecords {NS} count="{len(filas)}">'
            f'{"".join(filas)}</pivotCacheRecords>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/workbook.xml", f"<workbook {NS}/>")
        z.writestr("xl/pivotCache/pivotCacheDefinition1.xml", definicion)
        z.writestr("xl/pivotCache/pivotCacheRecords1.xml", recs)
    return buf.getvalue()


def _zip(xlsx: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("TD_Ventas_mercado.xlsx", xlsx)
    return buf.getvalue()


# Dos meses completos (4 productos) y un tercero con uno solo con dato y otro en cero: es el
# placeholder del mes en curso (cuenta productos con dato, no suma).
REGISTROS = [
    (2025, 1, "gasoil_g2_comun", 100.0), (2025, 1, "gasoil_g2_comun", 50.5),
    (2025, 1, "nafta_g2_super", 70.0), (2025, 1, "nafta_g1_comun", 1.0),
    (2025, 1, "nafta_g3_ultra", 2.0),
    (2025, 2, "gasoil_g2_comun", 110.0), (2025, 2, "nafta_g2_super", 80.0),
    (2025, 2, "nafta_g2_super", None), (2025, 2, "nafta_g1_comun", 1.5),
    (2025, 2, "nafta_g3_ultra", 2.5),
    (2025, 3, "gasoil_g2_comun", 5000.0), (2025, 3, "nafta_g2_super", 0.0),
] + [(2025, 1, "gasoil_g2_comun", 0.0)] * 120
# Los 120 registros en cero no cambian ninguna suma: llevan el único `<m/>` por debajo del
# MAX_OMITIDOS (1%), como en el zip real, donde no hay ninguno.

PRODUCTOS4 = ("gasoil_g2_comun", "nafta_g2_super", "nafta_g1_comun", "nafta_g3_ultra")


def _mes(anio, mes, total):
    """Los 4 productos del mes, repartiendo `total` m3 en partes iguales."""
    return [(anio, mes, p, total / 4) for p in PRODUCTOS4]


class ParseZip(unittest.TestCase):
    def test_suma_por_mes_y_producto(self):
        meses, desconocidos = source.parse_zip(_zip(_xlsx(REGISTROS)))
        self.assertEqual(meses[dt.date(2025, 1, 1)],
                         {"gasoil_g2_comun": 150.5, "nafta_g2_super": 70.0,
                          "nafta_g1_comun": 1.0, "nafta_g3_ultra": 2.0})
        # `<m/>` en cantidad se ignora, no suma ni rompe.
        self.assertEqual(meses[dt.date(2025, 2, 1)]["nafta_g2_super"], 80.0)
        self.assertEqual(desconocidos, set())

    def test_mes_placeholder_se_descarta(self):
        # 2025-03 trae 1 producto con dato contra 4 de un mes típico: es el placeholder.
        meses, _ = source.parse_zip(_zip(_xlsx(REGISTROS)))
        self.assertNotIn(dt.date(2025, 3, 1), meses)

    def test_el_dominio_de_anio_no_inventa_meses(self):
        # `anios` declara 2010 y 2024 sin registros (como el zip real): no aparecen.
        meses, _ = source.parse_zip(_zip(_xlsx(REGISTROS)))
        self.assertEqual(min(meses), dt.date(2025, 1, 1))

    def test_producto_desconocido_se_guarda_y_se_avisa(self):
        regs = REGISTROS + [(2025, 1, "Nafta Cohete (m3)", 3.0), (2025, 2, "Nafta Cohete (m3)", 4.0)]
        meses, desconocidos = source.parse_zip(
            _zip(_xlsx(regs, extra_productos=["Nafta Cohete (m3)"])))
        self.assertEqual(desconocidos, {"Nafta Cohete (m3)"})
        self.assertEqual(meses[dt.date(2025, 1, 1)]["nafta_cohete"], 3.0)

    def test_acepta_el_xlsx_pelado(self):
        meses, _ = source.parse_zip(_xlsx(REGISTROS))
        self.assertIn(dt.date(2025, 2, 1), meses)

    def test_memoria_plana_la_raiz_queda_vacia(self):
        # Vaciar cada <r> no alcanza: quedan colgados de la raíz (~1,46 M en el zip real). Se
        # intercepta `iterparse` para mirar la raíz al terminar: no tiene que retener ninguno.
        raices = []
        real = pivot_cache.iterparse

        def espia(f, events=None):
            for ev, el in real(f, events=events):
                if not raices:
                    raices.append(el)
                yield ev, el
        with mock.patch.object(pivot_cache, "iterparse", espia):
            meses, _ = source.parse_zip(_zip(_xlsx(REGISTROS)))
        self.assertTrue(raices[0].tag.endswith("pivotCacheRecords"))
        self.assertEqual(len(raices[0]), 0)
        # Y las sumas no cambian (mismas que `test_suma_por_mes_y_producto`).
        self.assertEqual(meses[dt.date(2025, 1, 1)]["gasoil_g2_comun"], 150.5)
        self.assertEqual(sorted(meses), [dt.date(2025, 1, 1), dt.date(2025, 2, 1)])

    def test_cuenta_registros_omitidos(self):
        lectura = source.leer_zip(_zip(_xlsx(REGISTROS)))
        self.assertEqual(lectura.registros, len(REGISTROS))
        self.assertEqual(lectura.omitidos, 1)

    def test_demasiados_omitidos_corta(self):
        regs = REGISTROS[:12] + [(2025, 1, "gasoil_g2_comun", None)] * 5
        with self.assertRaises(source.FormatoInesperado) as cm:
            source.parse_zip(_zip(_xlsx(regs)))
        self.assertIn("sin cantidad o producto", str(cm.exception))

    def test_sin_pivot_cache_corta(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("xl/workbook.xml", f"<workbook {NS}/>")
        with self.assertRaises(source.FormatoInesperado):
            source.parse_zip(_zip(buf.getvalue()))


class VolumenUltimoMes(unittest.TestCase):
    """El último mes del zip con todos los productos pero cargado a medias pasa el filtro de
    placeholder (cuenta productos); el control de volumen lo saca."""

    def _leer(self, registros):
        return source.leer_zip(_zip(_xlsx(registros, anios=(2024, 2025))))

    def test_ultimo_mes_bajo_contra_el_anio_anterior_se_descarta(self):
        regs = _mes(2024, 3, 1000) + _mes(2025, 1, 1000) + _mes(2025, 2, 900) + _mes(2025, 3, 500)
        lectura = self._leer(regs)
        self.assertNotIn(dt.date(2025, 3, 1), lectura.meses)
        self.assertIn(dt.date(2025, 2, 1), lectura.meses)  # solo el último
        c = lectura.control
        self.assertTrue(c.descartado)
        self.assertEqual((c.mes, c.referencia), (dt.date(2025, 3, 1), "2024-03"))
        self.assertAlmostEqual(c.cociente, 0.5)

    def test_caida_moderada_no_se_descarta(self):
        # 85%: por debajo del peor mes real (0,861) pero arriba del umbral.
        regs = _mes(2024, 3, 1000) + _mes(2025, 1, 1000) + _mes(2025, 2, 900) + _mes(2025, 3, 850)
        lectura = self._leer(regs)
        self.assertIn(dt.date(2025, 3, 1), lectura.meses)
        self.assertFalse(lectura.control.descartado)
        self.assertAlmostEqual(lectura.control.cociente, 0.85)

    def test_sin_anio_anterior_usa_la_mediana_de_tres(self):
        regs = (_mes(2025, 1, 1000) + _mes(2025, 2, 900) + _mes(2025, 3, 1100)
                + _mes(2025, 4, 400))
        lectura = source.leer_zip(_zip(_xlsx(regs, anios=(2025,), meses=(1, 2, 3, 4))))
        self.assertNotIn(dt.date(2025, 4, 1), lectura.meses)
        self.assertEqual(lectura.control.referencia, "mediana 2025-01..2025-03")
        self.assertAlmostEqual(lectura.control.cociente, 0.4)

    def test_toneladas_y_crudo_no_cuentan(self):
        # El control suma solo refinados en m3: un fueloil (Ton) enorme no tapa el faltante.
        regs = (_mes(2024, 3, 1000) + _mes(2025, 1, 1000) + _mes(2025, 2, 900)
                + _mes(2025, 3, 500) + [(2025, 3, "fueloil", 10_000.0)])
        lectura = source.leer_zip(_zip(_xlsx(
            regs, anios=(2024, 2025), productos=PRODUCTOS4 + ("fueloil",))))
        self.assertTrue(lectura.control.descartado)

    def test_umbral_conservador(self):
        # Peor cociente interanual real 2021..2026-10: 0,861. El umbral tiene que quedar abajo.
        self.assertLess(source.UMBRAL_VOLUMEN, 0.861)


def _resp_zip():
    r = mock.Mock(status_code=200)
    r.content = _zip(_xlsx(REGISTROS))
    return r


def _falla_proxy(*_a, **_k):
    raise requests.exceptions.ConnectTimeout(f"Max retries exceeded (Caused by ProxyError('{PROXY}'))")


class GetVentas(unittest.TestCase):
    def setUp(self):
        # `sanitize` tiene que conocer las credenciales inventadas del proxy.
        p = mock.patch.object(type(source.RUTAS), "secrets",
                              new_callable=mock.PropertyMock, return_value={USER, PASS})
        p.start()
        self.addCleanup(p.stop)

    def test_superset_ok_no_toca_el_zip(self):
        datos = ({dt.date(2025, 1, 1): {"gasoil_g2_comun": 1.0}}, set())
        with mock.patch.object(source, "get_ventas_superset", return_value=datos), \
                mock.patch.object(source.http, "fetch") as fetch:
            self.assertEqual(source.get_ventas(), datos)
        fetch.assert_not_called()
        self.assertEqual(source.ultima_fuente, source.FUENTE_SUPERSET)
        self.assertIsNone(source.falla_superset)

    def test_superset_falla_cae_al_zip(self):
        with mock.patch.object(source, "get_ventas_superset", side_effect=_falla_proxy), \
                mock.patch.object(source.http, "fetch", return_value=_resp_zip()) as fetch:
            meses, desconocidos = source.get_ventas()
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.args[0], source.ZIP_URL)
        self.assertEqual(source.ultima_fuente, source.FUENTE_ZIP)
        self.assertEqual(meses[dt.date(2025, 1, 1)]["gasoil_g2_comun"], 150.5)
        self.assertNotIn(dt.date(2025, 3, 1), meses)
        self.assertIn("ConnectTimeout", source.falla_superset)
        self.assertNotIn(PASS, source.falla_superset)
        self.assertNotIn(USER, source.falla_superset)

    def test_superset_con_formato_roto_tambien_cae_al_zip(self):
        roto = mock.Mock(text="no,es,el,csv\n1,2,3,4\n")
        with mock.patch.object(source, "_post_con_reintentos", return_value=roto), \
                mock.patch.object(source.http, "fetch", return_value=_resp_zip()):
            source.get_ventas()
        self.assertEqual(source.ultima_fuente, source.FUENTE_ZIP)
        self.assertIn("FormatoInesperado", source.falla_superset)

    def test_superset_colgado_agota_su_presupuesto_corto_y_cae_al_zip(self):
        # Superset (directo y proxies) acepta y se cuelga: cada intento quema su timeout. Con
        # el presupuesto corto el zip arranca en ~3 min de reloj (falso), no en ~45.
        reloj = {"t": 1000.0}

        def colgado(method, url, timeout, proxies=None, **kw):
            reloj["t"] += timeout[0] + timeout[1]
            raise requests.exceptions.ReadTimeout(f"Read timed out ('{PROXY}')")
        session = mock.Mock()
        session.request.side_effect = colgado
        lista = proxies.ProxyList([PROXY.replace("10.0.0.9", f"10.0.0.{i}") for i in range(9)],
                                  {USER, PASS})
        rutas = proxies.Rutas("ventas_combustibles", lambda: lista, session=session,
                              presupuesto=source.PRESUPUESTO_SUPERSET, log=lambda m: None)
        inicio_zip = []

        def fetch_zip(*a, **kw):
            inicio_zip.append(reloj["t"])
            return _resp_zip()
        with mock.patch.object(source, "RUTAS", rutas), \
                mock.patch.object(proxies.time, "monotonic", lambda: reloj["t"]), \
                mock.patch.object(proxies.time, "sleep",
                                  lambda s: reloj.__setitem__("t", reloj["t"] + s)), \
                mock.patch.object(source.http, "fetch", side_effect=fetch_zip) as fz:
            source.get_ventas()
        self.assertEqual(source.ultima_fuente, source.FUENTE_ZIP)
        self.assertIn("PresupuestoAgotado", source.falla_superset)
        self.assertNotIn(PASS, source.falla_superset)
        # Desborde máximo: una conexión (12 s) + una lectura (TIMEOUT).
        self.assertLessEqual(inicio_zip[0] - 1000.0,
                             source.PRESUPUESTO_SUPERSET + 12 + source.TIMEOUT)
        # Y el zip también va con presupuesto propio.
        self.assertEqual(fz.call_args.kwargs["presupuesto"], source.PRESUPUESTO_ZIP)
        self.assertIsNotNone(source.lectura_zip)

    def test_fallan_las_dos(self):
        zip_caido = requests.exceptions.HTTPError("404 Client Error: Not Found")
        with mock.patch.object(source, "get_ventas_superset", side_effect=_falla_proxy), \
                mock.patch.object(source.http, "fetch", side_effect=zip_caido):
            with self.assertRaises(source.FuentesAgotadas) as cm:
                source.get_ventas()
        msg = str(cm.exception)
        self.assertIn("Superset: ConnectTimeout", msg)
        self.assertIn("zip: HTTPError: 404", msg)
        self.assertNotIn(PASS, msg)
        self.assertNotIn(USER, msg)
        self.assertIsNone(source.ultima_fuente)


class RecorteMotivo(unittest.TestCase):
    def test_motivo_largo_se_recorta(self):
        largo = "x" * 1000
        self.assertEqual(len(run._recortar(largo)), run.MAX_MOTIVO)
        self.assertEqual(run._recortar("corto"), "corto")


if __name__ == "__main__":
    unittest.main()
