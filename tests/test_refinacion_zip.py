"""Tests offline del respaldo zip de `refinacion` (pivot cache de argentina.gob.ar) y de la caída
Superset -> zip en `get_insumos`. Sin red ni base: Superset, `http.fetch` y la base son mocks y
el xlsx es sintético, con la misma estructura que el real (DOS caches: subproductos e insumos).

Las credenciales del proxy son inventadas; el punto es verificar que nunca salgan en un mensaje.
"""
from __future__ import annotations

import datetime as dt
import io
import unittest
import zipfile
from unittest import mock

import requests

from etl.core import pivot_cache, report
from etl.datasets.refinacion import config, run, source

NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
USER, PASS = "usuarioprueba", "clavesecreta"
PROXY = f"http://{USER}:{PASS}@10.0.0.9:9"

# Conceptos reales tal como los escribe la fuente (con el espacio doble de Santa Cruz).
NEUQUEN = "Cuenca Neuquina - Neuquen (Medanito)"
SCRUZ = "Cuenca Austral - Santa Cruz - On  Shore"
BIODIESEL = "Biodiesel"
GASOIL = "Cortes de gas oil"
CONCEPTOS = (NEUQUEN, SCRUZ, BIODIESEL, GASOIL)


def _cache(campos: dict[str, list[str]], numericos: list[str]) -> str:
    xml = "".join(
        f'<cacheField name="{n}"><sharedItems count="{len(v)}">{"".join(v)}</sharedItems>'
        f'</cacheField>' for n, v in campos.items())
    xml += "".join(f'<cacheField name="{n}"><sharedItems containsNumber="1"/></cacheField>'
                   for n in numericos)
    return (f'<?xml version="1.0"?><pivotCacheDefinition {NS}>'
            f'<cacheFields>{xml}</cacheFields></pivotCacheDefinition>')


def _xlsx(registros, *, anios=(2024, 2025), meses=(1, 2, 3), conceptos=CONCEPTOS,
          rectificado=("0",), con_subproductos=True, insumos_extra=False) -> bytes:
    """xlsx con el cache de insumos (2) y, delante, uno de subproductos (1) que comparte anio,
    mes, empresa, refineria, concepto y cantidadm3. `registros` = [(anio, mes, refineria,
    concepto, m3[, rect])]; m3 None -> `<m/>`."""
    s = lambda vs: [f'<s v="{v}"/>' for v in vs]  # noqa: E731
    n = lambda vs: [f'<n v="{v}"/>' for v in vs]  # noqa: E731
    refinerias = ("La Plata", "Lujan", "Campana")
    insumos = _cache({"anio": n(anios), "mes": n(meses), "empresa": s(["YPF"]),
                      "refineria": s(refinerias), "concepto": s(conceptos)},
                     ["cantidadm3", "cantidadtoneladas"])
    # observaciones y rectificado van como campos con dominio, como en el real.
    insumos = insumos.replace(
        "</cacheFields>",
        '<cacheField name="observaciones"><sharedItems><m/><s v="Planta sin producción."/>'
        '</sharedItems></cacheField><cacheField name="rectificado"><sharedItems>'
        + "".join(s(rectificado)) + "</sharedItems></cacheField></cacheFields>")
    filas = []
    for reg in registros:
        a, m, r, c, q = reg[:5]
        rect = reg[5] if len(reg) > 5 else 0
        cant = "<m/>" if q is None else f'<n v="{q}"/>'
        filas.append(f'<r><x v="{anios.index(a)}"/><x v="{meses.index(m)}"/><x v="0"/>'
                     f'<x v="{refinerias.index(r)}"/><x v="{conceptos.index(c)}"/>{cant}'
                     f'<n v="1"/><x v="0"/><x v="{rect}"/></r>')
    recs = (f'<?xml version="1.0"?><pivotCacheRecords {NS} count="{len(filas)}">'
            f'{"".join(filas)}</pivotCacheRecords>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/workbook.xml", f"<workbook {NS}/>")
        k = 1
        if con_subproductos:
            # Subproductos: mismos campos de agrupación y cantidadm3, otro contenido. Si el
            # parser lo eligiera, las sumas darían 999 por registro.
            sub = _cache({"anio": n(anios), "mes": n(meses), "empresa": s(["YPF"]),
                          "refineria": s(refinerias), "concepto": s(conceptos)},
                         ["cantidadm3", "cantidadtns"])
            z.writestr("xl/pivotCache/pivotCacheDefinition1.xml", sub)
            z.writestr("xl/pivotCache/pivotCacheRecords1.xml",
                       f'<pivotCacheRecords {NS}><r><x v="0"/><x v="0"/><x v="0"/><x v="0"/>'
                       f'<x v="0"/><n v="999"/><n v="1"/></r></pivotCacheRecords>')
            k = 2
        z.writestr(f"xl/pivotCache/pivotCacheDefinition{k}.xml", insumos)
        z.writestr(f"xl/pivotCache/pivotCacheRecords{k}.xml", recs)
        if insumos_extra:
            z.writestr(f"xl/pivotCache/pivotCacheDefinition{k + 1}.xml", insumos)
            z.writestr(f"xl/pivotCache/pivotCacheRecords{k + 1}.xml", recs)
    return buf.getvalue()


def _zip(xlsx: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("TD_cargas_y_subproductos_obtenidos.xlsx", xlsx)
    return buf.getvalue()


def _mes(anio, mes, crudo, otros=10.0):
    """Mes completo: el crudo repartido entre dos refinerías y dos cuencas, más dos insumos."""
    return [(anio, mes, "La Plata", NEUQUEN, crudo / 2), (anio, mes, "Lujan", NEUQUEN, crudo / 4),
            (anio, mes, "Campana", SCRUZ, crudo / 4), (anio, mes, "La Plata", BIODIESEL, otros),
            (anio, mes, "La Plata", GASOIL, otros)]


# 2025-01 y 2025-02 completos; 2025-03 con un solo concepto con dato: placeholder.
REGISTROS = (_mes(2025, 1, 1000) + _mes(2025, 2, 900)
             + [(2025, 3, "La Plata", NEUQUEN, 50.0), (2025, 3, "Lujan", BIODIESEL, 0.0)])


class LeerZip(unittest.TestCase):
    def test_suma_por_mes_y_concepto_desde_el_cache_de_insumos(self):
        lectura = source.leer_zip(_zip(_xlsx(REGISTROS)))
        self.assertEqual(lectura.meses[dt.date(2025, 1, 1)],
                         {"crudo_neuquina_neuquen": 750.0, "crudo_austral_scruz_on": 250.0,
                          "biodiesel": 10.0, "cortes_gasoil": 10.0})
        self.assertEqual(lectura.desconocidos, set())
        self.assertEqual((lectura.registros, lectura.omitidos, lectura.rectificados),
                         (len(REGISTROS), 0, 0))

    def test_mes_placeholder_se_descarta(self):
        lectura = source.leer_zip(_zip(_xlsx(REGISTROS)))
        self.assertNotIn(dt.date(2025, 3, 1), lectura.meses)

    def test_acepta_el_xlsx_pelado(self):
        self.assertIn(dt.date(2025, 2, 1), source.leer_zip(_xlsx(REGISTROS)).meses)

    def test_clave_repetida_corta_por_doble_conteo(self):
        regs = REGISTROS + [(2025, 1, "La Plata", NEUQUEN, 1.0, 1)]
        with self.assertRaises(source.FormatoInesperado) as cm:
            source.leer_zip(_zip(_xlsx(regs, rectificado=("0", "1"))))
        self.assertIn("doble conteo", str(cm.exception))

    def test_rectificado_sin_repetir_suma_y_se_cuenta(self):
        regs = REGISTROS + [(2025, 1, "Campana", BIODIESEL, 5.0, 1)]
        lectura = source.leer_zip(_zip(_xlsx(regs, rectificado=("0", "1"))))
        self.assertEqual(lectura.rectificados, 1)
        self.assertEqual(lectura.meses[dt.date(2025, 1, 1)]["biodiesel"], 15.0)

    def test_concepto_desconocido_se_guarda_y_se_avisa(self):
        nuevo = "Crudo de Marte"
        regs = REGISTROS + [(2025, 1, "Lujan", nuevo, 3.0)]
        lectura = source.leer_zip(_zip(_xlsx(regs, conceptos=CONCEPTOS + (nuevo,))))
        self.assertEqual(lectura.desconocidos, {nuevo})
        self.assertEqual(lectura.meses[dt.date(2025, 1, 1)]["crudo_de_marte"], 3.0)

    def test_demasiados_omitidos_corta(self):
        regs = _mes(2025, 1, 1000) + [(2025, 2, "Campana", NEUQUEN, None)]
        with self.assertRaises(source.FormatoInesperado) as cm:
            source.leer_zip(_zip(_xlsx(regs)))
        self.assertIn("sin cantidad o concepto", str(cm.exception))

    def test_sin_cache_de_insumos_corta(self):
        # Sólo el de subproductos (no tiene `rectificado`): no se lo toma por el de insumos.
        buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(_xlsx(REGISTROS))) as src, \
                zipfile.ZipFile(buf, "w") as dst:
            for name in src.namelist():
                if not name.endswith("2.xml"):
                    dst.writestr(name, src.read(name))
        with self.assertRaises(source.FormatoInesperado):
            source.leer_zip(buf.getvalue())

    def test_dos_caches_de_insumos_corta(self):
        with self.assertRaises(source.FormatoInesperado) as cm:
            source.leer_zip(_zip(_xlsx(REGISTROS, insumos_extra=True)))
        self.assertIn("hay 2", str(cm.exception))

    def test_memoria_plana_la_raiz_queda_vacia(self):
        raices = []
        real = pivot_cache.iterparse

        def espia(f, events=None):
            for ev, el in real(f, events=events):
                if not raices:
                    raices.append(el)
                yield ev, el
        with mock.patch.object(pivot_cache, "iterparse", espia):
            source.leer_zip(_zip(_xlsx(REGISTROS)))
        self.assertTrue(raices[0].tag.endswith("pivotCacheRecords"))
        self.assertEqual(len(raices[0]), 0)


class VolumenUltimoMes(unittest.TestCase):
    def _leer(self, registros, **kw):
        return source.leer_zip(_zip(_xlsx(registros, **kw)))

    def test_crudo_bajo_contra_el_anio_anterior_se_descarta(self):
        regs = _mes(2024, 3, 1000) + _mes(2025, 1, 1000) + _mes(2025, 2, 900) + _mes(2025, 3, 500)
        lectura = self._leer(regs)
        self.assertNotIn(dt.date(2025, 3, 1), lectura.meses)
        c = lectura.control
        self.assertTrue(c.descartado)
        self.assertEqual(c.referencia, "2024-03")
        self.assertAlmostEqual(c.cociente, 0.5)

    def test_otros_insumos_no_tapan_el_faltante_de_crudo(self):
        regs = (_mes(2024, 3, 1000) + _mes(2025, 1, 1000) + _mes(2025, 2, 900)
                + _mes(2025, 3, 500, otros=10_000))
        self.assertTrue(self._leer(regs).control.descartado)

    def test_caida_moderada_no_se_descarta(self):
        regs = _mes(2024, 3, 1000) + _mes(2025, 1, 1000) + _mes(2025, 2, 900) + _mes(2025, 3, 850)
        lectura = self._leer(regs)
        self.assertIn(dt.date(2025, 3, 1), lectura.meses)
        self.assertFalse(lectura.control.descartado)

    def test_sin_anio_anterior_usa_la_mediana_de_tres(self):
        regs = (_mes(2025, 1, 1000) + _mes(2025, 2, 900) + _mes(2025, 3, 1100)
                + _mes(2025, 4, 400))
        lectura = self._leer(regs, anios=(2025,), meses=(1, 2, 3, 4))
        self.assertNotIn(dt.date(2025, 4, 1), lectura.meses)
        self.assertEqual(lectura.control.referencia, "mediana 2025-01..2025-03")

    def test_umbral_conservador(self):
        # Peor cociente interanual real del crudo (2021..2026-10): 0,897. Mediana de 3: 0,80.
        self.assertLess(source.UMBRAL_VOLUMEN, 0.80)


def _resp_zip():
    r = mock.Mock(status_code=200)
    r.content = _zip(_xlsx(REGISTROS))
    return r


def _falla_proxy(*_a, **_k):
    raise requests.exceptions.ConnectTimeout(f"Max retries exceeded (Caused by ProxyError('{PROXY}'))")


class GetInsumos(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(type(source.RUTAS), "secrets",
                              new_callable=mock.PropertyMock, return_value={USER, PASS})
        p.start()
        self.addCleanup(p.stop)

    def test_superset_ok_no_toca_el_zip(self):
        datos = ({dt.date(2025, 1, 1): {"biodiesel": 1.0}}, set())
        with mock.patch.object(source, "get_insumos_superset", return_value=datos), \
                mock.patch.object(source.http, "fetch") as fetch:
            self.assertEqual(source.get_insumos(), datos)
        fetch.assert_not_called()
        self.assertEqual(source.ultima_fuente, source.FUENTE_SUPERSET)
        self.assertIsNone(source.falla_superset)
        self.assertIsNone(source.lectura_zip)

    def test_superset_falla_cae_al_zip(self):
        with mock.patch.object(source, "get_insumos_superset", side_effect=_falla_proxy), \
                mock.patch.object(source.http, "fetch", return_value=_resp_zip()) as fetch:
            meses, _ = source.get_insumos()
        self.assertEqual(fetch.call_args.args[0], source.ZIP_URL)
        self.assertEqual(fetch.call_args.kwargs["presupuesto"], source.PRESUPUESTO_ZIP)
        self.assertEqual(source.ultima_fuente, source.FUENTE_ZIP)
        self.assertEqual(meses[dt.date(2025, 1, 1)]["crudo_neuquina_neuquen"], 750.0)
        self.assertIn("ConnectTimeout", source.falla_superset)
        self.assertNotIn(PASS, source.falla_superset)
        self.assertNotIn(USER, source.falla_superset)
        self.assertIsNotNone(source.lectura_zip)

    def test_superset_con_formato_roto_tambien_cae_al_zip(self):
        roto = mock.Mock(text="no,es,el,csv\n1,2,3,4\n")
        with mock.patch.object(source, "_post_con_reintentos", return_value=roto), \
                mock.patch.object(source.http, "fetch", return_value=_resp_zip()):
            source.get_insumos()
        self.assertEqual(source.ultima_fuente, source.FUENTE_ZIP)
        self.assertIn("FormatoInesperado", source.falla_superset)

    def test_fallan_las_dos(self):
        zip_caido = requests.exceptions.HTTPError("404 Client Error: Not Found")
        with mock.patch.object(source, "get_insumos_superset", side_effect=_falla_proxy), \
                mock.patch.object(source.http, "fetch", side_effect=zip_caido):
            with self.assertRaises(source.FuentesAgotadas) as cm:
                source.get_insumos()
        msg = str(cm.exception)
        self.assertIn("Superset: ConnectTimeout", msg)
        self.assertIn("zip: HTTPError: 404", msg)
        self.assertNotIn(PASS, msg)
        self.assertNotIn(USER, msg)
        self.assertIsNone(source.ultima_fuente)


class RunWiring(unittest.TestCase):
    def setUp(self):
        report.reset_failures()
        self.addCleanup(report.reset_failures)
        self.inserts = []

        def insert(conn, **kw):
            self.inserts.append(kw)
            return "nuevo"
        for target, attr, kw in [
            (run.db, "get_conn", dict(return_value=mock.Mock())),
            (run.db, "insert_if_changed", dict(side_effect=insert)),
            (run.window, "target_months",
             dict(return_value=[dt.date(2025, 1, 1), dt.date(2025, 2, 1), dt.date(2025, 3, 1)])),
            (type(source.RUTAS), "secrets",
             dict(new_callable=mock.PropertyMock, return_value={USER, PASS})),
        ]:
            p = mock.patch.object(target, attr, **kw)
            p.start()
            self.addCleanup(p.stop)

    def test_zip_es_la_fuente_de_las_filas_y_no_es_falla(self):
        with mock.patch.object(source, "get_insumos_superset", side_effect=_falla_proxy), \
                mock.patch.object(source.http, "fetch", return_value=_resp_zip()):
            run.main([])
        self.assertEqual({i["fuente"] for i in self.inserts}, {source.ZIP_URL})
        self.assertEqual({i["key_vals"][1] for i in self.inserts},
                         {dt.date(2025, 1, 1), dt.date(2025, 2, 1)})
        self.assertTrue(all(i["estado"] == "definitivo" for i in self.inserts))
        self.assertEqual(report.failures(), [])

    def test_superset_sirve_y_la_fuente_es_el_post(self):
        datos = ({dt.date(2025, 1, 1): {"crudo_neuquina_neuquen": 5.0, "biodiesel": 1.0}}, set())
        with mock.patch.object(source, "get_insumos_superset", return_value=datos):
            run.main([])
        self.assertEqual({i["fuente"] for i in self.inserts}, {source.API_DATA})

    def test_fallan_las_dos_es_falla(self):
        with mock.patch.object(source, "get_insumos_superset", side_effect=_falla_proxy), \
                mock.patch.object(source.http, "fetch",
                                  side_effect=requests.exceptions.ConnectionError("caido")):
            run.main([])
        self.assertEqual(self.inserts, [])
        fallas = report.failures()
        self.assertTrue(any("fallaron las dos fuentes" in f for f in fallas))
        self.assertFalse(any(PASS in f for f in fallas))

    def test_motivo_largo_se_recorta(self):
        self.assertEqual(len(run._recortar("x" * 1000)), run.MAX_MOTIVO)

    def test_catalogo_cubre_los_conceptos_del_test(self):
        for c in CONCEPTOS:
            self.assertIn(source._norm(c), config.CATALOGO)


if __name__ == "__main__":
    unittest.main()
