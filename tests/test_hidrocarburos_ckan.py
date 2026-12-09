"""Tests offline de la fuente CKAN de `hidrocarburos`: resolución de recursos con package_show,
parseo del CSV (unidades, convencional derivado, validaciones) y el cableado de `run.py`. Sin red
ni base: RUTAS, la conexión y `insert_if_changed` son mocks.
"""
from __future__ import annotations

import datetime as dt
import unittest
from unittest import mock

from etl.core import report
from etl.datasets.hidrocarburos import run, source

URL_PET = ("https://datos.energia.gob.ar/dataset/x/resource/a/download/"
           "serie_historica_de_produccion_de_petroleo_por_cuenca_y_sub_tipo_de_recurso_capitulo_iv_168.csv")
URL_GAS = ("https://datos.energia.gob.ar/dataset/x/resource/b/download/"
           "serie_historica_de_produccion_de_gas_natural_por_cuenca_y_sub_tipo_de_recurso_capitulo_iv_226.csv")

# Nombres tal como vienen en el package_show real (con tildes y mayúsculas).
R_PET = {"name": "Serie histórica de producción de petróleo por cuenca y sub tipo de recurso "
                 "(Capítulo IV)", "url": URL_PET}
R_GAS = {"name": "Serie histórica de producción de Gas Natural por cuenca y sub tipo de recurso "
                 "(Capítulo IV)", "url": URL_GAS}
R_OTRO = {"name": "Producción de Pozos de Gas y Petróleo - 2026\n",
          "url": "https://datos.energia.gob.ar/x/produccion_2026_184.csv"}

ENC_PET = ("indice_tiempo,cuenca_austral,cuenca_gsj,cuenca_neuquina,cuenca_noroeste,cuenca_cuyana,"
           "total,total_diario,shale,tight,part_no_conv,kbbl_diario")
ENC_GAS = ("indice_tiempo,produccion_gas_natural_cuenca_austral,produccion_gas_natural_cuenca_gsj,"
           "produccion_gas_natural_cuenca_neuquina,produccion_gas_natural_cuenca_noroeste,"
           "produccion_gas_natural_cuenca_cuyana,produccion_gas_natural_total,"
           "produccion_gas_natural_total_diario,produccion_shale_gas,produccion_tight_gas,"
           "participacion_no_convencional")


def _fila(mes, cuencas, total, shale, tight, extras=("1", "2", "3")):
    return ",".join([mes, *map(str, cuencas), str(total), extras[0], str(shale), str(tight),
                     *extras[1:]])


# Petróleo con BOM, como el archivo real. Cuencas suman el total.
CSV_PET = "﻿" + "\n".join([
    ENC_PET,
    _fila("2008-12", (100, 1000, 1500, 50, 350), 3000, 10, 20),
    _fila("2009-01", (100, 1000, 1600, 50, 250), 3000, 1200, 30),
    _fila("2026-10", (44215.8895, 830284.6814, 3877431.5342, 11757.3478, 65426.833),
          4829116.2859, 3499754.9123, 15230.8097),
]) + "\n"

CSV_GAS = "\n".join([
    ENC_GAS,
    ",".join(["2009-01", "1000", "500", "2000", "400", "100", "4000", "130", "16", "300", "7.9"]),
]) + "\n"


class ResolverRecursos(unittest.TestCase):
    def test_un_recurso_por_serie(self):
        urls = source.resolver_recursos({"resources": [R_OTRO, R_GAS, R_PET]})
        self.assertEqual(urls, {"petroleo": URL_PET, "gas": URL_GAS})

    def test_nombre_con_saltos_y_espacios_raros(self):
        pet = dict(R_PET, name="  Serie  histórica de producción de PETRÓLEO por cuenca y\n"
                               "subtipo de recurso")
        urls = source.resolver_recursos({"resources": [pet, R_GAS]})
        self.assertEqual(urls["petroleo"], URL_PET)

    def test_cero_matches_corta(self):
        with self.assertRaises(source.RecursoAmbiguo) as cm:
            source.resolver_recursos({"resources": [R_OTRO, R_GAS]})
        self.assertIn("petroleo", str(cm.exception))
        self.assertIn("hay 0", str(cm.exception))

    def test_dos_matches_corta(self):
        dup = dict(R_GAS, url=URL_GAS.replace("_226", "_227"))
        with self.assertRaises(source.RecursoAmbiguo) as cm:
            source.resolver_recursos({"resources": [R_PET, R_GAS, dup]})
        self.assertIn("gas", str(cm.exception))
        self.assertIn("hay 2", str(cm.exception))

    def test_recurso_que_no_es_csv_corta(self):
        zipeado = dict(R_PET, url=URL_PET.replace(".csv", ".zip"))
        with self.assertRaises(source.RecursoAmbiguo):
            source.resolver_recursos({"resources": [zipeado, R_GAS]})

    def test_get_recursos_va_por_rutas(self):
        rutas = mock.Mock()
        rutas.fetch.return_value.json.return_value = {
            "success": True, "result": {"resources": [R_PET, R_GAS]}}
        with mock.patch.object(source, "RUTAS", rutas):
            urls = source.get_recursos()
        rutas.fetch.assert_called_once_with("GET", source.PACKAGE_SHOW, headers=source.HEADERS,
                                            timeout=source.TIMEOUT)
        self.assertEqual(urls["gas"], URL_GAS)

    def test_package_show_sin_exito_corta(self):
        rutas = mock.Mock()
        rutas.fetch.return_value.json.return_value = {"success": False, "error": {}}
        with mock.patch.object(source, "RUTAS", rutas):
            with self.assertRaises(source.RecursoAmbiguo):
                source.get_recursos()


class ParseCsv(unittest.TestCase):
    def test_unidades_y_convencional_derivado(self):
        datos = source.parse_csv("petroleo", CSV_PET)
        oct26 = datos[dt.date(2026, 10, 1)]
        self.assertAlmostEqual(oct26["total"], 4829.1162859)
        self.assertAlmostEqual(oct26["shale"], 3499.7549123)
        self.assertAlmostEqual(oct26["tight"], 15.2308097)
        self.assertAlmostEqual(oct26["convencional"],
                               (4829116.2859 - 3499754.9123 - 15230.8097) / 1000)
        self.assertAlmostEqual(oct26["convencional"] + oct26["shale"] + oct26["tight"],
                               oct26["total"])

    def test_gas_con_sus_columnas(self):
        ene09 = source.parse_csv("gas", CSV_GAS)[dt.date(2009, 1, 1)]
        self.assertEqual(ene09, {"total": 4.0, "shale": 0.016, "tight": 0.3,
                                 "convencional": 3.684})

    def test_parse_lee_todo_el_archivo(self):
        # El recorte a INICIO es de get_serie, no del parser.
        self.assertIn(dt.date(2008, 12, 1), source.parse_csv("petroleo", CSV_PET))

    def test_columna_nueva_corta(self):
        texto = CSV_GAS.replace("participacion_no_convencional",
                                "participacion_no_convencional,produccion_gas_natural_cuenca_x")
        with self.assertRaises(source.FormatoInesperado) as cm:
            source.parse_csv("gas", texto)
        self.assertIn("produccion_gas_natural_cuenca_x", str(cm.exception))

    def test_columna_faltante_corta(self):
        texto = CSV_PET.replace(",tight,", ",tight_oil,")
        with self.assertRaises(source.FormatoInesperado) as cm:
            source.parse_csv("petroleo", texto)
        self.assertIn("tight", str(cm.exception))

    def test_csv_de_la_otra_serie_corta(self):
        with self.assertRaises(source.FormatoInesperado):
            source.parse_csv("petroleo", CSV_GAS)

    def test_cuencas_que_no_suman_el_total_corta(self):
        texto = "\n".join([ENC_PET, _fila("2009-01", (100, 1000, 1600, 50, 250), 3100, 1, 1)])
        with self.assertRaises(source.FormatoInesperado) as cm:
            source.parse_csv("petroleo", texto)
        self.assertIn("suma de cuencas", str(cm.exception))

    def test_no_convencional_mayor_al_total_corta(self):
        texto = "\n".join([ENC_PET, _fila("2009-01", (100, 1000, 1600, 50, 250), 3000, 2900, 200)])
        with self.assertRaises(source.FormatoInesperado):
            source.parse_csv("petroleo", texto)

    def test_tight_vacio_deja_solo_el_total(self):
        texto = "\n".join([ENC_PET, _fila("2009-01", (100, 1000, 1600, 50, 250), 3000, 10, "")])
        self.assertEqual(source.parse_csv("petroleo", texto)[dt.date(2009, 1, 1)],
                         {"total": 3.0})

    def test_mes_repetido_corta(self):
        fila = _fila("2009-01", (100, 1000, 1600, 50, 250), 3000, 10, 20)
        with self.assertRaises(source.FormatoInesperado):
            source.parse_csv("petroleo", "\n".join([ENC_PET, fila, fila]))

    def test_valor_no_numerico_corta(self):
        texto = "\n".join([ENC_PET, _fila("2009-01", (100, 1000, 1600, 50, 250), "s/d", 10, 20)])
        with self.assertRaises(source.FormatoInesperado):
            source.parse_csv("petroleo", texto)

    def test_sin_filas_corta(self):
        with self.assertRaises(source.FormatoInesperado):
            source.parse_csv("petroleo", ENC_PET + "\n")

    def test_get_serie_recorta_a_inicio(self):
        rutas = mock.Mock()
        rutas.fetch.return_value = mock.Mock(text=CSV_PET)
        with mock.patch.object(source, "RUTAS", rutas):
            datos = source.get_serie("petroleo", URL_PET)
        rutas.fetch.assert_called_once_with("GET", URL_PET, headers=source.HEADERS,
                                            timeout=source.TIMEOUT)
        self.assertEqual(sorted(datos), [dt.date(2009, 1, 1), dt.date(2026, 10, 1)])
        self.assertEqual(source.INICIO, dt.date(2009, 1, 1))


class RunWiring(unittest.TestCase):
    def setUp(self):
        report.reset_failures()
        self.addCleanup(report.reset_failures)
        self.inserts = []

        def insert(conn, **kw):
            self.inserts.append(kw)
            return "nuevo"
        for target, kw in [
            (run.db, dict(attribute="get_conn", return_value=mock.Mock())),
            (run.db, dict(attribute="insert_if_changed", side_effect=insert)),
            (run.window, dict(attribute="target_months",
                              return_value=[dt.date(2026, 9, 1), dt.date(2026, 10, 1)])),
            (run.seasonal, dict(attribute="run_desest")),
            (run.desest_params, dict(attribute="build_jobs", return_value=[])),
        ]:
            attr = kw.pop("attribute")
            p = mock.patch.object(target, attr, **kw)
            p.start()
            self.addCleanup(p.stop)

    def _datos(self, total):
        return {dt.date(2026, 10, 1): {"total": total, "convencional": total - 3,
                                       "shale": 2.0, "tight": 1.0}}

    def test_fuente_es_la_url_del_recurso(self):
        urls = {"petroleo": URL_PET, "gas": URL_GAS}
        with mock.patch.object(source, "get_recursos", return_value=urls), \
                mock.patch.object(source, "get_serie",
                                  side_effect=lambda s, u: self._datos(10.0)) as gs:
            run.main(["--no-desest"])
        self.assertEqual([c.args for c in gs.call_args_list],
                         [("petroleo", URL_PET), ("gas", URL_GAS)])
        # 2 series x 1 mes publicado x (total + 3 tipos); 2026-09 no está en la fuente.
        self.assertEqual(len(self.inserts), 8)
        self.assertEqual({(i["key_vals"][0], i["fuente"]) for i in self.inserts if
                          i["key_vals"][0] in ("petroleo", "gas")},
                         {("petroleo", URL_PET), ("gas", URL_GAS)})
        self.assertTrue(all(i["estado"] == "provisorio" for i in self.inserts))
        self.assertEqual(report.failures(), [])

    def test_package_show_caido_es_falla_y_no_baja_series(self):
        with mock.patch.object(source, "get_recursos",
                               side_effect=source.RecursoAmbiguo("gas: hay 2")), \
                mock.patch.object(source, "get_serie") as gs:
            run.main(["--no-desest"])
        gs.assert_not_called()
        self.assertEqual(self.inserts, [])
        self.assertTrue(any("package_show" in f for f in report.failures()))

    def test_formato_roto_en_una_serie_no_frena_la_otra(self):
        def get_serie(serie, url):
            if serie == "petroleo":
                raise source.FormatoInesperado("columna nueva")
            return self._datos(20.0)
        with mock.patch.object(source, "get_recursos",
                               return_value={"petroleo": URL_PET, "gas": URL_GAS}), \
                mock.patch.object(source, "get_serie", side_effect=get_serie):
            run.main(["--no-desest"])
        self.assertEqual({i["key_vals"][0] for i in self.inserts},
                         {"gas", "gas_convencional", "gas_shale", "gas_tight"})
        self.assertTrue(any("petroleo" in f for f in report.failures()))

    def test_serie_sin_meses_desde_inicio_es_falla(self):
        with mock.patch.object(source, "get_recursos",
                               return_value={"petroleo": URL_PET, "gas": URL_GAS}), \
                mock.patch.object(source, "get_serie", return_value={}):
            run.main(["--no-desest"])
        self.assertEqual(self.inserts, [])
        self.assertEqual(len(report.failures()), 2)

    def test_all_arranca_en_inicio(self):
        with mock.patch.object(source, "get_recursos",
                               return_value={"petroleo": URL_PET, "gas": URL_GAS}), \
                mock.patch.object(source, "get_serie", return_value=self._datos(1.0)), \
                mock.patch.object(run.window, "month_range",
                                  return_value=[dt.date(2026, 10, 1)]) as mr:
            run.main(["--all", "--no-desest"])
        self.assertEqual(mr.call_args.args[0], dt.date(2009, 1, 1))


if __name__ == "__main__":
    unittest.main()
