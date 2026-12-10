"""Parser de la planilla de balanza del INDEC ante columnas corridas (source_xls)."""
import unittest
import unittest.mock

import xlrd

from etl.datasets.datos_gob import source_xls as sx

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
        return sx._parse_cuadro(URL, hoja, columnas, encabezados, UNIDAD)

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


if __name__ == "__main__":
    unittest.main()
