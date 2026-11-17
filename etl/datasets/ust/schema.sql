-- Curva par diaria del Tesoro de EEUU a plazo constante (2, 5, 10 y 30 años). Dataset DIARIO,
-- append-only, sin X-13. La documentación vive en los COMMENT ON de abajo.

create table if not exists etl_ust (
  id          bigint generated always as identity primary key,
  fecha       date     not null,
  tenor       smallint not null,
  tasa        numeric  not null,
  estado      text,
  fuente      text,
  ingested_at timestamptz not null default now()
);

create index if not exists etl_ust_tenor_fecha_idx
  on etl_ust (tenor, fecha, ingested_at desc);

comment on table etl_ust is
  'Tasas de los bonos del Tesoro de EEUU a plazo constante (Daily Treasury Par Yield Curve Rates), '
  'diarias desde 2020-01-02, plazos de 2, 5, 10 y 30 años. Fuente: CSV anual de home.treasury.gov '
  '(son las mismas series que DGS2/DGS5/DGS10/DGS30 de FRED, que la Reserva Federal toma del Tesoro '
  'para el H.15; FRED no es accesible desde la VM del ETL). Histórico APPEND-ONLY: cada revisión '
  'entra como snapshot nuevo, nunca se pisa una fila. Consumir etl_ust_actual, no esta tabla.';
comment on column etl_ust.id is 'Identificador interno de la fila';
comment on column etl_ust.fecha is 'Día de mercado de EEUU (los feriados del mercado de bonos no tienen fila)';
comment on column etl_ust.tenor is 'Plazo constante en AÑOS: 2, 5, 10 o 30';
comment on column etl_ust.tasa is
  'Rendimiento par a plazo constante, en PORCENTAJE anual tal como lo publica el Tesoro '
  '(4.83 = 4,83 %), dos decimales. Para usarlo en decimal dividir por 100';
comment on column etl_ust.estado is '''definitivo'' (único estado del dataset)';
comment on column etl_ust.fuente is 'URL del CSV anual del Tesoro del que vino la fila';
comment on column etl_ust.ingested_at is 'Momento de la carga del snapshot';

create or replace view etl_ust_actual as
select distinct on (tenor, fecha)
    fecha, tenor, tasa, estado, fuente, ingested_at
from etl_ust
order by tenor, fecha, ingested_at desc;

comment on view etl_ust_actual is
  'Curva del Tesoro de EEUU vigente: último snapshot por (tenor, fecha) de etl_ust. tasa en '
  'PORCENTAJE anual, tenor en años (2, 5, 10, 30). Un día sin fila = feriado del mercado de bonos.';
