"""Tests offline de bcra_depositos: fecha AAAAMMDD, rótulos, parseo de hoja e identidad.

Sin red ni base: la hoja se arma como matriz (`source.Grilla`) con la geometría de dep2026.xls
(códigos en la fila 25, título del bloque en la 15, rótulos en 16-24, datos desde la 26).
"""
from __future__ import annotations

import datetime as dt
import unittest

from etl.datasets.bcra_depositos import run, source

D = dt.date

TIT_TOT = ("DEPOSITOS Y OBLIGACIONES DE Y CON EL SECTOR PUBLICO EN MONEDAS NACIONAL Y "
           "EXTRANJERA, Serie_diaria (1), saldos en millones de pesos")
TIT_ML = ("DEPOSITOS Y OBLIGACIONES DE Y CON EL SECTOR PUBLICO EN MONEDA NACIONAL, Serie_diaria "
          "(1), saldos en millones de pesos")
TIT_ME = ("DEPOSITOS Y OBLIGACIONES DE Y CON EL SECTOR PUBLICO EN MONEDA EXTRANJERA, "
          "Serie_diaria (1), saldos en millones de dólares estadounidenses")


def hoja(filas_datos: list[list]) -> source.Grilla:
    """Sector_público mínimo: col 3-5 bloque total, 6 ML, 7 ME, 8 vacía, 9 tipo de cambio."""
    n = 10
    celdas = [[""] * n for _ in range(26)]
    celdas[15][3], celdas[15][6], celdas[15][7] = TIT_TOT, TIT_ML, TIT_ME
    celdas[17][0] = "Fecha"
    celdas[17][3] = "Depósitos"          # combinada 3..5 (ver abajo)
    celdas[18][3] = "Total"
    celdas[18][4] = "De efectivo"
    celdas[19][4] = "Plazo fijo"
    celdas[20][4] = "Total (2)"
    celdas[20][5] = "De 30  a 59 días"
    celdas[17][6] = "Depósitos"
    celdas[18][6] = "Total"
    celdas[17][7] = "´Depósitos"
    celdas[18][7] = "Total"
    celdas[17][9] = "Tipo de cambio de referencia  1 u$s = (2)"
    codigos = ["dep000", "", "", "deppub001", "deppub009", "deppub012", "deppub049",
               "deppub097", "deppub004", "dep218"]
    celdas[25] = codigos
    celdas += filas_datos
    # "Depósitos" combinada sobre 3..5 en la fila 17; "Plazo fijo" sobre 4..5 en la 19.
    return source.Grilla(celdas, [(17, 18, 3, 6), (19, 20, 4, 6)])


class Fecha(unittest.TestCase):
    def test_dias_terminados_en_cero(self):
        # El ETL viejo hacía rstrip('.0') y convertía 20260930.0 en "2026093".
        self.assertEqual(source.parse_fecha(20260930.0), D(2026, 9, 30))
        self.assertEqual(source.parse_fecha(20261210.0), D(2026, 12, 10))
        self.assertEqual(source.parse_fecha(20261220), D(2026, 12, 20))
        self.assertEqual(source.parse_fecha("20260930"), D(2026, 9, 30))
        self.assertEqual(source.parse_fecha("20260930.0"), D(2026, 9, 30))

    def test_vacia(self):
        self.assertIsNone(source.parse_fecha(""))
        self.assertIsNone(source.parse_fecha("  "))

    def test_invalidas(self):
        for v in (2026093.0, 20261301.0, 20260930.5, "30/09/2026", 45930.0):
            with self.assertRaises(source.FormatoInesperado, msg=repr(v)):
                source.parse_fecha(v)


class Rotulos(unittest.TestCase):
    def test_limpiar(self):
        self.assertEqual(source.limpiar("Acepta-ciones"), "Aceptaciones")
        self.assertEqual(source.limpiar("´Depósitos"), "Depósitos")
        self.assertEqual(source.limpiar("Total (2)"), "Total")
        self.assertEqual(source.limpiar("De 7  a 13 días"), "De 7 a 13 días")

    def test_moneda_unidad(self):
        self.assertEqual(source.moneda_unidad(TIT_TOT, "x"), ("total", "ARS millones"))
        self.assertEqual(source.moneda_unidad(TIT_ML, "x"), ("ML", "ARS millones"))
        self.assertEqual(source.moneda_unidad(TIT_ME, "x"), ("ME", "USD millones"))
        # dep2000: el bloque total dice sólo "saldos en millones".
        viejo = "TOTAL DE DEPOSITOS Y OBLIGACIONES EN MONEDAS NACIONAL Y EXTRANJERA, saldos en millones"
        self.assertEqual(source.moneda_unidad(viejo, "x"), ("total", "ARS millones"))
        with self.assertRaises(source.FormatoInesperado):
            source.moneda_unidad(TIT_ME.replace("dólares estadounidenses", "pesos"), "x")
        ni = "DEPOSITOS, entidades no informantes, participación sobre el total informado, en %"
        self.assertEqual(source.moneda_unidad(TIT_ME, ni + " > En moneda extranjera > Total"),
                         ("ME", "porcentaje"))


class ParseHoja(unittest.TestCase):
    def setUp(self):
        self.g = hoja([
            [20260929.0, "", "", 100.0, 40.0, 5.0, 80.0, 0.01, "", 2000.0],
            [20260930.0, "", "", 110.0, 44.0, 6.0, 90.0, 0.01, "", 2000.0],
            ["", "", "", "", "", "", "", "", "", 0.0],
        ])

    def test_datos_y_fechas(self):
        datos, cat, tc = source.parse_hoja(self.g, "publico")
        self.assertEqual(datos["deppub001"], {D(2026, 9, 29): 100.0, D(2026, 9, 30): 110.0})
        self.assertEqual(datos["deppub004"], {})
        self.assertNotIn("dep218", datos)
        self.assertEqual(tc, {D(2026, 9, 29): 2000.0, D(2026, 9, 30): 2000.0})

    def test_catalogo(self):
        _, cat, _ = source.parse_hoja(self.g, "publico")
        self.assertEqual(cat["deppub001"]["rotulo"], "Depósitos > Total")
        self.assertEqual(cat["deppub009"]["rotulo"], "Depósitos > De efectivo > Plazo fijo > Total")
        self.assertEqual(cat["deppub012"]["rotulo"],
                         "Depósitos > De efectivo > Plazo fijo > De 30 a 59 días")
        self.assertEqual((cat["deppub049"]["moneda"], cat["deppub049"]["unidad"]),
                         ("ML", "ARS millones"))
        self.assertEqual((cat["deppub097"]["moneda"], cat["deppub097"]["unidad"],
                          cat["deppub097"]["rotulo"]), ("ME", "USD millones", "Depósitos > Total"))
        self.assertIsNone(cat["deppub004"]["rotulo"])
        self.assertFalse(cat["deppub004"]["con_datos"])

    def test_identidad(self):
        datos, _, tc = source.parse_hoja(self.g, "publico")
        # 80 + 0,01 x 2000 = 100 y 90 + 20 = 110: cierra.
        self.assertEqual(source.identidad(datos, tc, "publico"), [])
        datos["deppub001"][D(2026, 9, 30)] = 150.0
        malos = source.identidad(datos, tc, "publico")
        self.assertEqual(len(malos), 1)
        self.assertTrue(malos[0].startswith("2026-09-30"))

    def test_sin_dep000_falla(self):
        self.g.celdas[25][0] = "fecha"
        with self.assertRaises(source.FormatoInesperado):
            source.parse_hoja(self.g, "publico")

    def test_codigo_repetido_falla(self):
        self.g.celdas[25][5] = "deppub009"
        with self.assertRaises(source.FormatoInesperado):
            source.parse_hoja(self.g, "publico")


class NoInformantes(unittest.TestCase):
    """Columnas % de no informantes con su propia fecha (segundo dep000), ubicada por código."""

    def grilla(self, con_fecha_ni: bool) -> source.Grilla:
        celdas = [[""] * 6 for _ in range(26)]
        celdas[15][1] = TIT_TOT.replace("SECTOR PUBLICO", "TOTAL")
        celdas[17][1] = "Depósitos"
        celdas[18][1] = "Total"
        celdas[15][4] = "Participación de entidades no informantes en moneda nacional"
        celdas[17][4] = "% no informantes"
        celdas[25] = ["dep000", "deptot001", "", "dep000" if con_fecha_ni else "", "deptot140",
                      "dep218"]
        celdas += [[20260929.0, 100.0, "", 20260929.0, 1.5, 1.0],
                   [20260930.0, 110.0, "", 20260929.0, 1.6, 1.0]]
        return source.Grilla(celdas, [])

    def test_fecha_propia(self):
        datos, cat, _ = source.parse_hoja(self.grilla(True), "total")
        self.assertEqual(datos["deptot001"], {D(2026, 9, 29): 100.0, D(2026, 9, 30): 110.0})
        # El 30/9 la fecha propia no coincide con la de la fila: no se toma.
        self.assertEqual(datos["deptot140"], {D(2026, 9, 29): 1.5})
        self.assertEqual(cat["deptot140"]["unidad"], "porcentaje")

    def test_sin_fecha_propia_falla(self):
        with self.assertRaises(source.FormatoInesperado):
            source.parse_hoja(self.grilla(False), "total")


class Corrida(unittest.TestCase):
    def test_anios(self):
        self.assertEqual(run.anios_a_correr(vacia=False, todo=False, anios=None,
                                            hoy=D(2026, 12, 14)), [2026])
        self.assertEqual(run.anios_a_correr(vacia=False, todo=False, anios=None,
                                            hoy=D(2027, 1, 5)), [2026, 2027])
        todos = run.anios_a_correr(vacia=True, todo=False, anios=None, hoy=D(2026, 12, 14))
        self.assertEqual((todos[0], todos[-1], len(todos)), (2000, 2026, 27))
        self.assertEqual(run.anios_a_correr(vacia=True, todo=False, anios=[2016, 2016],
                                            hoy=D(2026, 12, 14)), [2016])

    def test_comparar(self):
        datos = {"deppub001": {D(2026, 9, 29): 1.0, D(2026, 9, 30): 2.0}}
        filas, cuenta = run.comparar(datos, {("deppub001", D(2026, 9, 29)): 1.0})
        self.assertEqual(filas, [("deppub001", D(2026, 9, 30), 2.0)])
        self.assertEqual(cuenta, {"nuevo": 1, "actualizado": 0, "sin_cambios": 1, "borrado": 0})

    def test_comparar_cambio_y_borrado(self):
        datos = {"deppub001": {D(2026, 9, 29): 1.5}}
        previos = {("deppub001", D(2026, 9, 29)): 1.0, ("deppub001", D(2026, 9, 30)): 2.0,
                   ("deppub009", D(2026, 9, 29)): 3.0,
                   ("deppub012", D(2026, 9, 29)): None}   # ya borrado: no se repite
        filas, cuenta = run.comparar(datos, previos)
        self.assertEqual(filas, [("deppub001", D(2026, 9, 29), 1.5),
                                 ("deppub001", D(2026, 9, 30), None)])
        # deppub009 no vino entera: falla de la fuente, no borrado (lo informa el run).
        self.assertEqual(cuenta, {"nuevo": 0, "actualizado": 1, "sin_cambios": 0, "borrado": 1})
        # Un dato que reaparece tras el borrado vuelve como actualizado.
        filas, cuenta = run.comparar({"deppub012": {D(2026, 9, 29): 4.0}},
                                     {("deppub012", D(2026, 9, 29)): None})
        self.assertEqual((filas, cuenta["actualizado"]), ([("deppub012", D(2026, 9, 29), 4.0)], 1))


if __name__ == "__main__":
    unittest.main()


class SerieVacia(unittest.TestCase):
    def test_serie_entera_vacia_no_se_borra(self):
        from etl.datasets.bcra_depositos import run
        import datetime as dt
        f = dt.date(2026, 1, 31)
        filas, cuenta = run.comparar({'dep001': {}}, {('dep001', f): 1.0})
        self.assertEqual(filas, [])
        self.assertEqual(cuenta["borrado"], 0)
