"""Tests offline del dataset `embi` (planilla de spreads del EMBI del BCRD). Sin red y sin base.

La planilla de prueba se arma acá con la misma forma que la real al 2026-11-04: título en la fila
0, encabezados en la 1, una fila por día, 'N/A' para los países que todavía no estaban en el
índice, la columna derivada RD-LATINO, columnas sin encabezado con números sueltos y filas vacías
al final.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import re
import unittest
from pathlib import Path
from unittest import mock

import openpyxl

from etl.core import report
from etl.datasets.embi import config, run, source

D = dt.date
TITULO = ("EMBI Global Diversified Subindices",)
HDR = ("Fecha", "Global", "LATINO", "REP DOM", "Argentina", "Bolivia", "Brasil", "Chile",
       "Colombia", "Costa Rica", "Ecuador", "El Salvador", "Guatemala", "Honduras", "México",
       "Paraguay", "Perú", "Panamá", "Uruguay", "Venezuela", "RD-LATINO", None, None)


def _fila(fecha, **valores):
    """Fila con 1.0 en cada serie salvo las que se pisan por encabezado (`Argentina=7.87`)."""
    celdas = {h: 1.0 for h in HDR[1:] if h}
    celdas.update({k.replace("_", " "): v for k, v in valores.items()})
    return (dt.datetime.combine(fecha, dt.time()),) + tuple(
        celdas.get(h) if h else None for h in HDR[1:])


def _planilla(*filas, hdr=HDR, titulo=TITULO):
    vacia = (None,) * len(hdr)
    return [titulo + (None,) * (len(hdr) - 1), hdr, *filas, vacia, vacia]


class ParseTest(unittest.TestCase):
    def test_convierte_a_puntos_basicos(self):
        d = source.parse_filas(_planilla(_fila(D(2026, 11, 3), Argentina=7.87, Venezuela=645.22789)))
        self.assertEqual(d.valores["argentina"], {D(2026, 11, 3): 787.0})
        self.assertEqual(d.valores["venezuela"][D(2026, 11, 3)], 64522.79)

    def test_redondea_a_dos_decimales(self):
        self.assertEqual(source.a_puntos_basicos(2.10117), 210.12)
        self.assertEqual(source.a_puntos_basicos(1), 100.0)

    def test_na_y_vacias_no_generan_fila(self):
        d = source.parse_filas(_planilla(
            _fila(D(2007, 10, 29), Bolivia="N/A", Paraguay=" n/a ", Honduras=None),
            _fila(D(2013, 2, 28), Bolivia=4.5)))
        self.assertEqual(d.valores["bolivia"], {D(2013, 2, 28): 450.0})
        self.assertEqual(d.valores["paraguay"], {D(2013, 2, 28): 100.0})
        self.assertEqual(d.na, 3)
        self.assertEqual(d.invalidas, [])

    def test_rd_latino_y_columnas_sin_encabezado_se_ignoran(self):
        fila = _fila(D(2024, 10, 25))[:-2] + (3.99, 231.95)  # números sueltos sin encabezado
        d = source.parse_filas(_planilla(fila))
        self.assertEqual(set(d.valores), set(config.SLUGS))
        self.assertNotIn("rd_latino", d.valores)
        self.assertEqual(d.desconocidas, [])
        self.assertEqual(len(d.valores), 19)

    def test_filas_vacias_finales_y_fechas(self):
        d = source.parse_filas(_planilla(_fila(D(2026, 11, 2)), _fila(D(2026, 11, 3))))
        self.assertEqual(d.fechas, [D(2026, 11, 2), D(2026, 11, 3)])

    def test_encabezados_sin_acento_o_con_espacios_matchean(self):
        hdr = tuple({"México": "Mexico", "Perú": " PERU ", "Costa Rica": "Costa  Rica"}.get(h, h)
                    for h in HDR)
        d = source.parse_filas(_planilla(_fila(D(2026, 11, 3)), hdr=hdr))
        self.assertIn("mexico", d.valores)
        self.assertIn("peru", d.valores)
        self.assertIn("costa_rica", d.valores)

    def test_no_finitos_son_celdas_invalidas(self):
        d = source.parse_filas(_planilla(
            _fila(D(2026, 11, 3), Brasil=float("nan"), Chile=float("inf"), **{"Perú": float("-inf")})))
        self.assertEqual(sorted(h for _, h, _ in d.invalidas), ["Brasil", "Chile", "Perú"])
        for serie in ("brasil", "chile", "peru"):
            self.assertEqual(d.valores[serie], {})
        with self.assertRaises(ValueError):
            source.a_puntos_basicos(float("nan"))

    def test_celda_con_texto_se_saltea_e_informa(self):
        d = source.parse_filas(_planilla(_fila(D(2026, 8, 26), Brasil="`")))
        self.assertEqual(d.invalidas, [(D(2026, 8, 26), "Brasil", "`")])
        self.assertEqual(d.valores["brasil"], {})

    def test_muchas_celdas_con_texto_es_formato_nuevo(self):
        filas = [_fila(D(2026, 1, 1) + dt.timedelta(days=i), Argentina="7,87")
                 for i in range(source.MAX_INVALIDAS + 1)]
        with self.assertRaisesRegex(source.FormatoInesperado, "texto en vez de número"):
            source.parse_filas(_planilla(*filas))


class ValidacionTest(unittest.TestCase):
    def test_falta_un_encabezado(self):
        hdr = tuple(h for h in HDR if h != "Uruguay")
        with self.assertRaisesRegex(source.FormatoInesperado, "Uruguay"):
            source.parse_filas(_planilla(hdr=hdr))

    def test_encabezado_renombrado(self):
        hdr = tuple("Rep. Dominicana" if h == "REP DOM" else h for h in HDR)
        with self.assertRaisesRegex(source.FormatoInesperado, "REP DOM"):
            source.parse_filas(_planilla(_fila(D(2026, 11, 3)), hdr=hdr))

    def test_falta_rd_latino_tambien_corta(self):
        hdr = tuple(None if h == "RD-LATINO" else h for h in HDR)
        with self.assertRaisesRegex(source.FormatoInesperado, "RD-LATINO"):
            source.parse_filas(_planilla(_fila(D(2026, 11, 3)), hdr=hdr))

    def test_columna_nueva_no_se_ingesta_pero_se_devuelve(self):
        hdr = HDR[:-2] + ("Jamaica", None)
        fila = _fila(D(2026, 11, 3))[:-2] + (2.5, None)
        d = source.parse_filas(_planilla(fila, hdr=hdr))
        self.assertEqual(d.desconocidas, ["Jamaica"])
        self.assertNotIn("jamaica", d.valores)
        self.assertEqual(d.valores["argentina"], {D(2026, 11, 3): 100.0})

    def test_titulo_de_otro_indice(self):
        with self.assertRaisesRegex(source.FormatoInesperado, "título"):
            source.parse_filas(_planilla(_fila(D(2026, 11, 3)), titulo=("EMBI+ Subindices",)))

    def test_sin_fila_de_encabezados(self):
        with self.assertRaisesRegex(source.FormatoInesperado, "encabezados"):
            source.parse_filas([TITULO, ("Date", "Global")])

    def test_encabezado_repetido(self):
        hdr = HDR[:-2] + ("Argentina", None)
        with self.assertRaisesRegex(source.FormatoInesperado, "repetido"):
            source.parse_filas(_planilla(hdr=hdr))

    def test_fecha_repetida(self):
        with self.assertRaisesRegex(source.FormatoInesperado, "repetida"):
            source.parse_filas(_planilla(_fila(D(2026, 11, 3)), _fila(D(2026, 11, 3))))

    def test_fecha_que_no_es_fecha(self):
        fila = ("03/11/2026",) + _fila(D(2026, 11, 3))[1:]
        with self.assertRaisesRegex(source.FormatoInesperado, "no es una fecha"):
            source.parse_filas(_planilla(fila))

    def test_fila_con_datos_sin_fecha(self):
        fila = (None,) + _fila(D(2026, 11, 3))[1:]
        with self.assertRaisesRegex(source.FormatoInesperado, "sin fecha"):
            source.parse_filas(_planilla(fila))

    def test_planilla_sin_datos(self):
        with self.assertRaisesRegex(source.FormatoInesperado, "ningún dato"):
            source.parse_filas(_planilla())


class XlsxTest(unittest.TestCase):
    def _xlsx(self, filas, hojas=1) -> bytes:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Serie Histórica"
        for f in filas:
            ws.append(list(f))
        for i in range(hojas - 1):
            wb.create_sheet(f"otra{i}")
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    def test_parse_de_un_xlsx_real(self):
        blob = self._xlsx(_planilla(_fila(D(2026, 11, 3), Argentina=5.19885, Bolivia="N/A")))
        d = source.parse(blob)
        self.assertEqual(d.valores["argentina"], {D(2026, 11, 3): 519.89})
        self.assertEqual(d.valores["bolivia"], {})

    def test_mas_de_una_hoja_corta(self):
        with self.assertRaisesRegex(source.FormatoInesperado, "una hoja"):
            source.parse(self._xlsx(_planilla(_fila(D(2026, 11, 3))), hojas=2))

    def test_descarga_lleva_cache_buster_y_fuente_no(self):
        with mock.patch.object(source.http, "fetch") as fetch:
            fetch.return_value = mock.Mock(content=b"x")
            source.download()
        url = fetch.call_args.args[0]
        self.assertRegex(url, r"^" + re.escape(source.URL) + r"\?v=\d+$")
        self.assertNotIn("?", source.URL)


class SeedTest(unittest.TestCase):
    def test_seed_de_la_dimension_coincide_con_config(self):
        sql = (Path(run.__file__).parent / "schema.sql").read_text(encoding="utf-8")
        seed = re.findall(r"^\s*\('([a-z_]+)',\s*'([^']+)',\s*'([^']+)',\s*'([a-z]+)',\s*"
                          r"(null|'[A-Z]{3}'),\s*'puntos básicos',\s*(\d+),\s*(\d+)\)", sql, re.M)
        esperado = [(s, h, n, t, f"'{iso}'" if iso else "null", str(i))
                    for i, (h, s, n, t, iso) in enumerate(config.SERIES, start=1)]
        self.assertEqual([(s, h, n, t, iso, o) for s, h, n, t, iso, _, o in seed], esperado)
        # Umbral de frescura (lo lee etl_embi_salud): las 19 series comparten el de 8 días.
        self.assertEqual({dias for *_, dias, _ in seed}, {"8"})


class FakeConn:
    def cursor(self):
        raise AssertionError("cargar no debería tocar la base directamente en este test")


class CargarTest(unittest.TestCase):
    """`run.cargar`: compara contra la base en memoria y escribe sólo lo nuevo o cambiado."""

    def _cargar(self, datos, previos, force=False):
        rep = report.Report("embi", "test")
        with mock.patch.object(run, "_previos", return_value=previos), \
                mock.patch.object(run.db, "bulk_insert", side_effect=lambda conn, **kw: len(kw["rows"])) as bulk, \
                contextlib.redirect_stdout(io.StringIO()):
            run.cargar(FakeConn(), datos, rep, force=force)
        return rep.counts, bulk.call_args.kwargs["rows"]

    def _datos(self):
        return source.parse_filas(_planilla(
            _fila(D(2026, 11, 2), Argentina=5.5, Bolivia="N/A"),
            _fila(D(2026, 11, 3), Argentina=5.6, Bolivia="N/A")))

    def test_primera_carga_todo_nuevo(self):
        counts, filas = self._cargar(self._datos(), {})
        self.assertEqual(counts["nuevos"], 2 * 18)          # 19 series, Bolivia sin dato
        self.assertEqual(counts["leidos"], 36)
        self.assertIn(("argentina", D(2026, 11, 3), 560.0, "definitivo", source.URL), filas)

    def test_segunda_corrida_idempotente(self):
        d = self._datos()
        previos = {(s, f): {"valor": v} for s, serie in d.valores.items() for f, v in serie.items()}
        counts, filas = self._cargar(d, previos)
        self.assertEqual((counts["nuevos"], counts["actualizados"], counts["sin_cambios"]), (0, 0, 36))
        self.assertEqual(filas, [])

    def test_revision_entra_como_actualizado(self):
        d = self._datos()
        previos = {(s, f): {"valor": v} for s, serie in d.valores.items() for f, v in serie.items()}
        previos[("argentina", D(2026, 11, 2))] = {"valor": 549.0}
        counts, filas = self._cargar(d, previos)
        self.assertEqual((counts["nuevos"], counts["actualizados"]), (0, 1))
        self.assertEqual(filas, [("argentina", D(2026, 11, 2), 550.0, "definitivo", source.URL)])

    def test_claves_ausentes_se_informan(self):
        d = self._datos()
        previos = {("argentina", D(2020, 1, 2)): {"valor": 1.0}}
        counts, _ = self._cargar(d, previos)
        self.assertEqual(counts["desaparecidas"], 1)



class MainTest(unittest.TestCase):
    """`run.main` de punta a punta, con la fuente y la base simuladas."""

    def _main(self, argv=(), datos=None, error=None, previos=None):
        conn = mock.Mock()
        get = mock.Mock(side_effect=error) if error else mock.Mock(return_value=datos)
        with mock.patch.object(report, "_FAILURES", []), \
                mock.patch.object(report, "_COUNTS", {}), \
                mock.patch.object(run.source, "get_datos", get), \
                mock.patch.object(run.db, "get_conn", return_value=conn), \
                mock.patch.object(run, "_previos", return_value=previos or {}), \
                mock.patch.object(run.db, "bulk_insert",
                                  side_effect=lambda c, **kw: len(kw["rows"])) as bulk, \
                contextlib.redirect_stdout(io.StringIO()):
            run.main(list(argv))
            fallas, counts = report.failures(), report.counts()
        conn.close.assert_called_once()
        filas = [r for call in bulk.call_args_list for r in call.kwargs["rows"]]
        return fallas, counts, filas

    def _datos(self, planilla=None):
        return source.parse_filas(planilla or _planilla(_fila(D(2026, 11, 3), Argentina=7.87)))

    def test_formato_inesperado_es_falla_y_no_carga(self):
        fallas, counts, filas = self._main(error=source.FormatoInesperado("faltan encabezados"))
        self.assertEqual(len(fallas), 1)
        self.assertIn("validación de la planilla", fallas[0])
        self.assertEqual(filas, [])
        self.assertEqual(counts["leidos"], 0)

    def test_descarga_caida_es_falla_y_no_carga(self):
        fallas, counts, filas = self._main(error=ConnectionError("timeout"))
        self.assertEqual(len(fallas), 1)
        self.assertIn("bajando/parseando", fallas[0])
        self.assertEqual(filas, [])

    def test_columna_nueva_es_falla_pero_carga_las_conocidas(self):
        hdr = HDR[:-2] + ("Jamaica", None)
        fila = _fila(D(2026, 11, 3), Argentina=7.87)[:-2] + (2.5, None)
        fallas, counts, filas = self._main(datos=self._datos(_planilla(fila, hdr=hdr)))
        self.assertEqual(len(fallas), 1)
        self.assertIn("Jamaica", fallas[0])
        self.assertEqual(counts["nuevos"], 19)
        self.assertIn(("argentina", D(2026, 11, 3), 787.0, "definitivo", source.URL), filas)
        self.assertFalse(any(f[0] == "jamaica" for f in filas))

    def test_corrida_normal_sin_fallas(self):
        fallas, counts, filas = self._main(datos=self._datos())
        self.assertEqual(fallas, [])
        self.assertEqual((counts["nuevos"], len(filas)), (19, 19))

    def test_force_reinserta_todas_las_claves(self):
        d = self._datos()
        previos = {(s, f): {"valor": v} for s, serie in d.valores.items() for f, v in serie.items()}
        _, counts, filas = self._main(datos=d, previos=previos)
        self.assertEqual((counts["sin_cambios"], len(filas)), (19, 0))
        fallas, counts, filas = self._main(["--force"], datos=d, previos=previos)
        self.assertEqual(fallas, [])
        self.assertEqual((counts["actualizados"], counts["nuevos"], counts["sin_cambios"]), (19, 0, 0))
        self.assertEqual(len(filas), 19)


if __name__ == "__main__":
    unittest.main()
