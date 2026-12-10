"""Config de etl_irfcl (formato long) para el núcleo genérico (etl.core.db).

Reservas internacionales del BCRA a fin de mes según la planilla IRFCL ("International Reserves
and Foreign Currency Liquidity", plantilla de datos del FMI), sección I.A, columna "Autoridades
Monetarias". Siete series: el total y sus cinco componentes, más el volumen de oro.

Star-schema como reservas_pasivos: hechos (`serie`, `date`, `valor`) + catálogo
`etl_irfcl_series` con nombre, unidad y la línea de la planilla. `serie` es un código estable
propio (`irfcl_*`), no el rótulo del PDF ni el código del FMI.

Valuación: a PRECIO DE MERCADO, como publica el BCRA. Las metas de reservas del programa con el
FMI usan precios de programa (oro y DEG a valores fijos); esa conversión no es responsabilidad
del ETL.
"""
import datetime as dt

TABLE = "etl_irfcl"
KEY_COLS = ["serie", "date"]
VALUE_COLS = ["valor"]
ACTUAL_VIEW = "etl_irfcl_actual"
CATALOG_TABLE = "etl_irfcl_series"

ESTADO = "definitivo"

# (serie, línea de la planilla, nombre, unidad, código de indicador del FMI). El orden es el de
# la planilla. Los códigos del FMI se verificaron contra el PDF (coinciden al centavo desde
# 2006-07); para el DEG no hay un código "SDR holdings": el FMI lo publica como
# IRFCL65_DIC_XDR (reservas en DEG).
SERIES = [
    ("irfcl_total",   "I.A",   "Activos de reserva oficiales — Total",
     "USD millones", "IRFCLDT1_IRFCL65_USD"),
    ("irfcl_divisas", "(1)",   "Reservas en moneda extranjera (divisas convertibles)",
     "USD millones", "IRFCLDT1_IRFCLCDCFC_USD"),
    ("irfcl_pos_fmi", "(2)",   "Posición de reserva en el FMI",
     "USD millones", "IRFCLDT1_IRFCL57_USD"),
    ("irfcl_deg",     "(3)",   "DEG",
     "USD millones", "IRFCLDT1_IRFCL65_DIC_XDR_USD"),
    ("irfcl_oro_usd", "(4)",   "Oro (incluye depósitos y oro en préstamo)",
     "USD millones", "IRFCLDT1_IRFCL56_USD"),
    ("irfcl_oro_oz",  "(4) v", "Oro — volumen",
     "millones de onzas troy finas", "IRFCLDT1_IRFCL56V_FTO"),
    ("irfcl_otros",   "(5)",   "Otros activos de reserva",
     "USD millones", "IRFCLDT1_IRFCL58_USD"),
]
CODIGOS = [s[0] for s in SERIES]
COMPONENTES = ["irfcl_divisas", "irfcl_pos_fmi", "irfcl_deg", "irfcl_oro_usd", "irfcl_otros"]
INDICADOR_FMI = {s[0]: s[4] for s in SERIES}

# Primer mes del PDF del BCRA con el layout actual. Antes (desde 1999-12) cambian los rótulos,
# 1999 usa enteros y no trae volumen de oro, y 2001/2005 dejan en blanco los totales de (1) y (5).
INICIO_PDF = dt.date(2007, 12, 1)
# Historia del FMI (respaldo b): hasta el mes anterior al PDF. La API arranca en 2000-09, pero
# antes de 2006-07 no valida: la posición en el FMI (IRFCL57) empieza recién en 2005-09 y hasta
# 2006-06 la serie de divisas trae solo "(a) valores", así que la suma no cierra con el total.
# Arrancar antes deja ~70 meses rechazados y `--all` siempre con exit 1.
INICIO_FMI = dt.date(2006, 7, 1)

# Corrida incremental: meses ya publicados que se vuelven a leer para captar revisiones.
RELECTURA = 3
# Pausa entre requests al BCRA (segundos). Mínimo 3 s.
PAUSA_BCRA = 3.5

# Serie 246 de etl_reservas_pasivos (reservas internacionales, diaria): contra ella se controla
# el total. Tolerancia en USD millones: el PDF trae centavos y la 246 viene redondeada (dic-18:
# 65.785,76 contra 65.786,3 el 28/12).
SERIE_246 = "246"
TOL_246 = 1.0
# La 246 sirve para el mes sólo si su último dato <= fin de mes no es más viejo que esto (días).
# Fin de mes en fin de semana largo: el último día hábil puede quedar 4-5 días antes.
MAX_DIAS_246 = 7

# Excepción explícita, SÓLO para esta ventana de fines de mes (inclusive): entre 2009-08 y
# 2009-11 la 246 del diar_bas.xls deja afuera la asignación general y especial de DEG de 2009,
# que el BCRA sí cuenta en la IRFCL (dif ~2.450-2.700 USD M). En esos meses la referencia es
# 246 + 274 ("Asignaciones DEGs 2009") de la misma fecha: medido, 246+274 = total IRFCL ±1
# (2009-08-31: 45.021,21 + 2.458 = 47.479,2 vs 47.479,03). No es una regla general: desde
# 2009-12 la 246 ya incluye la asignación. Sin dato de la 274 en esa fecha, el control se hace
# contra la 246 sola (y falla, como antes).
VENTANA_DEG_2009 = (dt.date(2009, 8, 31), dt.date(2009, 11, 30))
SERIE_274 = "274"

# Suma de componentes contra el total, en USD millones (redondeo a centavos de 5 sumandos).
TOL_SUMA = 0.05

# Volumen de oro: un mes cuyos dos vecinos coinciden entre sí y del que el mes se aparta más de
# esto (Moz) es sospecha de error de lectura, que se confirma contra el FMI: hay saltos reales
# de un solo mes, sobre todo en cierres de trimestre (ver `validar.volumen`).
TOL_VOLUMEN = 0.02

# Precio implícito (oro_usd / oro_oz) contra el promedio mensual PGOLD del FMI, como desvío
# relativo. Calibrado sobre la historia cargada (2006-07..2026-10; también sobre
# los 251 meses del FMI 2005-12..2026-10): el desvío máximo observado es 10,1% (2008-10: valor al cierre en plena caída contra el promedio
# del mes; el volumen redondeado a 2 decimales suma hasta ±0,3%). 15% deja ~50% de margen sobre
# ese máximo y sigue atrapando el error típico de lectura (tomar otra línea como oro o como
# volumen da desvíos de 30% para arriba). Un volumen mal leído entre 1,76 y 1,98 (12,5%) no lo
# ve este control sino el de vecinos.
TOL_PRECIO = 0.15
