-- Depósitos y otras obligaciones del sistema financiero, serie DIARIA: planillas anuales
-- depAAAA.xls del BCRA ("Información diaria sobre depósitos y obligaciones"), hojas
-- Total_sectores, Sector_público y Sector_privado, desde 2000 (dep2000.xls arranca el
-- 1999-12-30; antes el layout es otro).
-- Dataset DIARIO (date = fecha real, días hábiles) y de stock: sin X-13.
-- Modelo append-only: el BCRA rectifica días ya publicados; cada corrida relee el año en curso y
-- una rectificación entra como snapshot nuevo.
--
-- Star-schema: etl_bcra_depositos (hechos, serie = código de columna de la planilla) +
-- etl_bcra_depositos_series (catálogo armado desde el encabezado: sector, moneda, unidad y
-- rótulo legible). Reemplaza a las tablas legacy public."depSecPublico", "depSecPrivado",
-- "depTotalSectores" (deposDownloaderPostgres.py, que pierde los días 10/20/30); éstas no se
-- tocan.

create table if not exists etl_bcra_depositos (
  id          bigint generated always as identity primary key,
  serie       text    not null,          -- código de columna (deptot001, deppub049, ...)
  date        date    not null,          -- fecha diaria real
  valor       double precision,          -- unidad en etl_bcra_depositos_series.unidad
  estado      text,                      -- 'definitivo'
  fuente      text,                      -- URL del depAAAA.xls
  ingested_at timestamptz not null default now()
);

create index if not exists etl_bcra_depositos_serie_date_estado_idx
  on etl_bcra_depositos (serie, date, estado, ingested_at desc);
create index if not exists etl_bcra_depositos_date_idx on etl_bcra_depositos (date);

create table if not exists etl_bcra_depositos_series (
  serie          text primary key,
  sector         text not null,
  hoja           text not null,
  moneda         text not null,
  unidad         text not null,
  rotulo         text,
  columna        int,
  anio_rotulo    int  not null,
  actualizado_at timestamptz not null default now()
);

create or replace view etl_bcra_depositos_actual as
select distinct on (r.serie, r.date)
    r.serie, r.date, r.valor, r.estado, r.fuente, r.ingested_at,
    c.sector, c.moneda, c.unidad, c.rotulo
from etl_bcra_depositos r
left join etl_bcra_depositos_series c on c.serie = r.serie
order by r.serie, r.date, r.ingested_at desc;

comment on table etl_bcra_depositos is
  'Depósitos y otras obligaciones del sistema financiero (todas las entidades), saldos DIARIOS a fin del día, desde 1999-12-30. Fuente: planillas anuales depAAAA.xls del BCRA, hojas Total_sectores, Sector_público (= sector público NO financiero, sin abrir por titular) y Sector_privado (no financiero). Apertura por tipo de depósito, plazo y moneda. Unidad por serie en etl_bcra_depositos_series (ARS millones, USD millones o porcentaje). Tabla append-only: consumir etl_bcra_depositos_actual.';
comment on column etl_bcra_depositos.id is 'Identificador interno de la fila (snapshot); sin significado de negocio';
comment on column etl_bcra_depositos.serie is 'Código de columna de la planilla (fila 25): deptot* (Total_sectores), deppub* (Sector_público), deppri* (Sector_privado). Estable entre años (verificado 2000..2026); sector, moneda, unidad y rótulo en etl_bcra_depositos_series';
comment on column etl_bcra_depositos.date is 'Fecha del dato (día hábil; saldo al cierre del día). Se parsea del AAAAMMDD de la planilla como entero: incluye los días 10, 20 y 30 que perdía el ETL viejo';
comment on column etl_bcra_depositos.valor is 'Saldo en la unidad de etl_bcra_depositos_series.unidad: ARS millones (bloques total ML+ME y ML; el total convierte la ME a pesos con el tipo de cambio de referencia), USD millones (bloque ME) o porcentaje (deptot140..145, participación de entidades no informantes). Un 0 es un 0 publicado; celda vacía = sin fila; NULL = celda que tenía dato y la planilla releída trae vacía (baja: queda NULL como valor vigente en etl_bcra_depositos_actual). Datos provisorios: el BCRA los rectifica';
comment on column etl_bcra_depositos.estado is 'Siempre ''definitivo'' (no hay otra marca en la planilla; las rectificaciones entran como filas nuevas con la misma clave: usar etl_bcra_depositos_actual)';
comment on column etl_bcra_depositos.fuente is 'URL exacta del depAAAA.xls de donde salió el valor';
comment on column etl_bcra_depositos.ingested_at is 'Momento de la carga; para (serie, date) vale la fila con ingested_at más reciente';

comment on table etl_bcra_depositos_series is 'Catálogo de las series de etl_bcra_depositos, armado desde el encabezado de la planilla: sector, moneda, unidad y rótulo legible. Lo actualiza cada corrida; el rótulo es el de la planilla más reciente en la que la columna tiene datos';
comment on column etl_bcra_depositos_series.serie is 'Código de columna de la planilla; une con etl_bcra_depositos.serie';
comment on column etl_bcra_depositos_series.sector is 'total (todos los titulares, incluso entidades financieras y no residentes), publico (sector público NO financiero) o privado (sector privado NO financiero)';
comment on column etl_bcra_depositos_series.hoja is 'Hoja de la planilla: Total_sectores, Sector_público o Sector_privado';
comment on column etl_bcra_depositos_series.moneda is 'total (moneda nacional + extranjera convertida a pesos), ML (moneda nacional) o ME (moneda extranjera, en USD); para deptot140..145 la moneda del % de no informantes';
comment on column etl_bcra_depositos_series.unidad is 'Unidad de valor: ARS millones, USD millones (bloque ME) o porcentaje (participación de entidades no informantes)';
comment on column etl_bcra_depositos_series.rotulo is 'Rótulo legible armado con el encabezado en español de la planilla, de lo general a lo particular (p.ej. "Depósitos > De efectivo > Plazo fijo > De 30 a 59 días"); sin llamadas a notas. Las planillas viejas parten palabras en filas, así que un rótulo tomado de un año viejo puede verse cortado ("Cuentas > corrientes")';
comment on column etl_bcra_depositos_series.columna is 'Índice de columna (base 0) en la hoja del año de anio_rotulo; sólo referencia';
comment on column etl_bcra_depositos_series.anio_rotulo is 'Año de la planilla de donde salieron rótulo, moneda y unidad (la más reciente con datos en esa columna)';
comment on column etl_bcra_depositos_series.actualizado_at is 'Última vez que una corrida actualizó la fila';

comment on view etl_bcra_depositos_actual is 'Depósitos y obligaciones DIARIOS del sistema financiero (planillas depAAAA.xls del BCRA, desde 1999-12-30): versión vigente por (serie, date) con el catálogo pegado. Mezcla unidades (ARS millones, USD millones, %): filtrar por unidad/moneda antes de agregar. No sumar series: los totales ya están (p.ej. deppub001 = depósitos totales del sector público no financiero en ML+ME, en pesos). Sector público = no financiero, sin apertura por titular (para eso, etl_bcra_titular_actual, mensual)';
comment on column etl_bcra_depositos_actual.serie is 'Código de columna de la planilla (deptot*, deppub*, deppri*)';
comment on column etl_bcra_depositos_actual.date is 'Fecha del dato (día hábil), no la de publicación';
comment on column etl_bcra_depositos_actual.valor is 'Saldo vigente en la columna unidad. NULL = el BCRA vació una celda antes publicada';
comment on column etl_bcra_depositos_actual.estado is 'Siempre ''definitivo''';
comment on column etl_bcra_depositos_actual.fuente is 'URL del depAAAA.xls de donde salió el valor vigente';
comment on column etl_bcra_depositos_actual.ingested_at is 'Momento de carga de la versión vigente';
comment on column etl_bcra_depositos_actual.sector is 'total, publico (no financiero) o privado (no financiero)';
comment on column etl_bcra_depositos_actual.moneda is 'total (ML + ME en pesos), ML o ME (en USD)';
comment on column etl_bcra_depositos_actual.unidad is 'ARS millones, USD millones o porcentaje';
comment on column etl_bcra_depositos_actual.rotulo is 'Rótulo legible de la serie (encabezado de la planilla)';
