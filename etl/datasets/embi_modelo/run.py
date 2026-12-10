"""Calibración nocturna del EMBI Argentina estimado (base -> base). Ver config.py y modelo.py.

Cada corrida recalcula la canasta de TODAS las ruedas disponibles (es barato) y la calibración
con las últimas `config.VENTANA` diferencias. Escribe, en una sola transacción:

  - `terminal_embi_canasta`: la serie completa de la canasta. UPSERT de cada rueda (sólo toca la
    fila si el valor cambió) y DELETE de las ruedas guardadas que ya no son calculables, para que
    la tabla sea igual al cálculo actual.
  - `terminal_embi_modelo`: una fila por día de corrida (`fecha_calculo` = fecha local), UPSERT.

Son tablas DERIVADAS, no observadas: correr dos veces con los mismos insumos no cambia nada.
Los contadores del resumen (nuevos/actualizados/sin_cambios) son los de la canasta; la fila de
la calibración se informa en su propia línea.
Si hay menos de `config.VENTANA` diferencias, o falta algún insumo, la corrida falla
(`rep.error`) y no escribe nada.

Flags:
  --dry-run   calcula e informa, sin escribir
"""
from __future__ import annotations

import argparse
import datetime as dt
from collections import Counter

from etl.core import db, report
from . import config, modelo, source

SALTEADAS_A_MOSTRAR = 5


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="etl embi_modelo",
                                 description="Calibración del EMBI Argentina estimado")
    ap.add_argument("--dry-run", action="store_true", help="calcular sin escribir")
    args = ap.parse_args(argv)

    rep = report.Report("embi_modelo", "run")
    conn = db.get_conn()
    try:
        try:
            montos = source.leer_montos(conn)
            obs, repetidas = source.leer_bonos(conn)
            curvas = source.leer_curvas(conn)
            embi = source.leer_embi(conn)
        except source.DatosInconsistentes as e:
            rep.error(f"insumos: {e} (no se escribió nada)")
            return
        if repetidas:
            rep.info(f"bonds_ytm_historico: {len(repetidas)} filas repetidas (mismo bono y rueda); "
                     f"se usa la última cargada. Ej.: "
                     + ", ".join(f"{t} {f}" for t, f in repetidas[-SALTEADAS_A_MOSTRAR:]))
        if not curvas:
            rep.error("etl_ust_actual no tiene ningún día con los nodos 2, 5 y 10 años "
                      "(¿falta correr `python -m etl ust --desde 2020`?)")
            return
        rep.info(f"insumos: {len(obs)} ruedas con algún bono, {len(curvas)} días de curva UST "
                 f"({min(curvas)}..{max(curvas)}), {len(embi)} días de EMBI {config.SERIE} "
                 f"(último {max(embi) if embi else '-'})")

        can = modelo.calcular_canasta(obs, curvas, montos)
        if not can.valores:
            rep.error("ninguna rueda tiene los seis bonos y la curva UST")
            return
        rep.info(f"ruedas con canasta: {len(can.valores)} "
                 f"({min(can.valores)}..{max(can.valores)}) | salteadas: {len(can.salteadas)}")
        motivos = Counter(m for _, faltan in can.salteadas for m in faltan)
        rep.info("salteadas por insumo faltante: "
                 + ", ".join(f"{m}={n}" for m, n in sorted(motivos.items())))
        # Las últimas salteadas, y además las últimas por falta de algún BONO (las de feriado de
        # EEUU, sin curva, son las más frecuentes y taparían a las otras).
        por_bono = [s for s in can.salteadas if any(m in montos for m in s[1])]
        ultimas = dict(por_bono[-SALTEADAS_A_MOSTRAR:] + can.salteadas[-SALTEADAS_A_MOSTRAR:])
        for fecha, faltan in sorted(ultimas.items()):
            rep.info(f"  salteada {fecha}: falta {', '.join(faltan)}")

        try:
            cal = modelo.calibrar(can.valores, embi, ventana=config.VENTANA)
        except modelo.DatosInsuficientes as e:
            rep.error(f"calibración: {e} (no se escribió nada)")
            return
        rep.info(f"factor={cal.factor:.4f}  n_obs={cal.n_obs}  "
                 f"error_tipico_pb={cal.error_tipico_pb:.2f}  "
                 f"fecha_ultimo_par={cal.fecha_ultimo_par}")
        # Lo mismo que hará el consumidor, con la última canasta de cierre como "en vivo".
        d = modelo.ancla(can.valores, embi)
        hoy = max(can.valores)
        est = modelo.estimar(cal.factor, embi[d], can.valores[d], can.valores[hoy])
        rep.info(f"ancla D={d}  embi={embi[d]:.2f} pb  canasta={can.valores[d]:.2f} pb | "
                 f"canasta {hoy}={can.valores[hoy]:.2f} pb -> embi estimado {est:.2f} pb")

        if args.dry_run:
            rep.info("--dry-run: no se escribe")
            return
        fecha_calculo = dt.date.today()
        parametros = {"tickers": config.TICKERS, "settlement": config.SETTLEMENT,
                      "metodo": config.METODO, "nodos_ust": list(config.NODOS_UST),
                      "montos_emitidos_usd": montos, "ruedas_con_canasta": len(can.valores),
                      "ruedas_salteadas": len(can.salteadas)}
        try:
            n = source.guardar_canasta(conn, can.valores)
            status = source.guardar_modelo(conn, fecha_calculo, cal, parametros)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        # El conteo del reporte (y de etl_control_ejecucion) es el de la canasta, la serie que
        # mide `ULTIMO_DATO_SQL`: una rueda nueva = una fila nueva. La fila de la calibración
        # (una por noche) se informa aparte y no suma.
        for st, k in (("nuevo", "nuevas"), ("actualizado", "cambiadas"),
                      ("sin_cambios", "sin_cambios")):
            for _ in range(n[k]):
                rep.tally(st)
        rep.info(f"{config.CANASTA_TABLE}: nuevas={n['nuevas']} cambiadas={n['cambiadas']} "
                 f"sin_cambios={n['sin_cambios']} borradas={n['borradas']}")
        if n["borradas"]:
            rep.sumar("desaparecidas", n["borradas"])
            rep.info(f"  {n['borradas']} ruedas guardadas ya no son calculables: borradas")
        rep.info(f"{config.TABLE}: {fecha_calculo} factor={cal.factor:.4f} -> {status}")
    finally:
        rep.summary()
        conn.close()


if __name__ == "__main__":
    main()
