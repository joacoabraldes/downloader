"""Fuente BCRD: planilla histórica de spreads del EMBI Global Diversified (.xlsx, URL fija).

    https://cdn.bancentral.gov.do/documents/entorno-internacional/documents/
        Serie_Historica_Spread_del_EMBI.xlsx

La planilla (una hoja, "Serie Histórica") tiene:
  - fila 0: el título, "EMBI Global Diversified Subindices";
  - fila 1: los encabezados: Fecha, Global, LATINO, REP DOM, Argentina, ..., Venezuela, RD-LATINO;
  - desde la fila 2: una fila por día hábil desde 2007-10-29, Fecha como datetime, spreads en
    PUNTOS PORCENTUALES; 'N/A' donde el país todavía no estaba en el índice (Bolivia, Costa
    Rica, Guatemala, Honduras y Paraguay entran en 2012-2013);
  - filas vacías al final.

El archivo entero pesa ~1 MB y trae toda la historia: se baja completo en cada corrida.

## El CDN

Los links del sitio del BCRD llevan `?v=<número>`, un cache-buster. La URL sin query responde
igual, pero sale del caché del CDN (`x-cache: TCP_REMOTE_HIT`); con un `v` nuevo va al origen
(`TCP_MISS`). Medido el 2026-11-04 las dos versiones eran el mismo archivo (mismo ETag), pero
el caché puede servir una versión vieja justo el día que la planilla se actualiza. Por eso se
pide siempre con `v=<epoch>`: es lo mismo que hace el sitio y evita depender del TTL del CDN.
En `fuente` se guarda la URL sin query (estable).

## Validación: no se adivina

  - El título tiene que nombrar al EMBI Global Diversified. Si cambiara a otro índice (el EMBI
    Global a secas, o el EMBI+), los spreads serían otros y la serie quedaría empalmada mal.
  - Los encabezados esperados (`config.SERIES` + `config.IGNORADAS`) tienen que estar TODOS. Uno
    que falta o cambió de nombre corta con `FormatoInesperado` sin cargar nada.
  - Un encabezado nuevo no se ingesta: se devuelve en `Datos.desconocidas` y `run.py` lo reporta
    como falla (ver config.py).
  - Fecha que no es fecha, fecha repetida o fila con datos y sin fecha: `FormatoInesperado`.
  - Celdas: número finito -> dato; 'N/A' o vacía -> sin fila; cualquier otro texto o un número
    no finito (NaN, inf) -> celda inválida,
    se saltea y se informa. La planilla ya trae una (Brasil, 2026-08-26, un acento grave "`"):
    cortar por eso congelaría el dataset entero por un error de tipeo que la fuente quizás nunca
    corrija. Pero si las inválidas pasan de `MAX_INVALIDAS`, no es tipeo, es formato nuevo (p.ej.
    números como texto con coma decimal), y se corta.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import decimal
import io
import math
import re
import time
import unicodedata

import openpyxl

from etl.core import http
from . import config

URL = ("https://cdn.bancentral.gov.do/documents/entorno-internacional/documents/"
       "Serie_Historica_Spread_del_EMBI.xlsx")
HEADERS = {"User-Agent": "Mozilla/5.0 (embi ETL)"}
TIMEOUT = 120

TITULO = "embi global diversified"
FILAS_MAX_ENCABEZADO = 10   # el encabezado se busca en las primeras filas (hoy es la 1)
MAX_INVALIDAS = 20          # celdas con texto que no es 'N/A'; más que esto es formato nuevo
FACTOR_PB = 100             # puntos porcentuales -> puntos básicos


class FormatoInesperado(RuntimeError):
    """La planilla no tiene la forma que espera el parser. No se adivina: se corta."""


@dataclasses.dataclass
class Datos:
    """Resultado del parseo."""
    valores: dict[str, dict[dt.date, float]]     # {serie: {fecha: puntos básicos}}
    desconocidas: list[str]                       # encabezados nuevos, no ingestados
    invalidas: list[tuple[dt.date, str, str]]     # (fecha, encabezado, texto) salteadas
    na: int                                       # celdas 'N/A' o vacías salteadas

    @property
    def fechas(self) -> list[dt.date]:
        return sorted({f for s in self.valores.values() for f in s})


def _norm(s) -> str:
    """Minúsculas sin acentos y sin espacios dobles."""
    s = unicodedata.normalize("NFKD", str(s or "").strip())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip().lower()


def _vacia(v) -> bool:
    return v is None or (isinstance(v, str) and v.strip() == "")


def _a_fecha(v) -> dt.date | None:
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    return None


def a_puntos_basicos(pp: float) -> float:
    """Puntos porcentuales -> puntos básicos, a 2 decimales (7,87 pp = 787 pb).

    En decimal y redondeo half-up, no `round(pp * 100, 2)`: la fuente trae 5 decimales en pp
    (3 en pb), así que el tercer decimal es seguido un 5 exacto, y en binario 5.19885 * 100 da
    519.88499... -> 519.88 en vez de 519.89. `str(pp)` es la representación más corta del float,
    la que se ve en la planilla.

    Un valor no finito (NaN, inf) es `ValueError`: `parse_filas` ya los manda a celdas inválidas.
    """
    if not math.isfinite(float(pp)):
        raise ValueError(f"valor no finito: {pp!r}")
    pb = decimal.Decimal(str(float(pp))) * FACTOR_PB
    return float(pb.quantize(decimal.Decimal("0.01"), rounding=decimal.ROUND_HALF_UP))


def _encabezado(filas: list[tuple]) -> int:
    """Índice de la fila de encabezados, validando que el título esté arriba."""
    for i, fila in enumerate(filas[:FILAS_MAX_ENCABEZADO]):
        if fila and _norm(fila[0]) == "fecha":
            arriba = " ".join(_norm(c) for f in filas[:i] for c in f if not _vacia(c))
            if TITULO not in arriba:
                raise FormatoInesperado(
                    f"el título no nombra al EMBI Global Diversified: {arriba!r}")
            return i
    raise FormatoInesperado(
        f"no se encontró la fila de encabezados ('Fecha') en las primeras "
        f"{FILAS_MAX_ENCABEZADO} filas")


def parse_filas(filas: list[tuple]) -> Datos:
    """Filas de la hoja (tuplas de valores) -> `Datos`. Separado de `parse` para testear sin xlsx."""
    i_hdr = _encabezado(filas)
    hdr = filas[i_hdr]

    por_nombre = {_norm(h): serie for h, serie, _, _, _ in config.SERIES}
    ignoradas = {_norm(h) for h in config.IGNORADAS}
    columnas: dict[int, str] = {}       # índice de columna -> serie
    vistas: set[str] = set()
    desconocidas: list[str] = []
    for c, h in enumerate(hdr[1:], start=1):
        if _vacia(h):
            continue  # columnas sin encabezado: restos de cálculos de la planilla
        n = _norm(h)
        if n in vistas:
            raise FormatoInesperado(f"encabezado repetido: {h!r}")
        vistas.add(n)
        if n in por_nombre:
            columnas[c] = por_nombre[n]
        elif n not in ignoradas:
            desconocidas.append(str(h).strip())

    faltan = [h for h, _, _, _, _ in config.SERIES if _norm(h) not in vistas]
    faltan += [h for h in config.IGNORADAS if _norm(h) not in vistas]
    if faltan:
        raise FormatoInesperado(
            f"faltan encabezados esperados: {faltan} (¿renombrados?). Encabezados de la "
            f"planilla: {[h for h in hdr if not _vacia(h)]}")

    valores: dict[str, dict[dt.date, float]] = {s: {} for s in columnas.values()}
    invalidas: list[tuple[dt.date, str, str]] = []
    na = 0
    fechas_vistas: set[dt.date] = set()
    for n_fila, fila in enumerate(filas[i_hdr + 1:], start=i_hdr + 2):
        celdas = list(fila) + [None] * (len(hdr) - len(fila))
        fecha_cruda = celdas[0]
        con_datos = any(not _vacia(celdas[c]) for c in columnas)
        if _vacia(fecha_cruda):
            if con_datos:
                raise FormatoInesperado(f"fila {n_fila} con datos y sin fecha")
            continue  # fila vacía (las del final)
        fecha = _a_fecha(fecha_cruda)
        if fecha is None:
            raise FormatoInesperado(f"fila {n_fila}: Fecha no es una fecha: {fecha_cruda!r}")
        if fecha in fechas_vistas:
            raise FormatoInesperado(f"fecha repetida: {fecha}")
        fechas_vistas.add(fecha)
        for c, serie in columnas.items():
            v = celdas[c]
            if isinstance(v, bool):
                v = str(v)
            if isinstance(v, (int, float)) and math.isfinite(v):
                valores[serie][fecha] = a_puntos_basicos(v)
            elif _vacia(v) or _norm(v) == "n/a":
                na += 1
            else:
                invalidas.append((fecha, str(hdr[c]).strip(), str(v)))

    if len(invalidas) > MAX_INVALIDAS:
        raise FormatoInesperado(
            f"{len(invalidas)} celdas con texto en vez de número (máx. {MAX_INVALIDAS}): "
            f"¿cambió el formato? Ej.: {invalidas[:5]}")
    if not any(valores.values()):
        raise FormatoInesperado("la planilla no trae ningún dato")
    return Datos(valores=valores, desconocidas=desconocidas, invalidas=invalidas, na=na)


def parse(blob: bytes) -> Datos:
    """Contenido del .xlsx -> `Datos`. Lee la primera hoja (la planilla tiene una sola)."""
    wb = openpyxl.load_workbook(io.BytesIO(blob), read_only=True, data_only=True)
    try:
        if len(wb.worksheets) != 1:
            raise FormatoInesperado(f"se esperaba una hoja y hay {wb.sheetnames}")
        filas = list(wb.worksheets[0].iter_rows(values_only=True))
    finally:
        wb.close()
    return parse_filas(filas)


def download() -> bytes:
    """Baja la planilla salteando el caché del CDN (ver docstring del módulo)."""
    r = http.fetch(f"{URL}?v={int(time.time())}", headers=HEADERS, timeout=TIMEOUT)
    return r.content


def get_datos() -> Datos:
    return parse(download())


if __name__ == "__main__":  # smoke test
    d = get_datos()
    f = d.fechas
    print(f"{URL}\nseries: {len(d.valores)}  fechas: {f[0]}..{f[-1]}  n/a: {d.na}")
    print(f"desconocidas: {d.desconocidas}  invalidas: {d.invalidas}")
    for s in config.SLUGS:
        serie = d.valores.get(s, {})
        if serie:
            u = max(serie)
            print(f"  {s:15} {u}  {serie[u]:>9.2f} pb")
