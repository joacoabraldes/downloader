"""Controles de un mes de la planilla IRFCL antes de publicarlo.

Un mes que no pasa un control obligatorio NO se inserta y se registra con `rep.error` (ver
`run.py`). Los controles que dependen de una referencia externa (serie 246, PGOLD) se saltean
con una nota cuando la referencia no cubre el mes; eso no bloquea.

Cada función devuelve un `Resultado`: `ok` (pasó), `error` (no publicar) o `saltado` (sin
referencia), con un texto para el log.
"""
from __future__ import annotations

import bisect
import calendar
import dataclasses
import datetime as dt

from . import config


@dataclasses.dataclass
class Resultado:
    estado: str          # "ok" | "error" | "saltado"
    texto: str = ""
    desvio: float | None = None   # sólo precio: desvío relativo contra PGOLD


def _mes_anterior(f: dt.date) -> dt.date:
    return f.replace(day=1) - dt.timedelta(days=1)


def _mes_siguiente(f: dt.date) -> dt.date:
    y, m = (f.year + 1, 1) if f.month == 12 else (f.year, f.month + 1)
    return dt.date(y, m, calendar.monthrange(y, m)[1])


def completo(valores: dict[str, float | None]) -> Resultado:
    faltan = [s for s in config.CODIGOS if valores.get(s) is None]
    if faltan:
        return Resultado("error", f"faltan series: {', '.join(faltan)}")
    return Resultado("ok")


def suma(valores: dict[str, float]) -> Resultado:
    """(1)+(2)+(3)+(4)+(5) contra el total, ±TOL_SUMA."""
    comp = sum(valores[s] for s in config.COMPONENTES)
    dif = valores["irfcl_total"] - comp
    if abs(dif) > config.TOL_SUMA + 1e-9:
        return Resultado("error", f"suma de componentes {comp:,.2f} != total "
                                  f"{valores['irfcl_total']:,.2f} (dif {dif:,.2f})")
    return Resultado("ok")


def contra_246(fecha: dt.date, total: float, serie_246: list[tuple[dt.date, float]],
               serie_274: dict[dt.date, float] | None = None) -> Resultado:
    """Total contra el último dato de la serie 246 con fecha <= fin de mes, ±TOL_246.

    `serie_246` viene ordenada por fecha. Sin dato <= fin de mes (o con el último demasiado
    viejo, ver MAX_DIAS_246) el control se saltea.

    En `config.VENTANA_DEG_2009` (y sólo ahí) la referencia es 246 + 274 de la misma fecha, si
    `serie_274` tiene esa fecha; si no, se compara contra la 246 sola.
    """
    fechas = [f for f, _ in serie_246]
    i = bisect.bisect_right(fechas, fecha) - 1
    if i < 0:
        desde = fechas[0].isoformat() if fechas else "nunca"
        return Resultado("saltado", f"la serie 246 no llega a {fecha} (hay desde {desde})")
    f246, v246 = serie_246[i]
    if (fecha - f246).days > config.MAX_DIAS_246:
        return Resultado("saltado", f"último dato de la 246 <= {fecha} es del {f246}, "
                                    f"más de {config.MAX_DIAS_246} días antes")
    ref, nombre = v246, "serie 246"
    desde, hasta = config.VENTANA_DEG_2009
    if desde <= fecha <= hasta and serie_274 and f246 in serie_274:
        ref, nombre = v246 + serie_274[f246], "246+274 (asignación DEG 2009)"
    dif = total - ref
    if abs(dif) > config.TOL_246 + 1e-9:
        return Resultado("error", f"total {total:,.2f} vs {nombre} {ref:,.2f} al {f246} "
                                  f"(dif {dif:,.2f}, tolerancia ±{config.TOL_246:g})")
    etiqueta = "246+274" if nombre != "serie 246" else "246"
    return Resultado("ok", f"{etiqueta} al {f246}: {ref:,.2f}, dif {dif:,.2f}")


def volumen(fecha: dt.date, oz: float, vecinos: dict[dt.date, float],
            confirmar=None) -> Resultado:
    """Volumen positivo y sin saltos aislados que no confirme otra fuente.

    `vecinos` es {fin de mes: volumen} con todo lo conocido (ya cargado + candidatos de la
    corrida). Si el mes anterior y el siguiente coinciden entre sí y el mes se aparta de ellos
    más de TOL_VOLUMEN, es sospecha de error de lectura. Sin alguno de los dos vecinos, sólo se
    controla el signo.

    El salto aislado NO alcanza para rechazar: el backfill mostró 11 meses (2017-01 a 2023-07,
    casi todos cierres de trimestre: 2018-03, 2018-12, 2019-03, 2019-06, 2019-12, ...) con el
    volumen un mes en 1,76/1,82/1,92/1,93 entre dos meses en 1,98, y el FMI publica EXACTAMENTE
    los mismos valores. Son movimientos reales de un mes, no lecturas malas. Por eso la sospecha
    se resuelve contra el FMI: `confirmar(fecha)` devuelve el volumen del FMI para el mes (o
    None si no lo tiene o no responde). Si coincide (±0,01, los dos vienen a 2 decimales), pasa;
    si no coincide o no hay con qué confirmar, es error.
    """
    if oz <= 0:
        return Resultado("error", f"volumen de oro no positivo: {oz}")
    ant, sig = vecinos.get(_mes_anterior(fecha)), vecinos.get(_mes_siguiente(fecha))
    if ant is None or sig is None:
        return Resultado("ok")
    if abs(ant - sig) <= 1e-9 and abs(oz - ant) > config.TOL_VOLUMEN + 1e-9:
        otro = confirmar(fecha) if confirmar else None
        if otro is not None and abs(otro - oz) <= 0.01 + 1e-9:
            return Resultado("ok", f"volumen {oz} con vecinos {ant}: salto aislado confirmado "
                                   f"por el FMI ({otro})")
        detalle = f"el FMI da {otro}" if otro is not None else "sin el FMI para confirmar"
        return Resultado("error", f"volumen {oz} con vecinos {ant} y {sig}: salto aislado "
                                  f"({detalle}; posible error de lectura)")
    return Resultado("ok")


def precio(fecha: dt.date, oro_usd: float, oz: float,
           pgold: dict[dt.date, float] | None) -> Resultado:
    """Precio implícito oro_usd/oro_oz contra PGOLD del mes, ±TOL_PRECIO relativo."""
    if pgold is None:
        return Resultado("saltado", "sin PGOLD (falló la descarga)")
    ref = pgold.get(fecha)
    if ref is None or ref <= 0:
        return Resultado("saltado", f"PGOLD no tiene {fecha:%Y-%m}")
    if oz <= 0:
        return Resultado("saltado", "volumen no positivo")
    implicito = oro_usd / oz  # USD millones / millones de oz = USD por oz
    desvio = implicito / ref - 1
    if abs(desvio) > config.TOL_PRECIO:
        return Resultado("error", f"precio implícito {implicito:,.1f} USD/oz vs PGOLD "
                                  f"{ref:,.1f} ({desvio:+.1%}, tolerancia "
                                  f"±{config.TOL_PRECIO:.0%})", desvio)
    return Resultado("ok", f"precio implícito {desvio:+.1%} vs PGOLD", desvio)
