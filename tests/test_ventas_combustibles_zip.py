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

from etl.datasets.ventas_combustibles import config, source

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
]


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

    def test_sin_pivot_cache_corta(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("xl/workbook.xml", f"<workbook {NS}/>")
        with self.assertRaises(source.FormatoInesperado):
            source.parse_zip(_zip(buf.getvalue()))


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


if __name__ == "__main__":
    unittest.main()
