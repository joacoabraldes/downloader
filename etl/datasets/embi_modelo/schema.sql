create table if not exists terminal_embi_bonos (
  ticker            text primary key,
  ticker_base       text not null unique,
  isin              text not null unique,
  monto_emitido_usd numeric not null,
  fuente            text not null
);

comment on table terminal_embi_bonos is
  'Bonos Globales que forman la canasta del EMBI Argentina estimado (dataset embi_modelo) y su '
  'monto emitido, que pondera cada bono en la canasta. Son montos de EMISIÓN ORIGINAL (canje de '
  'deuda de 2020): la amortización se aplica en el modelo con bonds_ytm_historico.residual; las '
  'recompras NO están reflejadas. Seed curado en etl/datasets/embi_modelo/schema.sql: init-db lo '
  'reescribe; editar el seed, no la tabla.';
comment on column terminal_embi_bonos.ticker is 'Ticker de la pata CABLE en bonds_ytm_historico (GD29C, GD30C, ...)';
comment on column terminal_embi_bonos.ticker_base is 'Ticker base del Global, sin sufijo de moneda (GD29, GD30, ...)';
comment on column terminal_embi_bonos.isin is 'ISIN del Global (ley Nueva York)';
comment on column terminal_embi_bonos.monto_emitido_usd is 'Monto emitido original, en USD de valor nominal';
comment on column terminal_embi_bonos.fuente is 'Documento del que sale el monto emitido';

insert into terminal_embi_bonos (ticker, ticker_base, isin, monto_emitido_usd, fuente) values
  ('GD29C', 'GD29', 'US040114HX11',  2635028874, 'Republic of Argentina, Form FWP filed with the SEC, press release 2020-08-31, https://www.sec.gov/Archives/edgar/data/914021/000119312520236624/d31762dfwp.htm'),
  ('GD30C', 'GD30', 'US040114HS26', 16090612138, 'Republic of Argentina, Form FWP filed with the SEC, press release 2020-08-31, https://www.sec.gov/Archives/edgar/data/914021/000119312520236624/d31762dfwp.htm'),
  ('GD35C', 'GD35', 'US040114HT09', 20501717804, 'Republic of Argentina, Form FWP filed with the SEC, press release 2020-08-31, https://www.sec.gov/Archives/edgar/data/914021/000119312520236624/d31762dfwp.htm'),
  ('GD38C', 'GD38', 'US040114HU71', 11405065289, 'Republic of Argentina, Form FWP filed with the SEC, press release 2020-08-31, https://www.sec.gov/Archives/edgar/data/914021/000119312520236624/d31762dfwp.htm'),
  ('GD41C', 'GD41', 'US040114HV54', 10482111279, 'Republic of Argentina, Form FWP filed with the SEC, press release 2020-08-31, https://www.sec.gov/Archives/edgar/data/914021/000119312520236624/d31762dfwp.htm'),
  ('GD46C', 'GD46', 'US040114HW38',  2091997126, 'Republic of Argentina, Form FWP filed with the SEC, press release 2020-08-31, https://www.sec.gov/Archives/edgar/data/914021/000119312520236624/d31762dfwp.htm')
on conflict (ticker) do update set
  ticker_base = excluded.ticker_base, isin = excluded.isin,
  monto_emitido_usd = excluded.monto_emitido_usd, fuente = excluded.fuente;

-- Canasta por rueda. Tabla DERIVADA: el job la deja igual al cálculo de cada noche (UPSERT de
-- todas las ruedas + DELETE de las que ya no son calculables).
create table if not exists terminal_embi_canasta (
  fecha        date not null,
  serie        text not null,
  canasta_pb   double precision not null,
  calculado_at timestamptz not null default now(),
  primary key (fecha, serie)
);

comment on table terminal_embi_canasta is
  'Canasta de spreads de los Globales por rueda, insumo del EMBI Argentina estimado (dataset '
  'embi_modelo del repo downloader). Una fila por rueda y serie. Calculada con precios de CIERRE: '
  'bonds_ytm_historico settlement A-24HS, metodo CALC, pata CABLE (GD29C, GD30C, GD35C, GD38C, '
  'GD41C, GD46C), y la curva del Tesoro de EEUU del mismo día (etl_ust_actual). canasta = '
  'sum(spread_b * peso_b) / sum(peso_b), con spread_b = (yield_b - tsy(mduration_b)) * 10000, '
  'tsy = curva interpolada linealmente entre los nodos de 2, 5 y 10 años y plana fuera de ese '
  'tramo, y peso_b = monto_emitido_usd (terminal_embi_bonos) x residual/100 x mduration. Una rueda '
  'entra sólo si están los SEIS bonos y la curva: las salteadas NO tienen fila (nunca se promedia '
  'con cinco). Tabla DERIVADA: cada noche se recalcula la serie entera, se hace UPSERT de todas '
  'las ruedas (el valor de un día cambia si se corrige bonds_ytm_historico) y se borran las que '
  'ya no son calculables. Uso: embi_est = embi(D) + factor * (canasta_vivo - canasta(D)), con '
  'factor de la última fila de terminal_embi_modelo y D la última fecha de etl_embi_actual '
  '(serie argentina) que tiene fila acá. La terminal DEBE calcular canasta_vivo con exactamente '
  'el mismo método (mismos seis tickers cable, mismos pesos, misma interpolación); durante la '
  'rueda la curva del Tesoro disponible es la del cierre anterior.';
comment on column terminal_embi_canasta.fecha is 'Fecha de la rueda (fecha de bonds_ytm_historico y de la curva del Tesoro usada)';
comment on column terminal_embi_canasta.serie is 'Serie de etl_embi_actual a la que corresponde la canasta (hoy sólo ''argentina'')';
comment on column terminal_embi_canasta.canasta_pb is
  'Canasta de la rueda en puntos básicos: promedio de los spreads de los seis Globales contra el '
  'Tesoro interpolado a su duration, ponderado por monto emitido x residual x duration';
comment on column terminal_embi_canasta.calculado_at is
  'Momento en que se escribió o cambió por última vez el valor de la fila (una corrida que '
  'recalcula el mismo valor no la toca)';

-- Migración 2026-11-17: la forma vieja de terminal_embi_modelo guardaba el ancla (fecha_ancla,
-- valor_ancla, canasta_ancla, canasta_hoy, fecha_canasta_hoy). Si la tabla tiene esa forma se
-- descarta entera (es DERIVADA: la próxima corrida la vuelve a llenar). Idempotente: con la forma
-- nueva no hace nada.
do $$
begin
  if exists (select 1 from information_schema.columns
             where table_schema = current_schema() and table_name = 'terminal_embi_modelo'
               and column_name = 'fecha_ancla') then
    drop table terminal_embi_modelo;
  end if;
end $$;

create table if not exists terminal_embi_modelo (
  fecha_calculo     date not null,
  serie             text not null,
  factor            double precision not null,
  ventana_ruedas    int not null,
  n_obs             int not null,
  error_tipico_pb   double precision not null,
  fecha_ultimo_par  date not null,
  parametros        jsonb,
  calculado_at      timestamptz not null default now(),
  primary key (fecha_calculo, serie)
);

comment on table terminal_embi_modelo is
  'Calibración diaria del EMBI Argentina estimado (dataset embi_modelo del repo downloader), una '
  'fila por día de corrida y serie. Tabla DERIVADA: rehacer la corrida el mismo día pisa la fila '
  '(UPSERT). Guarda sólo el factor; la canasta por rueda está en terminal_embi_canasta y el EMBI '
  'publicado en etl_embi_actual. El ancla NO se guarda acá porque el BCRD publica a cualquier '
  'hora del día. Uso (lo hace el consumidor): factor de la última fila (order by fecha_calculo '
  'desc limit 1); D = última fecha de etl_embi_actual (serie argentina) con fila en '
  'terminal_embi_canasta; embi_est = embi(D) + factor * (canasta_vivo - canasta(D)), con '
  'canasta_vivo calculada con precios en vivo y el mismo método que terminal_embi_canasta.';
comment on column terminal_embi_modelo.fecha_calculo is 'Fecha local (Argentina) de la corrida que produjo la fila';
comment on column terminal_embi_modelo.serie is 'Serie de etl_embi_actual calibrada (hoy sólo ''argentina'')';
comment on column terminal_embi_modelo.factor is
  'Pendiente de MCO sin constante de las diferencias diarias del EMBI contra las de la canasta: '
  'sum(dx*dy)/sum(dx*dx) sobre las últimas ventana_ruedas diferencias entre fechas consecutivas con '
  'canasta (terminal_embi_canasta) y EMBI publicado. Adimensional (pb de EMBI por pb de canasta)';
comment on column terminal_embi_modelo.ventana_ruedas is 'Cantidad de diferencias pedidas para calibrar (260, ~un año de ruedas)';
comment on column terminal_embi_modelo.n_obs is 'Cantidad de diferencias efectivamente usadas para el factor y el error típico';
comment on column terminal_embi_modelo.error_tipico_pb is
  'RMSE en puntos básicos de (dy - factor*dx) sobre la ventana: error típico, dentro de muestra, '
  'de estimar la variación de un día del EMBI con la canasta';
comment on column terminal_embi_modelo.fecha_ultimo_par is
  'Fecha de la última diferencia de la ventana: último día con canasta y EMBI publicado que '
  'entró en el factor';
comment on column terminal_embi_modelo.parametros is
  'Contexto de la corrida (jsonb): tickers, settlement, método, nodos de la curva, montos '
  'emitidos usados, ruedas con canasta y ruedas salteadas';
comment on column terminal_embi_modelo.calculado_at is
  'Momento de la última escritura de la fila (se renueva cuando una corrida cambia algún valor; '
  'una corrida que recalcula lo mismo no la toca)';
