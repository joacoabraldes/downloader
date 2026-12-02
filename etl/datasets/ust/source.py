"""Fuente: curva par diaria del Tesoro de EEUU ("Daily Treasury Par Yield Curve Rates"), CSV por año.

    https://home.treasury.gov/resource-center/data-chart-center/interest-rates/
        daily-treasury-rate-archives/par-yield-curve-rates-{AÑO}.csv

Un archivo por año calendario. Columnas: `Date` (MM/DD/YYYY) y una por plazo ("1 Mo", "2 Mo",
..., "2 Yr", "5 Yr", "10 Yr", "20 Yr", "30 Yr"). El juego de plazos varía según el año ("4 Mo"
desde 2022, "1.5 Month" desde 2025), así que las columnas se buscan por encabezado, nunca por
posición. Las tasas vienen en PORCENTAJE con dos decimales. Las filas van del día más reciente al
más viejo. El archivo del año en curso ya trae el último día hábil publicado.

## Cambio de URL (2026-12-01)

Hasta el 2026-11-30 el CSV salía de `daily-treasury-rates.csv/{AÑO}/all?type=...&_format=csv`,
que respondía 200 con el cuerpo vacío para un año sin datos. El Tesoro rehízo la página
TextView (ahora la arma `dfu-textview.js` desde `/api/rates/manifest.json`) y esa ruta pasó a
dar 404 para TODOS los años. La ruta nueva tiene dos diferencias que importan:

  - Sólo hay archivos desde 2024 (el manifest lista `years`). Un `--desde` anterior da 404.
  - Un año que todavía no se publicó (los primeros días de enero) da 404 en vez de 200 vacío.
    `download` toma ese 404 como año sin datos, pero sólo para el año en curso o uno futuro:
    un 404 de un año pasado sigue siendo un error.

## Por qué no FRED

El pedido original apuntaba a FRED (`fredgraph.csv?id=DGS2,DGS5,DGS10,DGS30`), pero FRED corta la
conexión desde la IP de esta VM en el acto (curl error 92, HTTP/2 INTERNAL_ERROR, en todos sus
endpoints). Las series DGS* de FRED SON esta curva: la Reserva Federal las toma del Tesoro para
el H.15. Verificado el 2026-11-16: DGS5 y DGS10 coinciden exactamente con este CSV en los 1718 de
1718 días desde 2020.

## Validación: no se adivina

  - Falta la columna `Date` o alguno de los plazos de `config.TENORES`: `FormatoInesperado`.
  - Fecha que no parsea, de otro año que el pedido, o repetida: `FormatoInesperado`.
  - Celda vacía o 'N/A' (feriado, plazo que todavía no existía): sin fila.
  - Cualquier otro texto, o un número no finito: `FormatoInesperado`. El año entero no se carga.
"""
from __future__ import annotations

import csv
import dataclasses
import datetime as dt
import decimal
import io

import requests

from etl.core import http
from . import config

URL_BASE = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
            "daily-treasury-rate-archives")
HEADERS = {"User-Agent": "Mozilla/5.0 (ust ETL)"}
TIMEOUT = 60
VACIAS = {"", "n/a"}


class FormatoInesperado(RuntimeError):
    """El CSV no tiene la forma que espera el parser. No se adivina: se corta."""


@dataclasses.dataclass
class Datos:
    """Resultado del parseo de un año."""
    anio: int
    valores: dict[tuple[int, dt.date], decimal.Decimal]   # {(tenor, fecha): tasa en %}
    vacias: int                                           # celdas vacías / 'N/A' salteadas

    @property
    def fechas(self) -> list[dt.date]:
        return sorted({f for _, f in self.valores})


def url(anio: int) -> str:
    return f"{URL_BASE}/par-yield-curve-rates-{anio}.csv"


def _tasa(texto: str, fecha: dt.date, encabezado: str) -> decimal.Decimal | None:
    t = texto.strip()
    if t.lower() in VACIAS:
        return None
    try:
        v = decimal.Decimal(t)
    except decimal.InvalidOperation:
        raise FormatoInesperado(f"{fecha} {encabezado}: valor no numérico {texto!r}") from None
    if not v.is_finite():
        raise FormatoInesperado(f"{fecha} {encabezado}: valor no finito {texto!r}")
    return v


def parse(texto: str, anio: int) -> Datos:
    """Contenido del CSV de un año -> `Datos`. Cuerpo vacío = año sin datos (valores vacíos)."""
    texto = texto.lstrip("﻿")
    if not texto.strip():
        return Datos(anio=anio, valores={}, vacias=0)
    filas = list(csv.reader(io.StringIO(texto)))
    hdr = [h.strip() for h in filas[0]]
    if not hdr or hdr[0] != "Date":
        raise FormatoInesperado(f"la primera columna no es 'Date': {hdr[:5]!r}")
    if len(set(hdr)) != len(hdr):
        raise FormatoInesperado(f"encabezados repetidos: {hdr!r}")
    faltan = [h for h in config.TENORES.values() if h not in hdr]
    if faltan:
        raise FormatoInesperado(f"faltan columnas esperadas: {faltan}. Encabezados: {hdr!r}")
    columnas = {tenor: hdr.index(h) for tenor, h in config.TENORES.items()}

    valores: dict[tuple[int, dt.date], decimal.Decimal] = {}
    vistas: set[dt.date] = set()
    vacias = 0
    for n_fila, fila in enumerate(filas[1:], start=2):
        if not any(c.strip() for c in fila):
            continue
        try:
            fecha = dt.datetime.strptime(fila[0].strip(), "%m/%d/%Y").date()
        except ValueError:
            raise FormatoInesperado(f"fila {n_fila}: fecha inválida {fila[0]!r}") from None
        if fecha.year != anio:
            raise FormatoInesperado(f"fila {n_fila}: fecha {fecha} fuera del año pedido {anio}")
        if fecha in vistas:
            raise FormatoInesperado(f"fecha repetida: {fecha}")
        vistas.add(fecha)
        for tenor, c in columnas.items():
            v = _tasa(fila[c] if c < len(fila) else "", fecha, config.TENORES[tenor])
            if v is None:
                vacias += 1
            else:
                valores[(tenor, fecha)] = v
    return Datos(anio=anio, valores=valores, vacias=vacias)


def download(anio: int, hoy: dt.date | None = None) -> str:
    """CSV del año. Un 404 del año en curso (o futuro) es "todavía no publicado": cuerpo vacío."""
    hoy = hoy or dt.date.today()
    try:
        r = http.fetch(url(anio), headers=HEADERS, timeout=TIMEOUT)
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 404 and anio >= hoy.year:
            return ""
        raise
    r.encoding = "utf-8"
    return r.text


def get_datos(anio: int) -> Datos:
    return parse(download(anio), anio)


if __name__ == "__main__":  # smoke test
    import sys
    a = int(sys.argv[1]) if len(sys.argv) > 1 else dt.date.today().year
    d = get_datos(a)
    f = d.fechas
    print(f"{url(a)}\nvalores: {len(d.valores)}  fechas: {f[0] if f else '-'}..{f[-1] if f else '-'}"
          f"  vacias: {d.vacias}")
