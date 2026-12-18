"""Config de etl_bcra_titular (formato long) para el núcleo genérico (etl.core.db).

Préstamos y depósitos del sistema financiero con el sector público no financiero, abiertos por
tipo de titular (gobierno nacional, provincias, municipios, empresas públicas, ...), saldos a
fin de mes. Fuente: API "Estadísticas Monetarias" v4.0 del BCRA, idVariable 199..318 (120
series). La 319 en adelante NO se ingesta (otra grilla: fondos unificados de CABA, etc.).

Clave: `id_variable` (el idVariable de la API, entero estable), no un slug propio. Es lo que
pidió el usuario y es la clave natural de la fuente; en `series_actual` entra como texto en la
columna `serie`, igual que `reservas_pasivos` expone su `cd_serie`.

UNIDAD: la API dice "En miles de ARS" pero los valores están en MILLONES de ARS (verificado el
2026-12-10: id 209 al 2026-09-30 = 46.904.748, 46,9 billones de pesos). Las series ME (moneda
extranjera) también vienen EXPRESADAS EN PESOS, no en USD.

Grilla: 12 bloques de 10 titulares en orden fijo. El catálogo (titular, concepto, moneda, tipo
de depósito) se deriva de la posición del id en la grilla y se controla contra la `descripcion`
de la API en cada corrida (ver `source.validar_catalogo`).
"""
import datetime as dt

TABLE = "etl_bcra_titular"
KEY_COLS = ["id_variable", "date"]
VALUE_COLS = ["valor"]
ACTUAL_VIEW = "etl_bcra_titular_actual"
CATALOG_TABLE = "etl_bcra_titular_series"

ESTADO = "definitivo"
UNIDAD = "ARS millones"

ID_DESDE, ID_HASTA = 199, 318

# (slug, nombre legible, regex que tiene que matchear la descripcion de la API, normalizada:
# minúsculas, sin acentos). El orden es el de la grilla (offset 0..9 dentro de cada bloque).
TITULARES = [
    ("gobiernos_total", "Gobiernos nacional, provinciales, municipales y corporaciones "
     "intergubernamentales (total)", r"gobiernos nacional, provinciales, municipales"),
    ("administracion_central", "Administración central (gobierno nacional, sin entidades "
     "descentralizadas)", r"administracion central"),
    ("entidades_descentralizadas", "Entidades descentralizadas (nacionales)",
     r"entidades descentralizadas"),
    ("gobiernos_provinciales", "Gobiernos provinciales", r"gobiernos provinciales$"),
    ("gobiernos_municipales", "Gobiernos municipales", r"gobiernos municipales$"),
    # La API escribe "integubernamentales" (sic) en las 12 series de este titular.
    ("corporaciones_intergubernamentales", "Corporaciones intergubernamentales",
     r"(?<!municipales y )corporaciones inter?gubernamentales$"),
    ("empresas_nacionales", "Empresas y otros entes públicos nacionales",
     r"empresas y otros entes publicos nacionales"),
    ("empresas_provinciales", "Empresas y otros entes públicos provinciales",
     r"empresas y otros entes publicos provinciales"),
    ("empresas_municipales", "Empresas y otros entes públicos municipales",
     r"empresas y otros entes publicos municipales"),
    ("empresas_intergubernamentales", "Empresas y otros entes públicos intergubernamentales",
     r"empresas y otros entes publicos intergubernamentales"),
]

# (primer id del bloque, concepto, moneda, tipo_deposito, regex del tipo en la descripcion).
# tipo_deposito None = préstamos.
BLOQUES = [
    (199, "prestamos", "ML", None, r"^prestamos"),
    (209, "depositos", "ML", "total", r"^depositos (de|del|de la|de las|de los) "),
    (219, "prestamos", "ME", None, r"^prestamos"),
    (229, "depositos", "ME", "total", r"^depositos (de|del|de la|de las|de los) "),
    (239, "depositos", "ML", "cuenta_corriente", r"cuentas? corrientes?"),
    (249, "depositos", "ML", "caja_ahorro", r"cajas? de ahorros?"),
    (259, "depositos", "ML", "plazo_fijo", r"plazo fijo"),
    (269, "depositos", "ML", "otros", r"^otros depositos"),
    (279, "depositos", "ME", "cuenta_corriente", r"cuentas? corrientes?"),
    (289, "depositos", "ME", "caja_ahorro", r"cajas? de ahorros?"),
    (299, "depositos", "ME", "plazo_fijo", r"plazo fijo"),
    (309, "depositos", "ME", "otros", r"^otros depositos"),
]
CATEGORIA = {"prestamos": "Préstamos por tipo de titular",
             "depositos": "Depósitos por tipo de titular"}

# Identidad total = cuenta corriente + caja de ahorro + plazo fijo + otros, por titular y
# moneda. Sólo desde 2000-01: antes faltan componentes (caja de ahorro y todo ME por tipo
# empiezan en 2000-01; medido: 120 meses sin cerrar antes de 2000, 0 desde 2000).
# Se controla SÓLO la administración central (210 ML, 230 ME), que es lo que consume la vista
# tesoro_depositos. Medido 2026-12-14 sobre la historia completa: con los 10 titulares la
# identidad falla en 2024-07 y 2026-05 en ME para corporaciones intergubernamentales (234, dif
# -39 y -11), empresas intergubernamentales (238, -30) y por arrastre el total (229): es una
# inconsistencia de la fuente, no de la carga, y bloquearía esos meses para todas las series.
SUMA_DESDE = dt.date(2000, 1, 31)
TOL_SUMA = 3.0          # ARS millones: redondeo de 4 sumandos enteros
SUMAS = {210: (240, 250, 260, 270), 230: (280, 290, 300, 310)}

# Sanidad de escala: depósitos totales de los gobiernos en ML (id 209) en el último mes leído,
# en ARS millones. 2026-09 = 46,9 millones de millones. Si la API pasa a pesos o a miles, el
# valor se va 1000x fuera de rango y la corrida falla en vez de cargar basura.
ID_ESCALA = 209
ESCALA_MIN, ESCALA_MAX = 5e6, 5e9

URL_API = "https://api.bcra.gob.ar/estadisticas/v4.0/monetarias"
LIMITE = 3000           # máximo de la API por página
PAUSA = 1.0             # segundos entre requests
# Corrida incremental: meses hacia atrás que se releen (revisiones del BCRA).
RELECTURA_MESES = 12
INICIO = dt.date(1989, 12, 1)


def grilla() -> dict[int, dict]:
    """{id_variable: {concepto, moneda, tipo_deposito, titular, titular_nombre, orden}}."""
    out = {}
    for b, (ini, concepto, moneda, tipo, _) in enumerate(BLOQUES):
        for k, (slug, nombre, _) in enumerate(TITULARES):
            out[ini + k] = {"concepto": concepto, "moneda": moneda, "tipo_deposito": tipo,
                            "titular": slug, "titular_nombre": nombre, "bloque": b,
                            "offset": k, "orden": b * 10 + k + 1}
    return out


IDS = list(range(ID_DESDE, ID_HASTA + 1))
