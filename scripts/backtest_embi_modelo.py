"""Backtest fuera de muestra del EMBI Argentina estimado (dataset `embi_modelo`).

Reusa `etl/datasets/embi_modelo/modelo.py` (la misma matemática del job) y lee los insumos de la
base con `etl/datasets/embi_modelo/source.py` (curva del Tesoro desde `etl_ust_actual`). Sólo lee:
no escribe nada.

Protocolo:
  - La serie de pares (fechas con canasta y EMBI) se restringe a fechas >= --desde (default
    2023-01-03). Ese inicio incluye el calentamiento: las pruebas empiezan cuando hay --ventana
    diferencias previas.
  - Para cada diferencia k con `ventana` previas: factor_k con las diferencias [k-ventana, k)
    (estrictamente anteriores), error de la estimación = dy_k - factor_k*dx_k, error ingenuo
    (suponer que el EMBI no se movió) = dy_k.
  - RMSE para: todas; la mitad quieta (los n//2 días de menor |dy|); la mitad movida (el resto);
    los 30 días de mayor |dy|. Además n, correlación de Pearson entre los NIVELES de canasta y EMBI
    sobre la muestra restringida, y media/mín/máx del factor.

Pesos:
  --pesos tabla       (default) monto emitido de terminal_embi_bonos x residual x duration
  --pesos referencia  los del análisis de referencia, en miles de millones, SIN ajuste por
                      residual (sólo para comparar; no son los del job)

Uso: .venv/bin/python scripts/backtest_embi_modelo.py [--pesos tabla|referencia]
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from etl.core import db  # noqa: E402
from etl.datasets.embi_modelo import config, modelo, source  # noqa: E402

# Pesos del análisis de referencia (miles de millones de USD), por ticker de la pata cable.
PESOS_REFERENCIA = {"GD29C": 2.6, "GD30C": 16.1, "GD35C": 20.5, "GD38C": 11.4,
                    "GD41C": 20.5, "GD46C": 2.6}
TOP = 30


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Backtest del EMBI Argentina estimado")
    ap.add_argument("--pesos", choices=["tabla", "referencia"], default="tabla")
    ap.add_argument("--desde", type=dt.date.fromisoformat, default=dt.date(2023, 1, 3))
    ap.add_argument("--ventana", type=int, default=config.VENTANA)
    args = ap.parse_args(argv)

    conn = db.get_conn()
    try:
        if args.pesos == "tabla":
            montos, usar_residual = source.leer_montos(conn), True
        else:
            montos, usar_residual = dict(PESOS_REFERENCIA), False
        obs = source.leer_bonos(conn)
        curvas = source.leer_curvas(conn)
        embi = source.leer_embi(conn)
    finally:
        conn.close()

    can = modelo.calcular_canasta(obs, curvas, montos, usar_residual=usar_residual)
    pruebas = modelo.backtest(can.valores, embi, ventana=args.ventana, desde=args.desde)
    if not pruebas:
        sys.exit("sin pruebas: no hay suficientes diferencias después de --desde")
    fechas = modelo.fechas_comunes(can.valores, embi, desde=args.desde)
    corr = modelo.pearson([can.valores[f] for f in fechas], [embi[f] for f in fechas])

    n = len(pruebas)
    orden = sorted(pruebas, key=lambda p: abs(p.ingenuo))
    grupos = [("todas", pruebas), ("quieta", orden[:n // 2]), ("movida", orden[n // 2:]),
              (f"top{TOP}", orden[-TOP:])]
    facs = [p.factor for p in pruebas]

    pesos = ("tabla terminal_embi_bonos x residual" if usar_residual
             else "referencia (sin residual)")
    print(f"pesos: {pesos} | ventana={args.ventana} | desde={args.desde}")
    print(f"ruedas con canasta: {len(can.valores)} | pares en la muestra: {len(fechas)} | "
          f"pruebas n={n} ({pruebas[0].fecha}..{pruebas[-1].fecha})")
    print(f"correlación niveles canasta vs EMBI: {corr:.3f}")
    print(f"{'RMSE pb':10} {'estimación':>11} {'ingenuo':>9}  días")
    for nombre, g in grupos:
        print(f"{nombre:10} {modelo.rmse([p.error for p in g]):>11.1f} "
              f"{modelo.rmse([p.ingenuo for p in g]):>9.1f}  {len(g)}")
    print(f"factor: media={sum(facs) / n:.3f} mín={min(facs):.3f} máx={max(facs):.3f} "
          f"último={facs[-1]:.3f}")


if __name__ == "__main__":
    main()
