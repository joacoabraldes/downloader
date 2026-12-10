"""Tests offline de las fuentes de `datos_gob` sumadas el 2026-11-02. Sin red y sin base.

  - API REST del INDEC (`api.indec.gob.ar/v1`), primaria de `ipc_nacional` y única fuente de las
    `ipim_*` (sumadas el 2026-11-13).
  - CSV largo del INDEC (`serie_ipc_divisiones.csv`), respaldo de la anterior.
  - PDF de la Secretaría de Trabajo, primaria de `ripte`.
  - Fuente vacía: si una serie que ya tiene historia vuelve sin datos, es falla, no `no_publicado`.

Los textos de muestra son recortes reales (2026-11-02) de cada fuente.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import os
import unittest
from unittest import mock

import requests

from etl.core import report
from etl.datasets.datos_gob import config, run, source_csv, source_indec_api, source_pdf

D = dt.date

IPC_CSV = (
    "Codigo;Descripcion;Clasificador;Periodo;Indice_IPC;v_m_IPC;v_i_a_IPC;Region\r\n"
    "0;NIVEL GENERAL;Nivel general y divisiones COICOP;201612;100;NA;NA;GBA\r\n"
    "0;NIVEL GENERAL;Nivel general y divisiones COICOP;201612;100;NA;NA;Nacional\r\n"
    "01;Alimentos y bebidas no alcohólicas;Nivel general y divisiones COICOP;201612;100;NA;NA;Nacional\r\n"
    "0;NIVEL GENERAL;Nivel general y divisiones COICOP;202608;12276,766;1,7;33,5;Nacional\r\n"
    "0;NIVEL GENERAL;Nivel general y divisiones COICOP;202609;12514,1508;1,9;33,4;Nacional\r\n"
    "0;NIVEL GENERAL;Nivel general y divisiones COICOP;202609;9999,99;1,9;33,4;GBA\r\n"
)

RIPTE_TXT = """Remuneración imponible promedio
Período Monto en $ mes anterior Base 07/94 = 100
1994
Julio $ 874,87 - 100,00 100,00
Agosto $ 893,00 2,1% 102,07 102,07
Septiembre $ 907,99 1,7% 103,79 103,79
Octubre $ 910,75 0,3% 104,10 104,10
Noviembre $ 916,93 0,7% 104,81 104,81
Diciembre $ 936,83 2,2% 107,08 107,08
1995
Enero $ 934,85 -0,2% 106,86 107,08
Febrero $ 928,29 -0,7% 106,11 107,08
Marzo $ 931,37 0,3% 106,46 107,08
Abril $ 909,07 -2,4% 103,91 107,08
Mayo $ 920,51 1,3% 105,22 107,08
Junio $ 944,40 2,6% 107,95 107,95
Julio $ 882,35 - 2,3% 100,86 107,95
Agosto $ 881,81 -0,1% 100,79 107,95
Septiembre $ 883,15 0,2% 100,95 107,95
Octubre $ 1008,52 3,8% 115,28 115,28
Noviembre $ 1.020,36 1,2% 116,63 116,63
Diciembre $ 1.040,73 2,0% 118,96 118,96
* Resolución ex MTEySS 467/2021.
| 10
1996
Enero $ 1.646.344,54 0,8% 188.181,62 188.181,62
Febrero $ 1.734.357,18 5,3% 198.241,70 198.241,70
Marzo $ 1.775.664,12 2,4% 202.963,20 202.963,20
Abril $ 1.837.609,35 3,5% 210.043,70 210.043,70
Mayo $ 1.849.727,96 0,7% 211.428,89 211.428,89
Junio $ 1.915.878,76 3,6% 218.990,11 218.990,11
Julio $ 1.946.028,12 1,6% 222.436,26 222.436,26
Agosto $ 1.982.518,19 1,9% 226.607,17 226.607,17
Fuente: Subsecretaría de Seguridad Social.
"""


def _resp(texto: str, encoding: str = "latin1"):
    r = mock.Mock()
    r.content = texto.encode(encoding)
    r.text = texto
    r.raise_for_status = mock.Mock()
    return r


class CuadroLargoTest(unittest.TestCase):
    def setUp(self):
        self.cuadro = config.SERIES_CSV["ipc_divisiones"]
        # El sample es chico; MIN_FILAS existe para páginas de error, no para este test.
        p = mock.patch.object(source_csv, "MIN_FILAS", 1)
        p.start()
        self.addCleanup(p.stop)

    def _leer(self, texto):
        with mock.patch.object(source_csv.SESSION, "get", return_value=_resp(texto)):
            return source_csv.leer_cuadro(self.cuadro)

    def test_toma_solo_nivel_general_nacional(self):
        series, descartes = self._leer(IPC_CSV)
        self.assertEqual(descartes, [])
        self.assertEqual(series["ipc_nacional"], [
            (D(2016, 12, 1), 100.0), (D(2026, 8, 1), 12276.766), (D(2026, 9, 1), 12514.1508)])

    def test_columna_faltante_falla(self):
        with self.assertRaisesRegex(ValueError, "Region"):
            self._leer(IPC_CSV.replace(";Region", ";Zona"))

    def test_mes_duplicado_falla(self):
        dup = IPC_CSV + "0;NIVEL GENERAL;x;202609;12514,2;1,9;33,4;Nacional\r\n"
        with self.assertRaisesRegex(ValueError, "dos valores"):
            self._leer(dup)

    def test_cambio_de_base_falla(self):
        otra_base = IPC_CSV.replace("201612;100;NA;NA;Nacional", "201612;87,3;NA;NA;Nacional")
        with self.assertRaisesRegex(ValueError, "base"):
            self._leer(otra_base)

    def test_ipc_esta_en_el_carril_de_cuadros(self):
        self.assertEqual(config.CUADRO_POR_SERIE["ipc_nacional"],
                         {self.cuadro["url"], config.SERIES_INDEC_API["ipc_nacional"]["url"]})
        self.assertEqual(config.CUADRO_POR_SERIE["ripte"], {config.SERIES_PDF["ripte"]["url"]})


class RiptePdfTest(unittest.TestCase):
    def test_parsea_meses_con_formatos_irregulares(self):
        filas, descartes = source_pdf.parse_texto(RIPTE_TXT)
        # El tramo 1996 del sample es inventado (montos de 2026 bajo 1996) pero cuadra con el
        # índice, que es lo que se valida.
        self.assertEqual(descartes, [])
        self.assertEqual(len(filas), 26)
        self.assertEqual(filas[0], (D(1994, 7, 1), 874.87))
        porm = dict(filas)
        self.assertEqual(porm[D(1995, 7, 1)], 882.35)       # variación "- 2,3%"
        self.assertEqual(porm[D(1995, 10, 1)], 1008.52)     # sin punto de miles
        self.assertEqual(porm[D(1996, 8, 1)], 1982518.19)

    def test_indice_que_no_cuadra_falla(self):
        roto = RIPTE_TXT.replace("$ 1.020,36 1,2% 116,63", "$ 1.020,86 1,2% 116,63")
        with self.assertRaisesRegex(ValueError, "1995-11"):
            source_pdf.parse_texto(roto)

    def test_hueco_falla(self):
        hueco = RIPTE_TXT.replace("Marzo $ 931,37 0,3% 106,46 107,08\n", "")
        with self.assertRaisesRegex(ValueError, "hueco"):
            source_pdf.parse_texto(hueco)

    def test_pocas_filas_falla(self):
        with self.assertRaisesRegex(ValueError, "mínimo"):
            source_pdf.parse_texto("1994\nJulio $ 874,87 - 100,00 100,00\n")

    def test_resuelve_el_pdf_desde_la_pagina(self):
        html = ('<a href="blank:#/sites/default/files/ripte_agosto_2026-mdch.pdf" '
                'class="btn">Descargar</a>')
        with mock.patch.object(source_pdf.http, "fetch", return_value=_resp(html)):
            url = source_pdf.resolver_pdf(config.SERIES_PDF["ripte"]["url"])
        self.assertEqual(
            url, "https://www.argentina.gob.ar/sites/default/files/ripte_agosto_2026-mdch.pdf")

    def test_pagina_sin_link_falla(self):
        with mock.patch.object(source_pdf.http, "fetch", return_value=_resp("<html></html>")):
            with self.assertRaises(ValueError):
                source_pdf.resolver_pdf(config.SERIES_PDF["ripte"]["url"])

    def test_monto_de_2026_corrido_unos_pesos_falla(self):
        # Con la tolerancia escalada por el nivel del índice esto pasaba (±21 pesos hoy).
        roto = RIPTE_TXT.replace("$ 1.982.518,19", "$ 1.982.539,00")
        with self.assertRaisesRegex(ValueError, "1996-08"):
            source_pdf.parse_texto(roto)

    def test_pdf_truncado_es_value_error(self):
        pdf = mock.Mock(content=b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog", headers={})
        with mock.patch.object(source_pdf, "resolver_pdf", return_value="https://x/ripte_a.pdf"), \
             mock.patch.object(source_pdf.http, "fetch", return_value=pdf):
            with self.assertRaisesRegex(ValueError, "PDF ilegible"):
                source_pdf.get_cuadro(config.SERIES_PDF["ripte"])


class FuenteVaciaTest(unittest.TestCase):
    def setUp(self):
        report.reset_failures()
        self.addCleanup(report.reset_failures)
        self.rep = report.Report("datos_gob", "test")

    def test_vacia_con_historia_es_falla(self):
        run._fuente_vacia(self.rep, "ripte", "la API", {"ripte"})
        self.assertEqual(len(report.failures()), 1)
        self.assertIn("ripte", report.failures()[0])
        self.assertEqual(self.rep.counts["no_publicado"], 0)

    def test_vacia_sin_historia_es_no_publicado(self):
        run._fuente_vacia(self.rep, "serie_nueva", "la API", set())
        self.assertEqual(report.failures(), [])
        self.assertEqual(self.rep.counts["no_publicado"], 1)

    def _cargar(self, por_serie, con_historia, desde=None):
        cuadros = {"x": {"url": "u", "columnas": {"c": "ripte"}}}
        leer = mock.Mock(return_value=(por_serie, []))
        with mock.patch.object(run.db, "insert_if_changed", return_value="nuevo") as ins:
            cubiertas = run._cargar_cuadros(None, self.rep, ["ripte"], cuadros, leer, "t",
                                            con_historia=con_historia, desde=desde)
        return cubiertas, ins

    def test_cuadro_vacio_con_historia_es_falla_y_cae_a_la_api(self):
        cubiertas, ins = self._cargar({"ripte": []}, {"ripte"})
        self.assertEqual(cubiertas, set())
        self.assertEqual(len(report.failures()), 1)
        ins.assert_not_called()

    def test_desde_que_filtra_todo_no_es_falla(self):
        cubiertas, _ = self._cargar({"ripte": [(D(2026, 7, 1), 1.0)]}, {"ripte"},
                                    desde=D(2026, 9, 1))
        self.assertEqual(report.failures(), [])
        self.assertEqual(self.rep.counts["no_publicado"], 1)
        self.assertEqual(cubiertas, set())

    def test_cuadro_con_datos_cubre_la_serie(self):
        cubiertas, ins = self._cargar({"ripte": [(D(2026, 8, 1), 1982518.19)]}, {"ripte"})
        self.assertEqual(cubiertas, {"ripte"})
        self.assertEqual(ins.call_count, 1)
        self.assertEqual(ins.call_args.kwargs["fuente"], "u")

    def _main_api_vacia(self, con_historia):
        with mock.patch.object(run.db, "get_conn"), \
             mock.patch.object(run, "sincronizar_dimension"), \
             mock.patch.object(run, "_series_con_historia", return_value=con_historia), \
             mock.patch.object(run, "cargar_csv", return_value=set()), \
             mock.patch.object(run, "cargar_xls", return_value=set()), \
             mock.patch.object(run, "cargar_pdf", return_value=set()), \
             mock.patch.object(run, "_actual_por_mes", return_value={}), \
             mock.patch.object(run.desest_params, "jobs_for", return_value=[]), \
             mock.patch.object(run.source, "get_serie", return_value=([], [])):
            run.main(["--serie", "ripte", "--no-desest"])

    def test_api_vacia_con_historia_falla_la_corrida(self):
        """El caso real de ripte: la API devuelve `count: 0` y la base tiene 385 meses."""
        self._main_api_vacia({"ripte"})
        self.assertTrue(any("ripte" in f and "VACÍA" in f for f in report.failures()))

    def test_api_vacia_sin_historia_sigue_siendo_no_publicado(self):
        self._main_api_vacia(set())
        self.assertEqual(report.failures(), [])


def _fila_api(periodo: str, valor, **cambios) -> dict:
    """Fila de `/v1/ipc_nacional` con la forma real (2026-11-02)."""
    fila = {"clasificador": "IPC", "nivel": "Nivel General", "codigo": "0",
            "descripcion": "Nivel general", "periodo": periodo, "anio": int(periodo[:4]),
            "mes": int(periodo[4:]), "indicador": "IPC base Dic16=100",
            "tipo_de_indicador": "Indice",
            "tipo_de_indicador_descripcion": "Nivel del período, base Diciembre 2016 = 100",
            "region": "Nacional", "unidad_de_medida": "Unidad", "valor": valor,
            "valor_null": None, "observaciones": None}
    fila.update(cambios)
    return fila


# Valores reales de la API.
FILAS_API = [_fila_api("201612", 100.0), _fila_api("201904", 213.0517),
             _fila_api("202405", 6073.7165), _fila_api("202609", 12514.1508)]


def _resp_api(cuerpo, content_range: str | None = None):
    r = mock.Mock()
    r.json = mock.Mock(return_value=cuerpo)
    r.headers = {"Content-Range": content_range} if content_range else {}
    return r


def _http_error(status: int):
    resp = mock.Mock(status_code=status)
    return requests.HTTPError(f"{status} Client Error", response=resp)


class IndecApiTest(unittest.TestCase):
    def setUp(self):
        self.cuadro = config.SERIES_INDEC_API["ipc_nacional"]
        p = mock.patch.object(source_indec_api, "MIN_FILAS", 1)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.dict("os.environ", {"INDEC_API_TOKEN": "tok-de-prueba"})
        p.start()
        self.addCleanup(p.stop)

    def _leer(self, *respuestas):
        with mock.patch.object(source_indec_api.http, "fetch",
                               side_effect=list(respuestas)) as fetch:
            return source_indec_api.get_cuadro(self.cuadro), fetch

    def test_camino_feliz(self):
        (series, descartes), fetch = self._leer(_resp_api(FILAS_API, "0-3/4"))
        self.assertEqual(descartes, [])
        self.assertEqual(series["ipc_nacional"], [
            (D(2016, 12, 1), 100.0), (D(2019, 4, 1), 213.0517), (D(2024, 5, 1), 6073.7165),
            (D(2026, 9, 1), 12514.1508)])
        url = fetch.call_args.args[0]
        for parte in ("/v1/ipc_nacional?", "codigo=eq.0", "region=eq.Nacional",
                      "tipo_de_indicador=eq.Indice", "order=periodo.asc", "offset=0"):
            self.assertIn(parte, url)
        headers = fetch.call_args.kwargs["headers"]
        self.assertEqual(headers["Authorization"], "Bearer tok-de-prueba")
        self.assertEqual(headers["Prefer"], "count=exact")
        # El token va en el header, nunca en la URL ni en lo que se guarda como `fuente`.
        self.assertNotIn("tok-de-prueba", url)
        self.assertNotIn("tok-de-prueba", self.cuadro["url"])

    def test_pagina_hasta_el_total_del_content_range(self):
        # El servidor topea en 2 filas por página aunque se pidan 1000.
        (series, _), fetch = self._leer(_resp_api(FILAS_API[:2], "0-1/4"),
                                        _resp_api(FILAS_API[2:], "2-3/4"))
        self.assertEqual(len(series["ipc_nacional"]), 4)
        self.assertEqual(fetch.call_count, 2)
        self.assertIn("offset=2", fetch.call_args_list[1].args[0])

    def test_sin_content_range_pagina_hasta_una_pagina_vacia(self):
        (series, _), fetch = self._leer(_resp_api(FILAS_API), _resp_api([]))
        self.assertEqual(len(series["ipc_nacional"]), 4)
        self.assertEqual(fetch.call_count, 2)

    def test_total_que_no_cierra_falla(self):
        with self.assertRaisesRegex(ValueError, "Content-Range"):
            self._leer(_resp_api(FILAS_API[:2], "0-1/5"), _resp_api([], "*/5"))

    def test_vacio_no_es_error_del_parser(self):
        (series, _), _ = self._leer(_resp_api([], "*/0"))
        self.assertEqual(series, {"ipc_nacional": []})

    def test_error_de_postgrest_como_objeto_falla(self):
        with self.assertRaisesRegex(ValueError, "lista"):
            self._leer(_resp_api({"code": "PGRST205", "message": "Could not find the table"}))

    def test_campo_faltante_falla(self):
        rota = [{k: v for k, v in f.items() if k != "valor"} for f in FILAS_API]
        with self.assertRaisesRegex(ValueError, "valor"):
            self._leer(_resp_api(rota, "0-3/4"))

    def test_fila_fuera_del_filtro_falla(self):
        filas = FILAS_API + [_fila_api("202609", 9999.9, region="GBA")]
        with self.assertRaisesRegex(ValueError, "filtro"):
            self._leer(_resp_api(filas, "0-4/5"))

    def test_valor_no_numerico_falla(self):
        filas = FILAS_API[:-1] + [_fila_api("202609", "12514,1508")]
        with self.assertRaisesRegex(ValueError, "no numérico"):
            self._leer(_resp_api(filas, "0-3/4"))

    def test_mes_duplicado_falla(self):
        with self.assertRaisesRegex(ValueError, "dos valores"):
            self._leer(_resp_api(FILAS_API + [_fila_api("202609", 1.0)], "0-4/5"))

    def test_cambio_de_base_falla(self):
        filas = [_fila_api("201612", 87.3)] + FILAS_API[1:]
        with self.assertRaisesRegex(ValueError, "base"):
            self._leer(_resp_api(filas, "0-3/4"))

    def test_token_con_salto_de_linea_al_final_se_recorta(self):
        with mock.patch.dict("os.environ", {"INDEC_API_TOKEN": " tok-de-prueba\r\n"}):
            self.assertEqual(source_indec_api.token(), "tok-de-prueba")
            _, fetch = self._leer(_resp_api(FILAS_API, "0-3/4"))
        self.assertEqual(fetch.call_args.kwargs["headers"]["Authorization"], "Bearer tok-de-prueba")

    def test_token_con_cr_en_el_medio_se_rechaza_sin_mostrarlo(self):
        for malo in ("secreto\rX-Inyectado: 1", "secre to", "secre\tto", "secre\x1bto"):
            with self.subTest(malo=malo), mock.patch.dict("os.environ", {"INDEC_API_TOKEN": malo}):
                with self.assertRaises(ValueError) as cm:
                    source_indec_api.token()
                self.assertNotIn("secre", str(cm.exception))
                self.assertIn("INDEC_API_TOKEN", str(cm.exception))

    def test_describir_error_no_incluye_el_token(self):
        with mock.patch.dict("os.environ", {"INDEC_API_TOKEN": "secreto-123\n"}):
            invalid = requests.exceptions.InvalidHeader(
                "Invalid leading whitespace in header: ('Authorization', 'Bearer secreto-123\\n')")
            self.assertEqual(source_indec_api.describir_error(invalid), "InvalidHeader")
            self.assertEqual(source_indec_api.describir_error(_http_error(401)), "HTTPError 401")
            eco = ValueError("https://api/x: vino dict: {'auth': 'Bearer secreto-123'}")
            texto = source_indec_api.describir_error(eco)
            self.assertNotIn("secreto-123", texto)
            self.assertIn("***", texto)

    def test_valor_null_se_descarta_y_avisa(self):
        filas = FILAS_API + [_fila_api("202610", None, valor_null="s/d")]
        (series, descartes), _ = self._leer(_resp_api(filas, "0-4/5"))
        self.assertEqual(len(series["ipc_nacional"]), 4)
        self.assertEqual(len(descartes), 1)


class IndecApiPrioridadTest(unittest.TestCase):
    """Orden de `ipc_nacional`: API del INDEC -> CSV del INDEC -> API de datos.gob.ar."""

    def setUp(self):
        report.reset_failures()
        self.addCleanup(report.reset_failures)
        for target, valor in ((source_indec_api, "MIN_FILAS"), (source_csv, "MIN_FILAS")):
            p = mock.patch.object(target, valor, 1)
            p.start()
            self.addCleanup(p.stop)

    def _main(self, env: dict, *, fetch=None, vigente=None):
        """Corre `main` para ipc_nacional. Devuelve las `fuente` escritas y los mocks."""
        csv_get = mock.Mock(return_value=_resp(IPC_CSV))
        with mock.patch.dict("os.environ", env), \
             mock.patch.object(run.db, "get_conn"), \
             mock.patch.object(run, "sincronizar_dimension"), \
             mock.patch.object(run, "_series_con_historia", return_value={"ipc_nacional"}), \
             mock.patch.object(run, "_actual_por_mes", return_value=vigente or {}), \
             mock.patch.object(run.desest_params, "jobs_for", return_value=[]), \
             mock.patch.object(source_indec_api.http, "fetch",
                               side_effect=fetch or AssertionError("no debía llamar")) as f, \
             mock.patch.object(source_csv.SESSION, "get", csv_get), \
             mock.patch.object(run.source, "get_serie",
                               side_effect=AssertionError("no debía llegar a datos.gob.ar")), \
             mock.patch.object(run.db, "insert_if_changed", return_value="nuevo") as ins, \
             contextlib.redirect_stdout(io.StringIO()) as salida:
            if "INDEC_API_TOKEN" not in env:
                os.environ.pop("INDEC_API_TOKEN", None)   # patch.dict lo restaura al salir
            run.main(["--serie", "ipc_nacional", "--no-desest"])
        self.salida = salida.getvalue()
        escritas = [(c.kwargs["key_vals"][1], c.kwargs["fuente"]) for c in ins.call_args_list]
        return escritas, f, csv_get

    def test_api_del_indec_es_primaria(self):
        # La API y el CSV terminan en el mismo mes (2026-09): el CSV se lee pero no suma nada.
        escritas, fetch, csv_get = self._main(
            {"INDEC_API_TOKEN": "t"}, fetch=[_resp_api(FILAS_API, "0-3/4")])
        self.assertEqual({f for _, f in escritas}, {config.SERIES_INDEC_API["ipc_nacional"]["url"]})
        self.assertEqual(len(escritas), 4)
        csv_get.assert_called_once()
        self.assertNotIn("AVISO", self.salida)
        self.assertEqual(report.failures(), [])

    def test_csv_adelantado_suma_solo_los_meses_posteriores_a_la_api(self):
        url_api = config.SERIES_INDEC_API["ipc_nacional"]["url"]
        url_csv = config.SERIES_CSV["ipc_divisiones"]["url"]
        api_atrasada = FILAS_API[:-1] + [_fila_api("202608", 12276.7661)]
        escritas, _, _ = self._main({"INDEC_API_TOKEN": "t"},
                                    fetch=[_resp_api(api_atrasada, "0-3/4")])
        self.assertEqual([d for d, f in escritas if f == url_csv], [D(2026, 9, 1)])
        self.assertEqual([d for d, f in escritas if f == url_api],
                         [D(2016, 12, 1), D(2019, 4, 1), D(2024, 5, 1), D(2026, 8, 1)])
        self.assertIn("AVISO ipc_nacional", self.salida)
        self.assertIn("2026-08", self.salida)
        self.assertEqual(report.failures(), [])   # el atraso se avisa, no es falla

    def _sin_token_en_la_salida(self, token: str, fetch=None):
        escritas, _, csv_get = self._main({"INDEC_API_TOKEN": token}, fetch=fetch)
        csv_get.assert_called_once()
        self.assertEqual({f for _, f in escritas}, {config.SERIES_CSV["ipc_divisiones"]["url"]})
        self.assertEqual(len(report.failures()), 1)
        secreto = token.strip()[:10]
        self.assertNotIn(secreto, " ".join(report.failures()))
        self.assertNotIn(secreto, self.salida)

    def test_token_con_cr_es_falla_sin_mostrar_el_token(self):
        self._sin_token_en_la_salida("secreto-abc\r\nX: 1")

    def test_error_de_requests_con_el_header_no_filtra_el_token(self):
        error = requests.exceptions.InvalidHeader(
            "Invalid return character or leading space in header: Authorization: "
            "'Bearer secreto-abc'")
        self._sin_token_en_la_salida("secreto-abc", fetch=[error])

    def test_error_de_forma_que_repite_el_token_lo_tacha(self):
        self._sin_token_en_la_salida(
            "secreto-abc", fetch=[_resp_api({"message": "bad JWT secreto-abc"})])

    def test_sin_token_saltea_al_csv_sin_falla(self):
        escritas, fetch, csv_get = self._main({})
        fetch.assert_not_called()
        csv_get.assert_called_once()
        self.assertEqual({f for _, f in escritas}, {config.SERIES_CSV["ipc_divisiones"]["url"]})
        self.assertEqual(report.failures(), [])

    def _cae_al_csv(self, fetch):
        escritas, _, csv_get = self._main({"INDEC_API_TOKEN": "t"}, fetch=fetch)
        csv_get.assert_called_once()
        self.assertEqual({f for _, f in escritas}, {config.SERIES_CSV["ipc_divisiones"]["url"]})
        # Con token, una API caída SÍ es falla de la corrida (aunque la serie entre por el CSV).
        self.assertEqual(len(report.failures()), 1)
        self.assertIn("ipc_nacional", report.failures()[0])

    def test_404_cae_al_csv(self):
        self._cae_al_csv([_http_error(404)])

    def test_401_cae_al_csv(self):
        self._cae_al_csv([_http_error(401)])

    def test_forma_rota_cae_al_csv(self):
        self._cae_al_csv([_resp_api({"code": "PGRST205", "message": "x"})])

    def test_csv_de_respaldo_no_pisa_meses_de_la_api_del_indec(self):
        url_api = config.SERIES_INDEC_API["ipc_nacional"]["url"]
        vigente = {("ipc_nacional", D(2016, 12, 1)): ("definitivo", url_api),
                   ("ipc_nacional", D(2026, 8, 1)): ("definitivo", url_api)}
        escritas, _, _ = self._main({"INDEC_API_TOKEN": "t"}, fetch=[_http_error(503)],
                                    vigente=vigente)
        self.assertEqual([d for d, _ in escritas], [D(2026, 9, 1)])


def _fila_ipim(periodo: str, valor, codigo: str = "NG") -> dict:
    """Fila de `/v1/sipm_precios_mayoristas` con la forma real (2026-11-13)."""
    return {"operativo": "SIPM", "indicador": "IPIM", "clasificador": "SIPM 93",
            "nivel": "Nivel general", "codigo_apertura": codigo, "descripcion": "Nivel general",
            "periodo": periodo, "anio": int(periodo[:4]), "mes": int(periodo[4:]),
            "tipo_de_indicador": "Indice",
            "tipo_de_indicador_descripcion": "Nivel del período, base 1993, dic-15=100",
            "region": "Total del país", "valor": valor}


class IpimTest(unittest.TestCase):
    """IPIM: sólo API del INDEC, una entrada por apertura y sin respaldo."""

    SLUGS = {"NG": "ipim_nivel_general", "N": "ipim_nacionales", "I": "ipim_importados",
             "1": "ipim_primarios", "2": "ipim_manuf_energia", "D": "ipim_manufacturados",
             "E": "ipim_energia_electrica"}

    def setUp(self):
        report.reset_failures()
        self.addCleanup(report.reset_failures)
        p = mock.patch.object(source_indec_api, "MIN_FILAS", 1)
        p.start()
        self.addCleanup(p.stop)

    def test_config_por_apertura(self):
        for codigo, serie in self.SLUGS.items():
            with self.subTest(serie=serie):
                c = config.SERIES_INDEC_API[serie]
                self.assertEqual(c["columnas"], {"valor": serie})
                self.assertEqual(c["base"], ("2015-12-01", 100.0))
                self.assertEqual(c["url"], "https://api.indec.gob.ar/v1/sipm_precios_mayoristas?"
                                           "indicador=eq.IPIM&tipo_de_indicador=eq.Indice&"
                                           f"codigo_apertura=eq.{codigo}")
                self.assertIsNone(config.SERIES_META[serie][0])   # sin id en datos.gob.ar
                self.assertIsNone(config.SERIES_META[serie][4])   # no se deflacta
                self.assertIn(serie, config.SIN_RESPALDO)
        self.assertNotIn(None, config.POR_ID)
        self.assertNotIn("ipc_nacional", config.SIN_RESPALDO)

    def test_get_cuadro_valida_base_dic_2015(self):
        filas = [_fila_ipim("201512", 100.0), _fila_ipim("202609", 17104.0233)]
        with mock.patch.dict("os.environ", {"INDEC_API_TOKEN": "t"}), \
             mock.patch.object(source_indec_api.http, "fetch",
                               return_value=_resp_api(filas, "0-1/2")) as fetch:
            series, _ = source_indec_api.get_cuadro(config.SERIES_INDEC_API["ipim_nivel_general"])
        self.assertEqual(series, {"ipim_nivel_general": [(D(2015, 12, 1), 100.0),
                                                         (D(2026, 9, 1), 17104.0233)]})
        self.assertIn("codigo_apertura=eq.NG", fetch.call_args.args[0])
        filas[0]["valor"] = 105.0
        with mock.patch.dict("os.environ", {"INDEC_API_TOKEN": "t"}), \
             mock.patch.object(source_indec_api.http, "fetch",
                               return_value=_resp_api(filas, "0-1/2")), \
             self.assertRaisesRegex(ValueError, "cambió la base"):
            source_indec_api.get_cuadro(config.SERIES_INDEC_API["ipim_nivel_general"])

    def _main(self, env: dict, fetch):
        with mock.patch.dict("os.environ", env), \
             mock.patch.object(run.db, "get_conn"), \
             mock.patch.object(run, "sincronizar_dimension"), \
             mock.patch.object(run, "_series_con_historia", return_value=set()), \
             mock.patch.object(run, "_actual_por_mes", return_value={}), \
             mock.patch.object(run.desest_params, "jobs_for", return_value=[]), \
             mock.patch.object(source_indec_api.http, "fetch", side_effect=fetch), \
             mock.patch.object(run.source, "get_serie",
                               side_effect=AssertionError("no debía llegar a datos.gob.ar")), \
             mock.patch.object(run.db, "insert_if_changed", return_value="nuevo") as ins, \
             contextlib.redirect_stdout(io.StringIO()):
            if "INDEC_API_TOKEN" not in env:
                os.environ.pop("INDEC_API_TOKEN", None)
            run.main(["--serie", "ipim_importados", "--no-desest"])
        return ins

    def test_carga_desde_la_api_del_indec(self):
        filas = [_fila_ipim("201512", 100.0, "I"), _fila_ipim("202609", 14684.6507, "I")]
        ins = self._main({"INDEC_API_TOKEN": "t"}, [_resp_api(filas, "0-1/2")])
        self.assertEqual([c.kwargs["key_vals"] for c in ins.call_args_list],
                         [["ipim_importados", D(2015, 12, 1)], ["ipim_importados", D(2026, 9, 1)]])
        self.assertEqual({c.kwargs["fuente"] for c in ins.call_args_list},
                         {config.SERIES_INDEC_API["ipim_importados"]["url"]})
        self.assertEqual(report.failures(), [])

    def test_sin_token_es_falla_y_no_cae_a_datos_gob(self):
        ins = self._main({}, AssertionError("no debía llamar"))
        ins.assert_not_called()
        self.assertEqual(len(report.failures()), 1)
        self.assertIn("ipim_importados", report.failures()[0])

    def test_api_caida_es_falla_y_no_cae_a_datos_gob(self):
        ins = self._main({"INDEC_API_TOKEN": "t"}, [_http_error(503)])
        ins.assert_not_called()
        self.assertTrue(any("ipim_importados" in f for f in report.failures()))


if __name__ == "__main__":
    unittest.main()
