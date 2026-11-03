"""Config de la tabla etl_patentamientos (formato long) para el núcleo genérico (etl.core.db).

Como automotriz, la clave incluye `serie`: hay una serie por segmento del mercado 4W, cada una
con su propia desestacionalización X-13.

Desde nov-2026 la fuente son los microdatos de inscripciones iniciales de la DNRPA (ver
source.py y mapping.py). Las 7 series y sus nombres son los mismos que con SIOMAA: 4 segmentos
contados del microdato y 3 subtotales que se derivan de ellos.
"""
import datetime as dt

TABLE = "etl_patentamientos"
KEY_COLS = ["serie", "date"]
VALUE_COLS = ["valor"]
ACTUAL_VIEW = "etl_patentamientos_actual"

# Serie principal (headline del dataset).
MAIN_SERIE = "total_mercado"

# Series (orden estable). Coinciden con el CHECK de schema.sql y con el bloque
# [patentamientos] de series_desest.toml.
SERIES = ["total_mercado", "autos", "comercial_liviano", "comercial_pesado",
          "otros_pesados", "autos_cl", "autos_cl_cp"]

# `fuente` de toda fila observada que viene de la DNRPA. Es fija (no la URL) a propósito: la
# vista _actual y los controles de load_history distinguen DNRPA de SIOMAA por esta columna. La
# URL del recurso y la versión del mapeo van en `parametros`.
FUENTE = "dnrpa inscripciones iniciales"

# Estado de las filas DNRPA. 'definitivo' aunque la DNRPA revise: en la vista _actual gana
# 'definitivo' y, dentro de él, el ingested_at más nuevo. Así una revisión (insert_if_changed
# inserta un snapshot nuevo) y el reemplazo de los valores SIOMAA ('definitivo' y NULL) salen
# solos, sin borrar nada. Con 'provisorio' el 'definitivo' viejo de SIOMAA le ganaría.
ESTADO = "definitivo"

# Primer mes del histórico DNRPA que se carga (el primer ZIP anual de microdatos es 2018).
HISTORY_START = dt.date(2018, 1, 1)

# Control del conteo contra el agregado de la DNRPA (filas del microdato vs.
# cantidad_inscripciones_iniciales). En la calibración 2022-01..2026-09 el desvío medio fue
# +0,01% y el máximo 0,09%:
#   - por encima de AGG_AVISO se avisa (rep.info) y se carga;
#   - por encima de AGG_FALLA el mes NO se carga y la corrida falla: con un desvío así el
#     problema es el conteo (archivo truncado, mes duplicado), no la clasificación.
AGG_AVISO = 0.002
AGG_FALLA = 0.005

# Excepciones MEDIDAS (2026-11-02) al tope de arriba: {mes: tope propio}. Son meses de ZIPs
# congelados (2018 armado en jun-2019, 2021 en feb-2022) contra un agregado que la DNRPA siguió
# revisando: el desvío está repartido en todas las provincias, no es un error de conteo nuestro
# (el resto de 2018-2021 da 0,00% con la misma regla). No hay forma de corregirlo desde acá.
# Medido: 2018-02 +1,71% | 2018-06 -0,80% | 2018-07 -0,62% | 2021-02 -0,56%. Si la DNRPA rehace
# esos ZIP y el desvío pasa el tope propio, vuelve a fallar. Además, 13 meses de 2018-2020
# quedan entre -0,2% y -0,4% (sólo aviso).
AGG_EXCEPCIONES = {
    dt.date(2018, 2, 1): 0.02,
    dt.date(2018, 6, 1): 0.01,
    dt.date(2018, 7, 1): 0.01,
    dt.date(2021, 2, 1): 0.01,
}

# Además del año corriente y el anterior (que se releen siempre), se relee cualquier ZIP anual
# más viejo que CKAN marque como modificado en los últimos N días: una revisión tardía de un año
# viejo no pasa inadvertida, sin bajar los 9 ZIP en cada corrida.
REVISION_DIAS = 45
