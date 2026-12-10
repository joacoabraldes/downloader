"""Config de `embi_modelo`: calibración nocturna del EMBI Argentina estimado.

No es una fuente: es un dataset DERIVADO. Con datos que ya están en la base (rendimientos de los
Globales en `bonds_ytm_historico`, curva del Tesoro en `etl_ust_actual` y EMBI publicado en
`etl_embi_actual`) calibra cada noche la relación entre una canasta de spreads de los Globales y
el EMBI Argentina. Deja dos tablas para que el consumidor (otra app, no este repo) estime el EMBI
del día antes de que se publique:

  - `terminal_embi_canasta`: la canasta de cada rueda (precios de cierre), serie completa.
  - `terminal_embi_modelo`: el factor calibrado, una fila por día de corrida.

    D        = última fecha de etl_embi_actual (serie 'argentina') con fila en terminal_embi_canasta
    embi_est = embi(D) + factor * (canasta_vivo - canasta(D))

El ancla NO se guarda en la calibración: el BCRD publica a cualquier hora del día y el consumidor
toma siempre el último EMBI publicado de etl_embi_actual.

La matemática está en `modelo.py` (pura, sin base); el acceso a la base, en `source.py`.

Las tablas llevan prefijo `terminal_` (no `etl_`): es la convención de las tablas que lee la
terminal; este dataset no ingesta nada observado.
"""

SERIE = "argentina"            # serie de etl_embi_actual que se calibra

TABLE = "terminal_embi_modelo"
CANASTA_TABLE = "terminal_embi_canasta"
BONOS_TABLE = "terminal_embi_bonos"

# Pata CABLE de los Globales (ley Nueva York). Lista literal: NO se filtra por bonds_db.law
# (GD46 figura ahí como "Argentine Law", mal) ni se usa la pata MEP (...D).
TICKERS = ["GD29C", "GD30C", "GD35C", "GD38C", "GD41C", "GD46C"]
SETTLEMENT = "A-24HS"
METODO = "CALC"
# bonds_ytm_historico.cotizacion: 1 = pesos, 3 = MEP, 4 = cable. La clave de la tabla es
# (ticker, cotizacion, fecha, settlement, metodo): con este filtro hay una fila por bono y rueda.
COTIZACION = 4

NODOS_UST = (2, 5, 10)         # años; la curva se interpola entre estos nodos
VENTANA = 260                  # diferencias diarias usadas para calibrar (~1 año de ruedas)

# El control mide la frescura por la fecha de la última rueda con canasta, no por la de la
# corrida: si los rendimientos dejan de actualizarse, el job sigue corriendo pero esto envejece.
ULTIMO_DATO_SQL = f"select max(fecha) from {CANASTA_TABLE} where serie = '{SERIE}'"
