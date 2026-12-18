"""Fuente: planilla anual depAAAA.xls del BCRA (depósitos y obligaciones, serie diaria).

    https://www.bcra.gob.ar/archivos/Pdfs/PublicacionesEstadisticas/depAAAA.xls

Un año inexistente devuelve 404 con una página HTML: se exige status 200 y la firma OLE2 del
.xls (D0 CF 11 E0); cualquier otra cosa es `FormatoInesperado` (o `NoPublicado` si es 404).

## Layout (igual de 2000 a 2026)

- Fila 25: código de cada columna (dep000 = fecha; deptot*/deppub*/deppri* = series). Es la
  CLAVE: estable entre años, a diferencia de los rótulos, que cambian de fila y de redacción.
- Filas 0-11: encabezado en inglés; 12-24: en español. Fila 15: título del bloque, que dice la
  moneda y la unidad ("EN MONEDAS NACIONAL Y EXTRANJERA ... millones de pesos", "EN MONEDA
  NACIONAL ... millones de pesos", "EN MONEDA EXTRANJERA ... millones de dólares
  estadounidenses"). Filas 16-24: rótulo jerárquico (Depósitos > De efectivo > Plazo fijo >
  De 30 a 59 días), con celdas combinadas.
- Desde la fila 26: una fila por día hábil. La fecha es un número AAAAMMDD (20260930.0), no
  un serial de Excel. OJO: el ETL viejo hacía `str(fecha).rstrip('.0')` y convertía
  "20261210.0" en "2026121" -> se perdían todos los días 10, 20 y 30. Acá se parsea como
  entero (`parse_fecha`).

## Rótulo legible

Se arma recorriendo las columnas de izquierda a derecha con un "rótulo vigente" por fila del
encabezado (forward fill horizontal): una celda nueva en una fila reemplaza el vigente de esa
fila y borra los de las filas de abajo. El rótulo de una columna es el camino de los vigentes
hasta la fila más profunda en la que la columna tiene texto propio (o cubierto por una celda
combinada). Una columna sin texto propio en ninguna fila queda sin rótulo (son columnas
discontinuadas, vacías en el año).
"""
from __future__ import annotations

import datetime as dt
import re

from etl.core import http
from . import config

HEADERS = {"User-Agent": "Mozilla/5.0 (bcra_depositos ETL)"}
TIMEOUT = (15, 120)
PRESUPUESTO = 240
FIRMA_XLS = b"\xd0\xcf\x11\xe0"
_CODIGO = re.compile(r"^(deptot|deppub|deppri)\d{3}$")


class FormatoInesperado(RuntimeError):
    """La planilla no tiene la forma esperada. No se adivina: se corta."""


class NoPublicado(Exception):
    """El BCRA devolvió 404: el año no existe (todavía)."""


def url(anio: int) -> str:
    return config.URL.format(anio=anio)


# -- fechas -----------------------------------------------------------------------------------

def parse_fecha(v) -> dt.date | None:
    """Fecha AAAAMMDD de la columna dep000 (float, int o texto). None si la celda está vacía.

    20260930.0 -> 2026-09-30; "20261210" -> 2026-12-10. Cualquier otra cosa levanta
    FormatoInesperado (nunca se recorta texto: ese fue el bug del ETL viejo).
    """
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, bool):
        raise FormatoInesperado(f"fecha inesperada: {v!r}")
    if isinstance(v, (int, float)):
        if float(v) != int(v):
            raise FormatoInesperado(f"fecha con decimales: {v!r}")
        n = int(v)
    else:
        s = v.strip()
        if re.fullmatch(r"\d{8}(\.0+)?", s):
            n = int(s.split(".")[0])
        else:
            raise FormatoInesperado(f"fecha inesperada: {v!r}")
    a, md = divmod(n, 10000)
    m, d = divmod(md, 100)
    try:
        f = dt.date(a, m, d)
    except ValueError:
        raise FormatoInesperado(f"fecha inválida: {v!r}") from None
    if not 1990 <= a <= 2100:
        raise FormatoInesperado(f"fecha fuera de rango: {v!r}")
    return f


# -- grilla (abstracción de la hoja, para testear sin .xls) --------------------------------------

class Grilla:
    """Hoja como matriz de celdas + celdas combinadas [(r0, r1, c0, c1)) estilo xlrd."""

    def __init__(self, celdas: list[list], combinadas=()):
        self.celdas = celdas
        self.nrows = len(celdas)
        self.ncols = max((len(f) for f in celdas), default=0)
        self._origen = {}
        for r0, r1, c0, c1 in combinadas:
            for r in range(r0, r1):
                for c in range(c0, c1):
                    self._origen[(r, c)] = (r0, c0)

    @classmethod
    def de_xlrd(cls, sh) -> "Grilla":
        celdas = [sh.row_values(r) for r in range(sh.nrows)]
        return cls(celdas, getattr(sh, "merged_cells", ()) or ())

    def valor(self, r: int, c: int):
        if r >= self.nrows or c >= len(self.celdas[r]):
            return ""
        return self.celdas[r][c]

    def texto(self, r: int, c: int) -> tuple[str, bool]:
        """(texto de la celda o de su combinada, es_origen)."""
        r0, c0 = self._origen.get((r, c), (r, c))
        v = self.valor(r0, c0)
        return (str(v).strip() if v not in (None, "") else ""), (r0, c0) == (r, c)


def limpiar(s: str) -> str:
    s = s.replace("\n", " ").strip().lstrip("´'`")
    s = re.sub(r"(?<=[a-záéíóúñ])-\s*(?=[a-záéíóúñ])", "", s)   # "Acepta-ciones"
    s = re.sub(r"\s*\(\d\)\s*", " ", s)                          # llamadas "(2)"
    s = re.sub(r"\s+", " ", s).strip()
    return s


def rotulos(g: Grilla, columnas: list[int]) -> dict[int, str | None]:
    """{columna: rótulo "A > B > C"} con el forward fill descripto en el docstring."""
    filas = list(config.FILAS_ROTULO)
    vigente: dict[int, str] = {}
    out: dict[int, str | None] = {}
    for c in range(max(columnas) + 1):
        propias = []
        for r in filas:
            t, origen = g.texto(r, c)
            if not t:
                continue
            propias.append(r)
            if origen or vigente.get(r) != t:
                vigente[r] = t
                for rr in filas:
                    if rr > r and rr not in [x for x in filas if g.texto(x, c)[0]]:
                        vigente.pop(rr, None)
        if c not in columnas:
            continue
        if not propias:
            out[c] = None
            continue
        camino = []
        for r in filas:
            if r > max(propias):
                break
            t = vigente.get(r)
            if t:
                t = limpiar(t)
                # En planillas viejas el título del bloque (fila 15) baja a la 16: no es rótulo.
                if "serie_diaria" in t.lower() or "serie diaria" in t.lower():
                    continue
                if t and t.lower() != "fecha" and (not camino or camino[-1] != t):
                    camino.append(t)
        out[c] = " > ".join(camino) or None
    return out


def titulos(g: Grilla, columnas: list[int]) -> dict[int, str]:
    """{columna: título del bloque (fila 15) con forward fill}."""
    out, vigente = {}, ""
    for c in range(max(columnas) + 1):
        t, _ = g.texto(config.FILA_TITULO, c)
        if t:
            vigente = t
        out[c] = vigente
    return out


def moneda_unidad(titulo: str, rotulo: str | None) -> tuple[str, str]:
    """(moneda, unidad) de una columna: moneda total|ML|ME, unidad 'ARS millones' |
    'USD millones' | 'porcentaje'."""
    t = titulo.upper()
    r = (rotulo or "").lower()
    if "no informantes" in r or "no informantes" in titulo.lower():
        mon = "ME" if "moneda extranjera" in r else "ML" if "moneda nacional" in r else "total"
        return mon, "porcentaje"
    if "MONEDAS NACIONAL Y EXTRANJERA" in t:
        mon = "total"
    elif "MONEDA NACIONAL" in t:
        mon = "ML"
    elif "MONEDA EXTRANJERA" in t:
        mon = "ME"
    else:
        raise FormatoInesperado(f"título de bloque sin moneda: {titulo!r}")
    tl = titulo.lower()
    if "millones de dólares" in tl or "millones de dolares" in tl:
        uni = "USD millones"
    elif "millones de pesos" in tl or (mon != "ME" and "millones" in tl):
        # Hasta ~2015 el bloque total dice sólo "saldos en millones": ML + ME convertida = pesos.
        uni = "ARS millones"
    else:
        raise FormatoInesperado(f"título de bloque sin unidad: {titulo!r}")
    if (mon == "ME") != (uni == "USD millones"):
        raise FormatoInesperado(f"moneda {mon} con unidad {uni}: {titulo!r}")
    return mon, uni


# -- parseo -----------------------------------------------------------------------------------

def parse_hoja(g: Grilla, sector: str):
    """(datos {serie: {fecha: valor}}, catálogo {serie: dict}, tipo de cambio {fecha: tc}).

    Sólo las columnas con código del prefijo del sector (`config.PREFIJO`). Una celda vacía o
    con texto no es dato. Las columnas de entidades no informantes de Total_sectores tienen su
    propia columna de fecha y sólo se toman si coincide con la de la fila.
    """
    pref = config.PREFIJO[sector]
    cols, tc_col = [], None
    for c in range(g.ncols):
        cod = str(g.valor(config.FILA_CODIGOS, c)).strip()
        if _CODIGO.match(cod) and cod.startswith(pref):
            cols.append((c, cod))
        elif cod in config.TC_CODIGOS and tc_col is None:
            tc_col = c
    if str(g.valor(config.FILA_CODIGOS, config.COL_FECHA)).strip() != "dep000":
        raise FormatoInesperado(f"{sector}: la columna 0 de la fila 25 no es dep000")
    if not cols:
        raise FormatoInesperado(f"{sector}: no hay códigos {pref}* en la fila 25")
    codigos = [cod for _, cod in cols]
    repetidos = {x for x in codigos if codigos.count(x) > 1}
    if repetidos:
        raise FormatoInesperado(f"{sector}: códigos repetidos {sorted(repetidos)}")

    ncols = [c for c, _ in cols]
    rot = rotulos(g, ncols)
    tit = titulos(g, ncols)
    # Columna de fecha propia del bloque de no informantes: el segundo dep000 de la fila de
    # códigos (hoy la 145, pero se busca para no leer esos % contra la fecha principal si el
    # BCRA corre columnas).
    fechas_dep000 = [c for c in range(g.ncols)
                     if str(g.valor(config.FILA_CODIGOS, c)).strip() == "dep000"]
    col_fecha_ni = fechas_dep000[1] if len(fechas_dep000) > 1 else None
    if col_fecha_ni is None and any(
            "no informantes" in f"{tit[c]} {rot[c] or ''}".lower() for c in ncols):
        raise FormatoInesperado(f"{sector}: hay columnas de no informantes pero no su "
                                "columna de fecha (segundo dep000 en la fila 25)")

    datos: dict[str, dict[dt.date, float]] = {cod: {} for cod in codigos}
    tc: dict[dt.date, float] = {}
    for r in range(config.FILA_DATOS, g.nrows):
        f = parse_fecha(g.valor(r, config.COL_FECHA))
        if f is None:
            continue
        f_ni = parse_fecha(g.valor(r, col_fecha_ni)) if col_fecha_ni is not None else None
        for c, cod in cols:
            if col_fecha_ni is not None and c > col_fecha_ni and f_ni != f:
                continue
            v = g.valor(r, c)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                datos[cod][f] = float(v)
        if tc_col is not None:
            v = g.valor(r, tc_col)
            if isinstance(v, (int, float)) and v:
                tc[f] = float(v)

    catalogo = {}
    for c, cod in cols:
        mon, uni = moneda_unidad(tit[c], rot[c])
        catalogo[cod] = {"sector": sector, "moneda": mon, "unidad": uni, "rotulo": rot[c],
                         "columna": c, "con_datos": bool(datos[cod])}
    return datos, catalogo, tc


def identidad(datos: dict[str, dict[dt.date, float]], tc: dict[dt.date, float],
              sector: str) -> list[str]:
    """Días en que total ML+ME != ML + ME * tipo de cambio (relativo, TOL_IDENTIDAD)."""
    tot, ml, me = config.IDENTIDAD[sector]
    if datos.get(tot) and not tc:
        # Sin tipo de cambio no hay control: falla en vez de aprobar el año sin comparar.
        return [f"{sector}: no se encontró la columna de tipo de cambio; identidad sin controlar"]
    malos = []
    for f, v in sorted(datos.get(tot, {}).items()):
        a, b, t = datos.get(ml, {}).get(f), datos.get(me, {}).get(f), tc.get(f)
        if a is None or b is None or t is None or not v:
            continue
        calc = a + b * t
        if abs(calc / v - 1) > config.TOL_IDENTIDAD:
            malos.append(f"{f} {tot}={v:,.0f} vs {ml}+{me}*tc={calc:,.0f}")
    return malos


def parse(blob: bytes):
    """{sector: (datos, catálogo, tc)} de las hojas de `config.HOJAS` de un depAAAA.xls."""
    import xlrd

    try:
        wb = xlrd.open_workbook(file_contents=blob, formatting_info=True)
    except Exception as e:  # noqa: BLE001 — xls corrupto o truncado
        raise FormatoInesperado(f"no se pudo abrir el xls: {type(e).__name__}: {e}") from e
    nombres = wb.sheet_names()
    out = {}
    for hoja, sector in config.HOJAS.items():
        if hoja not in nombres:
            raise FormatoInesperado(f"falta la hoja {hoja!r} (hay {nombres})")
        out[sector] = parse_hoja(Grilla.de_xlrd(wb.sheet_by_name(hoja)), sector)
        n = sum(1 for s in out[sector][0].values() if s)
        if n < config.MIN_SERIES_HOJA:
            raise FormatoInesperado(f"{hoja}: sólo {n} series con datos "
                                    f"(mínimo {config.MIN_SERIES_HOJA})")
    return out


def bajar(anio: int) -> bytes:
    """Bytes del depAAAA.xls. `NoPublicado` si 404; FormatoInesperado si no es un xls."""
    import requests

    u = url(anio)
    try:
        resp = http.fetch(u, headers=HEADERS, timeout=TIMEOUT, presupuesto=PRESUPUESTO)
    except requests.HTTPError as e:
        r = getattr(e, "response", None)
        if r is not None and r.status_code == 404:
            raise NoPublicado(u) from None
        raise
    cuerpo = resp.content or b""
    if not cuerpo.startswith(FIRMA_XLS):
        raise FormatoInesperado(f"la respuesta de {u} no es un xls ({cuerpo[:15]!r})")
    return cuerpo
