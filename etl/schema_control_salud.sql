-- Salud de los ETLs: `etl_control_salud`, una fila por dataset, lista para alertar.
--
-- Separada de `schema_control.sql` por el ORDEN de `init-db`: esa tabla de control se aplica
-- antes que los datasets (no depende de ninguno), pero esta vista lee `etl_datos_gob_salud` y
-- `etl_embi_salud`, que las crean `etl/datasets/datos_gob/schema.sql` y `etl/datasets/embi/schema.sql`.
-- `etl/initdb.py` la aplica AL FINAL, después de los schemas de los datasets, y si falta alguna de
-- esas dos vistas aplica antes el schema de su dataset.
--
-- LA vista para la app: los 32 datasets SIEMPRE, hayan corrido o no.
--
--   select * from etl_control_salud where estado <> 'ok';        -- el PROCESO esta roto
--   select * from etl_control_salud where estado_dato <> 'ok';   -- la FUENTE dejo de publicar
--
-- Son dos preguntas distintas y por eso son dos columnas distintas, no un unico veredicto:
--
--   `estado`      mide el PROCESO. Se cae si el cron dejo de disparar o si la corrida fallo.
--                 Accionable por nosotros: hay algo que arreglar en esta maquina o en el codigo.
--   `estado_dato` mide el DATO. Se cae si la fuente no publico nada nuevo en el plazo esperado.
--                 NO es accionable por nosotros: el ETL puede estar corriendo perfecto todos los
--                 dias y devolver `sin_cambios` porque el organismo todavia no publico.
--
-- Meterlos en una sola columna haria que `where estado <> 'ok'` mezcle "se rompio mi codigo,
-- arreglalo ahora" con "el INDEC viene tarde, espera" -- dos urgencias que no se parecen en nada.
-- Ademas romperia a los consumidores actuales de `estado`, que hoy significa exactamente
-- "el proceso esta vivo". Separadas, cada alerta va a quien la puede resolver.
--
-- `horas_max` es el hueco legítimo más largo que puede haber entre dos corridas según la
-- ventana del cron (p.ej. cemento corre los días 1-10: del día 10 al 1 del mes siguiente pasan
-- ~21 días sin correr, y está bien). Pasarse de ahí significa que el cron dejó de disparar.
--
-- `dias_max_dato` es la edad máxima legítima de `ultimo_dato`. Sale de una cuenta, no del ojo:
--
--     dias_max_dato = EDAD DEL LABEL AL PUBLICARSE + un periodo de la serie + margen
--
-- OJO CON EL PRIMER TERMINO: no es el rezago de publicacion de la fuente. Es la edad que tiene
-- `ultimo_dato` el dia en que la fuente publica, y como `date` es el PRIMER dia del periodo, ya
-- trae adentro el periodo entero transcurriendo. Ejemplo con automotriz:
--
--     ADEFA publica junio el 04-jul  ->  rezago REAL de la fuente = 4 dias (junio cierra el 30-jun)
--     pero `ultimo_dato` vale 2026-06-01  ->  edad del label ese dia = 33 dias (29 + 4)
--
-- Los 33 son el numero que va en la cuenta, porque el umbral compara contra `ultimo_dato`, no
-- contra el cierre del periodo. Confundirlos hace leer "acero: 60 d" como "el INDEC tarda dos
-- meses", cuando en realidad tarda ~30 dias desde que cierra el mes.
--
-- El "+ un periodo" es el otro termino que se olvida: `ultimo_dato` no se queda quieto esperando,
-- ENVEJECE hasta que aterriza el dato siguiente. El junio de aves recien es reemplazado por el
-- julio a fines de agosto, y mientras tanto su edad llega a ~91 dias sin que pase nada malo. Un
-- umbral igual a la edad del label daria falsa alarma todos los meses.
--
-- La edad del label al publicarse se midio contra `min(ingested_at)` por fecha en cada tabla,
-- descartando los lotes del backfill inicial (se reconocen porque cientos de fechas comparten el
-- mismo `ingested_at`). Los umbrales son deliberadamente generosos: una alerta que grita al pedo
-- se termina ignorando, y entonces no sirve para nada. Reajustar cuando haya varios meses de
-- observacion incremental real.
create or replace view etl_control_salud as
with esperado(dataset, horas_max, dias_max_dato) as (values
    ('cemento',         530,  80),   -- cron 1-10   -> hueco max ~22 dias
                                     --   dato: edad del label al publicar 32-37 d (jun visto 03-jul, jul visto 07-ago)
    ('automotriz',      530, 105),   -- cron 1-10 desde el 14/08/2026 -> hueco max ~22 dias (del 10
                                     --   al 1 del mes siguiente), igual que cemento
                                     --   dato: edad del label al publicar 33 d (jun visto 04-jul) CON
                                     --   cron diario. Con la ventana 1-10 el umbral tiene que ser
                                     --   MAS grande, no mas chico: si ADEFA publica pasado el dia 10
                                     --   -- que es lo que paso con julio-2026 -- el ETL recien lo ve
                                     --   el 1 del mes siguiente, y `ultimo_dato` puede llegar a ~92 d
                                     --   antes de que lo reemplace el mes que sigue. 105 cubre eso.
                                     --   El respaldo por gacetillas NO ayuda a acortarlo: adelanta el
                                     --   dato solo si el ETL corre, y con esta ventana no corre entre
                                     --   el 11 y el 31.
    ('patentamientos',   80,  75),   -- cron DIARIO (0 13 * * *) desde el 10-dic-2026 (cambio a la
                                     --   DNRPA). Aplicado junto con el cron: con la ventana 1-10
                                     --   vieja, 80 h daria SIN_CORRER del 14 al 31.
                                     --   horas_max 80: igual que los otros diarios (bovinos, cot):
                                     --   tolera ~2 corridas perdidas.
                                     --   dato: `ultimo_dato` = max(date) de la tabla = el ultimo mes
                                     --   de total_mercado, que sale del AGREGADO DNRPA (~2 dias
                                     --   despues del cierre: oct-2026 visto el 02-nov -> label de 32
                                     --   d). 32 + 31 de periodo + margen = 75, como transferencias
                                     --   (misma DNRPA). ESTIMADO sobre una observacion.
                                     --   OJO: el detalle (microdatos, 1 semana a 10 semanas de
                                     --   rezago) termina antes y este control NO lo ve: un microdato
                                     --   parado no pone DATO_VIEJO mientras el agregado avance.
                                     --   (Con el microdato como fuente del total el umbral era 135.)
    ('transferencias',  530,  75),   -- cron 1-10 -> hueco max ~22 dias
                                     --   dato: la DNRPA carga el mes apenas cierra -- agosto-2026
                                     --   ya estaba el 02-sep -> edad del label ~32 d. 32 + 31 de
                                     --   periodo + margen = 75.
                                     --   OJO: umbral ESTIMADO sobre UNA sola observacion, no medido.
                                     --   Reajustar cuando haya varios meses de incremental real,
                                     --   como se hizo con comex y reservas_pasivos.
    ('acero',           130, 105),   -- cron 15-31,1-10 -> hueco max 5 dias (del 10 al 15)
                                     --   dato: edad del label al publicar 60 d (jun visto 31-jul) -> 60+31 = 91 + margen
    ('granos',          450,  95),   -- cron 18-31  -> hueco max ~18 dias
                                     --   dato: edad del label al publicar 50 d (jun visto 21-jul)
    ('aves',            500, 105),   -- cron 20-31  -> hueco max ~20 dias
                                     --   dato: edad del label al publicar 60 d (jun visto 31-jul)
    ('bovinos',          80,  95),   -- cron diario: MAGyP movio la fecha (jun salio el 20-jul y
                                     --   jul el 7-ago), la ventana 20-31 lo perdia. ~72 h por el finde
                                     --   dato: edad del label al publicar 42-49 d, y la fecha se mueve -> margen ancho
    ('leche',           260,  95),   -- cron 20-31,1-10 -> hueco max ~10 dias
                                     --   dato: edad del label al publicar 49 d (jun visto 20-jul)
    ('hidrocarburos',   260, 105),   -- cron 20-31,1-10 -> hueco max ~10 dias (del 10 al 20), igual que leche
                                     --   dato: la Secretaria de Energia publica el capitulo IV a
                                     --   fines del mes siguiente (julio-2026 ya estaba el 26-ago) ->
                                     --   edad del label al publicar ~50-56 d. 56 + 31 de periodo +
                                     --   margen = 105.
                                     --   OJO: umbral ESTIMADO, no medido. Al 2026-08 no hay corridas
                                     --   incrementales todavia; la unica observacion es que el dato de
                                     --   julio estaba disponible el 26-ago. Reajustar cuando haya
                                     --   varios meses de incremental real, como se hizo con comex.
    ('demanda_energia',  80, 105),   -- cron diario -> hueco max viernes 12:00 a lunes 12:00 ~72 h:
                                     --   la VM esta apagada el finde (con 26 h daba SIN_CORRER los lunes)
                                     --   dato: edad del label al publicar 60 d (jun visto 31-jul)
    ('refinacion',       260, 105),   -- cron 20-31,1-10, misma fuente que hidrocarburos y ventas
                                     --   dato: mismo borde (jul-2026 disponible al 26-ago).
                                     --   ESTIMADO, no medido: reajustar con incremental real.
    ('ventas_combustibles', 260, 105),  -- cron 20-31,1-10 -> hueco max ~10 dias, igual que hidrocarburos
                                     --   dato: misma fuente y mismo borde que hidrocarburos (jul-2026
                                     --   disponible al 26-ago) -> edad del label ~50-56 d + 31 de
                                     --   periodo + margen. ESTIMADO, no medido: reajustar con corridas
                                     --   incrementales reales.
    ('escrituras_caba', 580, 105),   -- cron 22-31 -> hueco max ~22 dias (del 31 al 22), igual que icg
                                     --   dato: MEDIDO sobre los 120 informes publicados. Los ultimos 24
                                     --   salen entre el dia 22 y el 26 del mes siguiente, con la edad del
                                     --   label en 51-56 d (mediana 52). 56 + 31 de periodo = 87 + margen.
                                     --   El margen es ancho a proposito: en 2016-2017 la fuente se
                                     --   atrasaba mucho mas (maximo historico 96 d, dic-2016 salio el
                                     --   01-mar-2017). Si vuelve a aflojar el ritmo, 95 daria falsa alarma.
    ('icc',             470,  70),   -- cron 17-31 -> hueco max ~17 dias (del 31 al 17) + finde
                                     --   dato: UTDT publica DENTRO del mes de referencia (ICC un
                                     --   jueves entre el 17 y el 24), no al mes siguiente: el label
                                     --   llega a ~24 d, no a ~50 -> 24+31 = 55 + margen. Sin observacion
                                     --   incremental todavia (el backfill del 12-ago trajo hasta
                                     --   jul); si en oct-2026 no disparo falsos, dejarlo asi.
    ('icg',             580,  70),   -- cron 22-31 -> hueco max ~22 dias (del 31 al 22) + finde
                                     --   dato: idem icc, ICG sale un lunes entre el 22 y el 28.
    ('datos_gob',        80, null),  -- cron diario 15:45 y 17:30: son 22 series de organismos
                                     --   distintos, cada una con su propio calendario. Hueco max
                                     --   viernes a lunes ~72 h.
                                     --   dato: SIN umbral de dataset, a proposito. Se controla POR
                                     --   SERIE en `etl_datos_gob_salud` (umbrales medidos en
                                     --   DIAS_MAX_DATO de datos_gob/config.py) y entra por el CTE
                                     --   `por_serie` de abajo. El max(date) del dataset no sirve:
                                     --   `smvm` trae meses futuros fijados por decreto (hoy hasta
                                     --   2027-04), asi que nunca envejece, y aun sin eso avanza en
                                     --   cuanto publica la serie mas rapida.
    ('comex',           450,  95),   -- cron 18-31 -> hueco max ~18 dias (del 31 al 18), igual que granos
                                     --   dato: INDEC publica el ICA a mediados del mes siguiente (junio-2026
                                     --   salio el 20-jul: la planilla quedo guardada ese dia) -> edad del
                                     --   label al publicar ~50 d. 50 + 31 de periodo + margen = 95.
                                     --   Medido sobre el `Last Saved` de las dos planillas, no sobre
                                     --   ingested_at: al 2026-08 no hay corridas incrementales todavia.
                                     --   Reajustar cuando haya varios meses de observacion real.
    ('irfcl',            80,  80),   -- cron L-V 12:30 -> fin de semana ~72 h, como los diarios
                                     --   dato: `date` = ULTIMO dia del mes. El BCRA publica la
                                     --   planilla IRFCL 4 a 6 semanas despues del cierre (oct-2026
                                     --   ya estaba el 10-dic) -> edad del label al publicar hasta
                                     --   ~42 d, y sigue envejeciendo un mes mas hasta el proximo:
                                     --   42 + 31 = 73 + margen = 80. UMBRAL ESTIMADO, no medido.
    ('bcra_titular',    200, 115),   -- cron SEMANAL (miercoles) -> 168 h + margen, como los de MAGyP.
                                     --   dato: `date` = ULTIMO dia del mes. El BCRA publica estos saldos
                                     --   con ~2 meses de rezago (2026-09-30 ya estaba el 2026-12-10 ->
                                     --   edad del label al publicar ~70 d); envejece un mes mas hasta el
                                     --   proximo: 70 + 31 = 101 + margen = 115. UMBRAL ESTIMADO sobre una
                                     --   sola observacion (2026-12-14), no medido: reajustar.
    ('bcra_depositos',   80,  10),   -- cron L-V -> fin de semana ~72 h, como reservas_pasivos.
                                     --   dato: dia habil real. El 2026-12-14 (lunes) el dep2026.xls
                                     --   llegaba al 2026-12-09 (con feriados 7-8/12 en el medio): rezago
                                     --   normal 2-3 dias habiles, +2 por finde, +2 por feriados = 7 +
                                     --   margen = 10. UMBRAL ESTIMADO (2026-12-14), no medido.
    ('reservas_pasivos', 80,  11),   -- cron L-V 10:00 y 16:30 -> hueco max vie 16:30 a lun 10:00 ~65 h
                                     --   dato: 8 -> 11 el 16/08/2026, junto con el cambio de horario del cron.
                                     --   Medido sobre las 27 fechas de incremental real (descartando los lotes
                                     --   del backfill, que comparten ingested_at): lag de 2 a 6 dias con el
                                     --   horario viejo (19:15, que agarraba la publicacion de ~18:22 el mismo
                                     --   dia). Con 10:00 + 16:30 ninguna pasada ve la publicacion del dia: el
                                     --   dato entra a la mañana siguiente, +1 dia, y +3 si publica un viernes.
                                     --   6 + 3 = 9, + 1 dia habil de periodo + margen = 11. Con 8 disparaba
                                     --   DATO_VIEJO falso. Si se vuelve al horario 19:15/20:30, volver a 8.
    ('compras_granos',   80,  25),   -- cron L-V -> fin de semana ~71 h (ver nota de la ventana abajo)
                                     --   dato: edad del label al publicar 7-11 d medido sobre 3 semanas (el corte 05-ago
                                     --   entro el 12-ago) -> 11 + 7 de periodo + margen
    ('cot',              80,  14),   -- cron diario: son 4 requests a la API de la CFTC, idempotentes
                                     --   dato: la CFTC corta los martes y publica el viernes 15:30 ET,
                                     --   asi que el lag normal del label es de 3 a 5 dias. 14 deja
                                     --   margen para los feriados de EEUU, que corren la publicacion
                                     --   al lunes, y para los cierres de gobierno, que la suspenden
                                     --   por semanas (paso en 2018-2019: el COT estuvo cinco semanas
                                     --   sin publicarse y despues salio todo junto).
                                     --   UMBRAL ESTIMADO, no medido.
    ('estimaciones_agricolas', 200, 210),  -- cron semanal (lunes) -> hueco max 7 dias + margen
                                     --   por si el lunes la VM no corre: 168 h + ~32 h.
                                     --   dato: `ultimo_dato` = fecha del ultimo RELEASE procesado
                                     --   (etl_estimaciones_agricolas_releases), no una fecha de la
                                     --   serie (grano campaña). MAGyP no tiene calendario: releases
                                     --   vistos 2023-10, 2026-03 (CKAN) y 25/08/2026 (portal).
                                     --   UMBRAL ESTIMADO (~7 meses), no medido: reajustar cuando
                                     --   haya varios releases observados.
    ('estimaciones_semanal', 200, 21), -- cron semanal (viernes) -> 168 h + margen, como
                                     --   estimaciones_agricolas. dato: `ultimo_dato` = fecha del
                                     --   ultimo INFORME procesado (..._semanal_informes). MAGyP
                                     --   publica todos los jueves (miercoles si es feriado); 21 dias
                                     --   = dos semanas sin informe + la semana del cron.
                                     --   UMBRAL ESTIMADO, no medido (receso de fin de año sin ver).
    ('estimaciones_mensual', 200, 45), -- corre con el mismo cron de los viernes. dato: fecha del
                                     --   ultimo informe MENSUAL (uno por mes, un jueves de mitad de
                                     --   mes: 17/09/2026, 23/04/2026) -> hueco normal ~35 dias.
                                     --   UMBRAL ESTIMADO, no medido.
    ('bcba_pas',         200, 17),   -- cron semanal (viernes) -> 168 h + margen, como los de MAGyP.
                                     --   dato: `ultimo_dato` = "Datos al" del ultimo release
                                     --   procesado (etl_bcba_pas_releases). La BCBA publica el PAS
                                     --   los jueves con datos al miercoles (23/09/26 visto el
                                     --   24/09): edad normal del dato el viernes ~2 d, hasta ~9 d
                                     --   antes del proximo. 17 = una semana sin PAS + margen.
                                     --   UMBRAL ESTIMADO, no medido (receso de verano sin ver).
    ('fob_granos',      80,   6),   -- cron L-V -> fin de semana ~71 h
                                     --   dato: la fuente publica el precio FOB del dia habil ese mismo dia y el
                                     --   ETL corre a la mañana siguiente -> lag normal 1 dia, 3 si el ultimo dia
                                     --   con datos fue viernes. 3 + margen = 6. UMBRAL ESTIMADO, no medido:
                                     --   reajustar con corridas incrementales reales. Ojo: `ultimo_dato` es el
                                     --   MAX sobre los cuatro granos, asi que no detecta un grano individual
                                     --   congelado -- solo el corte total.
    ('embi',             80, null), -- cron L-V 11:30-17:30 cada 2 h -> fin de semana ~72 h
                                     --   dato: SIN umbral de dataset, igual que datos_gob. Se controla POR
                                     --   SERIE en `etl_embi_salud` (umbral `dias_max_dato` = 8 en el seed de
                                     --   etl_embi_series, la cuenta esta en embi/schema.sql) y entra por el
                                     --   CTE `por_serie`. El max(date) del dataset es ciego a un pais
                                     --   congelado: `global` sigue avanzando. UMBRAL ESTIMADO, no medido.
    ('ust',              80,   7),   -- cron L-V 19:00 y 22:00 (reintento) -> fin de semana ~72 h
                                     --   dato: el Tesoro publica la curva del dia ~18:15 ART -> lag
                                     --   normal 0 dias, 3 un lunes antes de correr, 4 con un feriado
                                     --   de EEUU pegado al finde. 4 + margen = 7. UMBRAL ESTIMADO.
    ('embi_modelo',      80,   7)    -- derivado (calibracion nocturna, terminal_embi_canasta y
                                     --   terminal_embi_modelo), cron L-V 19:15 y 22:15 -> ~72 h. dato:
                                     --   `ultimo_dato` = max(fecha) de terminal_embi_canasta
                                     --   (ultima rueda con los seis Globales y la curva UST), no la
                                     --   fecha de la corrida: envejece si bonds_ytm_historico o
                                     --   etl_ust dejan de actualizarse. Feriado argentino + finde +
                                     --   margen = 7. UMBRAL ESTIMADO, no medido.
)
-- Datasets con control de frescura POR SERIE: datos_gob y embi. Para esos, `estado_dato`
-- NO sale de `ultimo_dato` vs `dias_max_dato` del dataset sino de sus series: DATO_VIEJO si
-- cualquiera no esta en 'ok', y `series_no_ok` dice cuales. El detalle (dias, umbral, estado de
-- cada una) esta en la vista por serie del dataset.
, por_serie(dataset, series_no_ok) as (
    select 'datos_gob'::text,
           array_agg(serie || ':' || estado_dato order by serie)
             filter (where estado_dato <> 'ok')
    from etl_datos_gob_salud
    union all
    select 'embi'::text,
           array_agg(serie || ':' || estado_dato order by serie)
             filter (where estado_dato <> 'ok')
    from etl_embi_salud
)
, salud as (
    select e.dataset,
           u.estado          as estado_ultima_corrida,
           u.fin             as ultima_corrida,
           u.horas_desde,
           e.horas_max,
           u.ultimo_dato,
           u.fallas,
           case when u.dataset is null              then 'NUNCA_CORRIO'
                when u.estado = 'falla'             then 'FALLA'
                when u.horas_desde > e.horas_max    then 'SIN_CORRER'
                else 'ok'
           end as estado,
           -- Columnas nuevas al FINAL a proposito: `create or replace view` en Postgres solo permite
           -- AGREGAR columnas al final. Insertarlas en el medio obligaria a un `drop view` y a recrear
           -- todo lo que dependa de esta vista.
           (current_date - u.ultimo_dato)                     as dias_dato,
           e.dias_max_dato,
           case when u.ultimo_dato is null                    then 'SIN_DATO'
                -- Control por serie: pisa al del dataset (que para estos no tiene umbral).
                when p.dataset is not null
                     then case when p.series_no_ok is null then 'ok' else 'DATO_VIEJO' end
                when (current_date - u.ultimo_dato) > e.dias_max_dato then 'DATO_VIEJO'
                else 'ok'
           end as estado_dato,
           -- NULL salvo en los datasets con control por serie que tienen alguna fuera de 'ok':
           -- '{serie:ESTADO,...}', p.ej. {expo_total:DATO_VIEJO}.
           p.series_no_ok
    from esperado e
    left join etl_control_ultima u using (dataset)
    left join por_serie p using (dataset)
)
select *
from salud
order by (case estado when 'NUNCA_CORRIO' then 0
                      when 'FALLA'        then 1
                      when 'SIN_CORRER'   then 2
                      -- El dato viejo ordena DESPUES de los problemas de proceso: si el cron esta
                      -- caido, el dato viejo es consecuencia, no causa. Primero se arregla lo que
                      -- es nuestro.
                      else case estado_dato when 'SIN_DATO'   then 3
                                            when 'DATO_VIEJO' then 4
                                            else 5 end
          end), dataset;
