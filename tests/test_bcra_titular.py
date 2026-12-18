"""Tests offline de bcra_titular: grilla, parseo de la API y validaciones. Sin red ni base."""
from __future__ import annotations

import datetime as dt
import unittest

from etl.datasets.bcra_titular import config, run, source

D = dt.date


def _catalogo() -> dict[int, dict]:
    """Catálogo sintético con las descripciones reales de la API (incluida la errata)."""
    tit = {
        0: "los gobiernos nacional, provinciales, municipales y corporaciones intergubernamentales",
        1: "la administración central", 2: "las entidades descentralizadas",
        3: "los gobiernos provinciales", 4: "los gobiernos municipales",
        5: "corporaciones integubernamentales",
        6: "empresas y otros entes públicos nacionales",
        7: "empresas y otros entes públicos provinciales",
        8: "empresas y otros entes públicos municipales",
        9: "empresas y otros entes públicos intergubernamentales",
    }
    pref = {None: "Préstamos a", "total": "Depósitos de", "cuenta_corriente":
            "Depósitos en cuentas corrientes de", "caja_ahorro": "Depósitos en caja de ahorros de",
            "plazo_fijo": "Depósitos a plazo fijo de", "otros": "Otros depósitos de"}
    out = {}
    for ini, concepto, moneda, tipo, _ in config.BLOQUES:
        for k in range(10):
            out[ini + k] = {"idVariable": ini + k, "descripcion": f"{pref[tipo]} {tit[k]}",
                            "categoria": config.CATEGORIA[concepto], "moneda": moneda,
                            "periodicidad": "M"}
    return out


class Grilla(unittest.TestCase):
    def test_120_ids(self):
        g = config.grilla()
        self.assertEqual(sorted(g), list(range(199, 319)))
        self.assertEqual(g[210]["titular"], "administracion_central")
        self.assertEqual((g[230]["moneda"], g[230]["tipo_deposito"]), ("ME", "total"))
        self.assertEqual((g[240]["tipo_deposito"], g[240]["titular"]),
                         ("cuenta_corriente", "administracion_central"))
        self.assertIsNone(g[219]["tipo_deposito"])
        self.assertEqual(g[318]["titular"], "empresas_intergubernamentales")

    def test_catalogo_ok(self):
        self.assertEqual(source.validar_catalogo(_catalogo()), [])

    def test_catalogo_corrido_falla(self):
        cat = _catalogo()
        cat[212], cat[213] = dict(cat[213], idVariable=212), dict(cat[212], idVariable=213)
        errores = source.validar_catalogo(cat)
        self.assertTrue(any("id 212" in e for e in errores))
        self.assertTrue(any("id 213" in e for e in errores))

    def test_catalogo_moneda_y_faltante(self):
        cat = _catalogo()
        cat[230]["moneda"] = "ML"
        del cat[318]
        errores = source.validar_catalogo(cat)
        self.assertTrue(any("id 230: moneda" in e for e in errores))
        self.assertTrue(any("id 318: no está" in e for e in errores))

    def test_total_no_matchea_corporaciones(self):
        cat = _catalogo()
        cat[214]["descripcion"] = cat[209]["descripcion"]
        self.assertTrue(any("id 214" in e for e in source.validar_catalogo(cat)))


class Parseo(unittest.TestCase):
    def test_serie(self):
        obj = {"status": 200, "results": [{"idVariable": 209, "detalle": [
            {"fecha": "2026-09-30", "valor": 46904748.0},
            {"fecha": "2026-08-31", "valor": 44187379.0}]}]}
        self.assertEqual(source.parse_serie(obj, 209),
                         {D(2026, 9, 30): 46904748.0, D(2026, 8, 31): 44187379.0})

    def test_fecha_no_fin_de_mes(self):
        obj = {"results": [{"idVariable": 209, "detalle": [{"fecha": "2026-09-29", "valor": 1}]}]}
        with self.assertRaises(source.FormatoInesperado):
            source.parse_serie(obj, 209)

    def test_otro_id(self):
        obj = {"results": [{"idVariable": 210, "detalle": []}]}
        with self.assertRaises(source.FormatoInesperado):
            source.parse_serie(obj, 209)


def _datos(f: D, **v) -> dict[int, dict[D, float]]:
    return {int(k[1:]): {f: x} for k, x in v.items()}


class Validaciones(unittest.TestCase):
    F = D(2026, 9, 30)

    def test_suma_ok_con_redondeo(self):
        d = _datos(self.F, i210=19846174, i240=6837343, i250=5437, i260=10000000, i270=3003393,
                   i230=477819, i280=0, i290=400000, i300=77000, i310=820)
        self.assertEqual(source.validar_sumas(d), {})

    def test_suma_no_cierra(self):
        d = _datos(self.F, i210=100, i240=50, i250=10, i260=10, i270=10,
                   i230=10, i280=1, i290=2, i300=3, i310=4)
        malos = source.validar_sumas(d)
        self.assertIn(self.F, malos)
        self.assertEqual(len(malos[self.F]), 1)
        self.assertIn("id 210", malos[self.F][0])

    def test_suma_antes_de_2000_no_se_controla(self):
        f = D(1999, 12, 31)
        d = _datos(f, i210=100, i240=1, i260=1, i270=1)
        self.assertEqual(source.validar_sumas(d), {})

    def test_componente_faltante(self):
        d = _datos(self.F, i210=100, i240=50, i260=25, i270=25)
        self.assertIn("faltan componentes [250]", source.validar_sumas(d)[self.F][0])

    def test_escala(self):
        self.assertIsNone(source.validar_escala({209: {self.F: 46904748.0}}))
        self.assertIn("escala", source.validar_escala({209: {self.F: 46904748000.0}}))
        self.assertIn("escala", source.validar_escala({209: {D(2026, 8, 31): 1e9,
                                                             self.F: 46904.0}}))


class Carga(unittest.TestCase):
    def test_ventana(self):
        hoy = D(2026, 12, 14)
        self.assertEqual(run.ventana(vacia=True, todo=False, hoy=hoy, relectura=12),
                         (config.INICIO, D(2026, 12, 31)))
        self.assertEqual(run.ventana(vacia=False, todo=False, hoy=hoy, relectura=12),
                         (D(2025, 12, 1), D(2026, 12, 31)))

    def test_filas_a_cargar(self):
        datos = {209: {D(2026, 8, 31): 1.0, D(2026, 9, 30): 2.0, D(2026, 7, 31): 3.0}}
        previos = {(209, D(2026, 8, 31)): 1.0, (209, D(2026, 7, 31)): 2.5}
        filas, cuenta = run.filas_a_cargar(datos, previos)
        self.assertEqual(cuenta, {"nuevo": 1, "actualizado": 1, "sin_cambios": 1, "borrado": 0})
        self.assertEqual(filas, [(209, D(2026, 7, 31), 3.0), (209, D(2026, 9, 30), 2.0)])

    def test_filas_a_cargar_borrado(self):
        datos = {209: {D(2026, 8, 31): 1.0}, 210: {}}
        previos = {(209, D(2026, 8, 31)): 1.0, (209, D(2026, 9, 30)): 2.0,
                   (210, D(2026, 7, 31)): 5.0, (210, D(2026, 6, 30)): None,
                   (210, D(2026, 10, 31)): 7.0}
        # Octubre no cerró sumas (excluido): no es baja aunque falte en datos.
        filas, cuenta = run.filas_a_cargar(datos, previos, excluir={D(2026, 10, 31)})
        # 210 vino vacía entera: falla de la API, no borrado (lo informa el run).
        self.assertEqual(filas, [(209, D(2026, 9, 30), None)])
        self.assertEqual(cuenta, {"nuevo": 0, "actualizado": 0, "sin_cambios": 1, "borrado": 1})


if __name__ == "__main__":
    unittest.main()


class SerieVacia(unittest.TestCase):
    def test_serie_entera_vacia_no_se_borra(self):
        from etl.datasets.bcra_titular import run
        import datetime as dt
        f = dt.date(2026, 1, 31)
        filas, cuenta = run.filas_a_cargar({209: {}}, {(209, f): 1.0})
        self.assertEqual(filas, [])
        self.assertEqual(cuenta["borrado"], 0)
