"""Lectura en streaming del pivot cache de un .xlsx (las tablas dinámicas de argentina.gob.ar).

Algunos organismos publican en argentina.gob.ar un zip con un .xlsx cuya hoja visible es una
tabla dinámica de UN mes, pero que adentro trae el dato entero en el pivot cache:

  - `xl/pivotCache/pivotCacheDefinitionN.xml` lista los campos (`cacheField name=...`) con su
    dominio en `sharedItems`;
  - `xl/pivotCache/pivotCacheRecordsN.xml` trae un `<r>` por registro, con un hijo por campo:
    `<x v="i"/>` es el índice al dominio del campo y `<n>`/`<s>`/`<d>`/`<b>`/`<e>` un valor
    literal; `<m/>` es vacío.

Lo usan `ventas_combustibles` y `refinacion` como respaldo de Superset. Cada dataset hace su
agregación (y sus controles) sobre lo que devuelve `registros`; acá sólo vive lo que es igual
para todos: abrir el zip, elegir el cache POR NOMBRE DE CAMPOS (no por número: el xlsx de
refinación trae dos caches con campos parecidos) y recorrer los registros con memoria plana.

`error` es la excepción del dataset que llama (su `FormatoInesperado`), para que el formato roto
se reporte con la misma clase que el resto de su parser.
"""
from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Iterator, Sequence
from xml.etree.ElementTree import fromstring, iterparse

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _valor(el) -> str | None:
    """Valor de un ítem del pivot cache (`<n>`, `<s>`, `<d>`, `<b>`, `<e>`); `<m/>` = None."""
    return None if el.tag == NS + "m" else el.get("v")


def abrir_xlsx(contenido: bytes, *, error: type[Exception]) -> zipfile.ZipFile:
    """El zip de descarga trae un único .xlsx adentro; se acepta también el .xlsx pelado."""
    z = zipfile.ZipFile(io.BytesIO(contenido))
    if any(n.startswith("xl/") for n in z.namelist()):
        return z
    xlsx = [n for n in z.namelist() if n.lower().endswith(".xlsx")]
    if len(xlsx) != 1:
        raise error(f"el zip no trae un único .xlsx: {z.namelist()}")
    return zipfile.ZipFile(io.BytesIO(z.read(xlsx[0])))


def elegir_cache(x: zipfile.ZipFile, campos: Sequence[str], *, error: type[Exception]
                 ) -> tuple[list[str], list[list[str | None]], str]:
    """(nombres de campo, dominio de cada campo, nombre del XML de registros) del ÚNICO pivot
    cache que trae todos los `campos`. Ninguno o más de uno: corta (elegir uno a ciegas podría
    sumar otra tabla). El XML de registros lleva el mismo número que la definición."""
    defs = sorted(n for n in x.namelist()
                  if re.fullmatch(r"xl/pivotCache/pivotCacheDefinition\d+\.xml", n))
    hits = []
    for nombre in defs:
        raiz = fromstring(x.read(nombre))
        cfs = raiz.findall(f"{NS}cacheFields/{NS}cacheField")
        nombres = [c.get("name") for c in cfs]
        if set(campos) <= set(nombres):
            dominios = [[_valor(it) for it in c.iterfind(f"{NS}sharedItems/*")] for c in cfs]
            hits.append((nombres, dominios, nombre.replace("Definition", "Records")))
    if len(hits) != 1:
        raise error(f"se esperaba 1 pivot cache con los campos {tuple(campos)} y hay "
                    f"{len(hits)}")
    nombres, dominios, registros = hits[0]
    if registros not in x.namelist():
        raise error(f"falta {registros} en el xlsx")
    return nombres, dominios, registros


def registros(contenido: bytes, campos: Sequence[str], *, error: type[Exception]
              ) -> Iterator[tuple[str | None, ...]]:
    """Zip (o .xlsx) -> una tupla por registro con los valores de `campos`, en ese orden.

    Los índices `<x>` ya vienen traducidos al dominio del campo; `<m/>` es None. Se recorre en
    streaming: el XML de registros puede pesar ~160 MB descomprimido (ventas). Tampoco alcanza
    con vaciar cada `<r>` (`el.clear()`): el elemento vacío sigue colgado de la raíz y con
    ~1,46 M registros eso son ~140 MB de pico. Se toma la raíz en el primer evento y se la vacía
    después de cada registro, así la memoria queda plana.
    """
    x = abrir_xlsx(contenido, error=error)
    nombres, dominios, xml = elegir_cache(x, campos, error=error)
    indices = [nombres.index(n) for n in campos]
    necesarios = set(indices)
    tag_r = NS + "r"
    with x.open(xml) as f:
        eventos = iterparse(f, events=("start", "end"))
        _, raiz = next(eventos)
        for evento, el in eventos:
            if evento != "end" or el.tag != tag_r:
                continue
            vals: dict[int, str | None] = {}
            for i, c in enumerate(el):
                if i not in necesarios:
                    continue
                vals[i] = dominios[i][int(c.get("v"))] if c.tag == NS + "x" else _valor(c)
            raiz.clear()  # suelta este <r> (y los anteriores): memoria plana
            if len(vals) != len(necesarios):
                raise error(f"registro del pivot cache con campos de menos: {vals}")
            yield tuple(vals[i] for i in indices)
