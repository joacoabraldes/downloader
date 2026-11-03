"""Fuente: publicación mensual del RIPTE de la Secretaría de Trabajo (PDF en argentina.gob.ar).

Primaria de `ripte` desde el 2026-11-02 (`config.SERIES_PDF`); la API de series de tiempo queda de
respaldo. Por qué se cambió de fuente, con los números, en config.py.

Cómo se llega al archivo. La URL del PDF lleva el mes en el nombre
(`/sites/default/files/ripte_agosto_2026-mdch.pdf`), así que NO es fija: se lee la página de la
publicación (`config.SERIES_PDF[...]["url"]`, fija) y se toma el primer link a un PDF cuyo nombre
empiece con `ripte_`. Es el botón "Descargar" de la "Publicación <mes> <año>". El href viene con
un prefijo raro (`blank:#/sites/...`): se toma sólo el camino desde `/sites/` y se lo resuelve
contra el host.

Qué trae el PDF: la serie COMPLETA desde 1994-07, no sólo el último mes. Una línea por mes bajo
una línea con el año:

  1994
  Julio $ 874,87 - 100,00 100,00
  Agosto $ 893,00 2,1% 102,07 102,07
  ...
  2026
  Agosto $ 1.982.518,19 1,9% 226.607,17 226.607,17

Columnas: monto en pesos (punto de miles, coma decimal), variación mensual, índice base
07/94 = 100 y el índice "no decreciente" (de uso exclusivo de Riesgos del Trabajo). Se guarda el
MONTO, que es lo que publicaba la API.

Control de parseo: el índice base 07/94 es monto / monto(1994-07) * 100, redondeado a 2 decimales
por el organismo. Se recalcula para cada mes y se exige que cuadre. Una columna corrida, un mes
pegado al año equivocado o un monto mal leído rompen esa igualdad y la corrida falla en vez de
cargar un número malo.
"""
from __future__ import annotations

import datetime as dt
import io
import re
from urllib.parse import urljoin

import pdfplumber

from etl.core import http

MESES = {m: i for i, m in enumerate(
    ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
     "octubre", "noviembre", "diciembre"], start=1)}

# Punto de miles y coma decimal; el punto de miles a veces falta ("Octubre $ 1008,52", 2003-10).
_NUM = r"(?:\d{1,3}(?:\.\d{3})+|\d+),\d{2}"
# "Agosto $ 1.982.518,19 1,9% 226.607,17 226.607,17". La variación puede ser '-' (primer mes) y
# a veces trae un espacio después del signo ("Julio $ 882,35 - 2,3% ...", 2000-07).
_FILA = re.compile(rf"^(?P<mes>[A-Za-zÁÉÍÓÚáéíóú]+)\s+\$\s*(?P<monto>{_NUM})\s+"
                   rf"(?:(?:-\s*)?\d+,\d+\s*%|-)\s+(?P<indice>{_NUM})\b")
_ANIO = re.compile(r"^(?P<anio>(?:19|20)\d{2})$")
_ENLACE = re.compile(r"/sites/default/files/ripte_[^\"'#?\s]*\.pdf", re.IGNORECASE)

# Una página de error o un PDF recortado no debe pasar por publicación válida.
MIN_FILAS = 24
# Tolerancia del control monto -> índice: el organismo redondea el índice a 2 decimales (±0,005),
# y el monto publicado también viene redondeado; sobre el PDF de 1994-07..2026-08 la diferencia
# máxima medida es 0,0054. PLANA a propósito: escalarla con el nivel del índice (226.607 hoy)
# dejaba pasar un monto mal leído en ±21 pesos. Con 0,011 fijo, hoy el margen es ~0,1 peso.
TOL_INDICE = 0.011


def _num(texto: str) -> float:
    return float(texto.replace(".", "").replace(",", "."))


def resolver_pdf(pagina_url: str) -> str:
    """URL absoluta del PDF vigente, leída de la página de la publicación."""
    resp = http.fetch(pagina_url)
    m = _ENLACE.search(resp.text)
    if not m:
        raise ValueError(f"{pagina_url}: no se encontró el link al PDF del RIPTE (ripte_*.pdf)")
    return urljoin(pagina_url, m.group(0))


def parse_texto(texto: str) -> tuple[list[tuple[dt.date, float]], list[str]]:
    """Texto del PDF -> ([(mes, monto)], descartes). Valida la serie entera; ValueError si no."""
    filas: dict[dt.date, tuple[float, float]] = {}
    descartes: list[str] = []
    anio = None
    for linea in texto.splitlines():
        linea = linea.strip()
        if m := _ANIO.match(linea):
            anio = int(m["anio"])
            continue
        m = _FILA.match(linea)
        if not m:
            continue
        mes = MESES.get(m["mes"].lower())
        if mes is None or anio is None:
            descartes.append(f"fila sin mes/año reconocible: {linea!r}")
            continue
        fecha = dt.date(anio, mes, 1)
        if fecha in filas:
            raise ValueError(f"RIPTE: {fecha:%Y-%m} aparece dos veces en el PDF")
        filas[fecha] = (_num(m["monto"]), _num(m["indice"]))

    if len(filas) < MIN_FILAS:
        raise ValueError(f"RIPTE: el PDF trajo {len(filas)} meses (mínimo {MIN_FILAS})")

    serie = sorted(filas.items())
    # Meses consecutivos: un hueco es una página que no se leyó, no un mes sin dato.
    for (a, _), (b, _) in zip(serie, serie[1:]):
        siguiente = dt.date(a.year + a.month // 12, a.month % 12 + 1, 1)
        if b != siguiente:
            raise ValueError(f"RIPTE: hueco en el PDF entre {a:%Y-%m} y {b:%Y-%m}")

    base = serie[0][1][0]
    for fecha, (monto, indice) in serie:
        calculado = monto / base * 100
        if abs(calculado - indice) > TOL_INDICE:
            raise ValueError(f"RIPTE {fecha:%Y-%m}: monto {monto} da índice {calculado:.2f} y el "
                             f"PDF dice {indice} (¿columna corrida o monto mal leído?)")
    return [(f, monto) for f, (monto, _) in serie], descartes


def get_cuadro(cuadro: dict) -> tuple[dict[str, list], list[str], str]:
    """Baja la publicación y devuelve ({serie: [(mes, monto)]}, descartes, url_del_pdf).

    Mismo contrato que `source_csv.leer_cuadro`, más la URL del PDF para el log: en la base queda
    como `fuente` la página (fija), no el PDF (cambia todos los meses).
    """
    pdf_url = resolver_pdf(cuadro["url"])
    resp = http.fetch(pdf_url)
    if not resp.content.startswith(b"%PDF"):
        # Página de error servida con 200: que caiga como fuente no disponible (ValueError) y no
        # como una excepción de pdfminer que tumbaría la corrida entera.
        raise ValueError(f"{pdf_url} no es un PDF ({resp.headers.get('Content-Type')})")
    try:
        with pdfplumber.open(io.BytesIO(resp.content)) as pdf:
            texto = "\n".join(p.extract_text() or "" for p in pdf.pages)
    except Exception as e:
        # Un PDF truncado o roto (empieza con %PDF pero no cierra) levanta PDFSyntaxError /
        # PdfminerException, que no son ValueError y tumbaban la corrida entera (el resto de las
        # series y la desest). El except es amplio pero cubre SÓLO la lectura de un archivo
        # ajeno: cualquier cosa que salga de acá es "el PDF no se puede leer".
        raise ValueError(f"{pdf_url}: PDF ilegible ({type(e).__name__}: {str(e)[:200]})") from e
    filas, descartes = parse_texto(texto)
    (serie,) = cuadro["columnas"].values()
    return {serie: filas}, descartes, pdf_url


if __name__ == "__main__":  # smoke test
    from . import config
    for nombre, cuadro in config.SERIES_PDF.items():
        series, desc, url = get_cuadro(cuadro)
        print(f"[{nombre}] {url} descartes={len(desc)}")
        for serie, filas in series.items():
            print(f"  {serie:24} {len(filas):>4}  {filas[0][0]}..{filas[-1][0]}  ult={filas[-1][1]}")
