"""Fuente: página del Consejo del Salario de la Secretaría de Trabajo (HTML en argentina.gob.ar).

Primaria de `smvm` desde el 2026-12-10 (`config.SERIES_HTML`); la API de series de tiempo queda
de respaldo y de complemento (ver run.py). Por qué se cambió de fuente, con los números, en
config.py.

Qué se lee. La sección "Resoluciones del Salario Mínimo, Vital y Móvil" (un <h2>) trae, para la
resolución vigente:

  <h4>Resolución 2026</h4>
  <a href="https://www.boletinoficial.gob.ar/...">Resolución 4/2026</a>
  <span class="h3">$ 383.800</span> <p>Salario Mínimo Vital y Móvil (septiembre 2026)</p>
  ... (los mismos recuadros para la prestación por desempleo)
  <table>
    Fecha | Salario Mínimo, Vital y Móvil | Prestación por Desempleo monto mínimo | ... máximo
    a partir del 1/10/2026 | $ 391.200 | ...
    1/11/2026              | $ 398.800 | ...
  </table>
  <h4>Resoluciones anteriores</h4>   (sólo links: la historia ya está en la base)

El titular es el PRIMER mes del cronograma y la tabla los siguientes. Se guarda el monto mensual
del SMVM (columna validada por su encabezado exacto), que es lo que publicaba la API.

La página NO muestra todo el cronograma: la Res. 4/2026 fija sep-2026..abr-2027 y la tabla corta
en dic-2026. Los meses que la página no muestra no se inventan: quedan como estén en la base, y
la API, si vuelve, los puede sumar (complemento en run.py).

Control de parseo: cualquier diferencia con la forma esperada —sección, titular, link a la
resolución, tabla, encabezados, formato "$ N.NNN", fechas "1/M/AAAA", meses consecutivos, montos
no decrecientes— es ValueError. Un cambio de diseño tiene que hacer FALLAR la corrida, nunca
cargar un número equivocado (por ejemplo, la prestación por desempleo en lugar del salario).
"""
from __future__ import annotations

import datetime as dt
import re

from bs4 import BeautifulSoup

from etl.core import http, meses

# "$ 383.800": peso entero con punto de miles. El SMVM no lleva centavos desde hace décadas; un
# monto sin punto de miles o con decimales es otro formato y se rechaza.
_MONTO = re.compile(r"^\$\s?(\d{1,3}(?:\.\d{3})+)$")
# "a partir del 1/10/2026" (primera fila) o "1/11/2026". Siempre el día 1: el SMVM rige por mes.
_FECHA = re.compile(r"^(?:a partir del\s+)?1/(\d{1,2})/(\d{4})$", re.IGNORECASE)
_RESOLUCION = re.compile(r"^Resoluci[oó]n\s+\d+/\d{4}$", re.IGNORECASE)
# Mínimo de meses entre titular y tabla. Una resolución que fije un solo mes dejaría la página sin
# tabla: si pasa, falla y se revisa a mano (mejor eso que aceptar una tabla vacía en silencio).
MIN_MESES = 2


def _texto(nodo) -> str:
    """Texto del nodo con los espacios (incluido &nbsp;) colapsados."""
    return " ".join(nodo.get_text(" ").replace("\xa0", " ").split())


def _monto(texto: str, donde: str) -> float:
    m = _MONTO.match(texto)
    if not m:
        raise ValueError(f"SMVM: {donde}: monto con formato inesperado {texto!r} "
                         f"(se esperaba '$ N.NNN')")
    return float(m.group(1).replace(".", ""))


def _siguiente(f: dt.date) -> dt.date:
    return dt.date(f.year + f.month // 12, f.month % 12 + 1, 1)


def _bloque(soup, seccion: str) -> list:
    """Nodos hermanos que siguen al <h2> `seccion`, hasta el próximo <h2> o el <h4> de las
    resoluciones anteriores (que son sólo links a otras fuentes)."""
    titulos = [h for h in soup.find_all("h2") if _texto(h) == seccion]
    if len(titulos) != 1:
        raise ValueError(f"SMVM: se esperaba una sección {seccion!r} y hay {len(titulos)}")
    nodos = []
    for nodo in titulos[0].find_next_siblings():
        if nodo.name == "h2" or (nodo.name == "h4"
                                 and _texto(nodo).lower().startswith("resoluciones anteriores")):
            break
        nodos.append(nodo)
    return nodos


def parse_pagina(html: str | bytes, cuadro: dict) -> tuple[list[tuple[dt.date, float]], str]:
    """HTML de la página -> ([(mes, monto)], 'Resolución N/AAAA (link)'). ValueError si no cuadra."""
    soup = BeautifulSoup(html, "lxml")
    nodos = _bloque(soup, cuadro["seccion"])

    def buscar(nombre, **kw):
        return [n for nodo in nodos
                for n in ([nodo] if nodo.name == nombre else nodo.find_all(nombre, **kw))]

    # Resolución vigente: va al log, no a la base (ahí `fuente` es la página, fija).
    links = [a for a in buscar("a", href=True) if _RESOLUCION.match(_texto(a))]
    if len(links) != 1:
        raise ValueError(f"SMVM: se esperaba un link 'Resolución N/AAAA' en la sección y hay "
                         f"{len(links)}")
    resolucion = f"{_texto(links[0])} ({links[0]['href']})"

    # Titular: "<span>$ 383.800</span><p>Salario Mínimo Vital y Móvil (septiembre 2026)</p>".
    titular = re.compile(rf"^{re.escape(cuadro['titular'])} \((\w+) (\d{{4}})\)$")
    rotulos = [(p, m) for p in buscar("p") if (m := titular.match(_texto(p)))]
    if len(rotulos) != 1:
        raise ValueError(f"SMVM: se esperaba un titular '{cuadro['titular']} (mes año)' y hay "
                         f"{len(rotulos)}")
    p, m = rotulos[0]
    mes = meses.numero(m.group(1))
    if mes is None:
        raise ValueError(f"SMVM: mes ilegible en el titular {_texto(p)!r}")
    importes = p.parent.find_all("span", class_="h3") if p.parent else []
    if len(importes) != 1:
        raise ValueError(f"SMVM: el titular {_texto(p)!r} no tiene un único monto al lado")
    filas = [(dt.date(int(m.group(2)), mes, 1), _monto(_texto(importes[0]), "titular"))]

    # Tabla: encabezados exactos, y la columna del salario por su encabezado.
    tablas = buscar("table")
    if len(tablas) != 1:
        raise ValueError(f"SMVM: se esperaba una tabla en la sección y hay {len(tablas)}")
    encabezados = [_texto(th) for th in tablas[0].find_all("th")]
    if encabezados != cuadro["encabezados"]:
        raise ValueError(f"SMVM: encabezados de la tabla {encabezados} distintos de los "
                         f"esperados {cuadro['encabezados']}")
    (columna,) = cuadro["columnas"]
    col = encabezados.index(columna)
    cuerpo = tablas[0].find("tbody") or tablas[0]
    for tr in cuerpo.find_all("tr"):
        celdas = [_texto(td) for td in tr.find_all("td")]
        if not celdas:
            continue
        if len(celdas) != len(encabezados):
            raise ValueError(f"SMVM: fila con {len(celdas)} celdas y {len(encabezados)} "
                             f"encabezados: {celdas}")
        f = _FECHA.match(celdas[0])
        if not f or not 1 <= int(f.group(1)) <= 12:
            raise ValueError(f"SMVM: fecha con formato inesperado {celdas[0]!r} "
                             f"(se esperaba '1/M/AAAA')")
        fecha = dt.date(int(f.group(2)), int(f.group(1)), 1)
        filas.append((fecha, _monto(celdas[col], f"fila {celdas[0]!r}")))

    if len(filas) < MIN_MESES:
        raise ValueError(f"SMVM: la página trajo {len(filas)} meses (mínimo {MIN_MESES})")
    for (a, va), (b, vb) in zip(filas, filas[1:]):
        if b != _siguiente(a):
            raise ValueError(f"SMVM: meses no consecutivos entre {a:%Y-%m} y {b:%Y-%m}")
        if vb < va:
            # Un cronograma del SMVM no baja en pesos corrientes. Es más probable una columna
            # o una fila cruzada que un decreto que lo reduzca: se revisa a mano.
            raise ValueError(f"SMVM: el monto baja de {va:g} ({a:%Y-%m}) a {vb:g} ({b:%Y-%m})")
    return filas, resolucion


def get_cuadro(cuadro: dict) -> tuple[dict[str, list], list[str], str]:
    """Baja la página y devuelve ({serie: [(mes, monto)]}, descartes, resolución vigente).

    Mismo contrato que `source_pdf.get_cuadro`. El tercer elemento sólo va al log: en la base
    `fuente` es la página (fija), que es lo que reconoce `config.CUADRO_POR_SERIE`.
    """
    resp = http.fetch(cuadro["url"])
    filas, resolucion = parse_pagina(resp.content, cuadro)
    (serie,) = cuadro["columnas"].values()
    return {serie: filas}, [], resolucion


if __name__ == "__main__":  # smoke test
    from . import config
    for nombre, cuadro in config.SERIES_HTML.items():
        series, _, resolucion = get_cuadro(cuadro)
        print(f"[{nombre}] {resolucion}")
        for serie, filas in series.items():
            for f, v in filas:
                print(f"  {serie:8} {f:%Y-%m}  {v:,.0f}")
