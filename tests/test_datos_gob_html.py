"""Página del Consejo del Salario (source_html), primaria de `smvm` desde el 2026-12-10, y el
complemento de la API para los meses que la página no muestra. Sin red y sin base.

El fixture es un recorte real de la página (2026-12-10): sección del SMVM con la Res. 4/2026.
"""
from __future__ import annotations

import datetime as dt
import pathlib
import unittest
from unittest import mock

import requests

from etl.core import report
from etl.datasets.datos_gob import config, run, source_html

D = dt.date
FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "consejodelsalario_smvm.html"
HTML = FIXTURE.read_text(encoding="utf-8")
CUADRO = config.SERIES_HTML["smvm"]
URL = CUADRO["url"]
API = run.source.url_serie(config.SERIES_META["smvm"][0])


def _parse(html: str):
    return source_html.parse_pagina(html.encode("utf-8"), CUADRO)


class ParsePaginaTest(unittest.TestCase):
    def test_pagina_real(self):
        filas, resolucion = _parse(HTML)
        self.assertEqual(filas, [(D(2026, 9, 1), 383800.0), (D(2026, 10, 1), 391200.0),
                                 (D(2026, 11, 1), 398800.0), (D(2026, 12, 1), 406400.0)])
        self.assertEqual(resolucion, "Resolución 4/2026 (https://www.boletinoficial.gob.ar/"
                                     "detalleAviso/primera/346775/20260902)")

    def test_get_cuadro_devuelve_la_serie_y_la_resolucion(self):
        resp = mock.Mock(content=HTML.encode("utf-8"))
        with mock.patch.object(source_html.http, "fetch", return_value=resp) as fetch:
            por_serie, descartes, resolucion = source_html.get_cuadro(CUADRO)
        fetch.assert_called_once_with(URL)
        self.assertEqual(len(por_serie["smvm"]), 4)
        self.assertEqual(descartes, [])
        self.assertTrue(resolucion.startswith("Resolución 4/2026"))

    def _falla(self, html: str, texto: str):
        with self.assertRaisesRegex(ValueError, texto):
            _parse(html)

    # --- cambios de diseño: tienen que fallar, nunca cargar otro número ---

    def test_encabezado_del_smvm_renombrado_falla(self):
        self._falla(HTML.replace("<th>Salario Mínimo, Vital y Móvil</th>",
                                 "<th>SMVM mensual</th>"), "encabezados")

    def test_columnas_cruzadas_falla(self):
        """Si la prestación pasara a la segunda columna, se leería la mitad del salario."""
        cruzada = (HTML.replace("<th>Salario Mínimo, Vital y Móvil</th>", "<th>X</th>")
                   .replace("<th>Prestación por Desempleo monto mínimo</th>",
                            "<th>Salario Mínimo, Vital y Móvil</th>")
                   .replace("<th>X</th>", "<th>Prestación por Desempleo monto mínimo</th>"))
        self._falla(cruzada, "encabezados")

    def test_columna_nueva_falla(self):
        self._falla(HTML.replace("<th>Fecha</th>", "<th>Fecha</th><th>Horas</th>"), "encabezados")

    def test_seccion_sin_titulo_falla(self):
        self._falla(HTML.replace("Resoluciones del Salario Mínimo, Vital y Móvil</h2>",
                                 "Salario mínimo</h2>"), "sección")

    def test_sin_titular_falla(self):
        self._falla(HTML.replace("Salario Mínimo Vital y Móvil (septiembre 2026)",
                                 "Salario Mínimo Vital y Móvil vigente"), "titular")

    def test_sin_link_a_la_resolucion_falla(self):
        self._falla(HTML.replace(">Resolución 4/2026</a>", ">Ver resolución</a>"), "Resolución")

    def test_sin_tabla_falla(self):
        inicio, fin = HTML.index("<table"), HTML.index("</table>") + len("</table>")
        self._falla(HTML[:inicio] + HTML[fin:], "tabla")

    def test_monto_sin_punto_de_miles_falla(self):
        self._falla(HTML.replace(">$ 391.200</td>", ">$ 391200</td>", 1), "formato")

    def test_monto_con_centavos_falla(self):
        self._falla(HTML.replace(">$ 391.200</td>", ">$ 391.200,50</td>", 1), "formato")

    def test_fecha_con_otro_formato_falla(self):
        self._falla(HTML.replace("a partir del 1/10/2026", "octubre 2026"), "fecha")

    def test_mes_salteado_falla(self):
        self._falla(HTML.replace("1/11/2026", "1/01/2027"), "consecutivos")

    def test_monto_que_baja_falla(self):
        self._falla(HTML.replace(">$ 398.800</td>", ">$ 298.800</td>", 1), "baja")


def _con_tabla_hasta_dic():
    return {"smvm": [(D(2026, 9, 1), 383800.0), (D(2026, 12, 1), 406400.0)]}


API_FILAS = [(D(2026, 11, 1), 1.0), (D(2026, 12, 1), 2.0), (D(2027, 1, 1), 414200.0),
             (D(2027, 4, 1), 437000.0)]


class ComplementoApiTest(unittest.TestCase):
    def setUp(self):
        report.reset_failures()
        self.addCleanup(report.reset_failures)
        self.rep = report.Report("datos_gob", "test")

    def _complemento(self, get_serie, **kw):
        with mock.patch.object(run.source, "get_serie", get_serie), \
             mock.patch.object(run.db, "insert_if_changed", return_value="nuevo") as ins:
            run._complemento_api(None, self.rep, "smvm", D(2026, 12, 1), **kw)
        return ins

    def test_solo_meses_posteriores_al_cuadro(self):
        ins = self._complemento(mock.Mock(return_value=(API_FILAS, [])))
        fechas = [c.kwargs["key_vals"][1] for c in ins.call_args_list]
        self.assertEqual(fechas, [D(2027, 1, 1), D(2027, 4, 1)])
        self.assertTrue(all(c.kwargs["fuente"] == API for c in ins.call_args_list))

    def test_no_toca_meses_vigentes_del_cuadro(self):
        ins = self._complemento(mock.Mock(return_value=(API_FILAS, [])),
                                protegidos={("smvm", D(2027, 1, 1))})
        self.assertEqual([c.kwargs["key_vals"][1] for c in ins.call_args_list], [D(2027, 4, 1)])

    def test_api_caida_es_aviso_no_falla(self):
        ins = self._complemento(mock.Mock(side_effect=requests.HTTPError("522 Server Error")))
        ins.assert_not_called()
        self.assertEqual(report.failures(), [])


class MainSmvmTest(unittest.TestCase):
    """`main` con la página arriba (complemento) y caída (respaldo que no pisa la página)."""

    def setUp(self):
        report.reset_failures()
        self.addCleanup(report.reset_failures)

    def _main(self, leer, vigente):
        with mock.patch.object(run.db, "get_conn"), \
             mock.patch.object(run, "sincronizar_dimension"), \
             mock.patch.object(run, "_series_con_historia", return_value={"smvm"}), \
             mock.patch.object(run, "_actual_por_mes", return_value=vigente), \
             mock.patch.object(run.desest_params, "jobs_for", return_value=[]), \
             mock.patch.object(run.source_html, "get_cuadro", leer), \
             mock.patch.object(run.source, "get_serie", return_value=(API_FILAS, [])), \
             mock.patch.object(run.db, "insert_if_changed", return_value="nuevo") as ins:
            run.main(["--serie", "smvm", "--no-desest"])
        return [(c.kwargs["key_vals"][1], c.kwargs["fuente"]) for c in ins.call_args_list]

    def test_pagina_arriba_la_api_solo_suma_lo_posterior(self):
        escritas = self._main(mock.Mock(return_value=(_con_tabla_hasta_dic(), [], "Res")), {})
        self.assertEqual(escritas, [(D(2026, 9, 1), URL), (D(2026, 12, 1), URL),
                                    (D(2027, 1, 1), API), (D(2027, 4, 1), API)])
        self.assertEqual(report.failures(), [])

    def test_pagina_caida_falla_y_la_api_no_pisa_meses_de_la_pagina(self):
        vigente = {("smvm", D(2026, 11, 1)): ("definitivo", URL),
                   ("smvm", D(2026, 12, 1)): ("definitivo", URL)}
        escritas = self._main(mock.Mock(side_effect=ValueError("SMVM: encabezados")), vigente)
        self.assertEqual(escritas, [(D(2027, 1, 1), API), (D(2027, 4, 1), API)])
        self.assertTrue(any("smvm" in f for f in report.failures()))


class ConfigTest(unittest.TestCase):
    def test_smvm_tiene_la_pagina_como_primaria_y_la_api_de_respaldo(self):
        self.assertEqual(config.CUADRO_POR_SERIE["smvm"], frozenset({URL}))
        self.assertNotIn("smvm", config.SIN_RESPALDO)
        self.assertIsNotNone(config.SERIES_META["smvm"][0])

    def test_columna_esta_entre_los_encabezados(self):
        for cuadro in config.SERIES_HTML.values():
            for columna in cuadro["columnas"]:
                self.assertIn(columna, cuadro["encabezados"])


if __name__ == "__main__":
    unittest.main()
