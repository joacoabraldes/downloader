# Pipeline del repo downloader — mapa verificado

Relevado contra el código el 2026-09-18. Si una línea no coincide, manda el código.

## 1. CLI y cron

- `python -m etl <ds> [run|load-history] [flags]` → `etl/__main__.py` importa `etl.datasets.<ds>.run|load_history` y llama `main(argv)`. Los flags pasan tal cual al argparse del módulo.
- También: `init-db [ds...]`, `redesest [ds...] [--clean] [--x13-out DIR]` y `export [ds] [--dir]` (escribe CSV d11).
- `_correr` registra en control SIEMPRE, en un `finally`. `_exit_on_failures` sale con 1 si hay `report.failures()`.
- `scripts/run_etl.sh <ds>` es el wrapper del cron:
  - Usa el `.venv` y loguea en `/home/jmt/data/etls/<ds>.log`.
  - Si falla, manda por stderr la cola de 25 líneas; eso dispara el MAILTO.
- Env: `POSTGRES_*` (orden de prioridad: `DATABASE_URL` → `PG*` → `POSTGRES_*`), `X13PATH` y `WEBSHARE_AR_LIST_URL`.
  - `WEBSHARE_AR_LIST_URL` es la URL (con token secreto) de la lista Webshare `ip:puerto:usuario:contraseña`; se baja perezosamente al primer request y se cachea en `~/.cache/downloader/webshare_ar.txt` (0600), que se usa si la descarga falla. `etl/datasets/cemento/proxies.txt` sólo lista prefijos de host permitidos (filtra la lista; orden aleatorio). `source.ProxyPool` hace failover (tope 5 proxies por request) y deja fijo el primero que responde. UA `downloader-etl/1.0` (con el de requests afcp.info redirige a 0.0.0.0 -> `ClienteRechazado`). Errores siempre por `source.sanitize_error` (tapa credenciales y el token de la lista).
  - No hay `.env`: en el crontab hay un bloque propio de variables.
- `load_history.py` existe solo en 14 datasets. datos_gob, transferencias, comex, icc, icg, refinacion, estimaciones_agricolas, estimaciones_semanal, estimaciones_mensual, bcba_pas y embi hacen el backfill con el mismo `run`.

## 2. Contrato de un dataset (`etl/datasets/<ds>/`)

- `config.py`: `TABLE`, `KEY_COLS` (normalmente `["serie","date"]`), `VALUE_COLS` (`["valor"]`), `ACTUAL_VIEW`.
- `source.py`: fetch y parse libres, según la fuente.
- `run.py` / `load_history.py`: exponen `main(argv)`.
- `schema.sql`:
  - Tabla con `estado`, `fuente`, `parametros jsonb` e `ingested_at default now()`.
  - Unique index parcial `(serie,date) where estado='desestacionalizado'`.
  - Vistas `_actual` y `_desest`.
- Registros fuera de la carpeta: `DATASETS` en `__main__.py`, la lista de carril en `initdb.py` (MONTHLY/DAILY/WEEKLY), la UNION en `schema_unified.sql`/`schema_daily.sql`, la fila `(horas_max, dias_max_dato)` en `etl_control_salud` (`schema_control_salud.sql`) y la documentación.

### Flujo típico de run (cemento)

1. `window.target_months(conn, table=...)` arma la ventana: desde min(último mes en la base, hoy−2) hasta el mes actual, con un tope de 24 meses. `--month` o `--months-back` la pisan.
2. Mes por mes:
   - Si el mes ya es `definitivo` (y no hay `--force`), queda `sin_cambios`.
   - Si no, se intenta `provisorio` y después `definitivo`.
   - Cada serie se escribe con `insert_if_changed(estado=..., fuente=url)`.
3. `rep.summary()`.
4. Si `rep.changed` y no hay `--no-desest`: `seasonal.run_desest(conn, ds, desest_params.build_jobs(ds, keep_dir=x13_out))`.

Flags comunes: `--month YYYY-MM`, `--months-back N`, `--force`, `--no-desest`, `--x13-out DIR`.

## 3. Modelo append-only

- `db.insert_if_changed` (db.py:107) compara contra el último snapshot de `(clave, estado)`, con tolerancia 1e-6.
  - Devuelve `nuevo`, `actualizado`, `sin_cambios` o `saltado` (cuando el valor es None).
  - Las columnas `extra` se escriben pero no se comparan.
  - Hace commit por fila.
- Valores de `estado`:
  - `NULL`: histórico del xlsx.
  - `provisorio`, `definitivo`.
  - Propios de un dataset: `relleno` (escrituras), `oficial` (fob), `publicado` (cot).
  - `desestacionalizado`.
- `_actual`: `distinct on (serie,date)` excluyendo la desest.
  - Precedencia: definitivo > NULL > provisorio, y después `ingested_at desc`.
  - datos_gob no tiene CASE: solo `ingested_at desc`. A propósito: el 'definitivo' de la API es
    una versión VIEJA; el 'provisorio' de la planilla XLS del INDEC es la revisión vigente.
    `run.cargar_xls` fuerza un snapshot nuevo cuando cambia el estado sin cambiar el valor, y el
    respaldo API no reescribe meses cuya fila vigente vino de un cuadro (`del_cuadro`).
- `_desest`: último snapshot con `estado='desestacionalizado'`.
- `bulk_insert` no deduplica. Lo usan comex y reservas_pasivos.
- `embi` (planilla xlsx del BCRD, historia entera en cada corrida): lee el último snapshot de todas
  las claves, compara en memoria con `db._changed` y manda nuevas Y cambiadas por un solo
  `bulk_insert` (una transacción; ya se comparó, `insert_if_changed` repetiría el SELECT). Valor en
  puntos básicos (pp x100, Decimal half-up a 2 decimales). Encabezado esperado faltante/renombrado
  -> `FormatoInesperado`, no carga nada; columna nueva -> no se ingesta, `rep.error`, las conocidas
  sí cargan. `RD-LATINO` (derivada) se ignora. Descarga con `?v=<epoch>` (cache-buster del CDN).
- `estimaciones_agricolas` (sin `date`, base entera por release): lee una vez el último snapshot de
  todas las claves, compara en memoria con `db._changed`, claves nuevas por `bulk_insert` y cambiadas
  por `insert_if_changed`. Su `ultimo_dato` sale de `config.ULTIMO_DATO_SQL` (control.py lo respeta).
- `estimaciones_semanal` / `estimaciones_mensual` (PDFs de MAGyP): mismo esquema de carga, en
  `etl/core/magyp_informes.py` (índice mensual, pausa 5 s, `--max-requests`, `--cache`, registro
  `<tabla>_informes` por URL). `date_informe` es columna de contexto, no clave; `_actual` ordena por
  `date_informe desc, ingested_at desc`.
- `bcba_pas` (BCBA, Power BI publish-to-web vía `etl/core/powerbi.py`; `http.fetch(json_body=)`
  para el POST): mismo esquema de carga, long `(cultivo, campania, zona_id, variable)`,
  `fecha_datos` de contexto, registro `etl_bcba_pas_releases` por LastRefreshTime. Validación
  estricta (dimensiones por id contra config) -> `rep.error` sin cargar nada.
- `estimaciones_actual` (`etl/schema_estimaciones.sql`): vista unificada long de las 4 fuentes de
  estimaciones. `init-db` la dropea ANTES de aplicar schemas y la recrea al final con un bloque
  `do` que une sólo las `_actual` que existen. Mapeo de cultivos/variables/unidades en ese SQL.

## 4. Deflación (serie real)

Hoy hay DOS lugares. Los dos son SQL, no Python.

### datos_gob → vista `etl_datos_gob_real` (datos_gob/schema.sql ~187-231)

- Fórmula: `real = valor * indice_base / indice(t)`.
- `mes_base` = el último mes de CADA serie con nominal y deflactor a la vez. Es base móvil y por serie; con un mes nuevo, la serie real se reescala entera.
- El deflactor lo elige la columna `etl_datos_gob_series.deflactor`, que sale de `SERIES_META` en config.py.
- Hay 12 series deflactadas:

  | deflactor | series |
  |---|---|
  | `ipc_largo` | ventas_supermercados, ventas_centros_compras, ripte, smvm, 5× indice_salarios_* |
  | `uscpi_mensual` (CPI-U NSA) | expo_total, impo_total, saldo_total |

- No se deflactan: `isac`, `ipi_manufacturero`, `ipc_nacional`.
- `saldo_total` se deflacta pero NO pasa por X-13 (puede ser negativo); su desest se deriva como
  `expo_desest - impo_desest` (ajuste indirecto). Con el mismo índice y el mismo `mes_base`,
  `saldo_real = expo_real - impo_real` exacto.
- `REAL_DESDE={"smvm":"1992-01-01"}`: antes de esa fecha no hay real, por las reformas monetarias.
- `origen` = publicado / proyectado / interpolado. Los meses proyectados se revisan.
- `etl_datos_gob_completo` junta nominal, real y desest en una fila.

### fob_granos → PRP (vistas y matviews)

- `ipc_base_1993` = `ipc_largo` dividido por el promedio de 1993.
- `fob_real = fob_usd * tc / ipc_1993` y `prp = fob_real * (1 - dex)`.
- `granos_prp` y `granos_prp_combinado` son materializadas. Se hace REFRESH CONCURRENTLY en cada run (`--no-refresh` lo saltea).
- No pasa por X-13.

### Deliberadamente SIN deflactar

- `escrituras_caba` (`monto`, `monto_medio`): se deja al consumidor.
- `comex`: son índices; el precio ya está separado de la cantidad.

### Patrón para deflactar algo nuevo

1. Vista `<tabla>_real` que haga JOIN con `public.deflactores` y use base móvil por serie.
2. Si la serie empieza antes de 1992, poner `real_desde` en el corte de moneda.
3. Si se desestacionaliza, poner `view = "<tabla>_real"` en el toml.
4. Si el deflactor cambia sin que haya dato nuevo, NO condicionar la desest a `rep.changed`. datos_gob la corre siempre.

## 5. X-13 (Census x13as)

- Cuadro: `etl/series_desest.toml`, leído por `desest_params.build_jobs(ds)`.
  - Obligatorias: `table`, `desest`, `mode` (add/mult/auto), `td` (td1coef/td/none), `seasonalma`.
  - Opcionales: `easter` (default 0; solo transferencias usa 1), `start`, `view` (default `<table>_actual`), `[ds.overrides.<serie>]`.
- `seasonal.deseasonalize` (seasonal.py:179):
  1. Si falta `X13PATH` o el binario: `skipped`, sin error.
  2. Lee `select date, valor from <view> where serie=%s` y recorta a `start`.
  3. Saltea si hay menos de 36 meses o la serie tiene huecos.
  4. Si hay algún valor ≤ 0 con mult/auto, fuerza `add` (queda en `parametros.modo_motivo`).
  5. Arma el `.spc`: transform, regression td[/easter], `automdl{}`, `outlier{}`, `x11{ seasonalma save=(d10 d11 d12 d13) }`.
  6. Corre con timeout de 200 s y lee la tabla d11 y el modelo ARIMA del `serie.html`.
  7. Hace UPSERT `ON CONFLICT (serie,date) WHERE estado='desestacionalizado'` con `fuente='census x13'` y `parametros` jsonb.
- Ajuste indirecto: `gasoil_mas_nafta` es la suma de las desest de gasoil y nafta, en la vista de ventas_combustibles.
- Desest oficial (datos_gob): `DESEST_OFICIAL` para isac e ipi escribe el mismo carril.
  - Ahí `fuente` es la URL y `parametros.origen` es `"indec"`.
  - `run.py` aborta si una serie está también en el toml.
- Qué pasa por X-13:
  - Sí: granos (total/soja/girasol/mani, desde 2003), automotriz, cemento, patentamientos (desde 2022-12 con SIOMAA; 2018-01 con DNRPA tras la recarga pendiente), transferencias, acero, aves, leche, bovinos, demanda_energia, hidrocarburos (2 totales), ventas_combustibles (gasoil/nafta/glp/asfaltos), escrituras_caba (compraventa), datos_gob (4, sobre la real), comex (6 de cantidad).
  - No: refinacion, icc, icg, reservas_pasivos, fob_granos, embi, compras_granos, cot.
- `redesest`:
  - Recalcula desde la base sin bajar nada de la web. Por default hace UPSERT.
  - `--clean` borra el carril antes de regenerar. Aborta sin borrar si no está X-13.
  - **Trampa:** `redesest datos_gob --clean` también borra la desest oficial de isac/ipi, y no la regenera. Vuelve con el próximo `python -m etl datos_gob`.
- Para calibrar: `scripts/calibrar_<ds>.py` barre mode×td×seasonalma(×easter) contra la columna `desest` del xlsx de referencia. Los parámetros calibrados y su error están documentados en README.md, sección *Desestacionalización*.

## 6. Control

- `etl_control_ejecucion` guarda una fila por corrida: estado ok/falla, `fallas[]`, contadores y `ultimo_dato`.
- `etl_control_salud` compara cada dataset contra sus `horas_max` y `dias_max_dato`.
  - Vive en `etl/schema_control_salud.sql`, NO en `schema_control.sql` (tabla + `etl_control_ultima`): lee `etl_datos_gob_salud`, así que `initdb.py` la aplica AL FINAL, después de los datasets, y la saltea con aviso si esa vista no existe (base nueva sin datos_gob).
  - `estado`: NUNCA_CORRIO / FALLA / SIN_CORRER / ok.
  - `estado_dato`: SIN_DATO / DATO_VIEJO / ok. Columna final `series_no_ok` (text[] `serie:ESTADO`).
- El control del dato es por DATASET, salvo datos_gob y embi, que van POR SERIE (CTE `por_serie`):
  - embi: umbral `dias_max_dato` (8) en el SEED de `etl_embi_series` (schema.sql, sin sincronizar desde config); vista `etl_embi_salud`; `initdb.apply_control_salud` aplica el schema de embi si falta la vista.
  - `DIAS_MAX_DATO` en `datos_gob/config.py` (umbral por serie, medido y comentado) → `sincronizar_dimension` lo copia a `etl_datos_gob_series.dias_max_dato` en cada corrida.
  - Vista `etl_datos_gob_salud` (datos_gob/schema.sql): serie, ultimo_dato, dias, dias_max_dato, estado_dato (ok / DATO_VIEJO / SIN_DATO / SIN_UMBRAL). Las fechas futuras de `smvm` son legítimas: `dias` negativo.
  - En `etl_control_salud`, datos_gob tiene `dias_max_dato` NULL y `estado_dato = DATO_VIEJO` si cualquier serie no está en ok.
  - Serie nueva en SERIES_META sin umbral en DIAS_MAX_DATO: `run.py` aborta.

## 7. Trampas conocidas

- `schema_unified.sql:123,127` tiene comentarios viejos: escrituras_caba y ventas_combustibles SÍ se desestacionalizan.
- El comentario de `[granos]` en el toml habla de un timeout de 120 s; en el código es 200 s.
- `apis.datos.gob.ar` puede ir meses atrás del INDEC, y con una versión vieja del dato: pegarle a la API antes de dar un ETL por roto. Por eso en datos_gob los cuadros del INDEC de URL fija son primarios (`SERIES_CSV`: índice de salarios; `SERIES_XLS`: `balanmensual.xls` para expo/impo/saldo) y la API es respaldo. Desde el 2026-12-10
  ninguna serie tiene la API de primaria: `smvm` sale de la página del Consejo del Salario
  (`SERIES_HTML`, `source_html.py`) y la API además la complementa sólo con meses posteriores al
  último de la página (`complemento_api`, `run._complemento_api`; API caída = aviso, no falla).
- Una URL inexistente de INDEC devuelve HTML con 200: validar encabezado y cantidad de filas.
  `sh_isac.xls`, `sh_ipi_manufacturero.xls`, `sh_super.xls` y `sh_shopping.xls` son ese HTML (38.065 B).
  Los reales (desde 2026-12-10, primarios de isac/ipi/ventas en `SERIES_XLS`) llevan año o mes en
  el nombre: `archivo` (regex) + `url` = vista parcial del tema (`/Nivel4/Tema/3/3/42`; la de
  `/indec/web/Nivel4-Tema-...` es la cáscara SPA sin links). Hrefs se resuelven contra la raíz.
- Sin CI. Hay tests unitarios offline (`tests/`, stdlib `unittest`, sin red ni base; patentamientos y `etl.__main__._correr`). Correrlos SIN las variables de la base: `env -u POSTGRES_HOST -u POSTGRES_PORT -u POSTGRES_USER -u POSTGRES_PASSWORD -u POSTGRES_DB -u PGHOST -u PGPASSWORD -u DATABASE_URL .venv/bin/python -m unittest discover -s tests -t .`. El `.venv` no trae pytest. El resto se verifica contra la base y contra las planillas de referencia.
- `python -m etl <ds> ...` con `POSTGRES_*` en el entorno ESCRIBE en la base (`_correr` registra en `etl_control_ejecucion`). Desde nov-2026 un `SystemExit` con código 0/None (`--help`) ya no registra nada; antes dejaba una fila `falla`. Igual: para mirar el uso o probar, no correr `python -m etl` contra producción.
- patentamientos (microdatos DNRPA, ver README *La fuente de patentamientos*):
  - El mapeo es dato: `mapping.toml` (versión, trámites, overrides, umbral de desconocidos) + `mapping_types.csv` (segmento por par `(tipo_codigo, tipo_descripcion)`; los códigos solos no son únicos). Cualquier cambio sube `version`, que va a `parametros.mapeo_version`.
  - Un tipo o trámite desconocido por encima de `max(10, 0,05%)` filas en un mes: ese mes no se carga y la corrida falla. Las filas tienen que dar con el agregado de la DNRPA dentro del 0,5%; `config.AGG_EXCEPCIONES` guarda 4 meses medidos de 2018 y 2021 con tope propio.
  - La DNRPA rehace ZIPs ya publicados: `run` relee siempre el año corriente y el anterior. El microdato sale ~1 semana después del cierre del mes (llegó a tardar 5-10 semanas), y el agregado sale antes.
  - Cambio de fuente PENDIENTE: la base tiene SIOMAA hasta que la DNRPA publique oct-2026 (~2026-11-07). Orden obligatorio: 1) `python -m etl patentamientos load-history` (si queda vigente algo no DNRPA o hay huecos, falla ANTES de X-13); 2) `python -m etl.datasets.patentamientos.purge_siomaa` y luego `--yes` (se niega si la cobertura DNRPA 2018-01..último mes no es completa: no corre antes de 1; lock exclusivo con `lock_timeout` 30 s + backup CSV a `~/data/etls/backups/` + borrado en una transacción; imprime el comando de restore, que toma la conexión de `DATABASE_URL`/`PG*`/`POSTGRES_*` y usa `ON_ERROR_STOP`); 3) `python -m etl redesest patentamientos` sólo si el purge lo pide (queda desest con `parametros.desde` distinto de 2018-01-01). Después: cron diario `0 13 * * *` e `init-db` para los umbrales nuevos de `etl_control_salud`.
  - Todo va `definitivo`, con `fuente='dnrpa inscripciones iniciales'`; en `_actual` tapa a SIOMAA (NULL y definitivo más viejos). `run` no carga nada mientras falten meses DNRPA 2018-01..último en alguna serie, quede vigente en `_actual` algo de otra fuente (en cualquier fecha) o haya desest con `parametros.desde` distinto de 2018-01-01. Un X-13 salteado por huecos es falla en este dataset (`run.run_desest`).
