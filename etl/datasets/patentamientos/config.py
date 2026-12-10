"""Config de la tabla etl_patentamientos (formato long) para el núcleo genérico (etl.core.db).

Como automotriz, la clave incluye `serie`: hay una serie por segmento del mercado 4W, cada una
con su propia desestacionalización X-13.

Desde nov-2026 la fuente es la DNRPA, con DOS recursos (ver source.py, mapping.py y README
*La fuente de patentamientos*):
  - `total_mercado` sale SIEMPRE del agregado de inscripciones iniciales (total país, suma de
    provincias), en todo el histórico. Una sola fuente: sin salto de nivel. Queda ~0,4% arriba
    de la suma de segmentos del microdato porque incluye los tipos que el mapeo excluye.
  - las 6 series de detalle (4 segmentos y 2 subtotales) salen de los microdatos. El agregado
    sale antes: un mes que está en el agregado y no en el microdato carga SÓLO total_mercado,
    y el detalle de ese mes es "no publicado" (no falla).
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

# Series de detalle: las que salen del microdato (todas menos total_mercado).
DETALLE = [s for s in SERIES if s != MAIN_SERIE]

# `fuente` de las filas observadas DNRPA, una por recurso. Son fijas (no la URL) a propósito: la
# vista _actual, la guarda de run, load_history y purge_siomaa distinguen DNRPA de SIOMAA (y el
# recurso esperado de cada serie) por esta columna. La URL del recurso y la versión del mapeo van
# en `parametros`.
FUENTE_MICRO = "dnrpa inscripciones iniciales"              # detalle (y total_mercado viejo)
FUENTE_AGREGADO = "dnrpa agregado inscripciones iniciales"  # total_mercado
FUENTES_DNRPA = (FUENTE_MICRO, FUENTE_AGREGADO)


def fuente_esperada(serie: str) -> str:
    """`fuente` que tiene que tener la fila vigente de `serie`."""
    return FUENTE_AGREGADO if serie == MAIN_SERIE else FUENTE_MICRO


def fuente_esperada_sql(col: str = "serie") -> str:
    """La misma regla en SQL, para comparar contra la columna `fuente` (`col` = columna serie).

    Los literales son constantes de este módulo, no entrada de usuario.
    """
    return (f"(case when {col} = '{MAIN_SERIE}' then '{FUENTE_AGREGADO}' "
            f"else '{FUENTE_MICRO}' end)")


# Estado de las filas DNRPA. 'definitivo' aunque la DNRPA revise: en la vista _actual gana
# 'definitivo' y, dentro de él, el ingested_at más nuevo. Así una revisión (insert_if_changed
# inserta un snapshot nuevo) y el reemplazo de los valores SIOMAA ('definitivo' y NULL) salen
# solos, sin borrar nada. Con 'provisorio' el 'definitivo' viejo de SIOMAA le ganaría.
ESTADO = "definitivo"

# Primer mes del histórico DNRPA que se carga (el primer ZIP anual de microdatos es 2018).
HISTORY_START = dt.date(2018, 1, 1)

# Control del conteo contra el agregado de la DNRPA (TODAS las filas del microdato vs.
# cantidad_inscripciones_iniciales). En la calibración 2022-01..2026-09 el desvío medio fue
# +0,01% y el máximo 0,09%:
#   - por encima de AGG_AVISO se avisa (rep.info) y se carga;
#   - por encima de AGG_FALLA el mes NO se carga y la corrida falla: con un desvío así el
#     problema es el conteo (archivo truncado, mes duplicado), no la clasificación.
AGG_AVISO = 0.002
AGG_FALLA = 0.005

# Brecha del detalle contra el agregado: agregado / suma de los 4 segmentos - 1. NO es error de
# conteo (eso lo mide el control de arriba): son los tipos que el mapeo excluye (cuatriciclos,
# trailers, casas rodantes...). Medido 2018-01..2026-09 (105 meses): media +0,40%, desvío 0,29%,
# de +0,10% a +1,21% (los diciembres ~1%), salvo 2018-02 (-1,53%, excepción de arriba). Fuera de
# esta banda se avisa (rep.info) y se carga igual: el total no depende del detalle, y un tipo
# nuevo con volumen ya lo frena el umbral de desconocidos.
BRECHA_MIN = 0.0
BRECHA_MAX = 0.015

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
