"""Config del dataset `datos_gob` (API oficial Series de Tiempo del Estado).

A diferencia del resto del repo —un scraper por fuente, porque cada fuente es un PDF o un Excel
distinto— acá hay UNA API y N series. Sumar una serie nueva es agregar una fila a SERIES_META,
no escribir código.

Las series NO comparten unidad (hay índices, dólares y pesos en la misma tabla), así que la
unidad y el nombre legible viven en la dimensión `etl_datos_gob_series`, igual que en
`reservas_pasivos`. El seed de esa dimensión se genera desde SERIES_META (ver schema.sql).

Los IDs se fijan acá y no se descubren en runtime: el buscador de la API matchea sólo título y
descripción —nunca IDs— y su relevancia es pobre (ver docs/datos_gob_ar.md).
"""

TABLE = "etl_datos_gob"
KEY_COLS = ["serie", "date"]
VALUE_COLS = ["valor"]
ACTUAL_VIEW = "etl_datos_gob_actual"

# Deflactores: de dónde sale el índice de precios que pasa de valores corrientes a constantes, y
# mes base en el que quedan expresados los valores reales.
#
# Son DOS, uno por moneda, y los dos salen de `public.deflactores`, que ya publica ambos con la
# misma forma (fecha, indice, origen):
#
#   'ipc_largo'      pesos.   NO es el `ipc_nacional` de este dataset: ese arranca en 2016-12 y
#                    dejaba a `ripte` (nominal desde 1994) y `smvm` (desde 1965) sin valor real
#                    en casi toda su historia. `ipc_largo` cubre desde 1990-01.
#   'uscpi_mensual'  dólares. CPI-U del BLS (serie CUUR0000SA0, all items, NOT seasonally
#                    adjusted), desde 1913-01. Es el deflactor de `expo_total`, `impo_total` y
#                    `saldo_total`.
#
# Que el CPI sea NSA no es un detalle: si se deflactara con la versión desestacionalizada del
# CPI, la serie real quedaría con la estacionalidad del deflactor invertida encima, y el X-13
# posterior estaría ajustando un artefacto nuestro además de la estacionalidad del comercio.
#
# Los dos los mantiene otro repo (/home/jmt/dev/downloaders_viejos/downloader). Los detalles
# —dependencia externa, valores de la columna `origen`, precisión del tramo pre-2016— están en
# el comentario de la vista.
#
# El mes base es MÓVIL y POR SERIE: cada serie queda expresada en moneda de SU último dato
# observado, y toda su historia se reexpresa hacia atrás en esa moneda. Las 12 deflactables
# terminan en meses distintos, así que no comparten base: la fecha efectiva de cada fila viaja
# en la columna `mes_base` de la vista. No se escribe una fecha acá porque se calcula sola.
#
# El deflactor entra completo, observado y proyectado por igual: las proyecciones de
# `inflacion_proyectada` son las que permiten deflactar los meses que el índice todavía no
# cubre. Para las series en dólares esto casi nunca se usa: el BLS publica el CPI de un mes a
# mitad del siguiente, bastante antes que el INDEC el comercio exterior de ese mismo mes.
#
# Estas dos constantes son DOCUMENTACIÓN: ningún código las lee, la lógica vive en la vista
# etl_datos_gob_real y el deflactor de cada serie sale de SERIES_META. Cambiar la base es editar
# la vista, y actualizar acá.
SERIE_DEFLACTOR = "public.deflactores (deflactor='ipc_largo' | 'uscpi_mensual', según la serie)"
MES_BASE_REAL = "último mes publicado del deflactor de cada serie (base móvil; ver mes_base)"

# Piso del valor REAL, por serie. Excepción, no regla: sólo va acá la serie cuya serie nominal
# NO es homogénea hacia atrás, y por eso deflactarla daría un número sin sentido.
#
# `smvm` publica el monto en la moneda de curso legal de cada época, y esa moneda cambió tres
# veces dentro de la serie: 1983-06 (peso ley -> peso argentino, /10.000), 1985-07 (peso
# argentino -> austral, /1.000) y 1992-01 (austral -> peso convertible, /10.000). En diciembre
# de 1991 el monto es 970.000 y en enero de 1992 es 97: no bajó el salario, cambió la unidad.
# El deflactor, en cambio, es un índice de poder adquisitivo y atraviesa esas reformas sin
# saltos. Deflactar australes contra él da un valor 10.000 veces más grande que el correcto.
#
# Se recorta y NO se convierte a propósito: reescalar los tramos viejos sería reescribir el
# valor que publica el organismo, y el `valor_nominal` de este repo tiene que seguir siendo lo
# que publica el organismo. Quien necesite 1965-1991 hace la conversión del lado del análisis.
REAL_DESDE = {
    "smvm": "1992-01-01",   # última reforma monetaria; antes el nominal está en otra moneda
}

# serie -> (id en la API, nombre legible, unidad, organismo, deflactor)
#
# `id en la API` es None para las series que apis.datos.gob.ar no publica y salen sólo de otra
# fuente (hoy los `ipim_*`, de SERIES_INDEC_API). Esas no tienen respaldo: si su fuente no las
# cubre, la corrida lo registra como falla (ver run.py).
#
# `deflactor` marca las series expresadas en VALORES CORRIENTES, es decir las que mezclan
# variación real con inflación, y dice con qué índice se las deflacta:
#
#   None             la serie no se deflacta.
#   'ipc_largo'      serie en pesos corrientes.
#   'uscpi_mensual'  serie en dólares corrientes.
#
# Estar en dólares NO exime de deflactar, y por un tiempo acá se creyó que sí. Un dólar de 1992
# compra bastante más que uno de 2026: comparar el nivel de exportaciones de los 90 contra el de
# hoy en dólares nominales sobrestima el crecimiento por toda la inflación de EEUU del medio.
# Por eso expo/impo/saldo van con 'uscpi_mensual', no con None.
#
# Quedan sin deflactor los índices de volumen (isac, ipi), que ya son cantidades, y el propio
# ipc_nacional. Los índices de salarios SÍ llevan: son índices nominales, así que deflactados
# dan el salario real, que es su uso natural.
#
# El orden es el de presentación en la dimensión.
SERIES_META = {
    "isac": (
        "33.2_ISAC_NIVELRAL_0_M_18_63",
        "ISAC. Actividad de la construcción, nivel general",
        "índice 2004=100", "INDEC", None),
    "ipi_manufacturero": (
        "453.1_SERIE_ORIGNAL_0_0_14_46",
        "IPI manufacturero, nivel general (serie original)",
        "índice 2004=100", "INDEC", None),
    "ipc_nacional": (
        "148.3_INIVELNAL_DICI_M_26",
        "IPC. Nivel general nacional",
        "índice dic-2016=100", "INDEC", None),
    # IPIM (Índice de Precios Internos al por Mayor, SIPM del INDEC). Salen SOLO de la API REST
    # del INDEC (ver SERIES_INDEC_API): no tienen id en apis.datos.gob.ar ni cuadro de respaldo,
    # por eso el id va en None. Sin desest (índice de precios) y sin deflactor (es un deflactor).
    # La API trae sólo la base dic-2015=100 (desde 2015-12): la historia base 1993=100 no está.
    "ipim_nivel_general": (
        None,
        "IPIM. Nivel general",
        "índice dic-2015=100", "INDEC", None),
    "ipim_nacionales": (
        None,
        "IPIM. Productos nacionales",
        "índice dic-2015=100", "INDEC", None),
    "ipim_importados": (
        None,
        "IPIM. Productos importados",
        "índice dic-2015=100", "INDEC", None),
    "ipim_primarios": (
        None,
        "IPIM. Productos nacionales primarios",
        "índice dic-2015=100", "INDEC", None),
    "ipim_manuf_energia": (
        None,
        "IPIM. Productos nacionales, industria manufacturera y energía eléctrica",
        "índice dic-2015=100", "INDEC", None),
    "ipim_manufacturados": (
        None,
        "IPIM. Productos nacionales manufacturados",
        "índice dic-2015=100", "INDEC", None),
    "ipim_energia_electrica": (
        None,
        "IPIM. Energía eléctrica",
        "índice dic-2015=100", "INDEC", None),
    "expo_total": (
        "74.3_IET_0_M_16",
        "Exportaciones totales",
        "USD millones", "INDEC", "uscpi_mensual"),
    "impo_total": (
        "74.3_IIT_0_M_25",
        "Importaciones totales",
        "USD millones", "INDEC", "uscpi_mensual"),
    # Saldo comercial: la columna 'Saldo' de la planilla del INDEC (primaria, ver SERIES_XLS), NO
    # expo - impo calculado acá. El id de la API es el respaldo: misma familia 74.3 que expo/impo
    # y, contra la API, igual a 74.3_IET - 74.3_IIT hasta el error de punto flotante (4.5e-13,
    # medido el 2026-09-18). Deflactado con el mismo CPI que expo/impo: es la diferencia de dos
    # flujos en dólares corrientes, y deflactar ambos por el mismo índice y restar da lo mismo
    # que restar y deflactar. Puede ser NEGATIVO: por eso no pasa por X-13 (ver el toml).
    "saldo_total": (
        "74.3_ISC_0_M_19",
        "Saldo comercial",
        "USD millones", "INDEC", "uscpi_mensual"),
    "ventas_supermercados": (
        "455.1_VENTAS_TOTLOS_0_M_30_43",
        "Ventas en supermercados, total por grupo de artículos",
        "miles de pesos", "INDEC", "ipc_largo"),
    "ventas_centros_compras": (
        "458.1_TOTALTAL_ABRI_M_5_38",
        "Ventas en centros de compras, total",
        "pesos", "INDEC", "ipc_largo"),
    "ripte": (
        "158.1_REPTE_0_0_5",
        "RIPTE. Remuneración imponible promedio de los trabajadores estables",
        "pesos corrientes", "Secretaría de Trabajo", "ipc_largo"),
    "smvm": (
        "57.1_SMVMM_0_M_34",
        "Salario mínimo, vital y móvil (mensual)",
        "pesos corrientes", "Secretaría de Trabajo", "ipc_largo"),
    # Índice de salarios (INDEC), base oct-2016=100. Las 5 aperturas que publica el organismo.
    # OJO: `SOR_PRIADO` aparece en dos ids que sólo difieren en el sufijo — 0_25 es el privado
    # REGISTRADO y 0_28 el privado NO registrado. Es facilísimo cruzarlos.
    "indice_salarios_total": (
        "149.1_TL_INDIIOS_OCTU_0_21",
        "Índice de salarios. Nivel general",
        "índice oct-2016=100", "INDEC", "ipc_largo"),
    "indice_salarios_registrado": (
        "149.1_TL_REGIADO_OCTU_0_16",
        "Índice de salarios. Empleo registrado (total)",
        "índice oct-2016=100", "INDEC", "ipc_largo"),
    "indice_salarios_priv_registrado": (
        "149.1_SOR_PRIADO_OCTU_0_25",
        "Índice de salarios. Empleo registrado, sector privado",
        "índice oct-2016=100", "INDEC", "ipc_largo"),
    "indice_salarios_publico": (
        "149.1_SOR_PUBICO_OCTU_0_14",
        "Índice de salarios. Empleo registrado, sector público",
        "índice oct-2016=100", "INDEC", "ipc_largo"),
    "indice_salarios_priv_no_registrado": (
        "149.1_SOR_PRIADO_OCTU_0_28",
        "Índice de salarios. Empleo no registrado, sector privado",
        "índice oct-2016=100", "INDEC", "ipc_largo"),
}

# serie -> edad máxima legítima, en días, de su último dato (`current_date - max(date)`). Lo lee
# la vista `etl_datos_gob_salud`, una fila por serie, y de ahí `etl_control_salud` marca el
# dataset entero como DATO_VIEJO si CUALQUIER serie se pasa.
#
# POR QUÉ POR SERIE Y NO UN UMBRAL DEL DATASET: son 22 series de organismos distintos, cada una
# con su calendario. Un umbral sobre el max(date) del dataset es ciego por construcción: `smvm`
# trae meses FUTUROS (el salario mínimo se fija por decreto con meses de anticipación, hoy hasta
# 2027-04), así que ese max nunca envejece. Y aun sin eso, basta que publique la serie más
# rápida para que una congelada pase inadvertida: los 5 `indice_salarios_*` llegaron a estar
# 162 días parados con el control en `ok`.
#
# La cuenta es la misma que en `etl/schema_control_salud.sql`:
#
#     dias_max_dato = EDAD DEL LABEL AL APARECER EN LA BASE + un periodo (31) + margen
#
# La edad del label se MIDIÓ el 2026-09-18 como `min(ingested_at)::date - date` de cada mes
# nuevo, descartando los lotes del backfill inicial del 2026-08-12 (cientos de meses con el mismo
# ingested_at). Es poca historia: un mes de corridas incrementales, una o dos observaciones por
# serie. Por eso los márgenes son anchos y cada valor dice de dónde sale. Reajustar cuando haya
# varios meses de incremental real.
#
# OJO: la edad medida es la de la fuente PRIMARIA de cada serie (API, CSV, XLS o PDF), no la del
# organismo. apis.datos.gob.ar puede ir semanas atrás del INDEC (expo/impo de julio: INDEC lo
# publicó a mediados de agosto y la API lo trajo el 16-sep), así que una serie servida por la
# API tiene que tolerar ese atraso o daría falsa alarma. Las que tienen un cuadro del INDEC como
# primaria (SERIES_CSV, SERIES_XLS, SERIES_PDF, SERIES_HTML) se miden contra el cuadro, y su umbral
# es más corto.
#
# Sumar una serie a SERIES_META exige sumarla acá: `run.py` valida que estén las mismas.
DIAS_MAX_DATO = {
    # ISAC e IPI: planilla del INDEC primaria desde el 2026-12-10 (ver SERIES_XLS). oct visto el
    # 09-dic en la planilla (Last-Modified 18:51 UTC) -> 69 d; con la API era 70 d (jul visto
    # 09-sep). Justo antes del informe siguiente el último dato tiene ~100 d. 69 + 31 + margen
    # para un informe que se corra una semana. Antes 115, con la API de primaria.
    "isac":                   110,
    "ipi_manufacturero":      110,  # idem isac, mismo día de publicación
    # IPC: API del INDEC primaria y su CSV detrás, desde el 2026-11-02 (ver SERIES_INDEC_API y
    # SERIES_CSV). Las edades de abajo son las del CSV; la de la API todavía no se midió (el
    # 2026-11-02 ya traía 2026-09, igual que el CSV). El INDEC publica a mitad
    # del mes siguiente: jul 14-ago (44 d), ago 12-sep (42 d), sep 13-oct (42 d, en el CSV ese
    # mismo día según el IPCIndec de downloaders_viejos). 44 + 31 + margen. La API sola llegó a
    # 93 d sin septiembre: con el CSV caído, la frescura salta igual, que es lo buscado.
    "ipc_nacional":            90,
    # IPIM: sólo API del INDEC (SIPM), sin respaldo. El INDEC lo publica a mitad del mes
    # siguiente, como el IPC; la edad todavía NO se midió (se sumaron el 2026-11-13 con 2026-09
    # como último mes). Mismo umbral que el IPC hasta tener dos o tres meses de incremental.
    "ipim_nivel_general":      90,
    "ipim_nacionales":         90,
    "ipim_importados":         90,
    "ipim_primarios":          90,
    "ipim_manuf_energia":      90,
    "ipim_manufacturados":     90,
    "ipim_energia_electrica":  90,
    # Comercio exterior: planilla del INDEC primaria (ver SERIES_XLS). El ICA sale a mitad del mes
    # siguiente, 16:00; ago visto 18-sep (48 d) en la corrida de las 17:30, el mismo día. Justo
    # antes del ICA siguiente el último dato tiene ~80 d (ago contra el ~20-oct). 48 + 31 +
    # margen para un ICA que se corra una semana. Con la API sola (jul visto 16-sep, 77 d) el
    # umbral era 120; con 100, una planilla caída varias semanas salta también por frescura, que
    # es lo buscado: la API de respaldo va ~4 semanas atrás.
    "expo_total":             100,
    "impo_total":             100,  # idem expo_total, misma planilla
    "saldo_total":            100,  # idem expo_total, misma planilla
    # Supermercados y centros de compras: planilla del INDEC primaria desde el 2026-12-10 (ver
    # SERIES_XLS). sep visto el 25-nov en las dos planillas (Last-Modified) -> 85 d; con la API
    # era 91 d (jun visto 31-ago). 85 + 31 + margen. Antes 140, con la API de primaria.
    "ventas_supermercados":   130,
    "ventas_centros_compras": 130,  # idem supermercados, mismo día de publicación
    # RIPTE: PDF de la Secretaría de Trabajo primario desde el 2026-11-02 (ver SERIES_PDF). Las
    # edades medidas son de la API, cuando todavía publicaba: jun visto 15-ago (75 d), jul visto
    # 13-sep (74 d). 75 + 31 + margen. Se mantiene: la edad contra el PDF todavía no se midió, y
    # la API venía al día con la Secretaría. Reajustar con dos o tres meses del PDF.
    "ripte":                  120,
    # `smvm` trae meses futuros y el umbral compara contra el ÚLTIMO mes fijado, así que la edad
    # es negativa hasta que ese mes llega; la alarma salta si pasado el cronograma no aparece el
    # decreto siguiente. Observado: sep-2026 entró el 13-sep (12 d) junto con oct..abr-2027, y
    # antes ago-2026 llegó a tener ~43 d sin reemplazo. 43 + 31 + margen: la fijación se demora
    # cuando el Consejo del Salario no acuerda y el gobierno termina laudando por decreto.
    # 2026-12-10, con la página del Consejo del Salario de primaria (ver SERIES_HTML): se
    # mantiene. El umbral mide el calendario de las resoluciones, no el canal: el último mes
    # fijado (hoy 2027-04, de la API, confirmado contra la Res. 4/2026) no cambia con la fuente.
    # Con la API caída y la página cortando en dic-2026, la alarma salta a fines de jun-2027 si
    # para entonces la página no muestra una resolución nueva. El atraso de la página respecto del
    # Boletín Oficial todavía no se midió (la Res. 4/2026 salió el 02-sep; la API la trajo el
    # 13-sep): medirlo con la próxima resolución.
    "smvm":                    90,
    # Índice de salarios: CSV del INDEC primario (ver SERIES_CSV). jun visto 10-sep -> 101 d, y es
    # COTA SUPERIOR: el CSV se sumó como fuente ese mismo día, así que jun pudo estar antes. El
    # may visto el mismo día (132 d) no cuenta: es la puesta al día del cambio de fuente, no un
    # rezago. 101 + 31 + margen. Con la API sola esto llegó a 162 d; con 150 habría saltado.
    "indice_salarios_total":              150,
    "indice_salarios_registrado":         150,
    "indice_salarios_priv_registrado":    150,
    "indice_salarios_publico":            150,
    "indice_salarios_priv_no_registrado": 150,
}

# serie -> id en la API de su versión DESESTACIONALIZADA, cuando el organismo la publica.
#
# Para varias series INDEC publica la ajustada como una serie APARTE, con su propio id. Para esas
# lo correcto es bajar la oficial y NO correrles X-13 nosotros encima (ver etl/series_desest.toml).
#
# POR QUÉ NO ES UNA FILA MÁS EN SERIES_META: si entrara como serie propia ('isac_desest'), el
# consumidor tendría que saber de antemano que ese slug existe, y `valor_desest` de 'isac' seguiría
# en NULL — el dato estaría en la base pero no donde se lo busca. Entra entonces por el MISMO
# carril que el X-13 propio: estado='desestacionalizado' bajo el slug de la serie base, que es lo
# que lee `etl_datos_gob_desest` y termina en la columna `valor_desest`.
#
# CÓMO SE DISTINGUE UNA DE OTRA, que es el punto: la fila lo dice.
#   fuente      URL de la serie en la API   vs.  'census x13'
#   parametros  {"origen": "indec", ...}    vs.  los parámetros de la corrida X-13
# Y `etl_datos_gob_completo` expone las dos como `desest_fuente` / `desest_parametros`, así que la
# procedencia viaja con el dato sin tener que ir a buscarla a otra tabla.
#
# INVARIANTE: una serie está acá o en el bloque [datos_gob] de series_desest.toml, nunca en los
# dos. Las dos rutas escriben la misma fila (serie, date, estado='desestacionalizado') y el unique
# index parcial deja una sola: la última en correr pisaría a la otra en silencio. `run.py` valida.
#
# PRIMERO EL CUADRO: si la planilla de SERIES_XLS de la serie trae la desest (`desest`), sale de
# ahí y la API queda de respaldo, igual que para la serie observada (hoy isac e ipi, desde el
# 2026-12-10). Una columna `desest` de una serie que no esté acá hace abortar `run.py`.
DESEST_OFICIAL = {
    "isac": "33.2_ISAC_SIN_EDAD_0_M_23_56",              # "ISAC. Nivel General. Sin Estacionalidad"
    "ipi_manufacturero": "453.1_SERIE_DESEADA_0_0_24_58",  # "IPI Nivel General Serie Desestacionalizada"
}

# API REST del INDEC (`api.indec.gob.ar/v1`, PostgREST, con token). Para las series que aparecen
# acá es la fuente PRIMARIA, POR DELANTE de SERIES_CSV: orden API del INDEC -> CSV del INDEC ->
# API de datos.gob.ar. Parser en `source_indec_api.py`.
#
# Requiere `INDEC_API_TOKEN` en el entorno (crontab). Sin token la fuente se saltea con un aviso
# y la serie sale del CSV como antes: no es falla. Con token, un 401/404, una respuesta con forma
# inesperada o un mes base que no cuadra SÍ son falla de la corrida, y la serie cae al CSV.
#
# POR QUÉ, medido el 2026-11-02 sobre `ipc_nacional` (Indice, Nacional, código 0) contra lo
# guardado en `etl_datos_gob_actual`:
#
#     meses                    : 118 y 118, 2016-12..2026-09 en los dos lados
#     iguales (<=1e-4)         : 111
#     2024-04..06, 2024-08..11 : difieren <= 0,0005: la API trae 4 decimales (6073,7165) y lo
#                                guardado 3 (6073,717, del CSV o de datos.gob.ar). Redondeo.
#     2019-04                  : 213,0517, igual que el CSV (datos.gob.ar tiene 212,9596)
#
# Es el dato del organismo por su canal propio, con un decimal más que el CSV y en formato
# estructurado (sin coma decimal ni latin1). La API está en BETA (`indice_salarios` figura en el
# OpenAPI y devuelve 404): por eso el CSV se queda detrás y no se borra.
#
# GENÉRICO A PROPÓSITO: sumar otra serie es otra entrada acá —endpoint, filtros que dejan UNA
# fila por mes, y el campo que se guarda—, sin tocar código. `url` (lo que queda en `fuente`, sin
# token) se deriva abajo. `base` es opcional: (mes, valor) que el índice tiene que tener.
INDEC_API_BASE = "https://api.indec.gob.ar/v1"
SERIES_INDEC_API = {
    "ipc_nacional": {
        "endpoint": "ipc_nacional",
        "filtros": {"codigo": "0", "region": "Nacional", "tipo_de_indicador": "Indice"},
        "columnas": {"valor": "ipc_nacional"},
        "base": ("2016-12-01", 100.0),
    },
}
# IPIM (`sipm_precios_mayoristas`), una entrada por apertura: `get_cuadro` mapea UN campo a UNA
# serie, y lo que distingue las aperturas es un filtro (`codigo_apertura`), no una columna.
# Verificado el 2026-11-13: cada filtro deja 130 filas, una por mes, 2015-12..2026-09, y las 7
# valen 100,0 exacto en 2015-12. `clasificador` varía entre aperturas ('SIPM 93' / 'CIIU3') y
# `region` es siempre 'Total del país', así que no hace falta filtrarlos. El código '3' (Sector,
# Productos importados) da los mismos valores que 'I': no se suma.
#
# La API sólo trae la base dic-2015=100. La serie larga base 1993=100 no está: no hay historia
# anterior a 2015-12 por esta fuente.
for _codigo, _serie in [("NG", "ipim_nivel_general"), ("N", "ipim_nacionales"),
                        ("I", "ipim_importados"), ("1", "ipim_primarios"),
                        ("2", "ipim_manuf_energia"), ("D", "ipim_manufacturados"),
                        ("E", "ipim_energia_electrica")]:
    SERIES_INDEC_API[_serie] = {
        "endpoint": "sipm_precios_mayoristas",
        "filtros": {"indicador": "IPIM", "tipo_de_indicador": "Indice",
                    "codigo_apertura": _codigo},
        "columnas": {"valor": _serie},
        "base": ("2015-12-01", 100.0),
    }
del _codigo, _serie
for _c in SERIES_INDEC_API.values():
    _c.setdefault("base_url", INDEC_API_BASE)
    # Misma forma que `source_indec_api.url_consulta`; se arma acá para no importar el módulo de
    # red desde la config.
    _c["url"] = (f"{_c['base_url']}/{_c['endpoint']}?"
                 + "&".join(f"{k}=eq.{v}" for k, v in _c["filtros"].items()))
del _c

INDEC_API_POR_SERIE = {serie: nombre
                       for nombre, cuadro in SERIES_INDEC_API.items()
                       for serie in cuadro["columnas"].values()}

# Cuadros CSV del INDEC. Para las series que aparecen acá, el CSV es la fuente PRIMARIA y la API
# de series de tiempo pasa a ser el RESPALDO. Fue la primera excepción a "todo sale de la API".
#
# POR QUÉ SE INVIRTIÓ LA PRIORIDAD, con el número que lo motivó: el feed de apis.datos.gob.ar va
# atrasado respecto de lo que el organismo ya publicó. Medido el 2026-09-10 sobre las 5 series del
# índice de salarios:
#
#     meses solapados API vs CSV : 611
#     discrepancias (>0.01)      :   0
#     meses que sólo tiene el CSV:  10   (2026-05 y 2026-06 de las 5 series)
#
# 611 meses idénticos dígito por dígito, y el CSV dos meses adelante. No son dos estimaciones de
# lo mismo: es el mismo dato por un canal que publica antes. Con eso, dejar la API como primaria
# significaba mostrar abril cuando junio ya estaba publicado.
#
# El CSV además ARRANCA en la misma fecha que la API serie por serie y la contiene por completo
# (superset estricto), así que invertir la prioridad no recorta histórico.
#
# NO se usa el PDF del informe de prensa, que fue la primera idea: sus tres cuadros publican sólo
# variaciones (mensual, interanual, acumulada) redondeadas a UN decimal. Reconstruir el nivel
# encadenando esas variaciones acumula error de redondeo y nunca vuelve a cuadrar con la serie
# oficial. El CSV publica el NIVEL, que es lo que guardamos.
#
# La URL es fija, sin fecha en el nombre: no hay que scrapear un link para llegar al mes nuevo.
SERIES_CSV = {
    "indice_salarios": {
        "url": "https://www.indec.gob.ar/ftp/cuadros/sociedad/indice_salarios.csv",
        # columna en el CSV -> serie nuestra
        "columnas": {
            "IS_indice_total": "indice_salarios_total",
            "IS_total_registrado": "indice_salarios_registrado",
            "IS_sector_privado_registrado": "indice_salarios_priv_registrado",
            "IS_sector_publico": "indice_salarios_publico",
            "IS_sector_no_registrado": "indice_salarios_priv_no_registrado",
        },
    },
    # IPC nacional: cuadro LARGO del INDEC (una fila por división, región y mes; ver
    # `source_csv.get_cuadro_largo`). Fue primaria de `ipc_nacional` el 2026-11-02 y ese mismo día
    # pasó a SEGUNDA, detrás de la API del INDEC (SERIES_INDEC_API): entra sólo si esa no cubrió
    # la serie, y entonces no pisa los meses que la API del INDEC ya escribió (ver run.py).
    #
    # POR QUÉ: el 2026-11-02 la API seguía cortando en 2026-08 (12276,766) cuando el INDEC había
    # publicado septiembre el 13-oct. La serie quedó en DATO_VIEJO (93 días contra 90). Es el
    # mismo CSV que usa el IPCIndec de downloaders_viejos desde el 2026-10-13.
    #
    # Contra la API y contra lo guardado, sobre los 117 meses que comparten (2016-12..2026-08),
    # medido el 2026-11-02:
    #
    #     iguales (<=0,0005)      : 114
    #     2024-05, 2024-06        : redondeo de la API (6073,7 vs 6073,717; 6351,7145 vs 6351,715)
    #     2019-04                 : 212,9596414 en la API, 213,0517 en el CSV (0,04 %). Gana el
    #                               CSV: es el valor del IPCIndec (validado contra el .xls del
    #                               INDEC) y el único que da la interanual publicada, 55,8 %
    #                               (contra 136,7512 de 2018-04; el de la API da 55,7 %)
    #     sólo en el CSV          :   1   (2026-09: 12514,1508)
    #
    # El mismo dato por un canal que publica antes, como el índice de salarios, salvo un mes que
    # la API tiene mal.
    #
    # Se elige la fila por (Codigo, Region): Codigo '0' es el NIVEL GENERAL y 'Nacional' la región
    # total país. `base` se valida en cada corrida: si el INDEC cambiara la base dic-2016=100, los
    # niveles cambiarían de escala y la unidad de la dimensión quedaría mintiendo.
    "ipc_divisiones": {
        "url": "https://www.indec.gob.ar/ftp/cuadros/economia/serie_ipc_divisiones.csv",
        "formato": "largo",
        "encoding": "latin1",
        "clave": ("Codigo", "Region"),
        "periodo": "Periodo",
        "valor": "Indice_IPC",
        "columnas": {("0", "Nacional"): "ipc_nacional"},
        "base": ("2016-12-01", 100.0),
    },
}

# serie -> cuadro que la publica. Derivado, para no repetir el mapeo al revés.
CSV_POR_SERIE = {serie: nombre
                 for nombre, cuadro in SERIES_CSV.items()
                 for serie in cuadro["columnas"].values()}

# Planillas .xls/.xlsx del INDEC. Mismo papel que SERIES_CSV —fuente PRIMARIA, la API de
# respaldo— para las series del comercio exterior y, desde el 2026-12-10, isac, ipi y las dos de
# ventas (ver su nota más abajo). Parser en `source_xls.py`; las claves opcionales de cada
# cuadro (`hoja`, `col_anio`/`col_mes`/`col_fecha`, `titulo`, `escala`, `min_meses`, `desest`,
# `archivo`) están explicadas en su docstring.
#
# POR QUÉ, con la medición del 2026-09-18: el INDEC publicó el ICA de agosto ese día a las 16:00
# y la API seguía cortando en 2026-07. Con la API como primaria, agosto habría entrado recién
# semanas después (julio lo trajo el 16-sep, un mes después de que el INDEC lo publicara).
#
# Contra la API, sobre los 415 meses que comparten (1992-01..2026-07):
#
#     meses idénticos (<1e-6)      : 271 de expo, 270 de impo
#     2005-06, 2014-15, 2018-21    : difieren menos de 0,5 USD M por mes (revisiones chicas)
#     2016, 2017, 2022, 2023       : difieren en serio. Máximo mensual expo/impo, USD M:
#                                    2016 21/59, 2017 7/2, 2022 149/81, 2023 79/36. En el año,
#                                    expo 2022 +258 M y 2023 +167 M en la planilla: la API tiene
#                                    una versión vieja de esos años, la planilla la revisada
#     2026-07 impo                 : 6.738,68 en la API, 6.755,73 en la planilla (revisado con
#                                    el ICA de agosto)
#     sólo en la planilla          : 1990-01..1991-12 y 2026-08
#
# O sea: NO es "el mismo dato por un canal más rápido", como en el índice de salarios. La
# planilla es la publicación VIGENTE del INDEC y la API arrastra una versión anterior de varios
# años. Eso refuerza la prioridad, pero tiene una consecuencia: el cambio de fuente dejó
# snapshots nuevos ('actualizado') en esos meses, y el respaldo no puede volver a pisarlos con el
# número viejo. Ver `del_cuadro` en run.py.
#
# El saldo es la columna 'Saldo' de la planilla, no una resta nuestra. Igual cuadra: saldo =
# expo - impo hasta 1.5e-12 en toda la planilla.
#
# ESTADO: la planilla marca meses provisorios ('*' en el año: todo el año) y estimados ('e' en el
# mes). Esos meses entran con estado='provisorio'; el resto, 'definitivo'. Ver el porqué en run.py.
#
# `columnas`: índice de columna (0-based) -> serie nuestra. `encabezados`: lo que esa columna
# tiene que decir en la fila 'Período'; se valida, para que una columna corrida no cargue
# importaciones como exportaciones. La URL es fija, sin fecha en el nombre, como la del CSV.
SERIES_XLS = {
    "balanza_comercial": {
        "url": "https://www.indec.gob.ar/ftp/cuadros/economia/balanmensual.xls",
        # El INDEC corre 'Saldo' entre col11 y col12 (oct-2026 a 12, nov-2026 de vuelta a 11). El
        # índice es sólo la primera opción: source_xls sigue la columna por su encabezado.
        "columnas": {2: "expo_total", 7: "impo_total", 12: "saldo_total"},
        "encabezados": {2: "Exportaciones", 7: "Importaciones", 12: "Saldo"},
        # Se valida contra el subencabezado de cada columna: si el INDEC cambiara de escala sin
        # tocar los títulos, todos los valores se correrían 1000x sin que nada lo note.
        "unidad": "Millones de dólares",
    },
    # ISAC, IPI manufacturero, supermercados y centros de compras: planillas del INDEC primarias
    # desde el 2026-12-10. Hasta ese día salían SÓLO de la API, y apis.datos.gob.ar está caída
    # desde el 2026-12-05 (Cloudflare 522 desde cualquier IP, no un bloqueo nuestro): las cuatro
    # quedaron congeladas en 2026-09 (isac, ipi) y 2026-08 (las ventas).
    #
    # OJO CON LOS NOMBRES: sh_isac.xls, sh_ipi_manufacturero.xls, sh_super.xls y sh_shopping.xls
    # devuelven HTTP 200, pero es la página HTML de error del INDEC (los cuatro, el mismo archivo
    # de 38.065 bytes). Los archivos reales salen de las páginas de cada tema y TRES llevan el año
    # o el mes en el nombre (sh_isac_2026.xls, sh_ipi_manufacturero_2026.xls,
    # sh_compras_11_26.xls): por eso `url` es la página y `archivo` la regex del link (ver
    # `source_xls.resolver_archivo`), como el PDF del RIPTE. En la base `fuente` guarda la página,
    # que es fija; el archivo leído queda en el log. Supermercados tiene nombre fijo, y es .xlsx.
    #
    # Contra lo guardado en `etl_datos_gob_actual` (todo de la API), medido el 2026-12-10:
    #
    #   isac (Cuadro 1, serie original, col2):
    #     meses comunes 177 (2012-01..2026-09), iguales (rel <= 1e-9) 176
    #     2026-09                 : 168,666174 en la API, 168,666800 en la planilla (revisión)
    #     sólo en la planilla     : 2026-10
    #   ipi_manufacturero (Cuadro 1, serie original, col3):
    #     meses comunes 129 (2016-01..2026-09), iguales 119
    #     2025-10 y 2026-01..09   : revisiones, máx 0,186 (2026-09: 122,4367 API, 122,6224
    #                               planilla, 0,15 %). La planilla marca 2023..2026 con '*' (sin
    #                               leyenda en el Cuadro 1): esos 46 meses entran 'provisorio'
    #     sólo en la planilla     : 2026-10
    #   ventas_supermercados (Cuadro 3., ventas totales a precios corrientes, col1):
    #     meses comunes 116 (2017-01..2026-08), iguales 116 (máx abs 0,002 miles de $, redondeo
    #     de la API a 5 decimales; rel 6e-11). La planilla está en MILLONES: escala 1000
    #     sólo en la planilla     : 2026-09
    #   ventas_centros_compras (CuadroWEB_3, total del país, total, col1):
    #     meses comunes 116, iguales 116 (máx abs 0,0001 $). Millones: escala 1e6
    #     sólo en la planilla     : 2026-09
    #
    # El mismo dato, con la última revisión que la API no llegó a traer. Las ventas a precios
    # corrientes son el concepto de los ids de la API (455.1_VENTAS_TOTLOS, 458.1_TOTALTAL); la
    # planilla también trae precios constantes e índices, que NO son lo guardado.
    #
    # DESEST OFICIAL de isac e ipi (`desest`): la misma planilla trae la desestacionalizada
    # oficial (col6 en ISAC, col7 en IPI), mismo concepto que 33.2_ISAC_SIN_EDAD y
    # 453.1_SERIE_DESEADA de DESEST_OFICIAL. Contra lo guardado difiere en TODOS los meses: máx
    # 1,01 (0,55 %) en isac y 0,25 (0,22 %) en ipi, sobre 177 y 129 meses. Es lo esperable: el
    # INDEC re-estima la desest entera con cada mes nuevo, y la de la API es la de su última
    # actualización. Entra por el mismo carril que la de la API (ver `cargar_desest_oficial`).
    #
    # `titulo` valida la base ('base 2004=100', la unidad de la dimensión) y la escala de las
    # ventas; `encabezados` en tupla valida el subencabezado (ver source_xls).
    "isac": {
        "url": "https://www.indec.gob.ar/Nivel4/Tema/3/3/42",
        "archivo": r"ftp/cuadros/economia/sh_isac_(?P<anio>\d{4})\.xls\b",
        "hoja": "Cuadro 1",
        "titulo": "base 2004=100",
        "columnas": {2: "isac"},
        "desest": {6: "isac"},
        "encabezados": {2: ("Serie original", "ISAC nivel general"),
                        6: ("Serie desestacionalizada (1)", "ISAC nivel general")},
        "unidad": "Números índice",
        "min_meses": 150,   # desde 2012-01
    },
    "ipi_manufacturero": {
        "url": "https://www.indec.gob.ar/Nivel4/Tema/3/6/14",
        "archivo": r"ftp/cuadros/economia/sh_ipi_manufacturero_(?P<anio>\d{4})\.xls\b",
        "hoja": "Cuadro 1",
        "titulo": "base 2004=100",
        # col0 dice 'Período' y queda vacía; el año va en col1 y el mes en col2
        "col_anio": 1,
        "col_mes": 2,
        "columnas": {3: "ipi_manufacturero"},
        "desest": {7: "ipi_manufacturero"},
        "encabezados": {3: ("Serie original", "Nivel general"),
                        7: ("Serie desestacionalizada (1)", "Nivel general")},
        "unidad": "Números índice",
        "min_meses": 100,   # desde 2016-01
    },
    "supermercados": {
        "url": "https://www.indec.gob.ar/ftp/cuadros/economia/serie_supermercados.xlsx",
        "hoja": "Cuadro 3.",
        "titulo": "en millones de pesos",
        "col_fecha": 0,
        "columnas": {1: "ventas_supermercados"},
        "encabezados": {1: ("Ventas totales", "a precios corrientes")},
        "unidad": "Millones de pesos",
        "escala": 1_000,    # millones -> miles de pesos
        "min_meses": 100,   # desde 2017-01
    },
    "centros_compras": {
        "url": "https://www.indec.gob.ar/Nivel4/Tema/3/1/36",
        # lista también sh_compras_10_19.xls (serie anterior): gana el de mayor (anio, mes)
        "archivo": r"ftp/cuadros/economia/sh_compras_(?P<mes>\d{2})_(?P<anio>\d{2})\.xls\b",
        "hoja": "CuadroWEB_3",
        "titulo": "en millones de pesos",
        "col_fecha": 0,
        "columnas": {1: "ventas_centros_compras"},
        "encabezados": {1: ("Total del país", "Total")},
        "unidad": "Millones de pesos",
        "escala": 1_000_000,  # millones -> pesos
        "min_meses": 100,     # desde 2017-01
    },
}

XLS_POR_SERIE = {serie: nombre
                 for nombre, cuadro in SERIES_XLS.items()
                 for serie in cuadro["columnas"].values()}

# Publicaciones en PDF. Mismo papel que SERIES_CSV y SERIES_XLS —fuente PRIMARIA, la API de
# respaldo—, hoy sólo para `ripte`. Parser en `source_pdf.py`.
#
# POR QUÉ, medido el 2026-11-02: la API devuelve `{"data": [], "count": 0}` para
# 158.1_REPTE_0_0_5. La serie se vació, aunque su metadata siga diciendo que llega a 2026-07, y
# hasta este cambio el ETL lo contaba como `no_publicado` sin alarma. Lo que se evaluó:
#
#   - el CSV de la distribución 158.1 en datos.gob.ar (infra.datos.gob.ar/.../158.1/download/...)
#     NO sirve: trae 2026-08 = 1.915.878,76, que es el valor de 2026-06 repetido. La Secretaría
#     publicó 1.982.518,19. Está roto, no atrasado.
#   - no hay otro id: el buscador de la API devuelve sólo 158.1_REPTE_0_0_5.
#   - la publicación de la Secretaría de Trabajo en argentina.gob.ar: la página trae una tabla
#     de los últimos 20 meses y un PDF con la serie COMPLETA desde 1994-07. Es el organismo que
#     produce el dato. Es la elegida, por el PDF.
#
# Contra lo guardado (todo de la API), sobre los 385 meses que comparten (1994-07..2026-07):
#
#     iguales al centavo      : 384
#     2017-11                 : 26.177,83 en la API (y en el CSV de datos.gob.ar), 26.177,33 en
#                               el PDF. Gana el PDF: su índice base 07/94 (2.992,14) y su
#                               variación (1,3 %) salen de 26.177,33, no del otro
#     sólo en el PDF          :   1   (2026-08: 1.982.518,19)
#
# `url` es la PÁGINA de la publicación, fija; el PDF lleva el mes en el nombre y se descubre en
# cada corrida (ver source_pdf.py). En la base, `fuente` guarda la página: es lo que permite a
# run.py reconocer las filas del cuadro (CUADRO_POR_SERIE) aunque el PDF cambie de nombre.
SERIES_PDF = {
    "ripte": {
        "url": "https://www.argentina.gob.ar/trabajo/seguridadsocial/ripte",
        "columnas": {"monto": "ripte"},
    },
}

PDF_POR_SERIE = {serie: nombre
                 for nombre, cuadro in SERIES_PDF.items()
                 for serie in cuadro["columnas"].values()}

# Páginas HTML. Mismo papel que SERIES_PDF —fuente PRIMARIA, la API de respaldo—, hoy sólo para
# `smvm`. Parser en `source_html.py` (qué se valida, en su docstring).
#
# POR QUÉ, el 2026-12-10: `smvm` salía SÓLO de apis.datos.gob.ar, caída desde el 2026-12-05
# (Cloudflare 522 desde cualquier IP). La página del Consejo del Salario es del organismo que
# fija el dato y publica la resolución vigente: titular con el primer mes del cronograma y una
# tabla con los siguientes. Las resoluciones anteriores son sólo links (a una planilla de Google),
# así que la página NO sirve para historia; no hace falta: la historia ya está en la base.
#
# Contra lo guardado en `etl_datos_gob_actual` (todo de la API), medido el 2026-12-10:
#
#     meses en la página      : 4 (2026-09..2026-12, Res. 4/2026), iguales al peso los 4
#                               (383.800, 391.200, 398.800, 406.400)
#     sólo en la base         : 2027-01..2027-04 (414.200, 422.000, 429.600, 437.000), de la API.
#                               La página corta en diciembre, pero el texto de la Res. 4/2026 en
#                               el Boletín Oficial (incisos a..h) fija sep-2026..abr-2027 y
#                               confirma esos 4 montos: no son proyecciones de la API.
#
# `complemento_api`: la página no muestra todo el cronograma, así que con la página cubriendo la
# serie igual se le pide a la API, pero SÓLO los meses posteriores al último de la página (y nunca
# uno cuya fila vigente ya venga de la página). Si la API está caída es un aviso, no una falla:
# la primaria ya cubrió la serie. Ver `_complemento_api` en run.py.
#
# `fuente` en la base es la página (fija); la resolución vigente y su link van al log.
SERIES_HTML = {
    "smvm": {
        "url": "https://www.argentina.gob.ar/trabajo/consejodelsalario",
        "seccion": "Resoluciones del Salario Mínimo, Vital y Móvil",
        "titular": "Salario Mínimo Vital y Móvil",
        "encabezados": ["Fecha", "Salario Mínimo, Vital y Móvil",
                        "Prestación por Desempleo monto mínimo",
                        "Prestación por Desempleo monto máximo"],
        # encabezado exacto de la columna -> serie nuestra
        "columnas": {"Salario Mínimo, Vital y Móvil": "smvm"},
        "complemento_api": True,
    },
}

HTML_POR_SERIE = {serie: nombre
                  for nombre, cuadro in SERIES_HTML.items()
                  for serie in cuadro["columnas"].values()}

# serie -> `fuente`s que van por delante de la API de datos.gob.ar (API del INDEC, CSV, XLS, PDF
# o HTML). Para las series sin id en esa API (`ipim_*`) es la ÚNICA fuente. Es un CONJUNTO porque `ipc_nacional` tiene dos (API del INDEC y su CSV de respaldo). Lo
# usa run.py para no pisar con la API de datos.gob.ar lo que ya escribió una fuente primaria.
CUADRO_POR_SERIE: dict[str, frozenset[str]] = {}
for _serie, _url in [
        *((s, SERIES_INDEC_API[n]["url"]) for s, n in INDEC_API_POR_SERIE.items()),
        *((s, SERIES_CSV[n]["url"]) for s, n in CSV_POR_SERIE.items()),
        *((s, SERIES_XLS[n]["url"]) for s, n in XLS_POR_SERIE.items()),
        *((s, SERIES_PDF[n]["url"]) for s, n in PDF_POR_SERIE.items()),
        *((s, SERIES_HTML[n]["url"]) for s, n in HTML_POR_SERIE.items())]:
    CUADRO_POR_SERIE[_serie] = CUADRO_POR_SERIE.get(_serie, frozenset()) | {_url}
del _serie, _url

# Series con UNA sola fuente: sin id en datos.gob.ar y sin un segundo cuadro detrás (hoy, las
# `ipim_*`). Si esa fuente no las cubre, nadie las cubre; run.py lo trata como falla.
SIN_RESPALDO = frozenset(s for s, fuentes in CUADRO_POR_SERIE.items()
                         if len(fuentes) == 1 and SERIES_META[s][0] is None)

# Deflactores válidos. Ningún código de acá los interpreta: viajan tal cual a la columna
# `deflactor` de la dimensión, y la vista los usa para filtrar `public.deflactores`. Este set
# existe sólo para que un typo en SERIES_META falle en la corrida y no salga como una serie
# sin valor real, que es lo que pasaría con el JOIN vacío.
DEFLACTORES = {"ipc_largo", "uscpi_mensual"}

# Orden estable: fija el `orden` de la dimensión y las opciones de `--serie`.
#
# NO hay un CHECK en schema.sql contra el cual cuadrar esta lista, y es a propósito: `serie` no
# lleva CHECK ni FK justamente para que sumar una serie sea editar SERIES_META y nada más. Este
# comentario decía lo contrario y mandaba a buscar un constraint que no existe.
SERIES = list(SERIES_META)

# id de la API -> serie, para resolver la respuesta.
POR_ID = {meta[0]: serie for serie, meta in SERIES_META.items() if meta[0] is not None}
