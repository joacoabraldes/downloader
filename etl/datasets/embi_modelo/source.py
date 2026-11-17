"""Acceso a la base de `embi_modelo`: lee los insumos y guarda la canasta y la calibración.

Insumos, todos en la misma base:
  - `bonds_ytm_historico` (de otra app, sólo lectura): ticker, fecha, yield (DECIMAL), mduration
    (años) y residual (% del nominal en circulación). Filtro settlement/metodo de config.
  - `etl_ust_actual` (dataset `ust`): curva del Tesoro en PORCENTAJE -> se pasa a decimal.
  - `etl_embi_actual` serie 'argentina': EMBI en PUNTOS BÁSICOS.
  - `terminal_embi_bonos`: monto emitido de cada bono (seed en schema.sql).
"""
from __future__ import annotations

import datetime as dt
import json

from . import config, modelo


class DatosInconsistentes(RuntimeError):
    """Los insumos no tienen la forma esperada. No se adivina: se corta."""


def leer_bonos(conn) -> dict[dt.date, dict[str, modelo.Bono]]:
    """{fecha: {ticker: (yield, mduration, residual)}} de los tickers de config."""
    sql = ("select ticker, fecha, yield, mduration, residual from bonds_ytm_historico "
           "where settlement = %s and metodo = %s and ticker = any(%s)")
    obs: dict[dt.date, dict[str, modelo.Bono]] = {}
    with conn.cursor() as cur:
        cur.execute(sql, (config.SETTLEMENT, config.METODO, config.TICKERS))
        for ticker, fecha, y, md, res in cur:
            dia = obs.setdefault(fecha, {})
            if ticker in dia:
                raise DatosInconsistentes(f"bonds_ytm_historico: fila repetida {ticker} {fecha}")
            dia[ticker] = tuple(float(v) if v is not None else None for v in (y, md, res))
    return obs


def leer_curvas(conn) -> dict[dt.date, modelo.Curva]:
    """{fecha: (y2, y5, y10) en DECIMAL} sólo para los días con los tres nodos."""
    sql = "select fecha, tenor, tasa from etl_ust_actual where tenor = any(%s)"
    por_dia: dict[dt.date, dict[int, float]] = {}
    with conn.cursor() as cur:
        cur.execute(sql, (list(config.NODOS_UST),))
        for fecha, tenor, tasa in cur:
            por_dia.setdefault(fecha, {})[int(tenor)] = float(tasa) / 100
    return {f: tuple(n[t] for t in config.NODOS_UST) for f, n in por_dia.items()
            if all(t in n for t in config.NODOS_UST)}


def leer_embi(conn) -> dict[dt.date, float]:
    with conn.cursor() as cur:
        cur.execute("select date, valor from etl_embi_actual where serie = %s and valor is not null",
                    (config.SERIE,))
        return {f: float(v) for f, v in cur}


def leer_montos(conn) -> dict[str, float]:
    """{ticker: monto emitido USD} en el orden de config.TICKERS. Tienen que estar los seis."""
    with conn.cursor() as cur:
        cur.execute(f"select ticker, monto_emitido_usd from {config.BONOS_TABLE}")
        montos = {t: float(m) for t, m in cur if m is not None}
    faltan = [t for t in config.TICKERS if t not in montos]
    sobran = sorted(set(montos) - set(config.TICKERS))
    if faltan or sobran:
        raise DatosInconsistentes(
            f"{config.BONOS_TABLE} no cuadra con config.TICKERS. Faltan: {faltan}; "
            f"sobran: {sobran}")
    return {t: montos[t] for t in config.TICKERS}


def guardar_canasta(conn, valores: dict[dt.date, float]) -> dict[str, int]:
    """Deja `terminal_embi_canasta` igual a `valores` (serie completa). Sin commit.

    UPSERT por (fecha, serie) que sólo toca la fila si el valor cambió, y DELETE de las ruedas
    guardadas que ya no son calculables (p.ej. se borró un rendimiento en bonds_ytm_historico).
    Devuelve {'nuevas', 'cambiadas', 'sin_cambios', 'borradas'}.
    """
    fechas = sorted(valores)
    sql = f"""
        insert into {config.CANASTA_TABLE} as c (fecha, serie, canasta_pb)
        select f, %s, v from unnest(%s::date[], %s::double precision[]) as t(f, v)
        on conflict (fecha, serie) do update set
            canasta_pb = excluded.canasta_pb, calculado_at = now()
        where c.canasta_pb is distinct from excluded.canasta_pb
        returning (xmax <> 0) as existia"""
    with conn.cursor() as cur:
        cur.execute(sql, (config.SERIE, fechas, [valores[f] for f in fechas]))
        tocadas = [r[0] for r in cur.fetchall()]
        cur.execute(f"delete from {config.CANASTA_TABLE} where serie = %s "
                    f"and not (fecha = any(%s::date[]))", (config.SERIE, fechas))
        borradas = cur.rowcount
    cambiadas = sum(1 for e in tocadas if e)
    nuevas = len(tocadas) - cambiadas
    return {"nuevas": nuevas, "cambiadas": cambiadas,
            "sin_cambios": len(fechas) - len(tocadas), "borradas": borradas}


def guardar_modelo(conn, fecha_calculo: dt.date, cal: modelo.Calibracion,
                   parametros: dict) -> str:
    """UPSERT por (fecha_calculo, serie) que sólo toca la fila si algo cambió. Sin commit.

    Devuelve el status del reporte: 'nuevo', 'actualizado' o 'sin_cambios'.
    """
    sql = f"""
        insert into {config.TABLE} as m
            (fecha_calculo, serie, factor, ventana_ruedas, n_obs, error_tipico_pb,
             fecha_ultimo_par, parametros)
        values (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)
        on conflict (fecha_calculo, serie) do update set
            factor = excluded.factor, ventana_ruedas = excluded.ventana_ruedas,
            n_obs = excluded.n_obs, error_tipico_pb = excluded.error_tipico_pb,
            fecha_ultimo_par = excluded.fecha_ultimo_par, parametros = excluded.parametros,
            calculado_at = now()
        where (m.factor, m.ventana_ruedas, m.n_obs, m.error_tipico_pb, m.fecha_ultimo_par,
               m.parametros)
              is distinct from
              (excluded.factor, excluded.ventana_ruedas, excluded.n_obs,
               excluded.error_tipico_pb, excluded.fecha_ultimo_par, excluded.parametros)
        returning (xmax <> 0) as existia"""
    with conn.cursor() as cur:
        cur.execute(sql, (fecha_calculo, config.SERIE, cal.factor, cal.ventana, cal.n_obs,
                          cal.error_tipico_pb, cal.fecha_ultimo_par, json.dumps(parametros)))
        r = cur.fetchone()
    if r is None:
        return "sin_cambios"
    return "actualizado" if r[0] else "nuevo"
