-- Patentamientos 0km del mercado 4W, formato LONG: una serie por segmento del mercado
-- (autos, comerciales, total, ...), cada una con su propia desest X-13.
-- Modelo append-only: cada corrida inserta un snapshot nuevo con su ingested_at; nunca
-- se pisa un dato.
--
-- Fuente: DNRPA, 2018-01 en adelante (ver README *La fuente de patentamientos*):
--   - total_mercado: agregado de inscripciones iniciales, fuente =
--     'dnrpa agregado inscripciones iniciales';
--   - las 6 de detalle: microdatos, fuente = 'dnrpa inscripciones iniciales' (URL del recurso y
--     versión del mapeo en `parametros`). El detalle puede terminar antes que el total.
-- El informe de SIOMAA (2022-01..2026-10) se tapó en _actual con 'definitivo' más nuevos y
-- purge_siomaa lo borró el 2026-11-24, con backup. El total_mercado viejo del microdato
-- (2018-01..2026-09) queda como historia: en _actual gana el del agregado.
--
-- Fuente distinta de `automotriz` (ADEFA = producción/ventas/expo de fábrica): acá son
-- registraciones (patentamientos). Sólo se guardan las UNIDADES del mes por segmento.

create table if not exists etl_patentamientos (
  id          bigint generated always as identity primary key,
  serie       text   not null check (serie in (
                 'total_mercado','autos','comercial_liviano','comercial_pesado',
                 'otros_pesados','autos_cl','autos_cl_cp')),
  date        date   not null,                 -- primer día del mes del informe
  valor       double precision,                -- unidades patentadas en el mes
  estado      text,                            -- definitivo (DNRPA; una revisión es un snapshot nuevo) / NULL (histórico SIOMAA) / desestacionalizado (X-13)
  fuente      text,                            -- 'dnrpa agregado inscripciones iniciales' (total) / 'dnrpa inscripciones iniciales' (detalle) / informe SIOMAA (viejo) / 'census x13'
  parametros  jsonb,                           -- DNRPA: url, recurso, mapeo_version, control vs agregado; desest: corrida X-13
  ingested_at timestamptz not null default now()
);
-- Upgrade idempotente para bases ya creadas sin esta columna.
alter table etl_patentamientos add column if not exists parametros jsonb;

-- Búsqueda del último snapshot de un (serie, date, estado).
create index if not exists etl_patentamientos_serie_date_estado_idx
  on etl_patentamientos (serie, date, estado, ingested_at desc);

-- Una sola fila desestacionalizada por (serie, mes) (UPSERT desde el núcleo X-13).
create unique index if not exists etl_patentamientos_desest_uq
  on etl_patentamientos (serie, date)
  where estado = 'desestacionalizado';

-- Serie observada "actual" por (serie, mes): último snapshot, excluyendo la desest.
-- 'definitivo' tiene prioridad sobre NULL y, dentro de cada estado, gana el ingested_at más
-- nuevo. Así la DNRPA (cargada después) tapa a SIOMAA sin borrar nada, y una revisión de la
-- DNRPA tapa a la versión anterior.
create or replace view etl_patentamientos_actual as
select distinct on (serie, date)
    serie, date, valor, estado, fuente, ingested_at
from etl_patentamientos
where estado is distinct from 'desestacionalizado'
order by serie, date,
         (case when estado = 'definitivo' then 0 when estado = 'provisorio' then 1
               when estado is null then 2 else 3 end),
         ingested_at desc;

-- Serie desestacionalizada (X-13), un valor por (serie, mes).
create or replace view etl_patentamientos_desest as
select distinct on (serie, date)
    serie, date, valor, fuente, ingested_at, parametros
from etl_patentamientos
where estado = 'desestacionalizado'
order by serie, date, ingested_at desc;
