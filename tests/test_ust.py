"""Tests offline del dataset `ust` (curva par diaria del Tesoro de EEUU). Sin red y sin base.

Los CSV de prueba tienen la forma real: `Date` MM/DD/YYYY, plazos con nombres que cambian según el
año ("1.5 Month" desde 2025) y filas del día más reciente al más viejo.
"""
from __future__ import annotations

import datetime as dt
import decimal
import unittest
import unittest.mock

import requests

from etl.datasets.ust import run, source

D = dt.date
CSV_2026 = (
    'Date,"1 Mo","1.5 Month","2 Mo","3 Mo","4 Mo","6 Mo","1 Yr","2 Yr","3 Yr","5 Yr","7 Yr",'
    '"10 Yr","20 Yr","30 Yr"\n'
    "11/16/2026,4.10,4.19,4.27,4.34,4.33,4.42,4.62,4.83,4.87,4.93,5.01,5.12,5.51,5.46\n"
    "11/13/2026,4.10,4.18,4.26,4.32,4.34,4.42,4.65,4.88,4.92,4.98,5.05,5.15,5.52,5.47\n"
)
CSV_2020 = (
    'Date,"1 Mo","2 Mo","3 Mo","6 Mo","1 Yr","2 Yr","3 Yr","5 Yr","7 Yr","10 Yr","20 Yr","30 Yr"\n'
    "12/31/2020,0.08,0.08,0.09,0.09,0.10,0.13,0.17,0.36,0.65,0.93,1.45,1.65\n"
)


class ParseTest(unittest.TestCase):
    def test_columnas_por_nombre_y_porcentaje(self):
        d = source.parse(CSV_2026, 2026)
        self.assertEqual(d.valores[(2, D(2026, 11, 16))], decimal.Decimal("4.83"))
        self.assertEqual(d.valores[(5, D(2026, 11, 16))], decimal.Decimal("4.93"))
        self.assertEqual(d.valores[(10, D(2026, 11, 13))], decimal.Decimal("5.15"))
        self.assertEqual(d.valores[(30, D(2026, 11, 13))], decimal.Decimal("5.47"))
        self.assertEqual(len(d.valores), 8)
        self.assertEqual(d.fechas, [D(2026, 11, 13), D(2026, 11, 16)])

    def test_otro_juego_de_columnas(self):
        d = source.parse("﻿" + CSV_2020, 2020)
        self.assertEqual(d.valores[(10, D(2020, 12, 31))], decimal.Decimal("0.93"))
        self.assertEqual(d.valores[(30, D(2020, 12, 31))], decimal.Decimal("1.65"))

    def test_celdas_vacias_no_generan_fila(self):
        csv = CSV_2020 + "12/30/2020,0.06,0.06,0.08,0.09,0.12,,0.17,N/A,0.66,0.93,1.46,\n"
        d = source.parse(csv, 2020)
        self.assertNotIn((2, D(2020, 12, 30)), d.valores)
        self.assertNotIn((5, D(2020, 12, 30)), d.valores)
        self.assertNotIn((30, D(2020, 12, 30)), d.valores)
        self.assertIn((10, D(2020, 12, 30)), d.valores)
        self.assertEqual(d.vacias, 3)

    def test_cuerpo_vacio_es_anio_sin_datos(self):
        d = source.parse("", 2027)
        self.assertEqual(d.valores, {})

    def test_texto_desconocido_corta(self):
        csv = CSV_2020 + "12/30/2020,0.06,0.06,0.08,0.09,0.12,abc,0.17,0.37,0.66,0.93,1.46,1.66\n"
        with self.assertRaisesRegex(source.FormatoInesperado, "no numérico"):
            source.parse(csv, 2020)

    def test_falta_tenor_corta(self):
        csv = CSV_2020.replace('"30 Yr"', '"30 Year"')
        with self.assertRaisesRegex(source.FormatoInesperado, "30 Yr"):
            source.parse(csv, 2020)

    def test_html_en_vez_de_csv_corta(self):
        with self.assertRaises(source.FormatoInesperado):
            source.parse("<html><body>error</body></html>", 2020)

    def test_fecha_de_otro_anio_o_repetida_corta(self):
        with self.assertRaisesRegex(source.FormatoInesperado, "fuera del año"):
            source.parse(CSV_2020, 2021)
        with self.assertRaisesRegex(source.FormatoInesperado, "repetida"):
            source.parse(CSV_2020 + CSV_2020.splitlines()[1] + "\n", 2020)


class AniosTest(unittest.TestCase):
    def test_incremental(self):
        self.assertEqual(run.anios_a_bajar(D(2026, 11, 16)), [2026])
        self.assertEqual(run.anios_a_bajar(D(2027, 1, 10)), [2026, 2027])
        self.assertEqual(run.anios_a_bajar(D(2027, 1, 11)), [2027])

    def test_backfill_y_anio(self):
        self.assertEqual(run.anios_a_bajar(D(2026, 11, 16), desde=2020),
                         [2020, 2021, 2022, 2023, 2024, 2025, 2026])
        self.assertEqual(run.anios_a_bajar(D(2026, 11, 16), anio=2023), [2023])


class DownloadTest(unittest.TestCase):
    """URL de archivo anual (desde 2026-12-01) y 404 = año todavía no publicado."""

    @staticmethod
    def _404():
        resp = requests.Response()
        resp.status_code = 404
        return requests.HTTPError("404 Client Error", response=resp)

    def test_url_archivo_anual(self):
        self.assertTrue(source.url(2026).endswith(
            "/daily-treasury-rate-archives/par-yield-curve-rates-2026.csv"))

    def test_404_del_anio_en_curso_es_vacio(self):
        with unittest.mock.patch.object(source.http, "fetch", side_effect=self._404()):
            self.assertEqual(source.download(2027, hoy=D(2027, 1, 1)), "")

    def test_404_de_anio_pasado_corta(self):
        with unittest.mock.patch.object(source.http, "fetch", side_effect=self._404()):
            with self.assertRaises(requests.HTTPError):
                source.download(2023, hoy=D(2026, 12, 2))


if __name__ == "__main__":
    unittest.main()
