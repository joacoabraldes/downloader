-- Reservas internacionales del BCRA a fin de mes: planilla IRFCL, sección I.A, columna
-- "Autoridades Monetarias" (PDF tempMMAA.pdf del BCRA desde 2007-12; API IRFCL del FMI como
-- respaldo y para la historia 2000-09..2007-11).
-- Dataset MENSUAL (date = ÚLTIMO día del mes) y de stock: sin X-13.
-- Modelo append-only: cada corrida inserta un snapshot con su ingested_at; una revisión del BCRA
-- entra como fila nueva sin pisar la anterior.
--
-- Star-schema como etl_reservas_pasivos: etl_irfcl (hechos, serie = código estable irfcl_*) +
-- etl_irfcl_series (catálogo). serie no tiene FK a propósito: una serie nueva aparece en la
-- vista con nombre NULL (señal de curar el seed) en vez de romper la ingesta.

create table if not exists etl_irfcl (
  id          bigint generated always as identity primary key,
  serie       text    not null,            -- código estable (irfcl_total, irfcl_oro_oz, ...)
  date        date    not null,            -- último día del mes
  valor       numeric,                     -- USD millones, salvo irfcl_oro_oz (Moz)
  estado      text,                        -- 'definitivo'
  fuente      text,                        -- URL exacta del PDF del BCRA o de la API del FMI
  ingested_at timestamptz not null default now()
);

comment on table etl_irfcl is
  'Reservas internacionales del BCRA a fin de mes (planilla IRFCL, I.A, Autoridades '
  'Monetarias). Valores a PRECIO DE MERCADO, como los publica el BCRA. El FMI mide la meta de '
  'reservas del programa a precios de programa (oro y DEG a valores fijos): esa conversión no '
  'la hace el ETL. date = último día del mes (referencia, no publicación). irfcl_total = suma '
  'de los 5 componentes: no sumar las series. Tabla append-only: consumir etl_irfcl_actual. '
  'fuente = URL exacta del PDF del BCRA o del indicador de la API del FMI.';

create index if not exists etl_irfcl_serie_date_estado_idx
  on etl_irfcl (serie, date, estado, ingested_at desc);

-- Catálogo de series. Idempotente vía upsert; se mantiene a mano junto con config.SERIES.
create table if not exists etl_irfcl_series (
  serie       text primary key,
  linea       text,                        -- línea de la planilla IRFCL (I.A, (1) ... (5))
  nombre      text not null,
  unidad      text not null,
  frecuencia  text not null default 'mensual',
  valuacion   text not null default 'precio de mercado (BCRA)',
  indicador_fmi text,                      -- código del indicador en la API IRFCL del FMI
  orden       int
);

insert into etl_irfcl_series (serie, linea, nombre, unidad, frecuencia, valuacion, indicador_fmi, orden) values
  ('irfcl_total',   'I.A',   'Activos de reserva oficiales — Total', 'USD millones',
   'mensual', 'precio de mercado (BCRA)', 'IRFCLDT1_IRFCL65_USD', 1),
  ('irfcl_divisas', '(1)',   'Reservas en moneda extranjera (divisas convertibles)', 'USD millones',
   'mensual', 'precio de mercado (BCRA)', 'IRFCLDT1_IRFCLCDCFC_USD', 2),
  ('irfcl_pos_fmi', '(2)',   'Posición de reserva en el FMI', 'USD millones',
   'mensual', 'precio de mercado (BCRA)', 'IRFCLDT1_IRFCL57_USD', 3),
  ('irfcl_deg',     '(3)',   'DEG', 'USD millones',
   'mensual', 'precio de mercado (BCRA)', 'IRFCLDT1_IRFCL65_DIC_XDR_USD', 4),
  ('irfcl_oro_usd', '(4)',   'Oro (incluye depósitos y oro en préstamo)', 'USD millones',
   'mensual', 'precio de mercado (BCRA)', 'IRFCLDT1_IRFCL56_USD', 5),
  ('irfcl_oro_oz',  '(4) v', 'Oro — volumen', 'millones de onzas troy finas',
   'mensual', 'precio de mercado (BCRA)', 'IRFCLDT1_IRFCL56V_FTO', 6),
  ('irfcl_otros',   '(5)',   'Otros activos de reserva', 'USD millones',
   'mensual', 'precio de mercado (BCRA)', 'IRFCLDT1_IRFCL58_USD', 7)
on conflict (serie) do update set
  linea = excluded.linea, nombre = excluded.nombre, unidad = excluded.unidad,
  frecuencia = excluded.frecuencia, valuacion = excluded.valuacion,
  indicador_fmi = excluded.indicador_fmi, orden = excluded.orden;

-- Último snapshot por (serie, date), con el catálogo pegado. Las columnas de la tabla van
-- primero (serie, date, valor, estado, fuente, ingested_at) para que series_actual las tome igual
-- que en los demás datasets.
create or replace view etl_irfcl_actual as
select distinct on (r.serie, r.date)
    r.serie, r.date, r.valor, r.estado, r.fuente, r.ingested_at,
    c.linea, c.nombre, c.unidad, c.valuacion
from etl_irfcl r
left join etl_irfcl_series c on c.serie = r.serie
order by r.serie, r.date, r.ingested_at desc;

-- Comentarios para quien consume la base sin leer el código (MCP de lectura). Idempotentes:
-- `comment on` pisa el anterior.
comment on column etl_irfcl.id is 'Identificador interno de la fila (snapshot); sin significado de negocio';
comment on column etl_irfcl.serie is 'Código estable de la serie (irfcl_total, irfcl_divisas, irfcl_pos_fmi, irfcl_deg, irfcl_oro_usd, irfcl_oro_oz, irfcl_otros); nombre y unidad en etl_irfcl_series';
comment on column etl_irfcl.date is 'Fecha de referencia: ÚLTIMO día del mes (stock a fin de mes), NO la fecha de publicación (el BCRA publica 4 a 6 semanas después)';
comment on column etl_irfcl.valor is 'Valor a precio de mercado en la unidad de etl_irfcl_series.unidad: USD millones, salvo irfcl_oro_oz en millones de onzas troy finas. Un 0 es un 0 publicado; un mes sin dato no tiene fila. irfcl_total = suma de los 5 componentes: no sumar las series entre sí';
comment on column etl_irfcl.estado is 'Siempre ''definitivo''. Las revisiones del BCRA entran como filas nuevas con la misma clave: usar etl_irfcl_actual';
comment on column etl_irfcl.fuente is 'URL exacta de donde salió el valor: PDF tempMMAA.pdf del BCRA o API IRFCL del FMI (un indicador por URL)';
comment on column etl_irfcl.ingested_at is 'Momento de la carga; para (serie, date) vale la fila con ingested_at más reciente';

comment on table etl_irfcl_series is 'Catálogo de las 7 series de etl_irfcl: nombre, línea de la planilla IRFCL, unidad y código del FMI';
comment on column etl_irfcl_series.serie is 'Código estable de la serie; une con etl_irfcl.serie';
comment on column etl_irfcl_series.linea is 'Línea de la planilla IRFCL, sección I.A: I.A (total), (1) a (5) componentes, "(4) v" volumen de oro';
comment on column etl_irfcl_series.nombre is 'Nombre legible de la serie';
comment on column etl_irfcl_series.unidad is 'Unidad de etl_irfcl.valor: USD millones o millones de onzas troy finas';
comment on column etl_irfcl_series.frecuencia is 'Frecuencia: mensual (stock a fin de mes)';
comment on column etl_irfcl_series.valuacion is 'Criterio de valuación: precio de mercado según el BCRA (la meta del programa con el FMI usa precios de programa; el ETL no convierte)';
comment on column etl_irfcl_series.indicador_fmi is 'Código del indicador en la API IRFCL del FMI (ARG.<indicador>.S1X.M), fuente de respaldo';
comment on column etl_irfcl_series.orden is 'Orden de la línea en la planilla';

comment on view etl_irfcl_actual is 'Reservas internacionales del BCRA a fin de mes (planilla IRFCL, I.A, Autoridades Monetarias): versión vigente por (serie, date), con el catálogo pegado. Una fila por serie y mes. Precio de mercado. irfcl_total = irfcl_divisas + irfcl_pos_fmi + irfcl_deg + irfcl_oro_usd + irfcl_otros: no sumar las series; irfcl_oro_oz está en otra unidad (Moz). Stock: sin desestacionalizar';
comment on column etl_irfcl_actual.serie is 'Código estable de la serie (irfcl_*)';
comment on column etl_irfcl_actual.date is 'Fecha de referencia: ÚLTIMO día del mes, NO la fecha de publicación';
comment on column etl_irfcl_actual.valor is 'Valor vigente a precio de mercado, en la columna unidad (USD millones; Moz para irfcl_oro_oz). No sumar series: irfcl_total ya es la suma de los componentes';
comment on column etl_irfcl_actual.estado is 'Siempre ''definitivo''';
comment on column etl_irfcl_actual.fuente is 'URL exacta del PDF del BCRA o del indicador de la API del FMI de donde salió el valor vigente';
comment on column etl_irfcl_actual.ingested_at is 'Momento de carga de la versión vigente';
comment on column etl_irfcl_actual.linea is 'Línea de la planilla IRFCL (I.A, (1) a (5), "(4) v")';
comment on column etl_irfcl_actual.nombre is 'Nombre legible de la serie';
comment on column etl_irfcl_actual.unidad is 'Unidad de valor: USD millones o millones de onzas troy finas';
comment on column etl_irfcl_actual.valuacion is 'Precio de mercado según el BCRA';
