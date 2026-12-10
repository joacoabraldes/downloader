"""Tests offline de la matemática de `embi_modelo` (etl/datasets/embi_modelo/modelo.py)."""
from __future__ import annotations

import datetime as dt
import unittest

from etl.datasets.embi_modelo import modelo, source

D = dt.date
CURVA = (0.04, 0.045, 0.05)   # 2, 5 y 10 años, en decimal


class TesoroTest(unittest.TestCase):
    def test_interpolacion_y_tramos_planos(self):
        self.assertAlmostEqual(modelo.tasa_tesoro(1.0, CURVA), 0.04)
        self.assertAlmostEqual(modelo.tasa_tesoro(2.0, CURVA), 0.04)
        self.assertAlmostEqual(modelo.tasa_tesoro(3.5, CURVA), 0.0425)
        self.assertAlmostEqual(modelo.tasa_tesoro(7.5, CURVA), 0.0475)
        self.assertAlmostEqual(modelo.tasa_tesoro(12.0, CURVA), 0.05)

    def test_spread_en_pb(self):
        self.assertAlmostEqual(modelo.spread_pb(0.10, 5.0, CURVA), 550.0)


class CanastaTest(unittest.TestCase):
    MONTOS = {"A": 100.0, "B": 300.0}

    def test_ponderada_por_monto_residual_y_duration(self):
        bonos = {"A": (0.10, 5.0, 100.0), "B": (0.12, 5.0, 50.0)}
        # pesos: A = 100*1*5 = 500, B = 300*0.5*5 = 750; spreads 550 y 750
        c = modelo.canasta_rueda(bonos, CURVA, self.MONTOS)
        self.assertAlmostEqual(c, (550 * 500 + 750 * 750) / 1250)
        sin_res = modelo.canasta_rueda(bonos, CURVA, self.MONTOS, usar_residual=False)
        self.assertAlmostEqual(sin_res, (550 * 100 + 750 * 300) / 400)

    def test_regla_dura_saltea_la_rueda_entera(self):
        obs = {
            D(2026, 1, 2): {"A": (0.10, 5.0, 100.0), "B": (0.12, 5.0, 100.0)},
            D(2026, 1, 5): {"A": (0.10, 5.0, 100.0)},                         # falta B
            D(2026, 1, 6): {"A": (0.10, 5.0, 100.0), "B": (0.12, None, 100.0)},  # B sin md
            D(2026, 1, 7): {"A": (0.10, 5.0, 100.0), "B": (0.12, 5.0, 100.0)},  # sin curva
        }
        curvas = {D(2026, 1, 2): CURVA, D(2026, 1, 5): CURVA, D(2026, 1, 6): CURVA}
        c = modelo.calcular_canasta(obs, curvas, self.MONTOS)
        self.assertEqual(list(c.valores), [D(2026, 1, 2)])
        self.assertEqual(c.salteadas, [(D(2026, 1, 5), ["B"]), (D(2026, 1, 6), ["B"]),
                                       (D(2026, 1, 7), ["curva UST"])])


def _series(n, factor=2.0):
    """canasta y embi con dy = factor*dx exacto, días consecutivos."""
    canasta, embi = {}, {}
    x = y = 0.0
    for i in range(n):
        f = D(2024, 1, 1) + dt.timedelta(days=i)
        dx = (i % 7) - 3.0
        x += dx
        y += factor * dx
        canasta[f], embi[f] = 500 + x, 800 + y
    return canasta, embi


class CalibracionTest(unittest.TestCase):
    def test_factor_exacto_y_ultimo_par(self):
        canasta, embi = _series(300)
        hoy = max(canasta) + dt.timedelta(days=1)
        canasta[hoy] = 510.0                    # rueda con canasta y sin EMBI todavía
        cal = modelo.calibrar(canasta, embi, ventana=260)
        self.assertAlmostEqual(cal.factor, 2.0)
        self.assertAlmostEqual(cal.error_tipico_pb, 0.0)
        self.assertEqual(cal.n_obs, 260)
        self.assertEqual(cal.fecha_ultimo_par, max(embi))

    def test_ancla_es_la_ultima_fecha_con_embi_y_canasta(self):
        canasta, embi = _series(10)
        ultimo = max(embi)
        del canasta[ultimo]                     # el día del último EMBI faltó un bono
        canasta[ultimo + dt.timedelta(days=1)] = 600.0   # canasta sin EMBI todavía
        self.assertEqual(modelo.ancla(canasta, embi), ultimo - dt.timedelta(days=1))
        self.assertIsNone(modelo.ancla({}, embi))

    def test_estimar(self):
        self.assertAlmostEqual(modelo.estimar(0.9, 834.0, 885.0, 905.0), 834.0 + 0.9 * 20)

    def test_menos_de_la_ventana_falla(self):
        canasta, embi = _series(260)            # 259 diferencias
        with self.assertRaises(modelo.DatosInsuficientes):
            modelo.calibrar(canasta, embi, ventana=260)

    def test_backtest_usa_solo_diferencias_previas(self):
        canasta, embi = _series(300)
        pruebas = modelo.backtest(canasta, embi, ventana=260)
        self.assertEqual(len(pruebas), 299 - 260)
        self.assertTrue(all(abs(p.error) < 1e-9 for p in pruebas))


class AgruparBonosTest(unittest.TestCase):
    def test_fila_repetida_queda_la_ultima_y_se_informa(self):
        filas = [("GD30C", D(2026, 11, 16), 0.16, 1.5, 64),
                 ("GD35C", D(2026, 11, 16), 0.13, 4.7, 100),
                 ("GD30C", D(2026, 11, 16), 0.17, 1.6, 64)]
        obs, repetidas = source.agrupar_bonos(filas)
        self.assertEqual(obs[D(2026, 11, 16)]["GD30C"], (0.17, 1.6, 64.0))
        self.assertEqual(len(obs[D(2026, 11, 16)]), 2)
        self.assertEqual(repetidas, [("GD30C", D(2026, 11, 16))])

    def test_sin_repetidas(self):
        obs, repetidas = source.agrupar_bonos([("GD30C", D(2026, 11, 16), 0.16, None, 64)])
        self.assertEqual(obs[D(2026, 11, 16)]["GD30C"], (0.16, None, 64.0))
        self.assertEqual(repetidas, [])


if __name__ == "__main__":
    unittest.main()
