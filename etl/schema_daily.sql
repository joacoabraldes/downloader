-- Vista unificada de los datasets DIARIOS. Misma forma que series_actual (dataset, serie, date,
-- valor, estado, fuente, ingested_at) pero para series diarias. Está SEPARADA a propósito de
-- series_actual (mensual): acá `date` es la fecha diaria real, no el primer día del mes, así que
-- no se mezclan frecuencias. Los nombres legibles viven en etl_reservas_pasivos_actual.
--
-- Depende de las vistas *_actual de los datasets diarios, así que init-db la aplica al final del
-- carril diario. Sumar un dataset diario = otro `union all`.
--
-- fob_granos entra por etl_fob_granos_diario y no por su *_actual: la tabla de hechos tiene
-- varias filas por (producto, día) —una por ventana de embarque de la curva forward— y acá hace
-- falta una sola serie por día. La vista ya resuelve cuál es el precio spot de cada día.
--
-- embi: spreads en PUNTOS BÁSICOS (la planilla del BCRD los trae en puntos porcentuales).
--
-- ust: curva del Tesoro de EEUU en PORCENTAJE anual; `serie` = plazo en años + 'y' ('2y', '5y',
-- '10y', '30y') y `date` = la columna `fecha` de etl_ust_actual.
--
-- bcra_depositos: `serie` = código de columna de la planilla depAAAA.xls (deptot*, deppub*,
-- deppri*); unidad y rótulo en etl_bcra_depositos_actual.

create or replace view series_diarias_actual as
  select 'reservas_pasivos'::text as dataset, cd_serie as serie, date, valor, estado, fuente, ingested_at
    from etl_reservas_pasivos_actual
  union all
  select 'fob_granos'::text as dataset, producto as serie, date, valor, estado, fuente, ingested_at
    from etl_fob_granos_diario
  union all
  select 'embi'::text as dataset, serie, date, valor, estado, fuente, ingested_at
    from etl_embi_actual
  union all
  select 'ust'::text as dataset, tenor::text || 'y' as serie, fecha as date, tasa::double precision as valor,
         estado, fuente, ingested_at
    from etl_ust_actual
  union all
  -- bcra_depositos: depositos y obligaciones diarios (depAAAA.xls). Mezcla ARS millones, USD
  -- millones y porcentajes: la unidad de cada `serie` esta en etl_bcra_depositos_actual.
  select 'bcra_depositos'::text as dataset, serie, date, valor, estado, fuente, ingested_at
    from etl_bcra_depositos_actual;
