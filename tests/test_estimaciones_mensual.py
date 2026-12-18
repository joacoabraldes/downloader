"""Tests del parser de estimaciones_mensual (rótulos del encabezado de las tablitas)."""
import unittest

from etl.datasets.estimaciones_mensual import source


class Encabezado(unittest.TestCase):
    def test_mes_pegado_al_anio_es_encabezado(self):
        # Errata de MAGyP en el maní dic-2026: "Nov2626" en vez de "Nov 26".
        for t in ("Nov2626", "Nov26", "dic.26", "Sept2026"):
            with self.subTest(t=t):
                self.assertTrue(source._es_encabezado(t.replace(".", "")))

    def test_rotulos_habituales(self):
        for t in ("Campaña", "vs", "Nov", "26", "25/26"):
            with self.subTest(t=t):
                self.assertTrue(source._es_encabezado(t))

    def test_prosa_no_es_encabezado(self):
        for t in ("Superficie", "novedades", "mani2026x", "abc26", "420.000"):
            with self.subTest(t=t):
                self.assertFalse(source._es_encabezado(t))


if __name__ == "__main__":
    unittest.main()
