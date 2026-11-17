-- Spreads del EMBI Global Diversified de J.P. Morgan ("riesgo pais"), formato LONG.
-- Fuente: planilla historica del Banco Central de la Republica Dominicana (BCRD).
--
-- Dataset DIARIO (date = dia de mercado real, NO primer dia del mes) y de precio de mercado:
-- sin X-13. Va en el carril diario (`series_diarias_actual`), no en `series_actual`.
--
-- Star-schema, igual que reservas_pasivos y refinacion:
--   etl_embi         hechos    (serie, date, valor)
--   etl_embi_series  dimension (nombre, tipo, pais_iso3, unidad, umbral de frescura)
--
-- UNIDAD: PUNTOS BASICOS. La planilla los trae en puntos porcentuales (Argentina 7,87 = 787 pb);
-- el ETL multiplica por 100 y redondea a 2 decimales.
--
-- `RD-LATINO` de la planilla NO se ingesta: es una resta (REP DOM - LATINO), no un spread
-- publicado. Ver etl/datasets/embi/config.py.
--
-- `serie` no tiene check ni FK, mismo criterio que el resto del repo. Una columna nueva de la
-- planilla igual no entra sola: el ETL la reporta como falla y no la ingesta (ver config.py).
--
-- Modelo append-only: cada corrida inserta un snapshot nuevo sólo de lo nuevo o revisado;
-- nunca se pisa un dato.

create table if not exists etl_embi (
  id          bigint generated always as identity primary key,
  serie       text   not null,             -- slug, ej. 'argentina', 'global', 'latino'
  date        date   not null,             -- dia de mercado (NO primer dia del mes)
  valor       double precision,            -- PUNTOS BASICOS (la fuente publica pp: x100)
  estado      text,                        -- 'definitivo' (unico estado del dataset)
  fuente      text,                        -- URL de la planilla (sin el cache-buster ?v=)
  parametros  jsonb,                       -- sin uso (no hay desest); se deja por contrato
  ingested_at timestamptz not null default now()
);

create index if not exists etl_embi_serie_date_estado_idx
  on etl_embi (serie, date, estado, ingested_at desc);

-- Por contrato con el resto de los datasets (un upsert de desest necesita este indice). Hoy no
-- hay filas desestacionalizadas: el EMBI no pasa por X-13.
create unique index if not exists etl_embi_desest_uq
  on etl_embi (serie, date)
  where estado = 'desestacionalizado';

-- Dimension. Seed curado; la fuente de verdad del mapeo encabezado -> serie es config.SERIES
-- (un test verifica que las dos listas coincidan).
--
-- `dias_max_dato`: edad maxima legitima del ultimo dato de la serie, en dias corridos. La lee
-- `etl_embi_salud`. Las 19 series salen en la misma planilla el mismo dia, asi que comparten
-- umbral; va por serie porque el max(date) del dataset es ciego a un pais congelado (`global`
-- sigue avanzando aunque un pais salga del indice o la planilla deje de cargarlo).
--
--   8 = el BCRD publica con atraso VARIABLE, 1 a 4 dias habiles, y a hora variable (11:02 el
--       2026-11-04, 11:54 el 2026-11-16); medido en nov-2026: el 06-nov aparecio el 11-nov y el
--       10-nov el 16-nov. El cron corre L-V 11:30/13:30/15:30/17:30. Peor caso normal: un lunes
--       con 4 dias habiles de atraso ve el martes anterior (D-6), + un
--       feriado de EEUU (J.P. Morgan sigue el calendario del mercado de bonos de EEUU) + margen
--       por un dia sin publicacion del BCRD. ESTIMADO, no medido: reajustar con incremental real
--       (en particular, ver que pasa entre Navidad y Año Nuevo).
create table if not exists etl_embi_series (
  serie          text primary key,     -- slug ('argentina', 'rep_dominicana', ...)
  encabezado     text not null,        -- encabezado de la columna en la planilla del BCRD
  nombre         text not null,
  tipo           text not null,        -- 'global' | 'regional' | 'pais'
  pais_iso3      text,                 -- ISO 3166-1 alfa-3; NULL en global / regional
  unidad         text not null,        -- 'puntos básicos'
  dias_max_dato  int,
  orden          int
);

insert into etl_embi_series (serie, encabezado, nombre, tipo, pais_iso3, unidad, dias_max_dato, orden) values
  ('global',         'Global',      'EMBI Global Diversified',                 'global',   null,  'puntos básicos', 8,  1),
  ('latino',         'LATINO',      'EMBI Global Diversified - Latinoamérica', 'regional', null,  'puntos básicos', 8,  2),
  ('rep_dominicana', 'REP DOM',     'República Dominicana',                    'pais',     'DOM', 'puntos básicos', 8,  3),
  ('argentina',      'Argentina',   'Argentina',                               'pais',     'ARG', 'puntos básicos', 8,  4),
  ('bolivia',        'Bolivia',     'Bolivia',                                 'pais',     'BOL', 'puntos básicos', 8,  5),
  ('brasil',         'Brasil',      'Brasil',                                  'pais',     'BRA', 'puntos básicos', 8,  6),
  ('chile',          'Chile',       'Chile',                                   'pais',     'CHL', 'puntos básicos', 8,  7),
  ('colombia',       'Colombia',    'Colombia',                                'pais',     'COL', 'puntos básicos', 8,  8),
  ('costa_rica',     'Costa Rica',  'Costa Rica',                              'pais',     'CRI', 'puntos básicos', 8,  9),
  ('ecuador',        'Ecuador',     'Ecuador',                                 'pais',     'ECU', 'puntos básicos', 8, 10),
  ('el_salvador',    'El Salvador', 'El Salvador',                             'pais',     'SLV', 'puntos básicos', 8, 11),
  ('guatemala',      'Guatemala',   'Guatemala',                               'pais',     'GTM', 'puntos básicos', 8, 12),
  ('honduras',       'Honduras',    'Honduras',                                'pais',     'HND', 'puntos básicos', 8, 13),
  ('mexico',         'México',      'México',                                  'pais',     'MEX', 'puntos básicos', 8, 14),
  ('paraguay',       'Paraguay',    'Paraguay',                                'pais',     'PRY', 'puntos básicos', 8, 15),
  ('peru',           'Perú',        'Perú',                                    'pais',     'PER', 'puntos básicos', 8, 16),
  ('panama',         'Panamá',      'Panamá',                                  'pais',     'PAN', 'puntos básicos', 8, 17),
  ('uruguay',        'Uruguay',     'Uruguay',                                 'pais',     'URY', 'puntos básicos', 8, 18),
  ('venezuela',      'Venezuela',   'Venezuela',                               'pais',     'VEN', 'puntos básicos', 8, 19)
on conflict (serie) do update set
  encabezado = excluded.encabezado, nombre = excluded.nombre, tipo = excluded.tipo,
  pais_iso3 = excluded.pais_iso3, unidad = excluded.unidad,
  dias_max_dato = excluded.dias_max_dato, orden = excluded.orden;

-- Serie observada "actual" por (serie, dia): ultimo snapshot, con la dimension pegada.
-- Columnas nuevas, AL FINAL (create or replace view solo admite agregar al final).
create or replace view etl_embi_actual as
select distinct on (e.serie, e.date)
    e.serie, c.nombre, c.tipo, c.pais_iso3, c.unidad,
    e.date, e.valor, e.estado, e.fuente, e.ingested_at, c.orden
from etl_embi e
left join etl_embi_series c on c.serie = e.serie
where e.estado is distinct from 'desestacionalizado'
order by e.serie, e.date, e.ingested_at desc;

-- Frescura POR SERIE, igual que etl_datos_gob_salud. `etl_control_salud` la lee (CTE
-- `por_serie`) y marca `embi` como DATO_VIEJO si CUALQUIER serie no esta en 'ok'; esta vista
-- dice cual.
--
--   estado_dato  'ok' | 'DATO_VIEJO' (dias > dias_max_dato) | 'SIN_DATO' (la serie esta en la
--                dimension y no tiene ningun dato) | 'SIN_UMBRAL' (dimension sin umbral). Los
--                dos ultimos NO son 'ok' a proposito: un control que no puede medir no dice "ok".
create or replace view etl_embi_salud as
select c.serie,
       c.nombre,
       c.tipo,
       a.ultimo_dato,
       (current_date - a.ultimo_dato) as dias,
       c.dias_max_dato,
       case when a.ultimo_dato is null                            then 'SIN_DATO'
            when c.dias_max_dato is null                          then 'SIN_UMBRAL'
            when (current_date - a.ultimo_dato) > c.dias_max_dato then 'DATO_VIEJO'
            else 'ok'
       end as estado_dato
from etl_embi_series c
left join (select serie, max(date) as ultimo_dato
           from etl_embi
           where estado is distinct from 'desestacionalizado'
           group by serie) a on a.serie = c.serie
order by c.orden;
