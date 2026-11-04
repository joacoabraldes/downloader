"""Config de etl_embi (formato long) para el núcleo genérico (etl.core.db).

Spreads del EMBI Global Diversified de J.P. Morgan ("riesgo país"): el índice global, el
subíndice latinoamericano y 17 países. La fuente es la planilla histórica que publica el Banco
Central de la República Dominicana (BCRD), que es la única copia pública y gratuita de la serie
diaria completa (J.P. Morgan la vende por suscripción).

## Unidad: PUNTOS BÁSICOS, no la de la fuente

La planilla trae los spreads en PUNTOS PORCENTUALES (Argentina 7,87 = 787 pb). Se guardan en
puntos básicos (pp * 100, redondeado a 2 decimales) porque es la unidad en la que se lee y se
comunica el riesgo país. Quien compare contra la planilla original tiene que dividir por 100.

## Qué NO se ingesta

`RD-LATINO` es una columna DERIVADA (REP DOM menos LATINO), no un spread publicado por J.P.
Morgan. Se ignora: se reconstruye con una resta y guardarla invita a tratarla como serie de
mercado. Las columnas sin encabezado tampoco se leen (la fila del 2024-10-25 trae números
sueltos ahí, restos de algún cálculo de la planilla).

## Columna nueva en la planilla

Un encabezado que no está en `SERIES` ni en `IGNORADAS` NO se ingesta con un slug inventado
(como sí hace refinacion con sus conceptos): en esta planilla una columna nueva puede ser otra
derivada como RD-LATINO, y meterla como serie sería adivinar. Las series conocidas se cargan
igual y la corrida se marca como falla (mail del cron) hasta que se la sume acá y al seed de la
dimensión, a propósito. Un encabezado esperado que falta o cambió de nombre, en cambio, corta
la corrida sin cargar nada (ver `source.parse`).
"""

TABLE = "etl_embi"
KEY_COLS = ["serie", "date"]
VALUE_COLS = ["valor"]
ACTUAL_VIEW = "etl_embi_actual"
CATALOG_TABLE = "etl_embi_series"

ESTADO = "definitivo"
UNIDAD = "puntos básicos"

# Encabezado de la planilla -> (serie, nombre, tipo, ISO 3166-1 alfa-3 o None).
#
# tipo: 'global' (el EMBI Global Diversified entero) | 'regional' (subíndice LATINO) | 'pais'.
# El match del encabezado es por nombre normalizado (minúsculas, sin acentos ni espacios dobles,
# ver `source._norm`): "México" y "Mexico" son la misma columna.
#
# El orden de esta lista es el `orden` de la dimensión y el de la planilla. Si se suma una
# serie, sumarla también al seed de `etl_embi_series` en schema.sql (un test compara los dos).
SERIES = [
    ("Global",      "global",         "EMBI Global Diversified",             "global",   None),
    ("LATINO",      "latino",         "EMBI Global Diversified - Latinoamérica", "regional", None),
    ("REP DOM",     "rep_dominicana", "República Dominicana",                "pais",     "DOM"),
    ("Argentina",   "argentina",      "Argentina",                           "pais",     "ARG"),
    ("Bolivia",     "bolivia",        "Bolivia",                             "pais",     "BOL"),
    ("Brasil",      "brasil",         "Brasil",                              "pais",     "BRA"),
    ("Chile",       "chile",          "Chile",                               "pais",     "CHL"),
    ("Colombia",    "colombia",       "Colombia",                            "pais",     "COL"),
    ("Costa Rica",  "costa_rica",     "Costa Rica",                          "pais",     "CRI"),
    ("Ecuador",     "ecuador",        "Ecuador",                             "pais",     "ECU"),
    ("El Salvador", "el_salvador",    "El Salvador",                         "pais",     "SLV"),
    ("Guatemala",   "guatemala",      "Guatemala",                           "pais",     "GTM"),
    ("Honduras",    "honduras",       "Honduras",                            "pais",     "HND"),
    ("México",      "mexico",         "México",                              "pais",     "MEX"),
    ("Paraguay",    "paraguay",       "Paraguay",                            "pais",     "PRY"),
    ("Perú",        "peru",           "Perú",                                "pais",     "PER"),
    ("Panamá",      "panama",         "Panamá",                              "pais",     "PAN"),
    ("Uruguay",     "uruguay",        "Uruguay",                             "pais",     "URY"),
    ("Venezuela",   "venezuela",      "Venezuela",                           "pais",     "VEN"),
]

# Encabezados conocidos que se leen pero NO se ingestan (ver docstring).
IGNORADAS = ["RD-LATINO"]

SLUGS = [s for _, s, _, _, _ in SERIES]

# Serie de referencia del dataset (control de "hasta dónde llega el dato").
MAIN_SERIE = "argentina"
