"""Parser de planillas del INDEC (source_xls): balanza ante columnas corridas y, desde el
2026-12-10, los formatos de ISAC/IPI (año y mes en otras columnas, subencabezado, desest, base en
el título), supermercados (.xlsx con fechas) y centros de compras (número de serie de Excel)."""
import datetime as dt
import io
import unittest
import unittest.mock

import openpyxl
import xlrd

from etl.core import report
from etl.datasets.datos_gob import run
from etl.datasets.datos_gob import source_xls as sx

D = dt.date

COLUMNAS = {2: "expo_total", 7: "impo_total", 12: "saldo_total"}
ENCABEZADOS = {2: "Exportaciones", 7: "Importaciones", 12: "Saldo"}
UNIDAD = "Millones de dólares"
URL = "https://example.invalid/balanmensual.xls"


def _c(v):
    if v is None or v == "":
        return xlrd.sheet.Cell(xlrd.XL_CELL_EMPTY, "")
    if isinstance(v, (int, float)):
        return xlrd.sheet.Cell(xlrd.XL_CELL_NUMBER, float(v))
    return xlrd.sheet.Cell(xlrd.XL_CELL_TEXT, v)


class Hoja:
    """Lo mínimo de xlrd.Sheet: filas de largo variable y `cell` que revienta fuera de rango."""

    def __init__(self, filas):
        self._filas = [[_c(v) for v in f] for f in filas]
        self.nrows = len(self._filas)

    def row_len(self, r):
        return len(self._filas[r])

    def cell(self, r, c):
        return self._filas[r][c]  # IndexError fuera de rango, como xlrd


def _planilla(col_saldo: int, meses: int = 30, recortar_datos: bool = False):
    """Planilla con 'Saldo' en `col_saldo` (11 = nov-2026, 12 = oct-2026)."""
    ancho = col_saldo + 1

    def fila(**vals):
        f = [""] * ancho
        for c, v in vals.items():
            f[int(c[1:])] = v
        return f

    filas = [fila(c0="Balanza comercial"), fila(),
             fila(c0="Período", c2="Exportaciones", c7="Importaciones", **{f"c{col_saldo}": "Saldo"}),
             fila(c2="Total mensual", c7="Total mensual"),
             fila(c2=UNIDAD, c7=UNIDAD, **{f"c{col_saldo}": UNIDAD}), fila()]
    nombres = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto",
               "Septiembre", "Octubre", "Noviembre", "Diciembre"]
    for i in range(meses):
        anio, m = 2020 + i // 12, i % 12
        expo, impo = 1000.0 + i, 600.0 + i
        f = fila(c1=nombres[m], c2=expo, c7=impo, **{f"c{col_saldo}": expo - impo})
        if m == 0:
            f[0] = str(anio)
        if recortar_datos:  # fila de datos más corta que el encabezado: el saldo no está
            f = f[:col_saldo]
        filas.append(f)
    return Hoja(filas)


class ColumnaCorridaTest(unittest.TestCase):
    def setUp(self):
        mock = unittest.mock.patch.object(sx, "MIN_MESES", 12)  # planillas de 30 meses
        mock.start()
        self.addCleanup(mock.stop)

    def _parse(self, hoja, columnas=COLUMNAS, encabezados=ENCABEZADOS):
        series, desest, desc = sx._parse_cuadro(
            URL, hoja, {"columnas": columnas, "encabezados": encabezados, "unidad": UNIDAD})
        self.assertEqual(desest, {})
        return series, desc

    def test_config_coincide_sin_aviso(self):
        series, desc = self._parse(_planilla(12))
        self.assertEqual(len(series["saldo_total"]), 30)
        self.assertFalse([d for d in desc if "corrida" in d])

    def test_saldo_vuelve_a_col11_se_sigue_por_encabezado(self):
        series, desc = self._parse(_planilla(11))
        self.assertIn("columna 'Saldo' corrida: col 12 -> col 11", desc)
        for (f, e, _), (_, i, _), (_, s, _) in zip(series["expo_total"], series["impo_total"],
                                                    series["saldo_total"]):
            self.assertAlmostEqual(s, e - i)

    def test_config_vieja_col11_con_saldo_en_col12(self):
        series, desc = self._parse(_planilla(12), {2: "expo_total", 7: "impo_total", 11: "saldo_total"},
                                   {2: "Exportaciones", 7: "Importaciones", 11: "Saldo"})
        self.assertIn("columna 'Saldo' corrida: col 11 -> col 12", desc)
        self.assertEqual(len(series["saldo_total"]), 30)

    def test_encabezado_ausente_es_value_error(self):
        hoja = _planilla(11)
        hoja._filas[2][11] = _c("Saldo comercial")
        with self.assertRaisesRegex(ValueError, "encabezado 'Saldo'"):
            self._parse(hoja)

    def test_encabezado_duplicado_es_value_error(self):
        hoja = _planilla(12)
        hoja._filas[2][11] = _c("Saldo")
        hoja._filas[2][12] = _c("")
        hoja._filas[2][10] = _c("Saldo")
        with self.assertRaisesRegex(ValueError, "aparece en \\[10, 11\\]"):
            self._parse(hoja)

    def test_filas_cortas_no_tiran_index_error(self):
        # Encabezado completo pero filas de datos sin la columna: unidad presente, valores vacíos.
        series, _ = self._parse(_planilla(12, recortar_datos=True))
        self.assertEqual(series["saldo_total"], [])
        self.assertEqual(len(series["expo_total"]), 30)

    def test_celda_fuera_de_rango_es_vacia(self):
        hoja = Hoja([["a", "b"]])
        self.assertEqual(sx._celda(hoja, 0, 5).ctype, xlrd.XL_CELL_EMPTY)



NOMBRES = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto",
           "Septiembre", "Octubre", "Noviembre", "Diciembre"]

# Recorte con la forma del Cuadro 1 de sh_ipi_manufacturero_2026.xls (2026-12-10): 'Período' en
# col0, año en col1, mes en col2, serie original en col3 y desest en col7.
IPI = {
    "hoja": "Cuadro 1",
    "titulo": "base 2004=100",
    "col_anio": 1,
    "col_mes": 2,
    "columnas": {3: "ipi_manufacturero"},
    "desest": {7: "ipi_manufacturero"},
    "encabezados": {3: ("Serie original", "Nivel general"),
                    7: ("Serie desestacionalizada (1)", "Nivel general")},
    "unidad": "Números índice",
    "min_meses": 12,
}


def _hoja_ipi(meses=24, titulo="Cuadro 1. IPI manufacturero nivel general. Serie original, "
              "desestacionalizada y tendencia-ciclo, base 2004=100, en números índice"):
    filas = [[titulo], [], [],
             ["Período", "", "", "Serie original", "Variación porcentual", "", "",
              "Serie desestacionalizada (1)"],
             ["", "", "", "Nivel general", "Variación porcentual", "", "", "Nivel general"],
             ["", "", "", "", "respecto al mismo mes del año anterior"],
             ["", "", "", "Números índice", "%", "", "", "Números índice"], []]
    for i in range(meses):
        anio, m = 2025 + i // 12, i % 12
        f = ["", "", NOMBRES[m], 100.0 + i, "///", "", "", 200.0 + i]
        if m == 0:
            f[1] = f"{anio}*" if anio == 2026 else float(anio)
        filas.append(f)
    filas += [["(1) Cuando se realiza un ajuste estacional..."], ["Fuente: INDEC."]]
    return Hoja(filas)


class FormatoIsacIpiTest(unittest.TestCase):
    def test_anio_y_mes_en_otras_columnas_con_desest(self):
        series, desest, desc = sx._parse_cuadro(URL, _hoja_ipi(), IPI)
        obs = series["ipi_manufacturero"]
        self.assertEqual(len(obs), 24)
        self.assertEqual(obs[0], (D(2025, 1, 1), 100.0, "definitivo"))
        # '2026*': todo el año provisorio
        self.assertEqual(obs[12], (D(2026, 1, 1), 112.0, "provisorio"))
        self.assertEqual(desest["ipi_manufacturero"][-1], (D(2026, 12, 1), 223.0))
        self.assertEqual(desc, [])

    def test_subencabezado_faltante_es_value_error(self):
        hoja = _hoja_ipi()
        hoja._filas[4][3] = _c("Alimentos y bebidas")
        with self.assertRaisesRegex(ValueError, "falta el subencabezado 'Nivel general'"):
            sx._parse_cuadro(URL, hoja, IPI)

    def test_espacios_internos_no_rompen_el_encabezado(self):
        # ISAC escribe 'ISAC     nivel general' en la desest y 'ISAC nivel general' al lado.
        hoja = _hoja_ipi()
        hoja._filas[4][7] = _c("    Nivel     general")
        series, desest, _ = sx._parse_cuadro(URL, hoja, IPI)
        self.assertEqual(len(desest["ipi_manufacturero"]), 24)

    def test_cambio_de_base_es_value_error(self):
        hoja = _hoja_ipi(titulo="Cuadro 1. IPI manufacturero, base 2023=100")
        with self.assertRaisesRegex(ValueError, "base 2004=100"):
            sx._parse_cuadro(URL, hoja, IPI)

    def test_min_meses_propio(self):
        with self.assertRaisesRegex(ValueError, "mínimo 30"):
            sx._parse_cuadro(URL, _hoja_ipi(), {**IPI, "min_meses": 30})


# Recorte con la forma de CuadroWEB_3 de sh_compras_11_26.xls: fecha como número de serie de
# Excel en col0, total del país en col1, en millones de pesos.
COMPRAS = {
    "col_fecha": 0,
    "titulo": "en millones de pesos",
    "columnas": {1: "ventas_centros_compras"},
    "encabezados": {1: ("Total del país", "Total")},
    "unidad": "Millones de pesos",
    "escala": 1_000_000,
    "min_meses": 3,
}


def _hoja_compras(seriales=(42736.0, 42767.0, 42795.0)):
    filas = [["Ventas totales a precios corrientes por jurisdicción y rubro, en millones de pesos"],
             [],
             ["Período", "Total del país", "", "Ciudad Autónoma de Buenos Aires"],
             ["", "Total", "Indumentaria", "Total"],
             ["", "Millones de pesos", "", "Millones de pesos"], []]
    for i, serial in enumerate(seriales):
        filas.append([serial, 6366.880791 + i, 1.0, 2.0])
    filas += [[], ["Fuente: INDEC. Dirección Nacional de Estadísticas Económicas."]]
    return Hoja(filas)


class FormatoFechaTest(unittest.TestCase):
    def test_numero_de_serie_y_escala(self):
        series, _, _ = sx._parse_cuadro(URL, _hoja_compras(), COMPRAS)
        filas = series["ventas_centros_compras"]
        self.assertEqual([f for f, _, _ in filas], [D(2017, 1, 1), D(2017, 2, 1), D(2017, 3, 1)])
        self.assertAlmostEqual(filas[0][1], 6366880791.0, places=3)
        self.assertEqual({e for *_, e in filas}, {"definitivo"})

    def test_fecha_que_no_es_primero_de_mes_falla(self):
        with self.assertRaisesRegex(ValueError, "no es un primero de mes"):
            sx._parse_cuadro(URL, _hoja_compras((42736.0, 42768.0, 42795.0)), COMPRAS)

    def test_periodo_en_texto_con_datos_falla(self):
        hoja = _hoja_compras()
        hoja._filas[7][0] = _c("feb-17")
        with self.assertRaisesRegex(ValueError, "período ilegible"):
            sx._parse_cuadro(URL, hoja, COMPRAS)

    def test_hueco_falla(self):
        with self.assertRaisesRegex(ValueError, "salto de 2017-01 a 2017-03"):
            sx._parse_cuadro(URL, _hoja_compras((42736.0, 42795.0, 42826.0)), COMPRAS)

    def test_unidad_en_miles_falla(self):
        hoja = _hoja_compras()
        hoja._filas[4][1] = _c("Miles de pesos")
        with self.assertRaisesRegex(ValueError, "no declara la unidad"):
            sx._parse_cuadro(URL, hoja, COMPRAS)


def _xlsx(filas, hoja="Cuadro 3.") -> bytes:
    libro = openpyxl.Workbook()
    ws = libro.active
    ws.title = hoja
    for f in filas:
        ws.append(f)
    buf = io.BytesIO()
    libro.save(buf)
    return buf.getvalue()


class XlsxTest(unittest.TestCase):
    """serie_supermercados.xlsx: fechas como datetime, leído con openpyxl."""

    FILAS = [["Encuesta de Supermercados. Ventas totales a precios corrientes y a precios "
              "constantes, en millones de pesos y variación porcentual."], [None],
             ["Período", "Ventas totales"],
             [None, "a precios corrientes", "a precios constantes"],
             [None, "Millones de pesos"], [None],
             [dt.datetime(2017, 1, 1), 27858.872082890004, 27477.3],
             [dt.datetime(2017, 2, 1), 25994.200168069103, 25223.4],
             [None], ["Fuente: INDEC."]]
    CUADRO = {"hoja": "Cuadro 3.", "col_fecha": 0, "titulo": "en millones de pesos",
              "columnas": {1: "ventas_supermercados"},
              "encabezados": {1: ("Ventas totales", "a precios corrientes")},
              "unidad": "Millones de pesos", "escala": 1_000, "min_meses": 2}

    def test_xlsx_se_lee_igual_que_un_xls(self):
        hoja, datemode = sx._abrir(URL, _xlsx(self.FILAS), "Cuadro 3.")
        series, _, _ = sx._parse_cuadro(URL, hoja, self.CUADRO, datemode)
        filas = series["ventas_supermercados"]
        self.assertEqual(filas[0][0], D(2017, 1, 1))
        self.assertAlmostEqual(filas[0][1], 27858872.08289, places=4)
        self.assertEqual(len(filas), 2)

    def test_hoja_inexistente_es_value_error(self):
        with self.assertRaisesRegex(ValueError, "no tiene la hoja"):
            sx._abrir(URL, _xlsx(self.FILAS, hoja="Otra"), "Cuadro 3.")

    def test_html_con_200_es_value_error(self):
        with self.assertRaisesRegex(ValueError, "no es un .xls ni un .xlsx"):
            sx._abrir(URL, b"<!DOCTYPE html><html>INDEC</html>", None)


def _resp(texto):
    return unittest.mock.Mock(text=texto)


class ResolverArchivoTest(unittest.TestCase):
    CUADRO = {"url": "https://www.indec.gob.ar/Nivel4/Tema/3/1/36",
              "archivo": r"ftp/cuadros/economia/sh_compras_(?P<mes>\d{2})_(?P<anio>\d{2})\.xls\b"}

    def test_gana_el_mas_nuevo(self):
        html = ('<a href="/ftp/cuadros/economia/sh_compras_11_26.xls" target="_blank">'
                '<a href="/ftp/cuadros/economia/sh_compras_10_19.xls" target="_blank">')
        with unittest.mock.patch.object(sx.http, "fetch", return_value=_resp(html)):
            url = sx.resolver_archivo(self.CUADRO)
        self.assertEqual(url, "https://www.indec.gob.ar/ftp/cuadros/economia/sh_compras_11_26.xls")

    def test_link_relativo_y_anio_de_4_digitos(self):
        cuadro = {"url": "https://www.indec.gob.ar/Nivel4/Tema/3/6/14",
                  "archivo": r"ftp/cuadros/economia/sh_ipi_manufacturero_(?P<anio>\d{4})\.xls\b"}
        html = ('<a href="../../ftp/cuadros/economia/sh_ipi_manufacturero_2026.xls">'
                '<a href="../../ftp/cuadros/economia/sh_ipi_manufacturero_2026.xlsx">')
        with unittest.mock.patch.object(sx.http, "fetch", return_value=_resp(html)):
            url = sx.resolver_archivo(cuadro)
        self.assertEqual(url, "https://www.indec.gob.ar/ftp/cuadros/economia/"
                              "sh_ipi_manufacturero_2026.xls")

    def test_sin_link_es_value_error(self):
        with unittest.mock.patch.object(sx.http, "fetch", return_value=_resp("<html></html>")):
            with self.assertRaisesRegex(ValueError, "ningún link"):
                sx.resolver_archivo(self.CUADRO)

    def test_sin_archivo_la_url_es_el_archivo(self):
        self.assertEqual(sx.resolver_archivo({"url": "https://x/balanmensual.xls"}),
                         "https://x/balanmensual.xls")


class DesestDelCuadroTest(unittest.TestCase):
    """La desest oficial que trae la planilla va por el carril desest y no se pide a la API."""

    def test_usa_el_cuadro_y_no_la_api(self):
        conn = unittest.mock.MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        filas = [(D(2026, 9, 1), 115.3), (D(2026, 10, 1), 116.1)]
        del_cuadro = {"ipi_manufacturero": (filas, "https://www.indec.gob.ar/Nivel4/Tema/3/6/14",
                                            "https://x/sh_ipi_manufacturero_2026.xls")}
        with unittest.mock.patch.object(run.source, "get_serie") as api:
            res = run.cargar_desest_oficial(conn, ["ipi_manufacturero"], del_cuadro=del_cuadro)
        api.assert_not_called()
        self.assertEqual(res[0]["status"], "ok")
        self.assertEqual(cur.execute.call_count, 2)
        args = cur.execute.call_args.args[1]
        self.assertEqual(args[3], "https://www.indec.gob.ar/Nivel4/Tema/3/6/14")
        self.assertEqual(args[4].adapted["cuadro"], "https://x/sh_ipi_manufacturero_2026.xls")

    def test_sin_cuadro_cae_a_la_api(self):
        conn = unittest.mock.MagicMock()
        with unittest.mock.patch.object(run.source, "get_serie",
                                        return_value=([(D(2026, 9, 1), 1.0)], [])) as api:
            run.cargar_desest_oficial(conn, ["isac"], del_cuadro={})
        api.assert_called_once_with(run.config.DESEST_OFICIAL["isac"])

    def test_respaldo_no_pisa_meses_de_la_planilla(self):
        conn = unittest.mock.MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchall.return_value = [(D(2026, 9, 1),)]  # sep ya vino de la planilla
        api_filas = [(D(2026, 9, 1), 1.0), (D(2026, 10, 1), 2.0)]
        with unittest.mock.patch.object(run.source, "get_serie", return_value=(api_filas, [])):
            res = run.cargar_desest_oficial(conn, ["isac"], del_cuadro={})
        self.assertEqual(res[0]["n"], 1)
        upserts = [c.args[1] for c in cur.execute.call_args_list if "insert" in c.args[0]]
        self.assertEqual([a[1] for a in upserts], [D(2026, 10, 1)])


class ConfigTest(unittest.TestCase):
    def test_columnas_desest_son_desest_oficial(self):
        for cuadro in run.config.SERIES_XLS.values():
            for serie in cuadro.get("desest", {}).values():
                self.assertIn(serie, run.config.DESEST_OFICIAL)

    def test_cada_columna_tiene_encabezado(self):
        for nombre, cuadro in run.config.SERIES_XLS.items():
            cols = set(cuadro["columnas"]) | set(cuadro.get("desest", {}))
            self.assertEqual(cols, set(cuadro["encabezados"]), nombre)


if __name__ == "__main__":
    unittest.main()
