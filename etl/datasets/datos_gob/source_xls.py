"""Fuente: planillas .xls de cuadros del INDEC (`indec.gob.ar/ftp/cuadros/...`).

Tercera fuente del dataset, y la PRIMARIA para las series que lista `config.SERIES_XLS`:
`expo_total`, `impo_total` y `saldo_total` (balanza comercial del ICA, `balanmensual.xls`), e
`isac`, `ipi_manufacturero`, `ventas_supermercados` y `ventas_centros_compras` desde el
2026-12-10. La API de series de tiempo queda de respaldo; ver la nota en config.py.

El formato de la balanza es un cuadro para leer, no una tabla:

  fila  col0        col1         col2           ...  col7           ...  col12
  2     Período                  Exportaciones       Importaciones       Saldo
  3                              Total mensual       Total mensual
  4                              Millones de dólares ...
  6     1990        Enero        795.559099          385.75274           409.806359
  7                 Febrero      811.273028          ...
  ...
  474   2026*       Enero        ...
  481               Agostoe      8882.58249877       ...
  484   Nota: ...
  486   *  Dato provisorio para los años 2024 y 2025
  487   e   Dato estimado para exportaciones de agosto de 2026

  - el año va SÓLO en el primer mes de cada año; el resto hereda el último visto
  - entre años hay una fila vacía
  - las MARCAS van pegadas al texto, sin separador: `2026*` en el año (todo el año provisorio) y
    `Agostoe` en el mes (dato estimado). La leyenda del pie dice "2024 y 2025" pero la celda de
    2026 también trae `*`: manda la celda, no la leyenda.
  - el pie empieza con 'Nota:', '*', 'e', 'Fuente:' en col0 y col1 vacía

Los valores son numéricos (celda float), sin formateo de miles ni coma decimal: acá no hay nada
que parsear, a diferencia del CSV.

Las otras planillas cambian en detalles que se declaran en la config del cuadro, no en código:

  - `hoja`: la serie no está en la primera hoja ('Cuadro 1', 'Cuadro 3.', 'CuadroWEB_3').
  - `col_anio` / `col_mes`: en el IPI el año va en col1 y el mes en col2 (col0 sólo dice
    'Período'). Default 0 / 1, como en la balanza.
  - `col_fecha`: supermercados y centros de compras no traen año y mes en texto sino UNA celda
    de fecha (datetime en el .xlsx, número de serie de Excel en el .xls). Excluye a las dos
    anteriores.
  - `encabezados` con TUPLA: el primer texto se busca en la fila 'Período' (ahí se ubica la
    columna) y los demás tienen que aparecer debajo, en alguna de las 3 filas siguientes. Hace
    falta porque en ISAC e IPI la fila 'Período' dice sólo 'Serie original': lo que distingue al
    nivel general es la fila de abajo.
  - `titulo`: texto que el título del cuadro (filas sobre 'Período') tiene que contener. Es el
    control de la BASE de los índices ('base 2004=100'): un cambio de base no toca la unidad
    ('Números índice') y cambiaría el nivel de toda la serie.
  - `escala`: factor por el que se multiplica cada valor. La planilla publica millones de pesos
    y lo guardado (lo que publicaba la API) está en miles de pesos (supermercados) o en pesos
    (centros de compras).
  - `min_meses`: piso de meses propio; las series que arrancan en 2012-2017 no llegan a 360.
  - `desest`: columnas de la serie desestacionalizada oficial, {col: serie}. Van aparte de las
    observadas (ver `cargar_desest_oficial` en run.py).
  - `archivo`: regex del link al archivo. Si está, `url` es la PÁGINA del tema en el sitio del
    INDEC y el archivo se descubre en cada corrida (ver `resolver_archivo`): ISAC, IPI y centros
    de compras llevan el año o el mes en el nombre.

El .xlsx (supermercados) se lee con openpyxl y se adapta a la interfaz de xlrd que usa el parser,
así el parseo es uno solo.

TRAMPA DEL INDEC: una URL inexistente bajo indec.gob.ar NO devuelve 404, devuelve una página
HTML con HTTP 200. Por eso se valida la firma del archivo (OLE2, la de un .xls binario), los
encabezados de las columnas que se leen y una cantidad mínima de meses. Sin eso, un cambio de
nombre del archivo pasaría como "planilla sin datos" y la serie quedaría congelada en silencio.
"""
from __future__ import annotations

import datetime as dt
import io
import re
from urllib.parse import urljoin

import openpyxl
import xlrd

from etl.core import http, meses

TIMEOUT = 60

# Firma de un archivo OLE2 (el .xls binario de Excel 97-2003). Lo primero que se mira: si la
# fuente devolvió HTML con 200, falla acá con un mensaje claro y no adentro de xlrd.
FIRMA_OLE2 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# Firma de un .xlsx (un zip).
FIRMA_XLSX = b"PK\x03\x04"

# Mínimo de meses para dar la planilla por buena, salvo que el cuadro declare `min_meses`. La de
# balanza comercial trae ~440 desde 1990; 30 años de piso deja pasar cualquier recorte razonable y
# frena una planilla truncada.
MIN_MESES = 360

# Cuántas filas del principio se barren buscando el encabezado. Hoy está en la fila 2.
FILAS_ENCABEZADO = 10

# Marcas que el INDEC pega al año o al mes. Cualquier OTRA marca hace fallar la corrida: no
# sabemos qué significa y no se adivina la calidad de un dato.
#   '*'  dato provisorio
#   'e'  dato estimado
MARCAS = {"*": "provisorio", "e": "estimado"}

_RX_ANIO = re.compile(r"(\d{4})\s*([^\d]*)")


def _anio_max() -> int:
    return dt.date.today().year + 1


def _texto(celda) -> str:
    """Texto de una celda. Un año guardado como número (2026.0) sale '2026', no '2026.0'."""
    v = celda.value
    if celda.ctype == xlrd.XL_CELL_NUMBER and float(v).is_integer():
        return str(int(v))
    return str(v).strip()


def _marcas(sufijo: str, donde: str) -> set[str]:
    """Marcas de un sufijo ('*', 'e', ' *'...). Levanta ante un carácter desconocido."""
    sufijo = sufijo.replace(" ", "")
    desconocidas = set(sufijo) - set(MARCAS)
    if desconocidas:
        raise ValueError(f"marca desconocida {''.join(sorted(desconocidas))!r} en {donde}. "
                         f"Conocidas: {MARCAS}. Revisar la leyenda del pie de la planilla.")
    return set(sufijo)


def _parse_anio(texto: str) -> tuple[int, set[str]]:
    m = _RX_ANIO.fullmatch(texto)
    if not m:
        raise ValueError(f"celda de año ilegible {texto!r}")
    return int(m.group(1)), _marcas(m.group(2), f"el año {texto!r}")


def _parse_mes(texto: str) -> tuple[int, set[str]]:
    """'Agostoe' -> (8, {'e'}). El mes más largo reconocible, y el resto tienen que ser marcas.

    No alcanza con sacar las 'e' finales con un strip: 'Septiembre' termina en 'e' y es el mes
    sin marca. Se busca entonces el PREFIJO más largo que sea un mes, y sólo lo que sobra se
    interpreta como marca: 'Septiembree' -> ('septiembre', 'e').
    """
    t = texto.strip()
    for corte in range(len(t), 0, -1):
        n = meses.numero(t[:corte])
        if n is not None:
            return n, _marcas(t[corte:], f"el mes {texto!r}")
    raise ValueError(f"mes ilegible {texto!r}")


def _valor(celda, donde: str) -> float | None:
    """Número, o None si la celda está vacía (hueco legítimo). Texto en una celda de dato: falla."""
    if celda.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
        return None
    if celda.ctype == xlrd.XL_CELL_NUMBER:
        return float(celda.value)
    if celda.ctype == xlrd.XL_CELL_TEXT and not celda.value.strip():
        return None
    raise ValueError(f"valor no numérico {celda.value!r} en {donde}")


_VACIA = xlrd.sheet.Cell(xlrd.XL_CELL_EMPTY, "")


def _celda(hoja, r: int, c: int):
    """`hoja.cell(r, c)`, pero una columna más allá del largo de la fila es una celda vacía.

    xlrd guarda filas de largo variable: si el INDEC saca una columna, `hoja.cell` revienta con
    IndexError en vez de devolver vacío, y esa excepción no la ataja nadie (se cae el run entero
    en lugar de caer al respaldo).
    """
    return hoja.cell(r, c) if c < hoja.row_len(r) else _VACIA


def _norm(texto: str) -> str:
    """`meses.normalizar` y además espacios internos colapsados: el INDEC escribe
    'ISAC     nivel general' en una columna y 'ISAC nivel general' en la de al lado."""
    return " ".join(meses.normalizar(texto).split())


class _HojaXlsx:
    """Una hoja de openpyxl con la interfaz de xlrd que usa este módulo (`nrows`, `row_len`,
    `cell`). Las fechas quedan como celdas XL_CELL_DATE con un `datetime` de valor."""

    def __init__(self, ws):
        self._filas = [[self._a_celda(v) for v in fila] for fila in ws.iter_rows(values_only=True)]
        self.nrows = len(self._filas)

    @staticmethod
    def _a_celda(v):
        if v is None:
            return _VACIA
        if isinstance(v, bool):  # bool es int en Python: que no pase como número
            return xlrd.sheet.Cell(xlrd.XL_CELL_TEXT, str(v))
        if isinstance(v, (int, float)):
            return xlrd.sheet.Cell(xlrd.XL_CELL_NUMBER, float(v))
        if isinstance(v, (dt.datetime, dt.date)):
            return xlrd.sheet.Cell(xlrd.XL_CELL_DATE, v)
        return xlrd.sheet.Cell(xlrd.XL_CELL_TEXT, str(v))

    def row_len(self, r: int) -> int:
        return len(self._filas[r])

    def cell(self, r: int, c: int):
        return self._filas[r][c]


def _abrir(url: str, contenido: bytes, hoja: str | None):
    """(hoja, datemode) de un .xls o un .xlsx, según la firma. Página HTML u otra cosa: ValueError."""
    try:
        if contenido.startswith(FIRMA_OLE2):
            libro = xlrd.open_workbook(file_contents=contenido)
            return (libro.sheet_by_name(hoja) if hoja else libro.sheet_by_index(0)), libro.datemode
        if contenido.startswith(FIRMA_XLSX):
            libro = openpyxl.load_workbook(io.BytesIO(contenido), read_only=True, data_only=True)
            try:
                return _HojaXlsx(libro[hoja] if hoja else libro.worksheets[0]), 0
            finally:
                libro.close()
    except KeyError as e:  # openpyxl: hoja inexistente
        raise ValueError(f"{url}: no tiene la hoja {hoja!r} ({e})") from e
    except xlrd.XLRDError as e:  # xlrd: archivo ilegible u hoja inexistente
        raise ValueError(f"{url}: xls ilegible ({e})") from e
    except Exception as e:  # zip roto, xml inválido: cualquier cosa es "no se puede leer"
        raise ValueError(f"{url}: xlsx ilegible ({type(e).__name__}: {str(e)[:200]})") from e
    raise ValueError(f"{url} no es un .xls ni un .xlsx (empieza con {contenido[:40]!r}). Probable "
                     f"página de error del INDEC servida con HTTP 200.")


def resolver_archivo(cuadro: dict) -> str:
    """URL del archivo a bajar. Sin `archivo` en la config, es `url` (nombre fijo).

    Con `archivo` (regex), `url` es la página del tema y se toma el link que matchee. Si hay
    varios —centros de compras lista `sh_compras_10_19.xls` (serie vieja, 2019) junto al vigente
    `sh_compras_11_26.xls`— gana el de mayor (`anio`, `mes`), los grupos con nombre de la regex.
    Un año de 2 dígitos se completa con `meses.anio_2d`. Ningún link: ValueError, y la serie cae
    al respaldo.

    La regex matchea el camino desde `ftp/` y se resuelve contra la RAÍZ del host, no contra la
    página: los href vienen como '/ftp/...' o '../../ftp/...', relativos a la URL que ve el
    navegador (`/indec/web/Nivel4-Tema-...`), no a la vista parcial que se baja acá
    (`/Nivel4/Tema/...`). Resueltos contra esta última darían `/Nivel4/Tema/ftp/...`.
    """
    if "archivo" not in cuadro:
        return cuadro["url"]
    resp = http.fetch(cuadro["url"], timeout=TIMEOUT)
    rx = re.compile(cuadro["archivo"], re.IGNORECASE)
    candidatos = {}
    for m in rx.finditer(resp.text):
        anio = int(m.group("anio"))
        anio = meses.anio_2d(anio) if anio < 100 else anio
        mes = int(m.groupdict().get("mes") or 0)
        candidatos[(anio, mes)] = m.group(0)
    if not candidatos:
        raise ValueError(f"{cuadro['url']}: ningún link coincide con {cuadro['archivo']!r} "
                         f"(¿cambió la página o el nombre del archivo?)")
    return urljoin(cuadro["url"], "/" + candidatos[max(candidatos)])


def _fila_encabezado(hoja) -> int:
    """Fila donde col0 dice 'Período'."""
    for r in range(min(FILAS_ENCABEZADO, hoja.nrows)):
        if _norm(_texto(_celda(hoja, r, 0))) == "periodo":
            return r
    raise ValueError(f"no se encontró la fila 'Período' en las primeras {FILAS_ENCABEZADO} filas")


def _textos_encabezado(encabezado) -> tuple[str, ...]:
    """Un encabezado de la config es un texto o una tupla (fila 'Período', debajo...)."""
    return (encabezado,) if isinstance(encabezado, str) else tuple(encabezado)


def _ubicar_columnas(hoja, fila0: int, columnas: dict, encabezados: dict,
                     avisos: list[str]) -> dict:
    """Columnas efectivas: la configurada si trae su encabezado; si no, la única que lo traiga.

    El INDEC corre columnas de un mes a otro (oct-2026 'Saldo' pasó de col11 a col12; nov-2026
    volvió a col11). Fijar el índice obliga a un fix por cada corrimiento; buscar por el texto
    del encabezado sigue a la columna sin perder el control que importa: que lo leído como
    'Importaciones' diga 'Importaciones'. Si el texto no aparece, o aparece en más de una
    columna, se falla (ValueError) y la serie cae al respaldo. Con un encabezado en tupla, la
    columna se ubica por el PRIMER texto (el de la fila 'Período').
    """
    textos = {c: _norm(_texto(_celda(hoja, fila0, c))) for c in range(hoja.row_len(fila0))}
    efectivas: dict = {}
    for col, serie in columnas.items():
        titulo = _textos_encabezado(encabezados[col])[0]
        esperado = _norm(titulo)
        if textos.get(col) == esperado:
            nueva = col
        else:
            candidatas = [c for c, t in textos.items() if t == esperado]
            if len(candidatas) != 1:
                raise ValueError(f"encabezado {titulo!r}: esperado en col {col} (dice "
                                 f"{textos.get(col, '')!r}), y aparece en {candidatas or 'ninguna'}. "
                                 f"Fila {fila0}: {textos}")
            nueva = candidatas[0]
            avisos.append(f"columna {titulo!r} corrida: col {col} -> col {nueva}")
        if nueva in efectivas:
            raise ValueError(f"col {nueva} asignada a {efectivas[nueva]!r} y a {serie!r}")
        efectivas[nueva] = serie
    return efectivas


def _debajo(hoja, fila0: int, c: int) -> list[str]:
    """Textos de la columna `c` en las 3 filas bajo 'Período' (subencabezados y unidad)."""
    return [_texto(_celda(hoja, r, c)) for r in range(fila0 + 1, min(fila0 + 4, hoja.nrows))]


def _validar_subencabezados(hoja, fila0: int, columnas: dict, encabezados_efectivos: dict) -> None:
    """Los textos 2..n de un encabezado en tupla tienen que estar bajo la columna efectiva."""
    for c, encabezado in encabezados_efectivos.items():
        vistas = _debajo(hoja, fila0, c)
        normal = {_norm(v) for v in vistas}
        for texto in _textos_encabezado(encabezado)[1:]:
            if _norm(texto) not in normal:
                raise ValueError(f"columna {c} ({columnas[c]!r}): falta el subencabezado "
                                 f"{texto!r} (bajo el encabezado dice {vistas})")


def _validar_unidad(hoja, fila0: int, columnas, unidad: str) -> None:
    """Cada columna leída tiene que declarar `unidad` en alguna de las 3 filas bajo 'Período'."""
    esperada = _norm(unidad)
    for c in columnas:
        vistas = _debajo(hoja, fila0, c)
        if not any(_norm(v) == esperada for v in vistas):
            raise ValueError(f"columna {c}: no declara la unidad {unidad!r} "
                             f"(bajo el encabezado dice {vistas})")


def _validar_titulo(hoja, fila0: int, titulo: str) -> None:
    """El título del cuadro (col0 de las filas sobre 'Período') tiene que contener `titulo`."""
    texto = " ".join(_texto(_celda(hoja, r, 0)) for r in range(fila0))
    if _norm(titulo) not in _norm(texto):
        raise ValueError(f"el título del cuadro no dice {titulo!r} (dice {texto[:200]!r}); "
                         f"¿cambió la base o el cuadro?")


def _fecha_celda(celda, datemode: int, donde: str) -> dt.date | None:
    """Fecha de una celda de período (modo `col_fecha`). None si la celda no es una fecha.

    datetime (xlsx) o número de serie de Excel (xls, sea XL_CELL_DATE o XL_CELL_NUMBER). Tiene
    que ser día 1: otra cosa no es un mes y no se adivina.
    """
    v = celda.value
    if isinstance(v, (dt.datetime, dt.date)):
        fecha = v.date() if isinstance(v, dt.datetime) else v
    elif celda.ctype in (xlrd.XL_CELL_DATE, xlrd.XL_CELL_NUMBER):
        try:
            fecha = xlrd.xldate_as_datetime(v, datemode).date()
        except (xlrd.xldate.XLDateError, ValueError, OverflowError) as e:
            raise ValueError(f"fecha ilegible {v!r} en {donde}") from e
    else:
        return None
    if fecha.day != 1:
        raise ValueError(f"fecha {fecha} en {donde} no es un primero de mes")
    return fecha


def get_cuadro(cuadro: dict) -> tuple[dict[str, list[tuple[dt.date, float, str]]],
                                      dict[str, list[tuple[dt.date, float]]], list[str], str]:
    """Baja una planilla (config de `config.SERIES_XLS`) y la parte en una serie por columna.

    Devuelve ({serie: [(fecha, valor, estado)]}, {serie: [(fecha, valor)]} de las columnas
    `desest`, descartes, url_del_archivo). `estado` es 'provisorio' si el mes o su año traen
    alguna marca ('*' provisorio, 'e' estimado) y 'definitivo' si no. Levanta ValueError ante
    cualquier formato que no reconoce: ante la duda se falla y entra el respaldo.
    """
    url = resolver_archivo(cuadro)
    resp = http.fetch(url, timeout=TIMEOUT)
    hoja, datemode = _abrir(url, resp.content, cuadro.get("hoja"))
    try:
        series, desest, descartes = _parse_cuadro(url, hoja, cuadro, datemode)
    except IndexError as e:  # red de seguridad: cualquier lectura fuera de rango es formato nuevo
        raise ValueError(f"{url}: celda fuera de rango ({e}); ¿cambió el formato?") from e
    return series, desest, descartes, url


def _parse_cuadro(url: str, hoja, cuadro: dict, datemode: int = 0,
                  ) -> tuple[dict[str, list[tuple[dt.date, float, str]]],
                             dict[str, list[tuple[dt.date, float]]], list[str]]:
    descartes: list[str] = []
    fila0 = _fila_encabezado(hoja)
    if cuadro.get("titulo"):
        _validar_titulo(hoja, fila0, cuadro["titulo"])
    # Observadas y desest se ubican JUNTAS: así una misma columna no puede quedar asignada a las
    # dos. La clave interna es (carril, serie).
    pedidas = {**{c: ("obs", s) for c, s in cuadro["columnas"].items()},
               **{c: ("desest", s) for c, s in cuadro.get("desest", {}).items()}}
    efectivas = _ubicar_columnas(hoja, fila0, pedidas, cuadro["encabezados"], descartes)
    inversa = {v: k for k, v in pedidas.items()}
    _validar_subencabezados(hoja, fila0, efectivas,
                            {c: cuadro["encabezados"][inversa[clave]]
                             for c, clave in efectivas.items()})
    if cuadro.get("unidad"):
        _validar_unidad(hoja, fila0, efectivas, cuadro["unidad"])
    escala = cuadro.get("escala", 1)
    col_fecha = cuadro.get("col_fecha")
    col_anio, col_mes = cuadro.get("col_anio", 0), cuadro.get("col_mes", 1)

    leidas: dict[tuple[str, str], list[tuple[dt.date, float, str]]] = {k: [] for k in efectivas.values()}
    anio: int | None = None
    marcas_anio: set[str] = set()
    fechas: list[dt.date] = []
    for r in range(fila0 + 1, hoja.nrows):
        if col_fecha is not None:
            celda = _celda(hoja, r, col_fecha)
            fecha = _fecha_celda(celda, datemode, f"fila {r} col {col_fecha}")
            if fecha is None:
                # Vacía o texto: subencabezados y el pie ('Fuente:', notas). Si la fila trae
                # valores en las columnas leídas, es un período que no sabemos leer: falla.
                if any(_celda(hoja, r, c).ctype == xlrd.XL_CELL_NUMBER for c in efectivas):
                    raise ValueError(f"fila {r}: período ilegible {celda.value!r} con datos")
                continue
            marcas: set[str] = set()
        else:
            txt_mes = _texto(_celda(hoja, r, col_mes))
            if not txt_mes:
                # Filas vacías entre años, subencabezados de unidades y el pie ('Nota:', '*', 'e',
                # 'Fuente:' en col0). Ninguna trae mes, así que ninguna es dato.
                continue
            txt_anio = _texto(_celda(hoja, r, col_anio))
            if txt_anio:
                anio, marcas_anio = _parse_anio(txt_anio)
            if anio is None:
                raise ValueError(f"fila {r}: mes {txt_mes!r} antes del primer año")
            n_mes, marcas_mes = _parse_mes(txt_mes)
            fecha = dt.date(anio, n_mes, 1)
            marcas = marcas_anio | marcas_mes
        if not (1900 <= fecha.year <= _anio_max()):
            descartes.append(f"fecha fuera de rango {fecha}")
            continue
        if fechas and fecha <= fechas[-1]:
            raise ValueError(f"fila {r}: {fecha} no es posterior a {fechas[-1]}; "
                             f"la planilla perdió el orden o repitió un mes")
        fechas.append(fecha)
        estado = "provisorio" if marcas else "definitivo"
        for col, clave in efectivas.items():
            valor = _valor(_celda(hoja, r, col), f"fila {r} col {col} ({fecha:%Y-%m})")
            if valor is not None:
                leidas[clave].append((fecha, valor * escala, estado))

    minimo = cuadro.get("min_meses", MIN_MESES)
    if len(fechas) < minimo:
        raise ValueError(f"{url} trajo {len(fechas)} meses (mínimo {minimo}). "
                         f"Planilla truncada o formato nuevo.")
    # Huecos: un mes faltante en el medio es un problema de lectura, no un dato. Mejor fallar y
    # caer a la API que cargar una serie agujereada que el X-13 después rechaza.
    for a, b in zip(fechas, fechas[1:]):
        siguiente = dt.date(a.year + a.month // 12, a.month % 12 + 1, 1)
        if b != siguiente:
            raise ValueError(f"{url}: salto de {a:%Y-%m} a {b:%Y-%m}, faltan meses")
    series = {s: filas for (carril, s), filas in leidas.items() if carril == "obs"}
    desest = {s: [(f, v) for f, v, _ in filas]
              for (carril, s), filas in leidas.items() if carril == "desest"}
    return series, desest, descartes


if __name__ == "__main__":  # smoke test
    from . import config
    for nombre, cuadro in config.SERIES_XLS.items():
        series, desest, desc, url = get_cuadro(cuadro)
        print(f"[{nombre}] {url} descartes={desc}")
        for carril, por_serie in (("obs", series), ("desest", desest)):
            for serie, filas in sorted(por_serie.items()):
                prov = sum(1 for f in filas if len(f) == 3 and f[2] == "provisorio")
                print(f"  {serie:24} {carril:6} {len(filas):>4} meses  {filas[0][0]}..{filas[-1][0]}"
                      f"  provisorios={prov}  ult={filas[-1][1]:g}")
