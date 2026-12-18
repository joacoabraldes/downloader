"""Config de etl_bcra_depositos (formato long) para el núcleo genérico (etl.core.db).

Serie DIARIA de depósitos y otras obligaciones del sistema financiero del BCRA ("Información
diaria sobre depósitos y obligaciones", planilla anual depAAAA.xls), hojas Total_sectores,
Sector_público y Sector_privado. Apertura por tipo de depósito, plazo y moneda; NO por titular
(sector público = sector público no financiero, todo junto; para el titular ver bcra_titular).

Clave: `serie` = el código de columna de la planilla (fila 25: deptot001, deppub049,
deppri097, ...). Es estable entre años (verificado 2000..2026, ver README) y es lo que la hace
comparable con las tablas legacy public."depSecPublico" etc. El rótulo legible, el sector, la
moneda y la unidad viven en `etl_bcra_depositos_series`, armado desde el encabezado.

Reemplaza a deposDownloaderPostgres.py (downloaders_viejos), que pierde los días 10/20/30
(`str.rstrip('.0')` sobre la fecha). Las tablas legacy no se tocan.
"""
import datetime as dt

TABLE = "etl_bcra_depositos"
KEY_COLS = ["serie", "date"]
VALUE_COLS = ["valor"]
ACTUAL_VIEW = "etl_bcra_depositos_actual"
CATALOG_TABLE = "etl_bcra_depositos_series"

ESTADO = "definitivo"

URL = "https://www.bcra.gob.ar/archivos/Pdfs/PublicacionesEstadisticas/dep{anio}.xls"

# Hojas que se ingestan -> sector. "UVAs" y "DM20_*" no: reusan códigos deppri* con otro
# significado (UVAs) o son aperturas por tamaño discontinuadas.
HOJAS = {"Total_sectores": "total", "Sector_público": "publico", "Sector_privado": "privado"}
# Prefijo de código esperado en cada hoja. Columnas con otro código (dep217/dep218, dep324/
# dep325, tip002: tipo de cambio de referencia repetido o vacías) se ignoran.
PREFIJO = {"total": "deptot", "publico": "deppub", "privado": "deppri"}

FILA_CODIGOS = 25
FILA_DATOS = 26
FILA_TITULO = 15            # título del bloque de moneda (español)
FILAS_ROTULO = range(16, 25)  # encabezado en español, de lo general a lo particular
COL_FECHA = 0
# Total_sectores: la participación de entidades no informantes (deptot140..145, en %) tiene su
# propia columna de fecha: el segundo dep000 de FILA_CODIGOS (lo ubica source.parse_hoja).

# Primer año con el layout actual (dep2000.xls arranca el 1999-12-30). dep1999.xls es otra
# planilla (Totales_diarios, 29 columnas): no se carga.
ANIO_DESDE = 2000

# Controles de un año parseado.
MIN_SERIES_HOJA = 60        # códigos con dato por hoja (2000: 95 en Sector_público)
TOL_IDENTIDAD = 0.005       # relativa: total ML+ME = ML + ME * tipo de cambio
# (total, ML, ME) por sector para la identidad; el tipo de cambio es la columna dep218/tip002.
IDENTIDAD = {"total": ("deptot001", "deptot049", "deptot097"),
             "publico": ("deppub001", "deppub049", "deppub097"),
             "privado": ("deppri001", "deppri049", "deppri097")}
TC_CODIGOS = ("tip002", "dep218", "dep325")

PAUSA = 2.0                 # segundos entre archivos del BCRA
