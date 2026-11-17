"""Matemática del EMBI Argentina estimado. Pura: sin base, sin red. La usan el job y el backtest.

## Canasta

Para cada bono b y rueda t:

    tsy(d, t)     = curva del Tesoro de EEUU en t interpolada linealmente entre los nodos de 2, 5
                    y 10 años, plana por debajo de 2 y por encima de 10 (en DECIMAL)
    spread_b(t)   = (yield_b(t) - tsy(mduration_b(t), t)) * 10000                      [pb]
    peso_b(t)     = monto_emitido_b * residual_b(t) / 100 * mduration_b(t)
                    (valor nominal en circulación x duration)
    canasta(t)    = sum(spread_b * peso_b) / sum(peso_b)

REGLA DURA: una rueda entra sólo si los SEIS bonos tienen yield, mduration y residual ese día Y
existe la curva del Tesoro. Si falta uno, la rueda se saltea entera: nunca se promedia con cinco
(el promedio cambiaría de composición y metería un salto que no es mercado).

## Calibración

Fechas con canasta Y EMBI publicado, ordenadas; diferencias entre fechas consecutivas de esa
lista: dx = canasta(j) - canasta(j-1), dy = embi(j) - embi(j-1).

    factor          = sum(dx*dy) / sum(dx*dx) sobre las últimas `ventana` diferencias
                      (MCO sin constante)
    error_tipico_pb = RMSE de (dy - factor*dx) sobre esas mismas diferencias
    fecha_ultimo_par = fecha de la última diferencia de la ventana (último par canasta/EMBI usado)

## Estimación (la hace el consumidor, no este repo)

    D        = última fecha con EMBI publicado Y canasta (ver `ancla`)
    embi_est = embi(D) + factor * (canasta_vivo - canasta(D))

`canasta_vivo` se calcula con precios en vivo y EXACTAMENTE el mismo método que `canasta_rueda`.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import math

# (yield en decimal, mduration en años, residual en % del nominal). None = sin dato.
Bono = tuple[float | None, float | None, float | None]
Curva = tuple[float, float, float]      # tasas del Tesoro en DECIMAL en los nodos 2, 5 y 10 años
NODOS = (2.0, 5.0, 10.0)


class DatosInsuficientes(RuntimeError):
    """No hay diferencias suficientes para calibrar con la ventana pedida."""


def tasa_tesoro(duracion: float, curva: Curva) -> float:
    """Curva interpolada linealmente en `duracion` años; plana fuera de [2, 10]."""
    (n2, n5, n10), (y2, y5, y10) = NODOS, curva
    if duracion <= n2:
        return y2
    if duracion <= n5:
        return y2 + (y5 - y2) * (duracion - n2) / (n5 - n2)
    if duracion <= n10:
        return y5 + (y10 - y5) * (duracion - n5) / (n10 - n5)
    return y10


def spread_pb(rendimiento: float, duracion: float, curva: Curva) -> float:
    """Spread del bono contra el Tesoro interpolado a su duration, en puntos básicos."""
    return (rendimiento - tasa_tesoro(duracion, curva)) * 10000


def peso(monto: float, residual: float, duracion: float, *, usar_residual: bool = True) -> float:
    """Nominal en circulación x duration. Sin `usar_residual`, el monto original x duration."""
    return monto * (residual / 100 if usar_residual else 1.0) * duracion


def canasta_rueda(bonos: dict[str, Bono], curva: Curva, montos: dict[str, float], *,
                  usar_residual: bool = True) -> float:
    """Canasta de una rueda (todos los bonos de `montos` con dato completo)."""
    num = den = 0.0
    for ticker, monto in montos.items():
        y, md, res = bonos[ticker]
        w = peso(monto, res, md, usar_residual=usar_residual)
        num += spread_pb(y, md, curva) * w
        den += w
    return num / den


@dataclasses.dataclass
class Canasta:
    valores: dict[dt.date, float]                    # {fecha: canasta en pb}
    salteadas: list[tuple[dt.date, list[str]]]       # (fecha, qué faltó), en orden de fecha


def calcular_canasta(obs: dict[dt.date, dict[str, Bono]], curvas: dict[dt.date, Curva],
                     montos: dict[str, float], *, usar_residual: bool = True) -> Canasta:
    """Canasta de todas las ruedas de `obs`, aplicando la regla dura (ver docstring).

    `obs`: {fecha: {ticker: (yield, mduration, residual)}}; una fecha aparece si al menos un bono
    tiene fila. `montos`: {ticker: monto emitido}; define qué bonos son obligatorios.
    """
    valores: dict[dt.date, float] = {}
    salteadas: list[tuple[dt.date, list[str]]] = []
    for fecha in sorted(obs):
        bonos = obs[fecha]
        faltan = [t for t in montos
                  if t not in bonos or any(v is None for v in bonos[t])]
        if fecha not in curvas:
            faltan.append("curva UST")
        if faltan:
            salteadas.append((fecha, faltan))
            continue
        valores[fecha] = canasta_rueda(bonos, curvas[fecha], montos, usar_residual=usar_residual)
    return Canasta(valores=valores, salteadas=salteadas)


def fechas_comunes(canasta: dict[dt.date, float], embi: dict[dt.date, float], *,
                   desde: dt.date | None = None) -> list[dt.date]:
    """Fechas con canasta y EMBI (y >= `desde`), ordenadas."""
    return sorted(f for f in canasta if f in embi and (desde is None or f >= desde))


def diferencias(canasta: dict[dt.date, float], embi: dict[dt.date, float], *,
                desde: dt.date | None = None) -> list[tuple[dt.date, float, float]]:
    """(fecha, dx, dy) entre fechas comunes consecutivas."""
    fs = fechas_comunes(canasta, embi, desde=desde)
    return [(fs[i], canasta[fs[i]] - canasta[fs[i - 1]], embi[fs[i]] - embi[fs[i - 1]])
            for i in range(1, len(fs))]


def factor_mco(diffs: list[tuple[dt.date, float, float]]) -> float:
    """sum(dx*dy) / sum(dx*dx): MCO sin constante."""
    sxx = sum(dx * dx for _, dx, _ in diffs)
    if sxx == 0:
        raise DatosInsuficientes("sum(dx^2) = 0: la canasta no se movió en la ventana")
    return sum(dx * dy for _, dx, dy in diffs) / sxx


def rmse(valores: list[float]) -> float:
    return math.sqrt(sum(v * v for v in valores) / len(valores))


def pearson(xs: list[float], ys: list[float]) -> float:
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxy = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
    return sxy / math.sqrt(sum((a - mx) ** 2 for a in xs) * sum((b - my) ** 2 for b in ys))


@dataclasses.dataclass
class Calibracion:
    factor: float
    ventana: int
    n_obs: int
    error_tipico_pb: float
    fecha_ultimo_par: dt.date      # fecha de la última diferencia usada en la ventana


def calibrar(canasta: dict[dt.date, float], embi: dict[dt.date, float], *,
             ventana: int) -> Calibracion:
    """Calibración con las últimas `ventana` diferencias. Menos que eso: `DatosInsuficientes`."""
    diffs = diferencias(canasta, embi)
    if len(diffs) < ventana:
        raise DatosInsuficientes(
            f"hay {len(diffs)} diferencias con canasta y EMBI; hacen falta {ventana}")
    win = diffs[-ventana:]
    factor = factor_mco(win)
    error = rmse([dy - factor * dx for _, dx, dy in win])
    return Calibracion(factor=factor, ventana=ventana, n_obs=len(win), error_tipico_pb=error,
                       fecha_ultimo_par=win[-1][0])


def ancla(canasta: dict[dt.date, float], embi: dict[dt.date, float]) -> dt.date | None:
    """Última fecha con EMBI publicado Y canasta: la D del consumidor. Si el último EMBI cae en
    una rueda sin canasta (faltó un bono), es la anterior que tiene ambos."""
    fs = fechas_comunes(canasta, embi)
    return fs[-1] if fs else None


def estimar(factor: float, embi_ancla: float, canasta_ancla: float, canasta_vivo: float) -> float:
    """Lo que hace el consumidor: embi(D) + factor * (canasta_vivo - canasta(D))."""
    return embi_ancla + factor * (canasta_vivo - canasta_ancla)


@dataclasses.dataclass
class Prueba:
    fecha: dt.date
    error: float        # dy - factor*dx: error de la estimación
    ingenuo: float      # dy: error de suponer que el EMBI no se movió
    factor: float


def backtest(canasta: dict[dt.date, float], embi: dict[dt.date, float], *, ventana: int,
             desde: dt.date | None = None) -> list[Prueba]:
    """Fuera de muestra: cada diferencia k se estima con el factor de las `ventana` previas
    [k-ventana, k), estrictamente anteriores. La serie se restringe a fechas >= `desde` (que
    incluye el período de calentamiento: las pruebas empiezan cuando hay `ventana` previas)."""
    diffs = diferencias(canasta, embi, desde=desde)
    out: list[Prueba] = []
    for k in range(ventana, len(diffs)):
        win = diffs[k - ventana:k]
        try:
            f = factor_mco(win)
        except DatosInsuficientes:
            continue
        fecha, dx, dy = diffs[k]
        out.append(Prueba(fecha=fecha, error=dy - f * dx, ingenuo=dy, factor=f))
    return out
