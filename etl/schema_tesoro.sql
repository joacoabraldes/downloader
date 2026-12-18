-- Depósitos del Tesoro (administración central) en el BCRA y en el sistema financiero.
--
-- Vistas derivadas, sin tabla propia. Dependen de:
--   - etl_reservas_pasivos_actual (dataset reservas_pasivos): cd_serie 8842 (depósitos del
--     Gobierno en el BCRA en moneda nacional), 8843 (en moneda extranjera) y 269 (total). OJO:
--     8843 está en PESOS aunque etl_reservas_pasivos_series diga USD (verificado: 269 = 8842 +
--     8843). La corrección del catálogo está pendiente de aprobación aparte; acá se usa en pesos.
--   - etl_bcra_titular_actual (dataset bcra_titular): id 210 (depósitos de la administración
--     central en ML) y 230 (en ME, expresados en pesos), saldo a fin de mes.
--   - public."A3500" (tipo de cambio de referencia Com. A 3500; lo carga otro repo).
-- `init-db` aplica este archivo al final y sólo si existen las tres (ver initdb.apply_tesoro).

create or replace view tesoro_depositos_bcra_diaria as
with p as (
  select date,
         max(valor) filter (where cd_serie = '8842') as ars,
         max(valor) filter (where cd_serie = '8843') as me_ars,
         max(valor) filter (where cd_serie = '269')  as total
  from etl_reservas_pasivos_actual
  where cd_serie in ('8842', '8843', '269')
  group by date
)
select p.date,
       p.ars::double precision                       as bcra_ars,
       p.me_ars::double precision                    as bcra_me_ars,
       (p.me_ars / a."A3500")::double precision      as bcra_me_usd,
       p.total::double precision                     as bcra_total_ars,
       (p.total - (p.ars + p.me_ars))::double precision as dif_total_ars,
       a."A3500"::double precision                   as a3500
from p
left join public."A3500" a on a.date = p.date
where p.ars is not null and p.me_ars is not null;

create or replace view tesoro_depositos as
with bcra as (
  -- Último día hábil del mes con 8842, 8843 y A3500 a la vez.
  select distinct on (date_trunc('month', d.date))
         (date_trunc('month', d.date) + interval '1 month - 1 day')::date as mes,
         d.date as fecha_bcra, d.bcra_ars, d.bcra_me_ars, d.a3500
  from tesoro_depositos_bcra_diaria d
  where d.a3500 is not null
  order by date_trunc('month', d.date), d.date desc
),
bancos as (
  select date as mes,
         max(valor) filter (where id_variable = 210)::double precision as bancos_ars,
         max(valor) filter (where id_variable = 230)::double precision as bancos_me_ars
  from etl_bcra_titular_actual
  where id_variable in (210, 230)
  group by date
),
tc as (
  -- Último A3500 del mes: convierte la pata bancos en los meses sin pata BCRA.
  select distinct on (date_trunc('month', date))
         (date_trunc('month', date) + interval '1 month - 1 day')::date as mes,
         date as fecha, "A3500"::double precision as a3500
  from public."A3500"
  where "A3500" is not null
  order by date_trunc('month', date), date desc
),
meses as (select mes from bcra union select mes from bancos),
j as (
  select m.mes, b.fecha_bcra, b.bcra_ars, b.bcra_me_ars,
         k.bancos_ars, k.bancos_me_ars,
         coalesce(b.a3500, t.a3500)     as a3500,
         coalesce(b.fecha_bcra, t.fecha) as fecha_a3500,
         case when b.bcra_ars is not null and b.bcra_me_ars is not null
                   and k.bancos_ars is not null and k.bancos_me_ars is not null
              then b.bcra_ars + b.bcra_me_ars + k.bancos_ars + k.bancos_me_ars
         end as total_ars
  from meses m
  left join bcra b using (mes)
  left join bancos k using (mes)
  left join tc t using (mes)
)
select mes                         as date,
       bcra_ars,
       bcra_me_ars,
       bcra_me_ars / a3500         as bcra_me_usd,
       bancos_ars,
       bancos_me_ars,
       bancos_me_ars / a3500       as bancos_me_usd,
       total_ars,
       total_ars / a3500           as total_usd,
       a3500,
       fecha_bcra,
       fecha_a3500
from j;

comment on view tesoro_depositos_bcra_diaria is 'Depósitos del Gobierno (Tesoro) en el BCRA, DIARIO, desde 2024-01-02 (primer dato de las series 8842/8843 de reservas_pasivos). Pata BCRA de tesoro_depositos. ARS millones, salvo bcra_me_usd (USD millones). La serie 8843 está en PESOS aunque el catálogo de reservas_pasivos diga USD (269 = 8842 + 8843). Una fila por día con 8842 y 8843; a3500 NULL si ese día no hay tipo de cambio de referencia';
comment on column tesoro_depositos_bcra_diaria.date is 'Fecha del dato (día hábil del BCRA)';
comment on column tesoro_depositos_bcra_diaria.bcra_ars is 'Depósitos del Gobierno en el BCRA en moneda nacional (cd_serie 8842), ARS millones';
comment on column tesoro_depositos_bcra_diaria.bcra_me_ars is 'Depósitos del Gobierno en el BCRA en moneda extranjera (cd_serie 8843), ARS millones: la serie viene en pesos aunque su catálogo diga USD';
comment on column tesoro_depositos_bcra_diaria.bcra_me_usd is 'bcra_me_ars / a3500 del mismo día, USD millones; NULL si no hay A3500 ese día';
comment on column tesoro_depositos_bcra_diaria.bcra_total_ars is 'Depósitos del Gobierno en el BCRA, total publicado (cd_serie 269), ARS millones; control: debería ser bcra_ars + bcra_me_ars';
comment on column tesoro_depositos_bcra_diaria.dif_total_ars is 'bcra_total_ars - (bcra_ars + bcra_me_ars), ARS millones: control, ~0 (redondeo) cuando las tres series están';
comment on column tesoro_depositos_bcra_diaria.a3500 is 'Tipo de cambio de referencia Com. A 3500 del mismo día (public."A3500"), ARS por USD';

comment on view tesoro_depositos is 'Depósitos del Tesoro (administración central) a FIN DE MES, en el BCRA y en el sistema financiero, en ARS millones y USD millones. "bancos" = TODO el sistema financiero (bancos públicos y privados): la API del BCRA no separa por tipo de banco. La administración central EXCLUYE a las entidades descentralizadas (ids 211/231 de etl_bcra_titular). Pata BCRA (series 8842/8843 de reservas_pasivos, desde 2024-01) y A3500: el último día hábil del mes en que existen las dos (en el mes en curso, el último disponible). Pata bancos: ids 210 (ML) y 230 (ME expresada en pesos) de etl_bcra_titular, saldo al último día del mes, publicada con ~2 meses de rezago. Una fila por mes con alguna de las dos patas; una pata ausente queda NULL y los totales sólo se calculan con las cuatro patas en pesos presentes: nunca hay un total parcial. Antes de 2024 sólo hay pata bancos; los meses recientes sin bancos publicados tienen pata BCRA y totales NULL';
comment on column tesoro_depositos.date is 'Último día del mes (referencia del saldo a fin de mes)';
comment on column tesoro_depositos.bcra_ars is 'Depósitos del Gobierno en el BCRA en pesos (8842) a fecha_bcra, ARS millones';
comment on column tesoro_depositos.bcra_me_ars is 'Depósitos del Gobierno en el BCRA en moneda extranjera (8843, viene en pesos) a fecha_bcra, ARS millones';
comment on column tesoro_depositos.bcra_me_usd is 'bcra_me_ars / a3500, USD millones';
comment on column tesoro_depositos.bancos_ars is 'Depósitos de la administración central en el sistema financiero en pesos (bcra_titular id 210) al último día del mes, ARS millones. NULL si el BCRA todavía no publicó el mes';
comment on column tesoro_depositos.bancos_me_ars is 'Depósitos de la administración central en el sistema financiero en moneda extranjera (bcra_titular id 230, expresados en pesos por el BCRA), ARS millones';
comment on column tesoro_depositos.bancos_me_usd is 'bancos_me_ars / a3500, USD millones';
comment on column tesoro_depositos.total_ars is 'bcra_ars + bcra_me_ars + bancos_ars + bancos_me_ars, ARS millones. NULL si falta cualquiera de las cuatro patas (nunca un total parcial)';
comment on column tesoro_depositos.total_usd is 'total_ars / a3500, USD millones. NULL si total_ars es NULL';
comment on column tesoro_depositos.a3500 is 'Tipo de cambio de referencia Com. A 3500 (ARS por USD) usado en todas las conversiones del mes: el de fecha_bcra si hay pata BCRA; si no, el último del mes';
comment on column tesoro_depositos.fecha_bcra is 'Día de la pata BCRA: último día hábil del mes con 8842, 8843 y A3500 a la vez. NULL antes de 2024-01';
comment on column tesoro_depositos.fecha_a3500 is 'Fecha del A3500 usado (= fecha_bcra cuando hay pata BCRA)';
