"""Config de etl_ust: tasas de los bonos del Tesoro de EEUU a plazo constante (curva par diaria).

Formato long: una fila por (tenor, fecha). `tenor` en AÑOS (2, 5, 10, 30).

## Unidad: PORCENTAJE, la de la fuente

`tasa` se guarda tal como la publica el Tesoro, en puntos porcentuales (4,83 = 4,83 % anual),
con los dos decimales de la planilla. NO se pasa a decimal ni a puntos básicos: es la unidad en la
que se cita la curva y la misma de las series DGS* de FRED. Quien la combine con un rendimiento
en decimal (p.ej. `bonds_ytm_historico.yield`) tiene que dividir por 100; `embi_modelo` lo hace.

## Por qué el Tesoro y no FRED

Ver `source.py`: FRED corta la conexión desde la IP de esta VM, y las DGS* son esta misma curva.
"""

TABLE = "etl_ust"
KEY_COLS = ["tenor", "fecha"]
VALUE_COLS = ["tasa"]
ACTUAL_VIEW = "etl_ust_actual"

ESTADO = "definitivo"
UNIDAD = "porcentaje anual"

# tenor en años -> encabezado de la columna en el CSV del Tesoro. El match es por NOMBRE: el
# juego de columnas cambia según el año (p.ej. "1.5 Month" aparece en 2025, "4 Mo" en 2022).
TENORES = {2: "2 Yr", 5: "5 Yr", 10: "10 Yr", 30: "30 Yr"}

# Backfill: primer año que se carga con `--desde` si no se indica otro.
ANIO_DESDE = 2020

# Durante los primeros días de enero el incremental baja TAMBIÉN el año anterior: el archivo del
# año nuevo puede estar vacío y el del anterior todavía puede traer el último día hábil de
# diciembre (o una revisión).
DIA_ENERO_RELEE_ANIO_ANTERIOR = 10

# El dataset no tiene columna `date`: el control usa esta consulta para `ultimo_dato`.
ULTIMO_DATO_SQL = f"select max(fecha) from {TABLE}"
