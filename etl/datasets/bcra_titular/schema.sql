-- Préstamos y depósitos del sistema financiero con el sector público no financiero, por tipo de
-- titular: API "Estadísticas Monetarias" v4.0 del BCRA, idVariable 199..318 (120 series).
-- Dataset MENSUAL (date = ÚLTIMO día del mes, saldo a fin de mes) y de stock: sin X-13.
-- Modelo append-only: cada corrida inserta un snapshot con su ingested_at; una revisión del BCRA
-- entra como fila nueva sin pisar la anterior.
--
-- Star-schema: etl_bcra_titular (hechos, clave id_variable + date) + etl_bcra_titular_series
-- (catálogo, lo actualiza cada corrida desde la API + la grilla de config.py). Sin FK a
-- propósito, como reservas_pasivos.
--
-- UNIDAD: ARS MILLONES en todas las series. La API dice "En miles de ARS", pero los valores
-- están en millones (id 209 al 2026-09-30 = 46.904.748). Las series ME (moneda extranjera)
-- también están EXPRESADAS EN PESOS, no en dólares.

create table if not exists etl_bcra_titular (
  id          bigint generated always as identity primary key,
  id_variable integer not null,           -- idVariable de la API del BCRA (199..318)
  date        date    not null,           -- último día del mes
  valor       numeric,                    -- ARS millones (ML y ME)
  estado      text,                       -- 'definitivo'
  fuente      text,                       -- URL del endpoint de la serie en la API
  ingested_at timestamptz not null default now()
);

create index if not exists etl_bcra_titular_id_date_estado_idx
  on etl_bcra_titular (id_variable, date, estado, ingested_at desc);

create table if not exists etl_bcra_titular_series (
  id_variable    integer primary key,
  descripcion    text,
  categoria      text,
  tipo_serie     text,
  periodicidad   text,
  concepto       text not null,
  moneda         text not null,
  unidad         text not null default 'ARS millones',
  unidad_api     text,
  titular        text not null,
  titular_nombre text not null,
  tipo_deposito  text,
  primer_fecha   date,
  ult_fecha_api  date,
  orden          int,
  actualizado_at timestamptz not null default now()
);

create or replace view etl_bcra_titular_actual as
select distinct on (r.id_variable, r.date)
    r.id_variable, r.date, r.valor, r.estado, r.fuente, r.ingested_at,
    c.concepto, c.moneda, c.unidad, c.titular, c.titular_nombre, c.tipo_deposito,
    c.descripcion
from etl_bcra_titular r
left join etl_bcra_titular_series c on c.id_variable = r.id_variable
order by r.id_variable, r.date, r.ingested_at desc;

-- Comentarios para quien consume la base sin leer el código (MCP de lectura).
comment on table etl_bcra_titular is
  'Préstamos y depósitos del sistema financiero (TODAS las entidades, bancos públicos y privados: la API no separa por tipo de banco) con el sector público no financiero, por tipo de titular, saldos a fin de mes. Fuente: API Estadísticas Monetarias v4.0 del BCRA, idVariable 199..318. Valores en ARS MILLONES (la API dice "miles", pero son millones); las series ME también están en PESOS. Tabla append-only: consumir etl_bcra_titular_actual.';
comment on column etl_bcra_titular.id is 'Identificador interno de la fila (snapshot); sin significado de negocio';
comment on column etl_bcra_titular.id_variable is 'idVariable de la API del BCRA (199..318); qué mide cada una está en etl_bcra_titular_series';
comment on column etl_bcra_titular.date is 'Fecha de referencia: ÚLTIMO día del mes (saldo a fin de mes), NO la fecha de publicación (el BCRA publica con ~2 meses de rezago)';
comment on column etl_bcra_titular.valor is 'Saldo en ARS MILLONES, también en las series de moneda extranjera (ME), que vienen convertidas a pesos. La API rotula "En miles de ARS" pero el valor está en millones. Un 0 es un 0 publicado; un mes sin dato no tiene fila. NULL = la API dejó de devolver un mes que antes publicaba (baja dentro de la ventana releída): en etl_bcra_titular_actual queda NULL como valor vigente';
comment on column etl_bcra_titular.estado is 'Siempre ''definitivo''. Las revisiones del BCRA entran como filas nuevas con la misma clave: usar etl_bcra_titular_actual';
comment on column etl_bcra_titular.fuente is 'URL del endpoint de la serie en la API (https://api.bcra.gob.ar/estadisticas/v4.0/monetarias/{id})';
comment on column etl_bcra_titular.ingested_at is 'Momento de la carga; para (id_variable, date) vale la fila con ingested_at más reciente';

comment on table etl_bcra_titular_series is 'Catálogo de las 120 series de etl_bcra_titular (idVariable 199..318): lo que dice la API (descripcion, categoria, fechas) más la grilla validada en cada corrida: 12 bloques (concepto x moneda x tipo de depósito) de 10 titulares en orden fijo';
comment on column etl_bcra_titular_series.id_variable is 'idVariable de la API del BCRA; une con etl_bcra_titular.id_variable';
comment on column etl_bcra_titular_series.descripcion is 'Descripción tal como la publica la API (con sus erratas, p.ej. "integubernamentales")';
comment on column etl_bcra_titular_series.categoria is 'Categoría de la API: "Préstamos por tipo de titular" o "Depósitos por tipo de titular"';
comment on column etl_bcra_titular_series.tipo_serie is 'Tipo de serie según la API ("Saldos a fin de mes")';
comment on column etl_bcra_titular_series.periodicidad is 'Periodicidad según la API: M (mensual)';
comment on column etl_bcra_titular_series.concepto is 'prestamos (del sistema financiero AL titular) o depositos (DEL titular en el sistema financiero)';
comment on column etl_bcra_titular_series.moneda is 'ML = moneda local (pesos); ME = moneda extranjera. OJO: las ME también están expresadas en ARS millones, no en USD';
comment on column etl_bcra_titular_series.unidad is 'Unidad real de etl_bcra_titular.valor: ARS millones (verificada; difiere de unidad_api)';
comment on column etl_bcra_titular_series.unidad_api is 'Unidad que declara la API ("En miles de ARS"): INCORRECTA, se guarda sólo como referencia';
comment on column etl_bcra_titular_series.titular is 'Slug del titular: gobiernos_total (nacional+provinciales+municipales+corporaciones, sin empresas públicas), administracion_central (gobierno nacional SIN entidades descentralizadas), entidades_descentralizadas, gobiernos_provinciales, gobiernos_municipales, corporaciones_intergubernamentales, empresas_nacionales, empresas_provinciales, empresas_municipales, empresas_intergubernamentales';
comment on column etl_bcra_titular_series.titular_nombre is 'Nombre legible del titular';
comment on column etl_bcra_titular_series.tipo_deposito is 'Sólo depósitos: total, cuenta_corriente, caja_ahorro, plazo_fijo u otros (total = suma de los cuatro desde 2000-01; antes faltan componentes). NULL en préstamos';
comment on column etl_bcra_titular_series.primer_fecha is 'Primer fecha informada según el catálogo de la API (1989-12-31, 1990-01-31, 1994-01-31 o 2000-01-31 según la serie)';
comment on column etl_bcra_titular_series.ult_fecha_api is 'Última fecha informada según el catálogo de la API en la última corrida';
comment on column etl_bcra_titular_series.orden is 'Posición en la grilla 199..318 (1..120)';
comment on column etl_bcra_titular_series.actualizado_at is 'Última vez que la corrida actualizó la fila desde la API';

comment on view etl_bcra_titular_actual is 'Préstamos y depósitos del sector público no financiero en el sistema financiero (todas las entidades, la API no separa bancos públicos de privados), por tipo de titular, saldo a fin de mes: versión vigente por (id_variable, date) con el catálogo pegado. ARS MILLONES en todas las series, incluidas las ME. No sumar series entre sí: gobiernos_total ya suma nación+provincias+municipios+corporaciones, y tipo_deposito=total ya suma los cuatro tipos';
comment on column etl_bcra_titular_actual.id_variable is 'idVariable de la API del BCRA (199..318)';
comment on column etl_bcra_titular_actual.date is 'Fecha de referencia: ÚLTIMO día del mes, NO la fecha de publicación';
comment on column etl_bcra_titular_actual.valor is 'Saldo vigente en ARS MILLONES (también las ME, convertidas a pesos por el BCRA). NULL = el BCRA dio de baja un dato antes publicado';
comment on column etl_bcra_titular_actual.estado is 'Siempre ''definitivo''';
comment on column etl_bcra_titular_actual.fuente is 'URL del endpoint de la serie en la API';
comment on column etl_bcra_titular_actual.ingested_at is 'Momento de carga de la versión vigente';
comment on column etl_bcra_titular_actual.concepto is 'prestamos o depositos';
comment on column etl_bcra_titular_actual.moneda is 'ML (pesos) o ME (moneda extranjera, igual expresada en ARS millones)';
comment on column etl_bcra_titular_actual.unidad is 'ARS millones';
comment on column etl_bcra_titular_actual.titular is 'Slug del titular (ver etl_bcra_titular_series.titular); administracion_central excluye entidades descentralizadas';
comment on column etl_bcra_titular_actual.titular_nombre is 'Nombre legible del titular';
comment on column etl_bcra_titular_actual.tipo_deposito is 'total, cuenta_corriente, caja_ahorro, plazo_fijo, otros; NULL en préstamos';
comment on column etl_bcra_titular_actual.descripcion is 'Descripción de la serie según la API';
