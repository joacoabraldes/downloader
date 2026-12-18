# ETLs mensuales → Postgres (granos · cemento · automotriz · patentamientos · transferencias · acero · aves · leche · bovinos · demanda_energia · hidrocarburos · ventas_combustibles · refinacion · escrituras_caba · icc · icg · datos_gob · comex)

Monorepo de ETLs de series mensuales argentinas. Un **núcleo compartido** + un paquete por
serie, todo detrás de un solo CLI (`python -m etl ...`). Modelo de datos **append-only**
(cada corrida guarda un snapshot, nunca pisa) con deduplicación, y **desestacionalización
Census X-13** reutilizable. La base es un **Postgres** (en el servidor: `10.0.16.3/data`).

## Series

| Comando | Tabla | Fuente histórica | Fuente mensual (incremental) |
|---|---|---|---|
| `granos` | `etl_molienda_granos` | Excel MAGyP | HTML MAGyP (provisorios) |
| `cemento` | `etl_cemento_despacho` | `cemento.xlsx` | HTML AFCP (provisorio/definitivo) |
| `automotriz` | `etl_automotriz` | `ind_automotriz.xlsx` | **PDF ADEFA** (pdfplumber) |
| `patentamientos` | `etl_patentamientos` | DNRPA 2018→ (`load-history`) | **CSV agregado DNRPA** (`total_mercado`) + **ZIP/CSV de microdatos DNRPA** (detalle) (datos.jus.gob.ar, API CKAN) |
| `transferencias` | `etl_transferencias` | — (el mismo cuadro trae 1995→) | **HTML DNRPA** (cuadro anual por provincia) |
| `acero` | `etl_acero` | `Acero.xlsx` (1993→) | **PDF CAA** (scrape + pdfplumber) |
| `aves` | `etl_aves` | `Aves.xlsx` (1981→) | **xlsx MAGyP** (scrape) + **PDF** de faena (fallback) |
| `leche` | `etl_leche` | `leche.xlsx` (2015→) | **xlsx MAGyP** (URL fija) |
| `bovinos` | `etl_bovinos` | `Bovinos.xlsx` (1998→) + planilla MAGyP (1990-1997) | **.xls MAGyP** (link dentro de un PDF) |
| `demanda_energia` | `etl_demanda_energia` | `energia.xlsx` (2005→) | **xlsx CAMMESA** (URL fija) |
| `hidrocarburos` | `etl_hidrocarburos` | `petroleo.xlsx` + `Gas.xlsx` (1996→; la vista lo usa hasta 2008-12) | **CKAN** datos.energia.gob.ar (CSV por recurso, 2009→; URL vía `package_show`) |
| `ventas_combustibles` | `etl_ventas_combustibles` | — (la fuente trae 2010→) | **API Superset** Sec. Energía (POST por producto); respaldo: zip de argentina.gob.ar (pivot cache, 2020→) |
| `refinacion` | `etl_refinacion` | — (la fuente trae 2010→) | **API Superset** Sec. Energía (POST por concepto); respaldo: zip de argentina.gob.ar (pivot cache, 2020→) |
| `escrituras_caba` | `etl_escrituras_caba` | — (los informes traen 2016-02→) | **API REST de WordPress** del Colegio de Escribanos |
| `icc` | `etl_icc` | — (la planilla trae 1998→) | **.xls UTDT** (link resuelto por scrape) |
| `icg` | `etl_icg` | — (la planilla y el .dta traen 2001→) | **.xls UTDT** (`icg`) + **microdatos .dta** (aperturas); links resueltos por scrape |
| `datos_gob` | `etl_datos_gob` | — (la API trae 1965→) | **API oficial** `apis.datos.gob.ar/series` + **API REST INDEC** (`ipc_nacional` y 7 `ipim_*`, token) + **.csv/.xls INDEC** y **PDF Trabajo** (URLs fijas) |
| `comex` | `etl_comex` | — (las planillas traen 2004→) | **2 .xls INDEC** (URLs fijas, `xlrd`) |
| `irfcl` | `etl_irfcl` + dimensión `etl_irfcl_series` | FMI IRFCL 2006-07→2007-11 (`--all`) | **PDF BCRA** planilla IRFCL `tempMMAA.pdf` (2007-12→, pdfplumber); respaldo: **API IRFCL del FMI** (SDMX) |
| `bcra_titular` | `etl_bcra_titular` + catálogo `etl_bcra_titular_series` | — (la API trae 1989-12→; primera corrida o `--all`) | **API Estadísticas Monetarias v4.0 del BCRA** (`idVariable` 199..318: préstamos y depósitos del sector público por titular; valores en ARS **millones** aunque la API diga "miles", ME también en pesos) |

Las tablas están en formato **long** (una fila por `serie, date, estado`). Series por
dataset:
- **granos**: `total` (molienda total) + los 7 granos `soja`, `girasol`, `lino`, `mani`,
  `algodon`, `cartamo`, `canola`.
- **cemento**: `despacho_nacional` + `exportacion`, `consumo_despacho_nacional`,
  `importaciones_propias` (estas 3 solo se llenan en los `definitivo`).
- **automotriz**: `produccion`, `ventas` (mayoristas), `expo`. Es **producción de fábrica**
  (ADEFA), no registraciones.
- **patentamientos**: inscripciones iniciales 0km del mercado 4W (DNRPA, ver *La fuente de
  patentamientos*). `total_mercado` es el **agregado** de la DNRPA (total país); el detalle se
  cuenta de los **microdatos**: una serie por segmento, `autos`, `comercial_liviano`,
  `comercial_pesado`, `otros_pesados`, y los subtotales `autos_cl` (autos + C.L.) y
  `autos_cl_cp` (autos + C.L. + C.P.). Mensual desde 2018-01. El detalle puede terminar
  antes que el total (el microdato sale después que el agregado).
- **transferencias**: `autos` — trámites de transferencia de automotores (DNRPA), total país,
  mensual desde 1995-01. Es el mercado de **usados**: cambio de titular de un vehículo que ya
  estaba en el parque, así que no se solapa ni con `automotriz` (fábrica) ni con
  `patentamientos` (0km) y los tres se pueden mirar juntos. El cuadro de la fuente trae la
  apertura por provincia y **no se persiste**: son 24 series más que nadie pidió. La fuente
  ofrece además Motos y Maquinarias con el mismo cuadro; sumarlas es una entrada en
  `config.SERIES_TIPO` (ver el dataset).
- **acero**: producción de `acero_crudo` (Cámara Argentina del Acero), en miles de toneladas.
  El PDF mensual trae 8 series (arrabio, esponja, laminados, etc.); hoy se ingesta solo acero
  crudo, que es la única con histórico (1993→) y referencia de calibración.
- **aves**: `faena` avícola (MAGyP, datos SENASA), en miles de cabezas. Histórico 1981→. La
  fuente de indicadores trae además producción/comercio/consumo, que podrían sumarse.
  El xlsx de indicadores se actualiza **más tarde** que el PDF `Faena Avícola <año>.pdf` de la
  misma página, así que los meses que el xlsx todavía no tiene se completan desde el PDF con
  estado `provisorio` (viene redondeado a la unidad: 67.120 vs 67119.556 del xlsx). Cuando el
  xlsx publica el mes entra como `definitivo` y la vista `_actual` lo prioriza sola. El PDF
  nunca pisa un mes que el xlsx ya tenga, ni rellena huecos viejos. Se desactiva con
  `--no-pdf-fallback`.
- **leche**: `produccion` nacional de leche (MAGyP, Dir. Nacional de Lechería), en litros por
  mes. Histórico 2015→.
- **bovinos**: `produccion` de carne bovina (MAGyP, base SENASA), en miles de toneladas res
  con hueso. Histórico 1998→. El xls fuente trae además faena (cabezas), % hembras y peso.
- **demanda_energia**: demanda eléctrica del MEM (CAMMESA), en **GWh**. La serie principal
  `no_residencial` = `no_res_estacionalizada` (Demanda No Residencial) + `no_estacionalizada`
  (grandes usuarios GUDI/GUME/GUMA/MATE). Histórico 2005→ (de `energia.xlsx`); CAMMESA cubre
  2023→. Se guardan además todas las filas del cuadro como series: `estacionalizada`,
  `residencial`, `gudi`, `gume`, `guma`, `mate_distribuidor`, `local`. La fuente está en MWh;
  se convierte a GWh (÷1000). Se parsea **por etiqueta**, no por fila (CAMMESA agrega filas).
- **hidrocarburos**: producción de petróleo y de gas (Secretaría de Energía). Dos totales,
  `petroleo` en **miles de m3** y `gas` en **millones de m3** (ojo: no comparten unidad), más
  el desagregado por tipo de recurso `<serie>_convencional` / `_shale` / `_tight`. Los totales
  tienen histórico 1996-2008 (Excel) y del CKAN de la Secretaría desde 2009-01, que es donde
  empalman; el desagregado arranca en 2009. Sólo se desestacionalizan los dos totales. La
  fuente publica el total, `shale` y `tight`; `convencional` = total − shale − tight.
- **ventas_combustibles**: ventas al mercado interno de derivados del petróleo (Secretaría de
  Energía), mensual desde 2010-01. Contracara de `hidrocarburos`: aquél mide producción, éste
  comercialización. **51 productos** en formato star-schema (hechos + dimensión
  `etl_ventas_combustibles_series` con unidad/tipo/familia). **Tres unidades que no se suman**
  (m3 / Ton / miles de m3) y **15 de los 51 productos son crudo por cuenca**, no refinados: van
  marcados `tipo='crudo'` y fuera de todos los totales. Los agregados (`gasoil_mas_nafta`,
  `gasoil`, `nafta`, …) se **derivan**, no se guardan como filas, pero aparecen en
  `etl_ventas_combustibles_actual` junto al grano —marcados `tipo='agregado'`— para que el
  dataset tenga la misma forma que los demás: `_actual` con agregados y componentes, y el join
  contra `_desest` funcionando. Atajos: `_totales` (sólo agregados) y `_productos` (sólo grano).
  Se desestacionalizan `gasoil`, `nafta`, `glp` y —único producto suelto— `asfaltos`;
  `gasoil_mas_nafta` sale de **sumar las dos primeras ya ajustadas** (ajuste indirecto, ver
  el cuadro).
- **refinacion**: **insumos** que entran a las refinerías (Secretaría de Energía), mensual desde
  2010-01, en m3. Ojo con el nombre de la fuente: su dashboard se llama "Productos procesados" y
  son entradas, no productos terminados. 36 conceptos en star-schema; `crudo_procesado` (los 15 de
  crudo) es la serie que se sigue y **no** es `total_procesado`: el crudo pasó de 85,5% de lo
  procesado en 2010 a 78,9% en 2026, por los biocombustibles. La `familia` del crudo es la cuenca
  de origen. **No se desestacionaliza**, y se decidió midiéndolo (ver el cuadro).
- **escrituras_caba**: escrituras de compraventa de inmuebles oficializadas por escribanos de
  CABA sobre inmuebles de esa demarcación (Colegio de Escribanos de la Ciudad de Buenos Aires).
  Histórico 2016-02→. 5 series del mismo informe,
  **con unidades distintas**: `compraventa` (cantidad de actos, la única con cobertura completa),
  `hipotecas` (cantidad de actos con hipoteca, **subconjunto** de `compraventa`), `monto` y
  `monto_medio` (**pesos** corrientes, nominales) y `monto_medio_usd` (**dólares**). Se cumple
  `monto / compraventa = monto_medio` con 0,0009% de error mediano: sirve de control cruzado.
- **icc**: Índice de Confianza del Consumidor (UTDT), escala 0-100. 7 series: `nacional`, sus
  3 aperturas geográficas (`capital`, `gba`, `interior`) y sus 3 subíndices
  (`situacion_personal`, `situacion_macro`, `bienes_durables`). `capital` arranca en 1998-07 y
  las otras 6 en 2001-03, cuando el índice pasó a relevarse a nivel nacional. Sin huecos.
  La planilla repite la columna "ICC Nacional" en sus dos hojas y **no coinciden** en 24 meses
  viejos (casi todo redondeo, pero 2009-06 difiere en 0,2): `nacional` se toma siempre de la
  hoja de regiones.
- **icg**: Índice de Confianza en el Gobierno (UTDT), escala 0-5, continuo desde 2001-11. La
  serie principal (`icg`) sale de la planilla, que está **traspuesta** (meses en columnas) y
  partida en dos hojas (2001-2022 y 2023→) que empalman sin solaparse. Las 16 **aperturas** se
  calculan desde los **microdatos .dta** de la misma página (~22 MB, ~1000 casos por mes), como
  media ponderada (`ponderacion_UTDT`) por `ola`: los 5 componentes (`icg_eval_gob`,
  `icg_benef_gob`, `icg_adm_gp`, `icg_cor_gob`, `icg_resol_prob`) y el ICG por zona
  (`icg_zona_{caba,bsas,interior}`), sexo (`icg_sexo_{femenino,masculino}`), edad
  (`icg_edad_{18_29,30_49,50_mas}`) y nivel educativo
  (`icg_edu_{primario,secundario,terciario_univ}`). Cada corrida controla que el ICG recalculado
  desde los microdatos coincida con la planilla: da igual en 289 de 299 meses (±0,005); los 10
  restantes son diferencias históricas de la fuente y sólo se informan. Una falla del .dta no
  frena la carga de `icg`.
- **datos_gob**: 22 series de organismos públicos, por **seis fuentes con prioridad explícita**.
  Desde el 2026-12-10 las 22 salen de **cuadros del organismo**, y la **API oficial de Series de
  Tiempo del Estado** (`apis.datos.gob.ar/series`, caída desde el 2026-12-05) no es primaria de
  ninguna. Para 15 de ellas la API es el **respaldo** (entra sólo si el cuadro no estuvo, y no
  pisa lo que el cuadro ya escribió); las 7 del IPIM no tienen respaldo:
  - las 5 aperturas del **índice de salarios** (`total`, `registrado`, `priv_registrado`,
    `publico`, `priv_no_registrado`), de un **CSV**
    (`indec.gob.ar/ftp/cuadros/sociedad/indice_salarios.csv`): la API va ~2 meses atrás, con
    611 meses idénticos en el solapamiento;
  - `ipc_nacional`, de la **API REST del INDEC** (`api.indec.gob.ar/v1/ipc_nacional`, nivel
    general, región Nacional, tipo `Indice`; necesita `INDEC_API_TOKEN` en el entorno del
    crontab, y sin él se saltea sin falla) y, detrás, del **CSV largo del IPC**
    (`indec.gob.ar/ftp/cuadros/economia/serie_ipc_divisiones.csv`, base dic-2016): la API de
    datos.gob.ar quedó en 2026-08 con septiembre ya publicado;
  - `ripte`, del **PDF de la Secretaría de Trabajo** con la serie completa desde 1994-07, que se
    descubre en cada corrida desde `argentina.gob.ar/trabajo/seguridadsocial/ripte`: la API vació
    la serie en oct-2026;
  - `smvm`, de la **página del Consejo del Salario** (`argentina.gob.ar/trabajo/consejodelsalario`,
    HTML): titular y tabla de la resolución vigente (hoy la Res. 4/2026, sep..dic-2026, iguales al
    peso a lo guardado). La página no muestra todo el cronograma (la resolución fija hasta
    abr-2027), así que la API además **complementa** los meses posteriores al último de la página,
    sin tocar los de la página; con la API caída eso es un aviso, no una falla. La historia
    (1965..) ya está en la base: la página no la trae;
  - **IPIM** (precios mayoristas, SIPM), 7 aperturas —`ipim_nivel_general`, `ipim_nacionales`,
    `ipim_importados`, `ipim_primarios`, `ipim_manuf_energia`, `ipim_manufacturados` y
    `ipim_energia_electrica`—, **sólo** de la **API REST del INDEC**
    (`api.indec.gob.ar/v1/sipm_precios_mayoristas`, `indicador=IPIM`, tipo `Indice`, una consulta
    por `codigo_apertura`), base dic-2015=100 desde 2015-12. **Sin respaldo**: apis.datos.gob.ar
    no las tiene, así que sin `INDEC_API_TOKEN` o con la API caída la corrida marca falla. La API
    sólo trae la base dic-2015; la serie larga base 1993=100 no está. Sin desest ni versión real
    (son índices de precios);
  - **comercio exterior en USD** —`expo_total`, `impo_total` y `saldo_total` (la columna Saldo
    del cuadro, no una resta nuestra)—, de la **planilla XLS** del ICA
    (`indec.gob.ar/ftp/cuadros/economia/balanmensual.xls`), desde 1990-01: trae el mes el mismo
    día del ICA, cuando la API va ~4 semanas atrás y arrastra una versión vieja de 2016, 2017,
    2022 y 2023. Los meses que la planilla marca provisorios (`*`) o estimados (`e`) entran con
    `estado='provisorio'`;
  - `isac` (construcción), `ipi_manufacturero`, `ventas_supermercados` y
    `ventas_centros_compras`, de **planillas del INDEC** desde el 2026-12-10, cuando
    apis.datos.gob.ar llevaba 5 días caída (Cloudflare 522): Cuadro 1 de `sh_isac_<año>.xls` y de
    `sh_ipi_manufacturero_<año>.xls` (serie original y, de la misma planilla, la desest oficial),
    Cuadro 3 de `serie_supermercados.xlsx` y CuadroWEB_3 de `sh_compras_<mes>_<aa>.xls` (ventas a
    precios corrientes, reescaladas de millones a la unidad que publicaba la API). Tres de los
    cuatro archivos llevan año o mes en el nombre: se descubren en cada corrida desde la página
    del tema en indec.gob.ar. El IPI marca 2023-2026 con `*`: entran `estado='provisorio'`.

  El resto entra con `estado='definitivo'`; la columna `fuente` dice por cuál entró cada fila. Es el único dataset **star-schema mensual**: sus series no comparten unidad
  (conviven índices, dólares y pesos), así que el nombre y la unidad viven en
  `etl_datos_gob_series`.
  Las 12 series en valores corrientes tienen además **valor real** en `etl_datos_gob_real`, a
  precios del último dato de cada serie (base móvil y por serie; el mes viaja en `mes_base`).
  Son **dos deflactores**, ambos de `public.deflactores` y elegidos por la columna `deflactor`:
  `ipc_largo` para las 9 en pesos (desde 1990-01) y `uscpi_mensual` —CPI-U del BLS, NSA— para
  `expo_total` / `impo_total` / `saldo_total`, porque estar en dólares no exime de deflactar.
  Las 2 de ventas y expo/impo se **desestacionalizan sobre esa serie real** (el saldo no: puede
  ser negativo, y su desest se deriva como expo − impo); `isac` e
  `ipi_manufacturero` traen la **desestacionalizada oficial de INDEC** —de su planilla, y la API de
  respaldo; no les corremos X-13 encima— y las columnas `desest_fuente` / `desest_parametros` dicen cuál de los dos orígenes es.
  `etl_datos_gob_completo` devuelve los tres valores —nominal, real y desestacionalizado— en una
  sola fila.
- **comex**: 18 **números índice** de comercio exterior del INDEC (ICA), **base 2004=100**, desde
  2004-01. Son `valor`, `precio` y `cantidad` para las exportaciones abiertas por **grandes
  rubros** (`general`, `primarios`, `moa`, `moi`, `combustibles`) y para las importaciones a
  nivel general —INDEC no abre las importaciones por grandes rubros en esta serie mensual—.
  El nombre de serie es un slug plano `<flujo>_<indice>_<rubro>` (p. ej. `expo_cantidad_moa`)
  porque el cuadro de desestacionalización selecciona por nombre; los tres ejes viven
  desarmados en la dimensión `etl_comex_series` para poder filtrar sin parsear strings.
  Se desestacionalizan las **6 series de cantidad** (los 5 rubros de expo + impo nivel general):
  son el volumen físico, que es lo que se compara mes contra mes. Precio y valor quedan crudos
  (ver `etl/series_desest.toml`).

> **`comex` no reemplaza a `expo_total` / `impo_total` de `datos_gob`, ni al revés.** Aquéllas
> son montos en **dólares** (y su serie real deflactada por CPI de EEUU); éstas son **números
> índice** que separan el monto en sus dos componentes: cuánto se despachó (`cantidad`) y a qué
> precio (`precio`). Cuando la pregunta es "¿exportamos más *cosas* o sólo subió el precio de la
> soja?", la respuesta está en `expo_cantidad_*`, no en el monto.

> Los dos índices de UTDT son la excepción del repo en dos cosas. **(1)** Se publican *dentro*
> del mes de referencia, no al mes siguiente. **(2)** No se desestacionalizan: UTDT los publica
> crudos, así que no hay referencia contra la cual calibrar X-13 (ver `etl/series_desest.toml`).

> **datos_gob scrapea lo mínimo.** Sumar una serie de la API es agregar una fila a
> `SERIES_META` en su `config.py` — no se escribe código. El CSV del índice de salarios, la
> planilla de comercio exterior y la de supermercados tienen URL **fija**, sin fecha en el nombre.
> Las de ISAC, IPI y centros de compras llevan año o mes en el nombre, así que se lee la página del
> tema y se toma el link que coincide con una regex (`archivo` en `SERIES_XLS`), como el PDF del
> RIPTE. Ojo: `sh_isac.xls`, `sh_super.xls` y parecidos devuelven HTTP 200, pero con la página de
> error del INDEC. La evaluación de la fuente, incluido
> **por qué NO reemplaza a ninguno de los otros scrapers**, está en `docs/datos_gob_ar.md`.

### Series diarias (BCRA)

Además de los datasets mensuales de arriba, hay un **carril diario** (`reservas_pasivos`, `fob_granos` y `embi`):

| Comando | Tabla | Dimensión (nombres) | Fuente |
|---|---|---|---|
| `reservas_pasivos` | `etl_reservas_pasivos` | `etl_reservas_pasivos_series` | **.xls BCRA** `diar_bas.xls` (URL fija, `xlrd`) |
| `bcra_depositos` | `etl_bcra_depositos` | `etl_bcra_depositos_series` | **.xls BCRA** `depAAAA.xls` (uno por año, 2000→; hojas Total_sectores, Sector_público, Sector_privado) |

`bcra_depositos` reemplaza a `deposDownloaderPostgres.py` (downloaders_viejos), que hacía
`str(fecha).rstrip('.0')` y perdía todos los días 10, 20 y 30. `serie` es el código de columna de
la planilla (`deptot001`, `deppub049`, ...), estable de 2000 a 2026 (verificado comparando rótulos
de los 400+ códigos en 2000, 2005, 2015, 2016 y 2026); el rótulo legible, sector, moneda y unidad
se arman del encabezado. Cada corrida relee el año en curso (en enero también el anterior): el BCRA
rectifica días ya publicados. Un año cuyo total ML+ME no cierra con ML + ME × tipo de cambio no se
carga. Las tablas legacy `public."depSecPublico"` etc. no se tocan.

Derivadas de BCRA (`etl/schema_tesoro.sql`, sin tabla propia): `tesoro_depositos` (mensual, fin de
mes: depósitos de la administración central en el BCRA —8842/8843 de reservas_pasivos— y en el
sistema financiero —210/230 de bcra_titular—, en pesos y en USD al A3500) y
`tesoro_depositos_bcra_diaria` (pata BCRA diaria). Dependen también de `public."A3500"` (otro repo).

`reservas_pasivos` trae las **37 series** del archivo *Información sobre reservas internacionales y
principales pasivos del BCRA* (reservas en USD + principales pasivos en pesos + tipos de cambio),
**diarias** desde 1996. Es un dataset distinto al resto: `date` es la **fecha diaria real** (no el
primer día del mes), **no se desestacionaliza** (es stock/nivel), y `serie` es el **`cd_serie`**
del BCRA (clave estable del archivo). Los nombres legibles, la unidad y el grupo de cada serie
viven en la dimensión `etl_reservas_pasivos_series`; la vista `etl_reservas_pasivos_actual` los une por JOIN. El
consumo transversal va por `series_diarias_actual` (carril separado de `series_actual`, que sigue
siendo 100% mensual). Ver `INTEGRATION.md`, sección *Series diarias*.

> El parser saltea las filas **aún no publicadas** (el BCRA carga la fila del día con casi todo en
> 0): usa las reservas totales (`cd 246`, nunca 0 en 30 años) como ancla. Los ceros legítimos de
> las demás series (p.ej. un monto de vencimiento sin vencimiento ese día) se conservan.

| Comando | Tabla | Dimensión (nombres) | Fuente |
|---|---|---|---|
| `embi` | `etl_embi` | `etl_embi_series` | **.xlsx BCRD** `Serie_Historica_Spread_del_EMBI.xlsx` (URL fija, `openpyxl`) |

`embi` trae los **spreads del EMBI Global Diversified** de J.P. Morgan ("riesgo país"), **diarios**
desde 2007-10-29: el índice global, el subíndice latinoamericano y 17 países (19 series), de la
planilla histórica que publica el Banco Central de la República Dominicana. Se guardan en
**puntos básicos** (la planilla los trae en puntos porcentuales: x100, 2 decimales). La columna
`RD-LATINO` de la planilla es una resta (REP DOM − LATINO) y **no** se ingesta. Cada corrida baja
la planilla entera (~1 MB) y escribe sólo lo nuevo o revisado; no se desestacionaliza.

> **Validación estricta.** Un encabezado esperado que falta o cambió de nombre, un título que no
> nombra al EMBI Global Diversified, una fecha repetida o más de 20 celdas con texto: la corrida
> falla **sin cargar nada**. Una columna **nueva** no se ingesta (puede ser otra derivada como
> RD-LATINO): las series conocidas se cargan igual y la corrida queda en falla hasta sumarla a
> `config.SERIES` y al seed de la dimensión. El CDN del BCRD cachea: se pide con `?v=<epoch>`.

| Comando | Tabla | Vista | Fuente |
|---|---|---|---|
| `ust` | `etl_ust` | `etl_ust_actual` | **CSV Tesoro de EEUU** *Daily Treasury Par Yield Curve Rates*, un archivo por año |

`ust` trae la **curva del Tesoro de EEUU a plazo constante** (2, 5, 10 y 30 años), **diaria**
desde 2020-01-02, en **porcentaje anual tal como la publica el Tesoro** (`tasa` 4.83 = 4,83 %).
Formato long `(fecha, tenor, tasa)`, `tenor` en años; las columnas del CSV se buscan por nombre
(el juego de plazos cambia según el año). Son las mismas series que DGS2/5/10/30 de FRED (H.15),
pero FRED corta la conexión desde la IP de la VM: se baja del Tesoro (DGS5 y DGS10 coinciden en
los 1718 días desde 2020, verificado el 2026-11-16). Backfill: `python -m etl ust --desde 2020`;
el incremental baja el año corriente (y el anterior hasta el 10 de enero). Celda vacía = sin fila;
texto desconocido = el año falla sin cargar nada.

### Derivados (calculados en la base)

| Comando | Tabla | Insumos |
|---|---|---|
| `embi_modelo` | `terminal_embi_canasta`, `terminal_embi_modelo` (+ pesos en `terminal_embi_bonos`) | `bonds_ytm_historico`, `etl_ust_actual`, `etl_embi_actual` |

`embi_modelo` no baja nada: cada noche calibra un **EMBI Argentina estimado** con datos que ya están
en la base. Canasta = spreads de los Globales GD29/30/35/38/41/46 (pata cable, `A-24HS`/`CALC`)
contra la curva del Tesoro interpolada a la duration de cada bono, ponderados por monto emitido ×
residual × duration. Una rueda entra sólo si están los **seis** bonos y la curva. El factor es la
pendiente MCO sin constante de las últimas 260 diferencias diarias del EMBI contra las de la
canasta. Escribe dos tablas derivadas: `terminal_embi_canasta` (la canasta de cada rueda, con
precios de cierre; cada noche se recalcula la serie entera, UPSERT de todas las ruedas y DELETE
de las que dejaron de ser calculables) y `terminal_embi_modelo` (una fila por día de corrida con
`factor`, `error_tipico_pb` y `fecha_ultimo_par`). El ancla NO se guarda: el BCRD publica a
cualquier hora, así que el consumidor toma el último EMBI publicado D de `etl_embi_actual` y estima
`embi(D) + factor * (canasta_vivo - canasta(D))` (detalle en INTEGRATION.md). La frescura del
control es `max(fecha)` de `terminal_embi_canasta`. La matemática está en
`etl/datasets/embi_modelo/modelo.py`; el backtest fuera de muestra, en
`scripts/backtest_embi_modelo.py` (2024-03..2026-11, n=631: RMSE 17,4 pb contra 38,5 pb de
suponer que el EMBI no se movió). Los montos emitidos (SEC, FWP del 2020-08-31) viven en el seed de
`terminal_embi_bonos`, no en Python.

### Series semanales (MAGyP)

Tercer carril: **semanal**. Hoy tiene un solo dataset.

| Comando | Tabla | Vista | Fuente |
|---|---|---|---|
| `compras_granos` | `etl_compras_granos` | `etl_compras_granos_actual` | **HTML MAGyP**, una página por semana |

`compras_granos` trae el informe semanal de **compras de granos y DJVE**: por cultivo (trigo, maíz,
sorgo, cebada cervecera, cebada forrajera, soja, girasol), campaña, **sector** (exportador /
industria / total) y métrica (semanal, total comprado, precio hecho, a fijar, fijado, saldo a
fijar, DJVE acumulada). En **miles de toneladas**, desde **marzo de 2005**. `date` es la fecha de
corte del informe (miércoles), **no** el primer día del mes, y **no se desestacionaliza**: mezcla
flujo semanal con acumulados de campaña. Por eso no entra en `series_actual`.

La fuente **no publica ningún archivo descargable**: el histórico son ~1.100 páginas HTML, una por
semana, y se navega índice de años → índice de semanas → página semanal. Los links semanales van
por `javascript:window.open(...)`, así que se extraen del HTML crudo. Se scrapea el índice en vez
de generar los miércoles: la fuente saltea semanas y algún link apunta a una página inexistente.

> El HTML cambió de formato **dos veces** (2005-2016, 2017-2018, 2019→) y `source.py` tiene un
> parser por familia. Los tres difieren en qué métricas publican: antes de 2017 no hay DJVE (sí
> "embarque estimado acumulado", que es otro concepto) y en los primeros años hay ventas
> potenciales/efectivas. Por eso la tabla es **long por métrica**: cada formato emite su
> subconjunto sin columnas fantasma ni `ALTER TABLE` en el próximo cambio de la fuente.

### Series anuales por departamento (MAGyP)

Cuarto carril: **anual (campaña agrícola)**. Sin `date`, sin vista unificada, sin desest ni
deflación (son cantidades físicas).

| Comando | Tabla | Vista | Fuente |
|---|---|---|---|
| `estimaciones_agricolas` | `etl_estimaciones_agricolas` (+ `_releases`) | `etl_estimaciones_agricolas_actual` | **CSV del portal datosestimaciones.magyp.gob.ar** (POST de formulario) |

Superficie sembrada y cosechada (ha), producción (t) y rendimiento (kg/ha, **el publicado**, no
recalculado) por **cultivo × campaña × departamento**, 41 cultivos, **1969/70 → hoy** (~162 mil
filas). Formato **wide**; clave `(cultivo, campania, departamento_id)`, con `cultivo` = slug
mapeado por el id de MAGyP (`config.CULTIVOS`) y `departamento_id` = código INDEC de 5 dígitos
(los "SIN DEFINIR" quedan como `PP000`).

- **Un release = la base entera** (~11 MB, un POST). La corrida hace primero un GET de la página
  y lee "Fecha de Actualización"; si ese release ya está en `etl_estimaciones_agricolas_releases`
  termina ahí. Máximo 2 requests por corrida, sin reintentos (host compartido).
- MAGyP **revisa celdas viejas** entre releases: cada release se compara entero contra el último
  snapshot (en memoria; las claves nuevas van por `bulk_insert`, las cambiadas por
  `insert_if_changed`). `fecha_actualizacion` en cada fila = release en que apareció ese valor.
- El encabezado del CSV se valida **exacto**: cambió en cada release histórico. Un id de cultivo
  sin mapear también aborta.
- Trampas para consumir: un **0 puede ser "sin dato"** (los "SD" viejos pasaron a 0);
  `soja_total = soja_1ra + soja_2da` y `trigo_candeal` es parte de `trigo_total` (no sumar);
  cebada cervecera/forrajera hasta 2015/16 y `cebada_total` desde 2016/17.
- Backfill: el mismo `run` (con la tabla vacía todo va por bulk, ~15 s). `--archivo PATH` carga un
  CSV ya bajado sin hacer el POST.

### Campaña en curso: Informes Semanal y Mensual de Estimaciones (MAGyP, PDF)

`estimaciones_agricolas` va ~1 campaña atrasada en los cultivos de verano. La campaña EN CURSO
sale de los informes en PDF de la misma Dirección, que se leen en dos datasets:

| Comando | Tabla | Vista | Qué trae |
|---|---|---|---|
| `estimaciones_semanal` | `etl_estimaciones_semanal` (+ `_informes`) | `etl_estimaciones_semanal_actual` | avance de siembra/cosecha por delegación, provincia y país: área sembrada / a sembrar, % de avance de las últimas 6 semanas, área cosechada / no cosechada |
| `estimaciones_mensual` | `etl_estimaciones_mensual` (+ `_informes`) | `etl_estimaciones_mensual_actual` | superficie implantada y producción estimada NACIONAL de trigo, cebada, girasol, maíz (grano / silaje), soja, sorgo, arroz, maní y algodón |

- **Fuente**: índice mensual `.../estimaciones/informes/?mes=AAAA-MM` con los links a los PDFs
  (nombres no predecibles: se scrapea). Semanal = jueves (miércoles si es feriado); mensual = un
  jueves a mitad de mes. Lo común (índice, pausa, tope de requests, cache, registro de PDFs
  procesados, carga) vive en `etl/core/magyp_informes.py`.
- **Parseo por coordenadas** (pdfplumber `extract_words`): `extract_tables` mezcla columnas. Las
  columnas se identifican por el TEXTO del encabezado (el layout 2023 no tiene área cosechada /
  no cosechada; las tablas de siembra traen "área a sembrar").
- **Long, clave sin `date_informe`**: semanal `(cultivo, campania, zona_tipo, zona, fase,
  variable, fecha_corte)`, mensual `(cultivo, campania, variable)`. `date_informe` es contexto:
  el informe en que apareció ese valor. Append-only con dedup, así que las revisiones de MAGyP
  quedan como snapshots nuevos (maíz 25/26 país: 11.158.197 ha al 30/04/2026 -> 11.675.537 al
  24/09/2026) y `_actual` es el más reciente.
- **Celda de % vacía = no hay fila** (no 0): la fuente no distingue "no empezó" de "no informó".
- **Mensual con validación estricta**: encabezado (mes del informe, campaña anterior), etiquetas
  conocidas, la variación % contra la campaña anterior tiene que cerrar con sus números
  (tolerando el redondeo de los valores publicados), rangos y rinde
  implícito plausibles, y los 9 cultivos presentes. Cualquier discrepancia = el informe NO se
  carga (falla ruidosa). El semanal aborta el informe ante números fuera de columna, % fuera de
  0-100, claves duplicadas o una tabla sin TOTAL PAÍS. Rarezas reales de la fuente que se
  absorben (todas vistas en 2025-26): números recortados por la celda ("6.500.00", se aceptan
  sólo si la variación % los valida), rótulos de campaña viejos, encabezados pegados ("Oct25",
  "26vs"), tablas partidas entre páginas, dígitos sueltos ("9 6" = 96), "-" como celda vacía.
- **Host compartido**: pausa de 5 s antes de cada request, 1 reintento, tope `--max-requests`.
  Corrida normal: 1 GET del índice (2 los primeros 7 días del mes) + los PDFs nuevos.
- **Backfill en tandas** (desde 2025-05 = campañas 2025/26 y 2026/27):

  ```bash
  python -m etl estimaciones_semanal --desde 2025-05 --max-requests 30 \
      --cache /home/jmt/data/etls/cache/estimaciones_informes   # repetir hasta "sin informes nuevos"
  python -m etl estimaciones_mensual --desde 2025-05 --max-requests 30 \
      --cache /home/jmt/data/etls/cache/estimaciones_informes
  ```

  El cache guarda PDFs e índices de meses cerrados: el segundo dataset no vuelve a pedir los
  índices, y un arreglo del parser se re-corre sin bajar nada (`--force`). `--archivo PDF --fecha
  AAAA-MM-DD` sólo parsea un PDF local (con `--url` además lo carga).

### Panorama Agrícola Semanal (Bolsa de Cereales de Buenos Aires, Power BI)

| Comando | Tabla | Vista | Qué trae |
|---|---|---|---|
| `bcba_pas` | `etl_bcba_pas` (+ `_releases`) | `etl_bcba_pas_actual` | PAS de la **BCBA**: soja, maíz, trigo, girasol, cebada y sorgo desde 2009/10, por zona PAS (I a XV), nacional (suma de zonas) y la estimación nacional oficial: área sembrada, avance de siembra/cosecha, área perdida / cosechable / cosechada, rinde (qq/ha) y producción (t) |

- **Fuente**: tablero público de Power BI de la Bolsa de Cereales de Buenos Aires
  ("Publicar en la web", `app.powerbi.com/view?r=...`). El sitio de la BCBA está detrás de
  Cloudflare; el tablero es la vía anónima. Cliente genérico en `etl/core/powerbi.py`: cluster
  desde el HTML del visor (`resolvedClusterUri`, `-redirect` -> `-api`) y modelId /
  LastRefreshTime desde `modelsAndExploration`, **en cada corrida** (no se hardcodean); las
  consultas van por `querydata` y la respuesta DSR se decodifica a mano.
- **Una foto por campaña**: el tablero pisa la campaña en curso cada semana (el PAS sale los
  jueves). La historia de vintages existe SÓLO en `etl_bcba_pas` (append-only, `fecha_datos` =
  "Datos al" como contexto, no clave). No hay backfill de semanas viejas por esta vía.
- **Long** `(cultivo, campania, zona_id, variable)`. `zona_id` 80 = nacional = suma de zonas;
  0 = "Actual" = la estimación nacional oficial redondeada (desde 2022/23). No son lo mismo
  (maíz 2025/26: 64,0 Mt vs 63,57 Mt).
- **Unidades como se publican**: `rinde_qq_ha` en qq/ha; `produccion_t` en t (el rótulo dice
  "MTn" pero el valor ya está en toneladas). La conversión a kg/ha la hace `estimaciones_actual`.
- **Corrida**: 2 requests si no hay release nuevo (visor + modelo); 3 si lo hay (un POST con
  Datos_al + dimensiones + `Histórico_PAS`). Pausa 1,5 s. **Validación estricta**: columna o tabla
  renombrada, cultivo / zona / campaña desconocida, fila duplicada, % fuera de rango o cantidad
  de filas implausible = la corrida falla y no carga nada.

### Vista unificada de estimaciones: `estimaciones_actual`

Las 4 fuentes de estimaciones de cultivos (`magyp_departamental`, `magyp_semanal`,
`magyp_mensual`, `bcba_pas`) en una vista LONG con cultivos, variables y unidades normalizados
(definición y mapeo en `etl/schema_estimaciones.sql`). La crea `init-db` al final y tolera que
falte alguna fuente. **Nunca sumar entre fuentes**: son metodologías distintas. Ver
INTEGRATION.md.

**Qué series se desestacionalizan y con qué parámetros lo define el cuadro central
`etl/series_desest.toml`** (ver la sección *Desestacionalización*): granos **4** series
(`total`, `soja`, `girasol`, `mani`), automotriz las 3 (`produccion`, `ventas`,
`expo`), cemento `despacho_nacional`, patentamientos las 7 categorías, acero `acero_crudo`,
aves `faena`, demanda_energia `no_residencial`, hidrocarburos los 2 totales
(`petroleo`, `gas`), ventas_combustibles `gasoil`/`nafta`/`glp`/`asfaltos`, escrituras_caba
`compraventa`, comex las **6 de cantidad**
(`expo_cantidad_*` + `impo_cantidad_general`). `lino`, `algodon`, `cartamo`
y `canola` **no** se desestacionalizan: su molienda es intermitente (mayormente ceros) y
X-13 no puede ajustarlas; quedan solo como serie observada.

## Estructura del repo

```
etl/
  series_desest.toml   CUADRO: qué series desestacionaliza cada dataset y con qué parámetros X-13
  schema_unified.sql   vistas series_actual / series_desest (unen los datasets mensuales)
  schema_daily.sql     vista series_diarias_actual (une los datasets diarios: reservas_pasivos, fob_granos, embi, ust)
  schema_estimaciones.sql  vista estimaciones_actual (une las 4 fuentes de estimaciones de cultivos)
  schema_tesoro.sql    vistas tesoro_depositos / tesoro_depositos_bcra_diaria (bcra_titular + reservas_pasivos + A3500)
  core/        db.py (conexión + insert/dedup genérico)  ·  seasonal.py (X-13)
               desest_params.py (lee el cuadro y arma los jobs de desest)
               window.py (ventana de meses del incremental)  ·  report.py (salida uniforme)
               meses.py (nombres y abreviaturas de mes en español, con sus variantes)
               powerbi.py (cliente anónimo de Power BI "Publicar en la web": bcba_pas)
  datasets/<dataset>/
       source.py       scraping/parsing de la fuente (HTML / PDF / xlsx / .xls, según el dataset)
       load_history.py carga histórica (one-off, desde el Excel de referencia)
       run.py          ETL incremental + desestacionalización
       config.py       tabla/columnas de la serie
       schema.sql      DDL de la serie (tabla + índices + vistas)
       data/           Excel de referencia/histórico (donde aplica)
  __main__.py  initdb.py  export.py  redesest.py (recalcular la desest desde la base)
scripts/       harness de calibración X-13 por serie (calibrar_<dataset>.py) y comparaciones
```

## Requisitos

```bash
pip install -r requirements.txt
```
**No hay archivo `.env`.** La configuración va por **variables de entorno**. `db.py` llama a
`load_dotenv()` (por si existiera un `.env`), pero hoy no hay ninguno: todo sale del entorno.
La conexión a Postgres se resuelve en este orden (ver `etl/core/db.py`): **1)** `DATABASE_URL`
si está (no se usa acá); **2)** `PG*`; **3)** `POSTGRES_*`. Se usan las `POSTGRES_*`.

Variables necesarias (host `10.0.16.3`, db `data`):
```
POSTGRES_HOST  POSTGRES_PORT  POSTGRES_DB  POSTGRES_USER  POSTGRES_PASSWORD   # conexión
X13PATH=/ruta/carpeta/del/binario/x13as    # OBLIGATORIO para la desest (X-13); si falta, se saltea con aviso
WEBSHARE_AR_LIST_URL=https://...   # URL (con token secreto) de la lista de proxies de cemento (afcp.info bloquea IPs de datacenter)
```

**Proxy de cemento.** afcp.info bloquea la IP del server (GCP), así que `cemento` sale por un
proxy pago (Webshare). La lista **no** está en el repo: `WEBSHARE_AR_LIST_URL` es una URL de
descarga cuyo path lleva un **token secreto**; devuelve un proxy por línea,
`ip:puerto:usuario:contraseña`. Se baja una vez por corrida, recién al primer request (timeout
20 s), y se guarda de forma atómica en `~/.cache/downloader/webshare_ar.txt` (archivo 0600,
carpeta 0700); si la descarga falla se usa esa caché. Con la variable definida pero sin lista ni
caché, cada mes se saltea con una falla clara (no se intenta la conexión directa, que desde el
server no llega). Sin `WEBSHARE_AR_LIST_URL` la conexión es directa, sin failover (uso local).

`etl/datasets/cemento/proxies.txt` (versionado) sólo trae **prefijos de host** permitidos (hoy
`104.239.73.`): de la lista bajada se usan los proxies de esos rangos, que son los que llegan a
afcp.info, en orden aleatorio por corrida. **Las credenciales nunca van en el repo.** Ante error
de conexión, timeout o error del proxy (407, CONNECT rechazado) se pasa al siguiente, con
timeout de conexión de 10 s y de lectura de 30 s, y un tope de **5 proxies por request**; el
primero que responde queda fijo para el resto de la corrida. Una respuesta de AFCP (404 = mes no
publicado, 5xx del sitio) no cambia de proxy. Si no responde ninguno, el mes se saltea con
**una** falla que nombra cada proxy por `host:puerto` (los mensajes de error se sanitizan: nunca
muestran usuario, contraseña ni el token de la lista).

Todas las requests de cemento mandan `User-Agent: downloader-etl/1.0`: con el UA por defecto de
python-requests afcp.info responde `302 Location: http://0.0.0.0` (rechazo del cliente). Ese
redirect (o uno a `localhost`/`127.x`/`::`) no se sigue: se reporta como error del mes, sin
cambiar de proxy, porque el problema es el cliente y no el camino. En cambio, un 403
`client_connect_invalid_ip` del proxy sí cuenta como falla del proxy y se pasa al siguiente. Si
los 5 probados fallan, la request siguiente arranca por los que no se probaron. Una descarga sin
proxies de los prefijos permitidos no pisa la caché (se usa la caché).

Dónde se definen:
- **Interactivo** (tu shell): exportadas en `~/.bashrc`.
- **Cron**: cron NO sourcea `~/.bashrc`, así que las mismas variables están declaradas en el
  **crontab** (bloque de env arriba de los jobs). Si agregás una var nueva al `.bashrc` que el
  ETL necesite, replicala en el crontab.
> El `cd /home/jmt/dev/downloader` en cada job del cron es obligatorio para que `python -m etl`
> encuentre el paquete y el `.venv` (no para cargar un `.env` — no hay).

## 1) Crear las tablas (DDL)

Los **DDL están en `etl/datasets/<serie>/schema.sql`** (uno por serie). Para aplicarlos a
la base apuntada por `DATABASE_URL`:

```bash
python -m etl init-db                 # crea todas las tablas + sus vistas (idempotente)
python -m etl init-db automotriz      # solo una serie
```
Es idempotente (`create table if not exists` / `create or replace view`): se puede correr
las veces que haga falta.

## 2) Carga histórica (una sola vez por serie)

```bash
python -m etl granos load-history
python -m etl cemento load-history    # requiere cemento.xlsx en etl/datasets/cemento/data/
python -m etl automotriz load-history
```
Inserta el histórico con `estado = NULL`.

> **transferencias no tiene `load-history`.** El mismo formulario de la DNRPA sirve el
> histórico completo (1995→) con el mismo parser que el incremental, así que el backfill es
> `python -m etl transferencias --all`. `transfer_autos.xlsx` está en `data/` como **referencia
> de calibración** de X-13, no como fuente de datos — y tiene cuatro meses mal (ver la sección
> de la fuente).

> **`cot` no necesita cuidado de ritmo.** La CFTC sirve desde un CDN del gobierno de EEUU y no
> corta por volumen: el `load-history` son ~44 zips (~200 MB) y termina en minutos.
> ```bash
> python -m etl cot load-history        # 1986 -> hoy, los cuatro origenes
> python -m etl cot                     # corrida semanal (API Socrata, 4 requests)
> ```

> **`fob_granos` es el backfill más caro del repo.** La API de precios FOB de MAGyP no tiene
> endpoint de rango (un request por fecha) y el histórico son ~8.600 días hábiles. **Empezar
> siempre por el atajo**, que lo deja en ~3.300 (~3,7 h):
> ```bash
> python -m etl fob_granos load-history --desde-precios-fob   # SQL, sin un solo request
> python -m etl fob_granos load-history --solo-faltantes      # sólo lo que falta de verdad
> ```
> `public.precios_fob` es un volcado previo de esta misma API que cubre 1993-01-04 → 2017-04-19
> (verificado: cero diferencias contra la API sobre las filas en común), y
> `etl_fob_granos_sin_dato` evita re-pedir los ~1.200 días que la fuente declaró vacíos.
> La pausa por defecto es de **4 segundos** y no es negociable a la baja: el host lo comparten
> `granos`, `aves`, `bovinos`, `leche` y `compras_granos` desde esta misma IP, y el bloqueo del
> 02/08/2026 (disparado con ~1,8 req/s) duró 4 horas y se los llevó puestos a los cinco.
> Correrlo por tramos y de noche; es reanudable y re-correrlo siempre es seguro.
> El detalle del dataset y del cálculo de PRP que lo consume está en `INTEGRATION.md`.

> **Piso histórico de granos (1993-01).** El Excel de MAGyP arranca en 1965, pero ese tramo
> (prefijo de ceros / cambio de escala) cuelga a X-13. Se recorta la ingesta a **1993-01 en
> adelante** (`config.START_DATE`), aplicado en los dos caminos (`load-history` y `run`), así
> ninguna corrida vuelve a cargar lo anterior. La base ya fue recortada a ese piso. La desest
> además arranca en 2003-01 (`start` en el cuadro), donde las series ya son densas.

## 3) ETL incremental (mensual / cron)

```bash
python -m etl granos                  # baja últimos meses + desestacionaliza
python -m etl cemento --month 2026-04
python -m etl automotriz              # baja el PDF de ADEFA del mes + desestacionaliza
python -m etl patentamientos          # agregado DNRPA entero + microdatos del año y el anterior + desestacionaliza
python -m etl acero                   # baja el último PDF de Cifras de la CAA + desestacionaliza
python -m etl aves                    # baja el último xlsx de indicadores de MAGyP + desestacionaliza
```
Flags comunes: `--month YYYY-MM`, `--months-back N`, `--force`, `--no-desest`.

> **acero** también scrapea la página de la CAA para encontrar el último PDF de *Cifras* (el
> nombre del archivo es inconsistente, no se puede construir la URL). Cada PDF re-publica los
> últimos 13 meses, así que `run` los reingesta y `insert_if_changed` absorbe las revisiones
> de la CAA. El histórico profundo (desde 1993) sale del Excel: `python -m etl acero load-history`.

> **patentamientos** no tiene `--month`/`--months-back`: `total_mercado` sale del agregado
> DNRPA, un CSV con todo el histórico que se snapshotea entero en cada corrida; el detalle, de
> los microdatos (un ZIP por año): `run` relee siempre el año corriente y el anterior (la DNRPA
> revisa archivos ya publicados). El histórico completo (2018→) se recarga con
> `python -m etl patentamientos load-history`.
> Todo va con `estado='definitivo'`; una revisión es un snapshot nuevo. Ver *La fuente de
> patentamientos*.

**Cron en el servidor** (idempotente: corre todos los días de la ventana hasta que la fuente
publica; cuando el dato ya está, es un no-op barato). Publican: cemento entre el 1 y el 10;
patentamientos: el agregado DNRPA (total) ~2 días después del cierre del mes y los microdatos
(detalle) ~1 semana, a veces 5-10 semanas (ver *La fuente de patentamientos*); granos cerca del 20; acero (CAA) **sin día
confirmado** (ver nota abajo); aves (MAGyP) entre el 20 y el 31; leche (MAGyP) entre el 20
y el 10; demanda_energia (CAMMESA) publica con ~1 mes de rezago y **sin fecha previsible**
(actualiza el mismo archivo, `wpdmdl` fijo), así que corre todos los días. **automotriz** está en
el mismo caso: ADEFA no tiene fecha de publicación previsible y julio-2026 salió después del día
10, así que la ventana 1-10 lo perdió y el dato hubiera entrado recién el 1 de septiembre; por eso
ahora corre todos los días, sin ventana. Los dos de UTDT son
la excepción: publican **dentro del mes de referencia** según un cronograma anual — el ICC un
jueves (día 17 al 24) y el ICG un lunes (día 22 al 28).
```cron
# ETLs mensuales downloader (idempotentes: corren diario en la ventana hasta que publican)
15  9 1-10      * * /home/jmt/dev/downloader/scripts/run_etl.sh cemento
# automotriz: ventana 1-10 desde el 14-ago-2026. OJO con el historial: ADEFA publica sin fecha
# previsible y julio-2026 salio DESPUES del dia 10, con lo que esta misma ventana lo perdio --
# por eso habia pasado a diario. Con 1-10 ese caso entra recien el 1 del mes siguiente, ~3
# semanas tarde, y el respaldo por gacetillas no lo salva: adelanta el dato solo si el ETL corre.
# Si vuelve a pasar, revertir a `10 12 * * *` y volver horas_max a 80.
10 12 1-10      * * /home/jmt/dev/downloader/scripts/run_etl.sh automotriz
0  12 18-31     * * /home/jmt/dev/downloader/scripts/run_etl.sh granos
0  13 *         * * /home/jmt/dev/downloader/scripts/run_etl.sh patentamientos
# transferencias: la DNRPA carga el mes apenas cierra (agosto-2026 ya estaba el 02-sep) y
# despues corrige ese ultimo mes hacia arriba mientras los registros seccionales terminan de
# informar. La ventana 1-10 cubre las dos cosas: agarra la publicacion y vuelve a leer el mes
# varias veces para captar la revision. UNA sola fecha observada: si aparece un mes que sale
# despues del dia 10, ensanchar la ventana y ajustar `horas_max` en el mismo cambio.
30 13 1-10      * * /home/jmt/dev/downloader/scripts/run_etl.sh transferencias
# acero: ventana ancha a proposito. NO sabemos el dia real de publicacion de la CAA: la unica
# publicacion observada es junio/2026, que aparecio el 31-jul (al 4-jul lo ultimo publicado era
# mayo). Con un solo dato no se puede acotar, y la corrida es un no-op de segundos. Cuando haya
# 2-3 fechas observadas, cerrar la ventana y bajar `horas_max` en etl/schema_control_salud.sql en el
# mismo cambio.
0  10 15-31,1-10 * * /home/jmt/dev/downloader/scripts/run_etl.sh acero
0  11 20-31     * * /home/jmt/dev/downloader/scripts/run_etl.sh aves
0  14 20-31,1-10 * * /home/jmt/dev/downloader/scripts/run_etl.sh leche
# bovinos: sin ventana. MAGyP movio la fecha de publicacion (junio salio el 20-jul y julio el
# 7-ago), con lo que la ventana 20-31 lo perdia.
0  11 *         * * /home/jmt/dev/downloader/scripts/run_etl.sh bovinos
0  12 *         * * /home/jmt/dev/downloader/scripts/run_etl.sh demanda_energia
# UTDT publica DENTRO del mes de referencia, con cronograma anual: ICC un jueves (dia 17 al 24),
# ICG un lunes (dia 22 al 28). Las ventanas arrancan antes del primer dia posible y llegan a fin
# de mes; la corrida es idempotente y repite hasta que la planilla trae el mes nuevo.
30 13 17-31     * * /home/jmt/dev/downloader/scripts/run_etl.sh icc
0  19 22-31     * * /home/jmt/dev/downloader/scripts/run_etl.sh icg
# escrituras_caba: el Colegio de Escribanos publica entre el dia 22 y el 26 del mes siguiente
# (medido sobre los ultimos 24 informes). Ventana 22-31, igual que icg.
0  16 22-31     * * /home/jmt/dev/downloader/scripts/run_etl.sh escrituras_caba
# datos_gob: 22 series de organismos distintos, cada uno con su calendario. Sin ventana; la
# corrida es 1 request a apis.datos.gob.ar (complemento de smvm; mas el respaldo de lo que un
# cuadro no cubra), 8 a la API del INDEC (con token) y ~15 GET al sitio del INDEC y a Trabajo
# (2 CSV, 4 planillas con 3 paginas de tema para descubrir el archivo, balanza, PDF del RIPTE,
# pagina del SMVM), y es idempotente. Segunda pasada a las 17:30: INDEC publica
# a las 16:00 y una sola pasada a las 15:45 deja el dato del dia para el dia habil siguiente.
45 15 *         * * /home/jmt/dev/downloader/scripts/run_etl.sh datos_gob
30 17 *         * * /home/jmt/dev/downloader/scripts/run_etl.sh datos_gob
# hidrocarburos: la Secretaria de Energia publica el capitulo IV a fines del mes siguiente
# (julio-2026 ya estaba el 26-ago). Ventana 20-31,1-10 como leche. La corrida son 3 GET al CKAN
# de datos.energia.gob.ar (package_show + 2 CSV de ~30 KB, por proxy AR) y es idempotente.
0  12 20-31,1-10 * * /home/jmt/dev/downloader/scripts/run_etl.sh hidrocarburos
# ventas_combustibles: Superset de la Sec. Energia (respaldo: zip de argentina.gob.ar); mismo
# borde que hidrocarburos.
0  13 20-31,1-10 * * /home/jmt/dev/downloader/scripts/run_etl.sh ventas_combustibles
# refinacion: misma fuente (y mismo tipo de respaldo) que ventas_combustibles, mismo borde.
0  14 20-31,1-10 * * /home/jmt/dev/downloader/scripts/run_etl.sh refinacion
# comex: INDEC publica el ICA a mediados del mes siguiente (junio-2026 quedo en las planillas el
# 20-jul). Ventana 18-31, igual que granos. La corrida re-lee siempre los meses de los anios que
# INDEC todavia marca provisorios, asi que ademas capta las revisiones sin pedirselo.
# Segunda pasada a las 17:30 porque INDEC publica a las 16:00 y los archivos no siempre estan a
# las 16:30: el 2026-09-18 las planillas del ICA se actualizaron a las 16:12 y la corrida de las
# 16:30 todavia leyo julio (cache). La de 17:30 es la que lo agarra. Idempotente.
30 16 18-31     * * /home/jmt/dev/downloader/scripts/run_etl.sh comex
30 17 18-31     * * /home/jmt/dev/downloader/scripts/run_etl.sh comex
# reservas_pasivos: dos pasadas por dia habil, 10:00 y 16:30 (pedido del usuario, 16/08/2026).
# OJO: el BCRA sube diar_bas.xls a la TARDE -- ~18:22 segun el `Last Saved` del archivo del
# viernes 14-ago -- asi que NINGUNA de las dos pasadas ve la publicacion del dia: el dato entra
# recien a la mañana siguiente. El horario anterior (19:15 + 20:30) la agarraba con ~1 h de
# atraso; las 30 fechas medidas habian entrado TODAS a las 19:15, ninguna a las 20:30.
# Costo medido: ~15 h mas de lag por dia habil, ~3 dias si publica un viernes. Por eso
# dias_max_dato paso de 8 a 11. Para revertir: `15 19` + `30 20` y dias_max_dato a 8.
0  10 *         * 1-5 /home/jmt/dev/downloader/scripts/run_etl.sh reservas_pasivos
30 16 *         * 1-5 /home/jmt/dev/downloader/scripts/run_etl.sh reservas_pasivos
# bcra_depositos (PROPUESTO, sin instalar al 2026-12-14): relee el depAAAA.xls del año (1 GET de
# ~1,2 MB). El BCRA lo actualiza en días hábiles; 18:15 deja la tarde para que suba el día.
15 18 *         * 1-5 /home/jmt/dev/downloader/scripts/run_etl.sh bcra_depositos
# bcra_titular (PROPUESTO, sin instalar al 2026-12-14): semanal, miércoles. ~122 GET a
# api.bcra.gob.ar con 1 s de pausa (~2,5 min); el dato sale con ~2 meses de rezago.
0  12 *         * 3   /home/jmt/dev/downloader/scripts/run_etl.sh bcra_titular
# Semanal (compras y DJVE de granos). Corre todos los dias habiles porque TODAVIA NO SABEMOS
# el dia real de publicacion: la pagina dice "se actualiza los miercoles" pero no esta verificado.
# Es idempotente y barato (baja ~4 paginas y re-lee las ultimas 3 semanas, con lo que ademas
# capta las revisiones), asi que correr de mas no cuesta nada. Cuando se confirme el dia, acotar
# la ventana y bajar `horas_max` en etl/schema_control_salud.sql en el mismo cambio.
0  10 *         * 1-5 /home/jmt/dev/downloader/scripts/run_etl.sh compras_granos
# Estimaciones agricolas por departamento (MAGyP). Sin calendario de releases: corre los lunes y
# la corrida normal es UN GET (compara la "Fecha de Actualizacion" con los releases ya
# procesados). Solo con release nuevo hace el POST de ~11 MB. horas_max=200 acompana esta ventana.
30 10 *         * 1   /home/jmt/dev/downloader/scripts/run_etl.sh estimaciones_agricolas
# Informes de Estimaciones Agricolas (MAGyP, PDF). Publican los jueves: se corre el viernes a las
# 11:30, entre bovinos (11:00) y granos (12:00), los otros ETLs de www.magyp.gob.ar. Corrida
# normal: 1 GET del indice + los PDFs nuevos (semanal: 1 por semana; mensual: 1 por mes).
30 11 *         * 5   /home/jmt/dev/downloader/scripts/run_etl.sh estimaciones_semanal
40 11 *         * 5   /home/jmt/dev/downloader/scripts/run_etl.sh estimaciones_mensual
# Panorama Agricola Semanal (BCBA, Power BI de Microsoft: NO es el host de MAGyP). El PAS sale los
# jueves; el viernes 12:30, fuera de las ventanas de MAGyP (9:00, 10:00, 11:00-11:40, 12:00).
# Corrida normal: 2 requests (3 con release nuevo).
30 12 *         * 5   /home/jmt/dev/downloader/scripts/run_etl.sh bcba_pas
# Diario (precios FOB oficiales de granos, MAGyP). Son ~8 requests con pausa de 1 s; la corrida
# re-lee 7 dias hacia atras ademas de lo que falta, por las circulares con efecto retroactivo.
# OJO con el horario: MAGyP publica el FOB del dia DESPUES de las 14 -- medido el 11-sep-2026, a
# las 14:05 no estaba y a las 23:30 si -- asi que a las 9:00 el dato del dia en curso nunca esta
# y entra a la mañana siguiente. Es una eleccion deliberada, no un descuido: si se quiere el dato
# el mismo dia, mover a `0 20 * * 1-5`.
# OJO: comparte host (magyp.gob.ar) e IP con granos, aves, bovinos, leche y compras_granos. Si se
# corre el `load-history` (~8.600 requests), hacerlo de noche y por tramos -- ver INTEGRATION.md.
0  9 *          * 1-5 /home/jmt/dev/downloader/scripts/run_etl.sh fob_granos
# Semanal (Commitments of Traders de la CFTC). Corte los martes, publicacion viernes 15:30 ET
# (16:30 ART con horario de verano de EEUU, 17:30 sin el). Corre diario porque los feriados de
# EEUU corren la publicacion al lunes y la corrida son 4 requests a la API de Socrata: sale mas
# barato correr de mas que acertar el dia. La pasada de las 9:00 no ve la publicacion del
# viernes; por eso hay una segunda los viernes a las 18:00 (desde el 18-sep-2026), que cubre
# las dos horas posibles y la hace entrar el mismo dia.
0  9 *          * * /home/jmt/dev/downloader/scripts/run_etl.sh cot
0 18 *          * 5 /home/jmt/dev/downloader/scripts/run_etl.sh cot
# Diario (spreads del EMBI, planilla del BCRD). Un GET de ~1 MB; baja la historia entera y escribe
# solo lo nuevo o revisado. OJO con el horario: el 2026-11-04 la planilla se actualizo a las 11:04
# ART (Last-Modified) con el dato del dia anterior, asi que la pasada de las 11:00 puede ver todavia
# el archivo de la vispera. El umbral de frescura (8 dias, etl_embi_series) ya lo contempla.
0 11 *          * 1-5 /home/jmt/dev/downloader/scripts/run_etl.sh embi
```
> Los jobs pasan por **`scripts/run_etl.sh`**, que hace el `cd` al repo, escribe
> `/home/jmt/data/etls/<dataset>.log` y —sólo si la corrida falla— repite el final por stderr
> para que dispare el mail del `MAILTO`. **No agregarles `>> log 2>&1`**: eso se traga el aviso
> y es exactamente el bug que el wrapper viene a resolver (ver *Fallas y código de salida*).
> Conexión, `X13PATH` y `WEBSHARE_AR_LIST_URL` salen del bloque de env del **crontab** (cron no
> sourcea `.bashrc`; ver *Requisitos*).
>
> **Lock del host MAGyP.** Los ETLs que le pegan a `www.magyp.gob.ar` (granos, aves, bovinos,
> leche, compras_granos, fob_granos, estimaciones_agricolas, estimaciones_semanal,
> estimaciones_mensual) toman en `run_etl.sh` un `flock` compartido sobre `/tmp/etl_magyp.lock`:
> si dos jobs se pisan, el segundo espera hasta 30 min en vez de duplicar el ritmo de requests
> contra un sitio que corta por volumen. Sin lock tras la espera -> exit 3 (llega al mail). Para
> sumar un dataset, agregarlo a `MAGYP` en el script; `ETL_SIN_LOCK=1` lo saltea a mano.

### Fallas y código de salida

`python -m etl <dataset>` sale con **código 1** si la corrida registró alguna falla: fuente
inalcanzable, HTML/PDF/Excel que no parsea, o una serie que X-13 no pudo ajustar. El detalle
va por **stderr**; el log del dataset queda igual que siempre.

Lo que **no** es falla: un mes que la fuente todavía no publicó (`-> no publicado`) y un
`skipped` de X-13 por diseño (serie corta, huecos entre meses). Esas corridas salen 0.

> Hasta jul-2026 **todo** salía con código 0: una corrida con `leidos=0` porque la fuente
> estaba caída le reportaba éxito al cron. Se detectó con MAGyP caído (aves/bovinos) y con
> `granos/lino` congelada 10 días tras un timeout de X-13, sin que nadie se enterara.

### Control de ejecución: ¿el ETL está vivo?

Cada corrida deja una fila en **`etl_control_ejecucion`** (`etl/schema_control.sql`), ande o no
—y también si revienta con una excepción no capturada—: dataset, comando, inicio/fin, duración,
`estado` (`ok`/`falla`), el array de `fallas`, los contadores del `resumen [...]` y el
`ultimo_dato` del dataset después de correr.

**Por qué hace falta una tabla aparte**: las tablas de datos son append-only con
`insert_if_changed`, así que una corrida sin cambios **no escribe nada**. `max(ingested_at)` es
"último día que un valor cambió", no "último día que el ETL corrió": un ETL muerto hace tres
meses se ve idéntico a uno que corre a diario sin novedad. Si el **dato** está viejo se ve
leyendo las tablas (y la vista trae `ultimo_dato` en la misma fila); esta tabla dice si el
**proceso** está vivo.

Para consumir desde una app, tres vistas:

| Vista | Para qué |
|---|---|
| `etl_control_ultima` | última corrida de cada dataset que alguna vez corrió |
| **`etl_control_salud`** | los 27 datasets **siempre**, con dos veredictos: proceso y dato |
| `etl_datos_gob_salud` | frescura **por serie** de `datos_gob` (14 filas), con el umbral de cada una |

```sql
-- ¿Hay algo roto de nuestro lado? Si vuelve vacío, está todo bien.
select * from etl_control_salud where estado <> 'ok';

-- ¿Alguna fuente dejó de publicar? No es accionable, pero explica un dato que no avanza.
select dataset, ultimo_dato, dias_dato, dias_max_dato
from etl_control_salud where estado_dato <> 'ok';
```

`estado` mide el **proceso**: `ok` · `FALLA` (la última corrida falló) · `SIN_CORRER` (pasó más de
`horas_max` sin correr → el cron dejó de disparar) · `NUNCA_CORRIO` (sin ninguna fila). `horas_max`
es el hueco legítimo más largo según la ventana del cron: cemento corre los días 1-10, así que ~21
días sin correr es normal para él y no para `demanda_energia`, que corre diario.

`estado_dato` mide el **dato**: `ok` · `DATO_VIEJO` (`ultimo_dato` superó `dias_max_dato`) ·
`SIN_DATO` (dataset vacío). Van en columnas separadas porque son urgencias distintas: `estado`
es accionable por nosotros (hay algo que arreglar acá), `estado_dato` casi nunca lo es (el
organismo se atrasó). El caso que sí importa mirar es `estado = ok` con `estado_dato = DATO_VIEJO`
sostenido: puede ser que la fuente cambió de formato y el parser la esté ignorando sin fallar.
El detalle de cómo se derivan los umbrales está en `help_etl.md`.

`datos_gob` es la excepción al control por dataset: sus 15 series tienen calendarios distintos y
`smvm` trae meses futuros fijados por decreto, así que el `max(date)` del dataset no envejece
nunca. Se controla **serie por serie** en `etl_datos_gob_salud` (umbrales en `DIAS_MAX_DATO` de
`etl/datasets/datos_gob/config.py`), y su fila de `etl_control_salud` pasa a `DATO_VIEJO` si
cualquier serie se atrasa; la columna `series_no_ok` dice cuáles.

> La escritura del control **nunca** rompe ni cambia el resultado de la corrida: si falla (base
> caída, tabla sin crear), avisa por stderr y sigue. Se crea con `python -m etl init-db`.

Para **recalcular la desestacionalización sin bajar de la web** (p.ej. después de cambiar el
cuadro `etl/series_desest.toml`), ver la sección *Recalcular la desest* más abajo (`redesest`).

## 4) Exportar los d11 (serie desestacionalizada) a CSV

```bash
python -m etl export                  # todos los datasets a CSV en la carpeta actual
python -m etl export automotriz       # solo automotriz -> automotriz_d11.csv
python -m etl export automotriz --dir ~/csvs
```
`automotriz_d11.csv`, `patentamientos_d11.csv` y `comex_d11.csv` salen en formato ancho (`date`
+ una columna por serie); granos y cemento en `date, d11`.

## Modelo de datos

Cada tabla es **append-only**: una corrida inserta un snapshot nuevo (con `ingested_at`)
solo si el valor es nuevo o cambió respecto del último de ese `(clave, estado)`. `estado`:
`NULL` = histórico (Excel) · `provisorio`/`definitivo` = fuente mensual · `desestacionalizado`
= X-13. Vistas por dataset:
- `<tabla>_actual`: serie **observada** (último snapshot por `serie, mes`, excluye la desest).
- `<tabla>_desest`: serie **desestacionalizada** (X-13), un valor por `serie, mes`. Incluye
  la columna **`parametros`** (jsonb) con lo que se usó en la corrida (modo mult/add/auto,
  trading-day, filtro, etc.), para poder auditar diferencias contra otro cálculo.

Y dos vistas que **homogeneízan el consumo** de todos los datasets en una sola forma (agregan
una columna `dataset`):
- `series_actual`: serie observada actual de granos + cemento + automotriz + patentamientos + acero + aves + leche + bovinos + demanda_energia + hidrocarburos + ventas_combustibles + escrituras_caba + icc + icg + datos_gob.
- `series_desest`: serie desestacionalizada de los nueve.

Y para el **carril diario** (BCRA, MAGyP, BCRD), una vista aparte que NO se mezcla con las mensuales:
- `series_diarias_actual`: serie observada de los datasets diarios (`reservas_pasivos`, `fob_granos`, `embi`, `ust`). Misma
  forma que `series_actual` (`dataset, serie, date, valor, estado, fuente, ingested_at`) pero
  `date` es fecha diaria real.

> **Para consumir los datos** (mapa completo de tablas → vistas, series por dataset y columnas
> de cada vista), ver **[`INTEGRATION.md`](INTEGRATION.md)**.

## Desestacionalización (Census X-13)

`etl/core/seasonal.py` arma un `.spc`, ejecuta el binario `x13as` (ruta en `X13PATH`) y lee
la tabla **d11**. Si `X13PATH`/el binario no están, **saltea con aviso** (no rompe el ETL;
útil para correr el resto en Windows y la desest en una VM Linux).

Corre el flujo **X-13ARIMA-SEATS**: preajuste **regARIMA** (modelo ARIMA automático vía
`automdl`) + **ajuste por días hábiles** (*trading-day*: las series son de flujo, un mes con más
días laborables produce/vende más) + detección de **outliers**, y descomposición **X-11** con
filtro estacional (leemos d11). Cada corrida recalcula la serie desestacionalizada **entera** (un
dato nuevo re-ajusta todos los meses).

### El cuadro por serie (`etl/series_desest.toml`)

Los parámetros de X-13 **no son globales: son por serie**, y salen del cuadro central
`etl/series_desest.toml` (lo lee `etl/core/desest_params.py`). Cada serie define:
- **`mode`**: `add` (aditivo, `transform=none`, admite ceros) · `mult` (multiplicativo,
  `transform=log`, requiere serie > 0) · `auto` (X-13 elige el modo por AIC).
- **`td`** (trading-day): `td1coef` (1 coef) · `td` (6 coef) · `none` (sin ajuste).
- **`seasonalma`**: filtro estacional del X-11 (`s3x5` estándar).
- **`easter`** *(opcional, default `0`)*: ancho del regresor de **Pascua**, en días previos.
  `0` = sin regresor, que es como corre todo el repo salvo `transferencias`. Semana Santa se
  mueve entre marzo y abril: su efecto **no es estacionalidad** —cae en un mes distinto según el
  año— así que el filtro estacional no lo puede sacar y queda entero en el irregular de marzo o
  de abril. Sólo declararlo cuando se midió que la serie lo tiene.

Parametrización actual (calibrada contra la referencia de cada serie, error ~0):

| Dataset | Series | `mode` | `td` | `seasonalma` | `easter` |
|---|---|---|---|---|---|
| granos | las 8 (`total` + 7 granos) | `add` | `none` | `s3x5` | — |
| automotriz | `produccion`, `expo` | `add` | `td1coef` | `s3x5` | — |
| automotriz | `ventas` | `auto` | `td` | `s3x5` | — |
| cemento | `despacho_nacional` | `mult` | `td` | `s3x5` | — |
| patentamientos | las 7 categorías | `auto` | `td1coef` | `s3x5` | — |
| transferencias | `autos` | `add` | `td1coef` | `s3x5` | **`1`** |
| acero | `acero_crudo` | `add` | `td1coef` | `s3x5` | — |
| aves | `faena` | `mult` | `td` | `s3x5` | — |
| leche | `produccion` | `add` | `td1coef` | `s3x5` | — |
| bovinos | `produccion` | `add` | `td1coef` | `s3x5` | — |
| demanda_energia | `no_residencial` | `add` | `td1coef` | `s3x5` | — |
| hidrocarburos | `gas` | `add` | `td1coef` | `s3x5` | — |
| hidrocarburos | `petroleo` | **`mult`** | **`none`** | `s3x5` | — |
| ventas_combustibles | `gasoil` | `add` | **`td`** | `s3x5` | — |
| ventas_combustibles | `nafta`, `glp` | `add` | `td1coef` | `s3x5` | — |
| ventas_combustibles | `asfaltos` | **`mult`** | **`td`** | **`s3x9`** | — |
| escrituras_caba | `compraventa` | `mult` | `td1coef` | `s3x5` | — |
| datos_gob | `ventas_supermercados`, `ventas_centros_compras` | `mult` | `td` | `s3x5` | — |
| datos_gob | `expo_total`, `impo_total` | `mult` | `td1coef` | `s3x5` | — |
| datos_gob | `saldo_total` | *sin X-13*: puede ser negativo; desest = expo − impo (ajuste indirecto) | — | — | — |
| comex | las 6 de cantidad | `mult` | `td1coef` | `s3x5` | — |

> **patentamientos** aún no tiene referencia de calibración: `mode=auto` deja que X-13 elija
> add/mult por AIC. Con la fuente DNRPA la desest arranca en **2018-01** (`start` en el cuadro;
> con SIOMAA era 2022-12, por el informe pago de nov-2022). Cada serie se ajusta hasta su
> propio último mes: `total_mercado` (agregado) suele ir uno o más meses adelante del detalle
> (microdatos). Revisar modo y outliers elegidos (`--x13-out`): el tramo incluye 2018-2019 y
> la cuarentena de 2020.

> **transferencias es la única serie del repo con regresor de Pascua**, y ahí está el 100% de
> la calibración: `add + td1coef + s3x5` sin Pascua se queda en **0,98%** de error medio (9,26%
> máx), y con `easter[1]` cae a **0,0000%** (0,0002% máx sobre 380 meses). El residuo sin Pascua
> caía todo en marzo y abril — 2002-03, 2002-04, 1996-04, 1995-04, 2005-03… — que es exactamente
> donde se mueve Semana Santa. El **ancho** importa tanto como el regresor: `easter[8]` deja
> 0,79% y `easter[15]` 0,97%, o sea casi lo mismo que no ponerlo. Tiene sentido físico: transferir
> un auto es un trámite presencial en un registro seccional, y una semana con dos feriados y
> mucha gente de viaje se ve en el conteo del mes.
>
> Ojo con la referencia: `transfer_autos.xlsx` tiene **cuatro eneros mal** (ver *La fuente de
> transferencias*), así que el d11 que produce el ETL —que corre sobre el dato correcto de la
> DNRPA— no coincide con la planilla alrededor de esos meses, y no tiene que coincidir. En los
> 376 restantes la diferencia es 0,32% media. Con el MISMO insumo reproduce exacto.

> **acero** está calibrado contra la referencia (`Acero.xlsx`, columna `desest`): `add` +
> `td1coef` + `s3x5` reproduce el d11 con error ~0 (máx 0.001% sobre 401 meses). En `auto`
> X-13 converge al mismo modelo.

> **aves** es multiplicativa (`mult`). `mult` + `td` + `s3x5` es lo que **más se acerca** a la
> referencia (`Aves.xlsx`), pero **no la reproduce exacto**: ~0.26% de error medio (1.73% máx
> sobre 545 meses). La referencia se hizo con un método algo distinto del x13as del repo.

> **leche** está calibrada contra la referencia (`leche.xlsx`): `add` + `td1coef` + `s3x5`
> reproduce el d11 con error ~0 (máx 0.0002% sobre 137 meses). Los valores son **litros**
> (~9 dígitos): el núcleo envuelve las líneas del `.spc` por ancho de caracteres (`MAX_LINEA`)
> para que X-13 no parta un número — si no, una línea de 10 valores grandes desborda su límite.

> **bovinos**, como aves, **no reproduce exacto** la referencia (`Bovinos.xlsx`): `add` +
> `td1coef` + `s3x5` es lo que más se acerca (~0.29% medio, 3% máx sobre 341 meses). La
> referencia se hizo con un método algo distinto del x13as del repo.

> **demanda_energia** está calibrada contra la referencia (`energia.xlsx`, columna `desest`):
> `add` + `td1coef` + `s3x5` reproduce el d11 con error ~0 (medio 0.0000%, máx 0.0001% sobre
> 257 meses). La serie observada empalma `energia.xlsx` (2005→2022) con CAMMESA (2023→), contigua.
> Fuente en MWh → se guarda en GWh (÷1000); `no_residencial` = Demanda No Residencial + Demanda
> No Estacionalizada. Guión de calibración: `scripts/calibrar_demanda_energia.py`.

> **hidrocarburos** se calibra contra la columna `desest` de `petroleo.xlsx` / `Gas.xlsx`, con
> **una ventana de comparación por serie** (recalibrado 2026-12, con el CKAN como fuente de 2009
> en adelante). La referencia se calculó sobre el observado del Excel, y el nuestro es el CKAN
> desde 2009: la brecha está en el insumo, no en la receta. **gas** coincide con el Excel
> (±0,01% anual en 2009-2021, salvo 2017) y se mide en 1996-2018; **petroleo** del CKAN corre
> +1,0% arriba ya en 2009 y +1,9% en 2018, así que sólo 1996-2008 (los dos observados son el mismo
> Excel) mide la receta. En esas ventanas: **gas** `add` + `td1coef` + `s3x5` da 0.040% medio
> (0.55% máx; 0.095% en el período completo) y **petroleo** `mult` + `none` + `s3x5` da 0.129%
> medio (0.67% máx; 0.916% en el período completo), contra 0.192% (0.96% máx) del `add` anterior.
>
> Tres resultados del barrido que valen la pena:
> - **gas reproduce exacto sobre su propio insumo.** Con el observado del Excel (el mismo de la
>   referencia) en vez del empalme, `add` + `td1coef` + `s3x5` da 0.0000% medio y máximo en los
>   367 meses: todo el error de gas que queda es del CKAN, no de X-13.
> - **gas NO es multiplicativa.** Parece que debería serlo (producción, siempre positiva, pico
>   estacional grande), pero `mult` es 8x peor: 0.32% medio y 8.10% máx. El pico de invierno lo
>   manda el clima y el parque de usuarios, no el nivel de producción: es aditivo.
> - **petroleo es `mult` y no lleva trading-day.** `mult` le gana a `add` en todos los tramos y
>   con los dos insumos (sobre el Excel: 0.120% contra 0.218% medio, 0.58% contra 2.95% máx).
>   `none` gana claro contra `td1coef` (0.129% vs 0.262% medio, 0.67% vs 3.63% máx): su perfil
>   estacional es de −1.6% invierno/verano una vez sacado el calendario, o sea plano. Un pozo no
>   cierra los domingos. Guión: `scripts/calibrar_hidrocarburos.py`.

> **ventas_combustibles** tiene el caso más interesante del cuadro: **`gasoil_mas_nafta` NO se
> ajusta directo, se DERIVA sumando `gasoil` + `nafta` ya ajustadas** (ajuste indirecto). Las dos
> componentes tienen estacionalidad **opuesta** —nafta pica en enero-febrero y diciembre por
> vacaciones (amplitud 19,1%), gasoil hace lo contrario con valle en enero y pico en noviembre por
> cosecha (9,6%)— y al sumarlas en crudo se cancelan: el agregado queda en 7,1%. Correr X-13 sobre
> el total rompería la identidad `gasoil_mas_nafta = gasoil + nafta` (mismo motivo por el que comex
> no ajusta su índice de valor) y, con componentes que se cancelan de forma imperfecta, suele
> dejar estacionalidad residual. La identidad se cumple **exacta** en los 199 meses.
>
> `gasoil` lleva `td` de 6 coeficientes y no `td1coef` porque con éste M3 se va arriba de 1 y el Q
> sube de 0,50 a 0,61. `nafta` lleva `td1coef` **aunque no sea el de menor Q**: `add+td` da 0,30
> contra 0,37 pero trae **estacionalidad móvil**, y `mult+td` deja M2 fuera de rango — `add+td1coef`
> es la mejor configuración *limpia*. Elegir por Q a secas habría metido una serie con el patrón
> estacional a la deriva.
>
> **`glp` se ajusta pero es la más débil, y hay que saberlo.** Tiene la estacionalidad más fuerte
> y menos discutible (pico en julio, valle en enero, amplitud 67,2%, F=225,9\*\*), pero **ninguna**
> de las 30 configuraciones probadas queda limpia: todas reportan estacionalidad móvil y dejan M3
> y M5 arriba de 1. El patrón se mueve de verdad: en 15 años se expandió la red de gas natural y
> hogares que calefaccionaban con garrafa pasaron a gas de red, lo que corre el perfil estacional
> del GLP año a año. Q=0,77 sigue debajo del umbral, así que es usable, pero es la de menor
> calidad de las tres.
>
> **`glp` es gas licuado de petróleo** (butano + propano, en toneladas): garrafa y granel, **no**
> el gas natural de red. El gas de red vive en la familia `gas`, se mide en miles de m3 y no entra
> en ningún total.

> **escrituras_caba** es la serie **más estacional del repo** y por eso se ajusta, aunque el
> pedido original haya sido "cantidad por ahora". Con el efecto calendario removido, enero está
> **43% abajo** de la tendencia y diciembre **34% arriba** (amplitud 71%; el pico de invierno del
> gas, para comparar, es 6,4%). Diciembre→enero cae ~55% en crudo **todos los años**; en la serie
> ajustada esos mismos pasos dan −1,0%, −15,1%, +1,6% y +4,4%. En enero-2026 el crudo marca
> −55,2% y el ajustado **+4,4%**: signo opuesto. El ajuste saca el 66% del ruido mensual (desvío
> del m/m: 24,9% → 8,6%). Leer esta serie cruda mes contra mes no es impreciso, es engañoso.
>
> `mult` no es preferencia: en aditivo X-13 reporta *"moving seasonality present"*, la firma de
> forzar aditivo sobre una serie multiplicativa. Diagnósticos con `mult` + `td1coef` + `s3x5`:
> **IDENTIFIABLE SEASONALITY PRESENT**, F de estacionalidad estable **53,134\*\***,
> Kruskal-Wallis p=0,000%, sin estacionalidad móvil, los 11 estadísticos M dentro de la región de
> aceptación (M7=0,223, Q=0,25). **Sin referencia de calibración**: el Colegio publica el conteo
> crudo, así que los parámetros son los que los diagnósticos de X-13 señalan como correctos, no
> los que reproducen un número oficial. El agujero de la cuarentena no rompe el ajuste (X-13
> detecta LS en 2020.Mar y AO en abril, mayo y julio) y el d11 conserva el 7 de abril-2020: el
> ajuste saca estacionalidad, no outliers.

> **Guard de ceros:** aunque el cuadro diga `mult`/`auto`, si la serie tiene algún valor ≤ 0
> (p.ej. `produccion` en **abril-2020**, COVID: producción 0) el núcleo la fuerza a **aditivo**
> (el X-11 multiplicativo/log no admite ceros).

Cada fila desestacionalizada guarda en **`parametros`** (jsonb) lo usado:
`{metodo, modo, transform, regarima, automdl, outliers, trading_day, seasonalma, tabla,
n_meses, arima}` — `arima` es el modelo que eligió automdl (ej. `(1 1 1)(0 1 1)`), parseado del
`serie.html` (la build HTML no genera `.udg`) anclando en "Final automatic model choice".

### Agregar una serie o un dataset nuevo

Todo se declara en `etl/series_desest.toml` (ver su header):
- **Serie nueva** en un dataset existente → sumá su nombre a `desest` del dataset (debe existir
  en la tabla) y, si difiere del default, agregá un `[<dataset>.overrides.<serie>]`.
- **Dataset nuevo** → un bloque `[<dataset>]` con `table`, `desest` y sus parámetros default.

De esta forma se pueden seguir agregando series para descargar y desestacionalizar sin tocar el
código del núcleo.

### Recalcular la desest (`redesest`)

`python -m etl redesest` recalcula la serie desestacionalizada de cada dataset **desde el
histórico que ya está en la base** (lee `<tabla>_actual`), **sin bajar nada de la web**. Corre
los datasets de corrido. Útil después de cambiar el cuadro.

```bash
python -m etl redesest                 # todos los datasets del cuadro (UPSERT, pisa en el lugar)
python -m etl redesest --clean         # borra las filas 'desestacionalizado' y las regenera
python -m etl redesest granos cemento  # solo esos
python -m etl redesest --x13-out ~/x13_out
```
- **Por default (UPSERT)** pisa cada `(serie, date)` en el lugar; conserva la continuidad por
  fila. Es lo mismo que hace el `run` mensual al final.
- **`--clean`** borra primero (`DELETE ... WHERE estado='desestacionalizado'`) y regenera
  (rebuild limpio): sirve para pizarra limpia y para borrar series huérfanas que salieron del
  cuadro. **Seguridad:** si falta `X13PATH`/el binario, aborta **sin borrar nada**.

**Guardar la salida de X-13 (para auditar / ajustar la serie):** agregá `--x13-out DIR` a
cualquier `run` o a `redesest`. Guarda en `DIR/<serie>/` el corrido completo de `x13as`: el
`serie.html` (modelo elegido, factores estacionales, diagnósticos M/Q), las tablas `serie.d10`
(factores estacionales), `serie.d11` (desest), `serie.d12` (tendencia), `serie.d13` (irregular)
y el `serie.spc` usado. Ej.: `python -m etl redesest automotriz --x13-out ~/x13_out`.

## Parsear meses: usar `etl/core/meses.py`

Las fuentes escriben los meses de todas las formas posibles y **septiembre es el problemático**:
`septiembre`, `setiembre`, `sept`, `sep` y `set`, las cinco vistas en documentos reales del repo.

Hasta agosto de 2026 cada dataset tenía su propio mapa —siete en total— y cada uno cubría un
conjunto distinto. No era duplicación inofensiva: se estaban rompiendo en lugares diferentes.

```
patentamientos:  "Sep.2026" OK   "Set.2026" OK   "Sept.2026" NO MATCHEA
utdt:            "sep-26"   OK   "set-26"   NO MATCHEA   "sept-26"  OK
granos:          sólo "SEPTIEMBRE" (sin "SETIEMBRE")
```

Y el modo de falla es el peor: **no explota, no matchea**. El mes no aparece, la serie se queda
quieta y nadie se entera hasta mirar el dato a mano.

```python
from etl.core import meses

meses.numero("Sept")       # 9   (tolera mayúsculas, acentos y punto final)
meses.numero("SETIEMBRE")  # 9
meses.anio_2d(26)          # 2026

# Para armar un regex, SIEMPRE con el helper y nunca con "|".join(...) a mano:
rx = re.compile(meses.alternancia(formas="cortas") + r"\.?\s*(\d{4}|\d{2})", re.IGNORECASE)
```

**Por qué `alternancia()` y no un `"|".join(...)`.** En un alternador de regex gana la primera
rama que matchea, no la más larga. Si `sep` va antes que `sept`, el texto "Sept.2026" matchea
`sep`, deja un `t` colgado y el regex falla entero. `alternancia()` ordena de más larga a más
corta, así que la regla queda escrita una sola vez y no se puede reintroducir el bug.

`formas` separa nombres completos (`largas`) de abreviaturas (`cortas`) porque hay parsers que
necesitaban la distinción: el parser de SIOMAA de `patentamientos` (retirado del código en
nov-2026; la fuente nueva, la DNRPA, trae fechas ISO) probaba primero el encabezado abreviado con año de dos
dígitos (`JUN.26`) y sólo después el título con nombre completo y año de cuatro.

> Migrados: `utdt` (icc/icg). Faltan `acero`, `aves`, `cemento`, `granos` y
> `automotriz`, que tienen su mapa propio y hoy funcionan; conviene migrarlos al tocar cada ETL
> y verificando contra la base, no todos de una.

## Bajar de la fuente: usar `etl/core/http.py`

Las fuentes del Estado fallan de **dos formas** distintas y las dos son transitorias:

1. **Cortan por volumen** y devuelven 403/429/5xx. En el backfill de `compras_granos`, tras
   ~700 páginas seguidas MAGyP empezó a devolver 403 en TODO, índices incluidos.
2. **No completan la conexión** y el request muere por timeout.

El 18 de agosto de 2026 la corrida de `granos` murió por la segunda: `ConnectTimeout` de 60 s
contra `www.magyp.gob.ar`. `compras_granos`, contra el MISMO host y dos horas antes, había
bajado sus páginas sin problema — o sea que la fuente estaba viva y el ETL falló igual.

Lo importante es que `compras_granos` YA tenía reintentos y tampoco lo habría salvado: su loop
miraba `resp.status_code`, y en un fallo de red la excepción se levanta **antes de que exista
una `Response`**. Reintentar por código de estado cubre el caso 1 y deja el caso 2 afuera.

```python
from etl.core import http

r = http.fetch(url, headers=HEADERS, timeout=TIMEOUT, verify=False)
r.raise_for_status()   # NO hace falta: fetch() ya lo llamó
blob = r.content
```

`fetch()` hace 4 intentos con backoff 5/10/20 s, reintentando tanto por estado (403, 429, 5xx)
como por error de red (`ConnectionError` y `Timeout`, que entre las dos cubren `ConnectTimeout`
y `ReadTimeout`). Devuelve la `Response` ya validada con `raise_for_status()`.

**El 404 no se reintenta y llega como `HTTPError`**, a propósito: no es un corte, es una página
que no existe, y aguas abajo eso es una señal. `compras_granos.load_history` lo usa para saltear
semanas que el índice linkea pero la fuente nunca publicó, y `automotriz.download_pdf` para
saber que el informe del mes todavía no salió.

**`verify` es `True` por default** aunque casi todas las fuentes `.gob.ar` necesiten `False`: si
alguien agrega un call site y se olvida del parámetro, el error es quedarse corto de permisivo y
no aflojar TLS sin querer.

**Qué NO pasa por acá, a propósito:**

- Los **probes HEAD** que preguntan "¿existe esta URL?" y tienen un camino alternativo cuando la
  respuesta es no (`automotriz.prensa_filename`, `leche._resolve_url`, `bovinos._resolver_xls`).
  Reintentar adentro de un barrido multiplica el peor caso por el largo del barrido:
  `automotriz.find_prensa` mira hasta 60 ids, y a 4 intentos × 90 s un caído de ADEFA pasaría de
  ~2 minutos a **~6,6 horas**. El barrido ya tolera que un id no conteste.

**El costo:** con la fuente realmente caída, una corrida ahora tarda minutos en vez de segundos
antes de fallar. El peor caso por corrida va de 4,6 min (`granos`) a ~28 min (`compras_granos`,
que encadena índice + semanas). El margen más ajustado es `reservas_pasivos`: 8,6 min contra las
6,5 h que separan sus dos corridas diarias. La corrida sigue fallando y mandando el mail cuando
la fuente está caída de verdad — reintentar no es esconder.

## La fuente de automotriz (ADEFA)

`etl/datasets/automotriz/source.py` baja el informe mensual y, con `pdfplumber`, lee las 3
cifras del mes (Producción Nacional / Exportaciones / Ventas a Concesionarios) de la tabla
**"Comparativo"**. Hay **dos canales con el mismo PDF**:

| Canal | URL | Rol |
|---|---|---|
| Estadísticas | `.../upload/estadisticas/resumen-<YYYY>-<MM>-es.pdf` | primario; el mes está en la ruta, un mes no publicado da 404 |
| Prensa | `.../es/prensa-archivo?id=<N>` | respaldo; ADEFA lo sube **antes**, adelanta el dato ~1 mes |

Los dos traen los **mismos números**: verificado 9 de 9 valores idénticos en abril, mayo y
junio de 2026. Por eso el respaldo entra con el mismo `estado='provisorio'` y, cuando
estadísticas publica el mes, el valor coincide y queda `sin_cambios`. La procedencia se
distingue en `fuente`, que guarda la URL usada. Se desactiva con `--no-prensa-fallback`.

**El `id` de la gacetilla es un contador, no un mes.** Entre el informe de octubre (288) y el
de noviembre (294) de 2025 hay cinco ids que son otra cosa, y varios devuelven
`application/octet-stream` sin ser PDF. Se descubre por `HEAD` leyendo el `Content-Disposition`
y matcheando el nombre del mes; nunca por aritmética. El `HEAD` importa: cada informe pesa
~3,7 MB y el barrido mira decenas de ids sin bajar un byte de cuerpo.

### La columna del mes se lee del encabezado, no por posición

El comparativo declara arriba el orden de sus columnas:

```
Jun 2026  Jul 2026  Var. %  Jul 2025  Var. %  Acumulado Acumulado Var. %
Producción Nacional  37.029  31.189  -15,8%  37.112  -16,0%  287.590  235.847  -18,0%
```

Antes se tomaba el 2º entero de la fila. Funcionaba **por accidente del layout**: si ADEFA saca
la columna del mes anterior, ese 2º entero pasa a ser `Jul 2025` — el mismo mes del año
anterior, un número plausible que se guardaría como si fuera del año en curso, sin excepción ni
aviso. Ahora se busca la columna rotulada con el (mes, año) pedido y, si no está, se corta con
`FormatoInesperado` en vez de adivinar. Es la doble guarda del canal de prensa: el nombre del
archivo tiene que nombrar el mes **y** el encabezado tiene que declararlo.

> Septiembre se abrevia **`Sept`** en ese encabezado, no `Sep` ni `Set`.

## La fuente de patentamientos (DNRPA: agregado + microdatos)

> **Cambio de fuente (nov-2026), HECHO en la base el 2026-11-24.** Desde noviembre de 2026 la
> fuente es la DNRPA en lugar del "Informe de Mercado 4W" de SIOMAA, que quedó detrás de un
> reCAPTCHA v3 imposible de automatizar desde el servidor. Mismas 7 series y mismos segmentos.
> Medido contra SIOMAA (2022-01..2026-09, sobre el microdato): **~1,2-1,3% arriba** (autos
> +1,2%, comercial liviano +1,3%, comercial pesado +3,0%, otros pesados -0,7%; correlación de
> las variaciones mensuales 0,9998 en el total).

### Regla de fuentes: el total del agregado, el detalle del microdato

| Serie | Recurso | `fuente` |
|---|---|---|
| `total_mercado` | agregado de inscripciones iniciales (total país, suma de provincias), **todo** el histórico | `dnrpa agregado inscripciones iniciales` |
| las 6 de detalle | microdatos clasificados con el mapeo | `dnrpa inscripciones iniciales` |

- **Una sola fuente por serie, en todo el histórico**: `total_mercado` no tiene salto de nivel.
  Queda **~0,4% arriba** de la suma de los 4 segmentos del microdato (105 meses: media +0,40%,
  de +0,10% a +1,21%; los diciembres ~1%; 2018-02 -1,53%, ver excepciones), porque el
  agregado incluye los tipos que el mapeo excluye. Al pasar a esta regla el total subió eso
  (2026-08: 45.060 -> 45.286; 2026-09: 50.299 -> 50.546). Por lo mismo, `autos_cl_cp +
  otros_pesados` ya no da exactamente `total_mercado`.
- **El agregado sale antes**: ~2 días después del cierre (oct-2026 estaba el 2026-11-02); el
  microdato ~1 semana, y llegó a tardar 5-10 semanas. Un mes que está en el agregado y no en
  el microdato carga **sólo `total_mercado`**; el detalle de ese mes es *no publicado* (no
  falla, no bloquea). El detalle termina antes que el total, y está bien.
- Los dos recursos son independientes: si uno se cae (red, API, formato) la corrida falla,
  pero el otro se carga igual.
- El `total_mercado` viejo del microdato (2018-01..2026-09) queda en la tabla como historia
  (append-only): en `_actual` gana el del agregado, más nuevo.

### Recursos y descubrimiento

`etl/datasets/patentamientos/source.py` usa la API CKAN de `datos.jus.gob.ar`:

- `package_show?id=inscripciones-iniciales-de-autos`: un **ZIP por año** desde 2018 (un CSV por
  mes adentro; el del año corriente trae los meses publicados hasta la fecha) y el CSV del
  último mes (`...-AAAAMM.csv`). Las URLs llevan el id del recurso y cambian cuando la DNRPA
  lo rehace: se descubren siempre por la API.
- `package_show?id=estadistica-de-tramites-de-automotores`, recurso "inscripciones iniciales de
  automotores": total mensual por provincia desde 2000 (`tipo_vehiculo = 'Automotores'`). Es la
  fuente de `total_mercado` (desde 2018-01) y el control del conteo del microdato.

### Conteo y mapeo

- **Una fila = una inscripción inicial.** No se pondera por `titular_porcentaje_titularidad`:
  el conteo simple de filas reproduce el agregado de la DNRPA (2022-2026: desvío medio +0,01%,
  máximo 0,09%).
- **El mes es `tramite_fecha`.** De cada archivo sólo cuentan las filas de su propio período
  (el año del ZIP, el año y mes del CSV) y desde 2018-01; las demás se descartan y se informan.
  En los archivos 2018-01..2026-09 no hay ninguna.
- Se excluyen los trámites que no son una venta de 0km (auto clásico, subasta form. 05,
  inscripción por dictamen/oficio; ~28 filas por mes).
- El segmento sale del par **(tipo_codigo, tipo_descripcion)**: los códigos no son únicos (el 30
  es "ACOPLADO" y "FURGONETA"). Encima van overrides por marca/modelo: chasis livianos (Hilux,
  Ranger, Sprinter, Daily...) a comercial liviano, ómnibus por marca a comercial pesado, Etios
  Aibo a comercial liviano. Los patrones de modelo van con borde de palabra (`\b`), así KAMA
  no matchea KAMAZ ni T60 una grúa XCMG XCT60. Se excluyen además cuatriciclos, areneros, casas rodantes, trailers
  livianos y UTV.
- La suma de los 4 segmentos (`total_detalle` en `parametros`) **no** es el total de filas,
  y tampoco se guarda como `total_mercado`: ese sale del agregado.

El mapeo es **dato, no código**: `etl/datasets/patentamientos/mapping.toml` (versión, trámites,
overrides, umbral) y `mapping_types.csv` (segmento por par, con la regla que lo generó). La
versión (`2026.11.2`) va en `parametros.mapeo_version` de cada fila; cambiarla en cualquier
cambio del mapeo.

**Un tipo o trámite desconocido no desaparece en silencio**: se lista en la salida con su
volumen y ejemplos de marca/modelo. Si en un mes supera `max(10 filas, 0,05% del mes)`, ese mes
**no se carga** y la corrida falla (exit 1 + mail). El umbral deja pasar la cola larga de
carrocerías escritas a mano (~1-3 filas, efecto <0,05%) y corta un tipo nuevo con volumen real
(cientos de filas). Se resuelve agregando el par a `mapping_types.csv` y subiendo la versión.

### Control contra el agregado

Cada mes del detalle se compara con el agregado de la DNRPA de dos formas. **Conteo**: TODAS
las filas del microdato (incluidas las excluidas y desconocidas) contra el agregado. Es lo que
dice si el archivo vino completo:

| Desvío | Acción |
|---|---|
| hasta 0,2% | nada |
| 0,2% a 0,5% | aviso en la salida; se carga |
| más de 0,5% | el mes **no se carga** y la corrida falla |
| mes sin agregado | aviso; se carga |

Hay 4 **excepciones medidas** en `config.AGG_EXCEPCIONES` (2018-02 +1,71%, 2018-06 -0,80%,
2018-07 -0,62%, 2021-02 -0,56%), con su propio tope. Son ZIPs viejos que la DNRPA no volvió
a armar, comparados con un agregado que sí siguió revisando. El desvío está repartido en todas
las provincias, así que no es un error de conteo. Otros 13 meses de 2018-2020 dan entre -0,2%
y -0,4% (sólo aviso).

**Brecha del detalle**: agregado / suma de los 4 segmentos - 1 (`brecha_agregado` en
`parametros`). No es error de conteo sino el peso de los tipos excluidos: normal entre +0,1% y
+1,2%. Fuera de la banda `config.BRECHA_MIN..BRECHA_MAX` (0%..+1,5%) se **avisa** y se carga
igual (el total no depende del detalle; un tipo nuevo con volumen ya lo corta el umbral de
desconocidos). Las 4 excepciones medidas no avisan.

### Rezago y revisiones

- El microdato de un mes sale **~1 semana** después del cierre, y llegó a tardar **5-10
  semanas**. Un mes que todavía no está es *no publicado*: no es falla, igual que en cemento. Un
  mes que falta **antes** del último publicado es un hueco, y eso sí falla.
- El mes en curso nunca se carga.
- **La DNRPA revisa archivos ya publicados.** El ZIP de 2024 se rehízo el 2025-03-20, y los de
  2025 y 2026 el 2026-10-07. Por eso `run` relee siempre el año corriente **y el anterior**,
  más cualquier ZIP anual que CKAN marque como modificado en los últimos 45 días
  (`config.REVISION_DIAS`). `insert_if_changed` guarda la revisión como un snapshot
  `definitivo` nuevo, y en `_actual` gana el más reciente. Si nada cambió, no escribe.
  Los años leídos pueden venir salteados (p.ej. 2021, 2025 y 2026): los huecos se buscan sólo
  dentro de esos años, no en los que no se leyeron.
- El agregado sale antes que el microdato: el 2026-11-02 ya traía oct-2026 y el microdato no.
  Ese mes carga sólo `total_mercado` (ver *Regla de fuentes*).
- El agregado es un solo CSV con todo el histórico: `run` snapshotea todos sus meses desde
  2018-01 en cada corrida, así una revisión vieja del total también entra. Un mes que falta
  antes del último del agregado es hueco (falla, sólo para el total).

### Recarga del histórico y reemplazo de SIOMAA

Hecho el 2026-11-24 (total del agregado 2018-01..2026-10, detalle del microdato
2018-01..2026-09; el detalle SIOMAA de oct-2026 se purgó). El orden, para rehacerlo:

```bash
# 1. Recarga DNRPA + X-13. Los 'definitivo' nuevos ganan en _actual.
python -m etl patentamientos load-history --x13-out ~/data/etls/x13_patentamientos
# 2. Purga de SIOMAA: primero ver qué borraría, después backup + borrado.
python -m etl.datasets.patentamientos.purge_siomaa
python -m etl.datasets.patentamientos.purge_siomaa --yes
# 3. Sólo si el paso 2 lo pide al terminar ("siguiente paso: ... redesest"):
python -m etl redesest patentamientos
```

Hecho el 10-dic-2026: el cron de patentamientos pasó a diario (`0 13 * * *`) y se aplicaron los
umbrales nuevos de `etl/schema_control_salud.sql` (80, 75).

- **`load-history`** es explícito e idempotente. Escribe `estado='definitivo'` con la `fuente`
  de cada recurso (ver *Regla de fuentes*), y la URL del recurso (y en el detalle la versión
  del mapeo y los controles contra el agregado) en `parametros`. En `_actual`, `definitivo`
  gana a `NULL`, y entre dos `definitivo` gana el más nuevo: la DNRPA tapa a SIOMAA sin borrar
  nada. Una clave cuya fila vigente no es de la fuente DNRPA esperada para su serie se inserta
  aunque el valor coincida, para que quede bien rotulada.
  - **Antes de X-13** falla, sin desestacionalizar, si algún mes no se cargó, si
    `total_mercado` (agregado) o el detalle (microdato) no cubren 2018-01..su propio último mes
    sin huecos, o si queda vigente en `_actual` alguna fila de otra fuente que el purge no
    puede borrar (p.ej. un total SIOMAA de un mes que el agregado todavía no trae: esperar y
    volver a correr). Si lo único que queda es detalle SIOMAA **posterior** al último mes del
    microdato, no falla: no desestacionaliza y pide `purge_siomaa --yes` + `redesest`.
  - Después desestacionaliza **siempre** sobre la serie DNRPA entera; un salteo de X-13 por
    huecos es falla. Al final falla si queda en `_desest` alguna fila que este ajuste no
    reescribió.
- **`purge_siomaa`** rompe a propósito la regla append-only. "DNRPA" son las dos fuentes
  (agregado y microdato): no borra ninguna. **Se niega a correr** si `total_mercado` o el
  detalle no cubren 2018-01..su último mes sin huecos, si queda en `_actual` alguna fila
  vigente de otra fuente que no sea detalle posterior al último mes del microdato, o si hay
  observados de `total_mercado` de otra fuente posteriores al último mes del agregado
  (borrarlos acortaría el total). El detalle SIOMAA posterior al último mes del microdato **sí**
  se borra: la serie de detalle termina antes, y eso está aceptado. O sea: no corre antes de
  `load-history`. Sin `--yes` sólo
  muestra qué borraría. Con `--yes`, en una sola transacción, bloquea la tabla
  (`LOCK ... IN EXCLUSIVE MODE`, con `lock_timeout` de 30 s: si el cron la tiene, aborta sin
  tocar nada y se reintenta), vuelve a chequear, vuelca toda la tabla a
  `~/data/etls/backups/etl_patentamientos_<fecha>.csv`, verifica la cantidad de filas y recién
  ahí borra los observados que no son DNRPA y las desest de fechas sin observado DNRPA. Backup y
  borrado ven el mismo snapshot. El backup queda con `fsync` (archivo y directorio) antes del
  commit del borrado. Al terminar dice si hace falta `redesest`: sí cuando queda alguna desest
  anterior a la serie DNRPA (más vieja que el primer snapshot DNRPA de su mes, o de un mes sin
  observado DNRPA), sin importar si borró desest o no.
- **Deshacer el purge** (repone sólo las filas del backup cuyo `id` ya no está, ids incluidos;
  no borra nada, así que lo escrito después del purge se conserva; si una desest repuesta choca
  con una desest nueva del mismo mes, queda la nueva). `id` es `GENERATED ALWAYS`, por eso pasa
  por una tabla temporal (`on commit drop`); la secuencia no se toca porque ya va por delante de
  todos los ids del backup. El comando exacto sale impreso al terminar el purge. Toma la conexión del mismo entorno que el ETL (`DATABASE_URL`, o `PG*` con
  `POSTGRES_*` de respaldo); la contraseña se lee del entorno al ejecutar y nunca se imprime:

  ```bash
  PGHOST="${PGHOST:-$POSTGRES_HOST}" PGPORT="${PGPORT:-${POSTGRES_PORT:-5432}}" \
  PGUSER="${PGUSER:-${POSTGRES_USER:-postgres}}" PGDATABASE="${PGDATABASE:-${POSTGRES_DB:-postgres}}" \
  PGPASSWORD="${PGPASSWORD:-$POSTGRES_PASSWORD}" psql -v ON_ERROR_STOP=1 ${DATABASE_URL:+"$DATABASE_URL"} <<'SQL'
  begin;
  create temp table r (like etl_patentamientos) on commit drop;
  \copy r from '/home/jmt/data/etls/backups/etl_patentamientos_AAAAMMDD_HHMMSS.csv' with csv header
  insert into etl_patentamientos overriding system value
    select r.* from r where not exists (select 1 from etl_patentamientos t where t.id = r.id)
    on conflict do nothing;
  commit;
  SQL
  ```
- **Guarda de `run`**: mientras `total_mercado` (agregado) no cubra 2018-01..su último mes o
  el detalle (microdato) 2018-01..el suyo sin huecos, quede en `_actual` alguna fila vigente
  que no es de la fuente DNRPA esperada para su serie (en cualquier fecha; un detalle SIOMAA
  posterior al último mes del microdato se resuelve con `purge_siomaa`), o quede alguna desest
  anterior a la serie DNRPA (su `ingested_at` es más viejo que el primer snapshot de la fuente
  esperada de su (serie, mes), como las del ajuste SIOMAA o las del total sobre el microdato;
  no depende de `start` en `series_desest.toml`), `run` **no carga nada** y falla pidiendo la
  recarga. Si cargara sólo su ventana, la serie quedaría con dos fuentes y un salto de nivel
  en el medio. Que el detalle termine antes que el total **no** la dispara.

## La fuente de transferencias (DNRPA)

`etl/datasets/transferencias/source.py` consulta el **Boletín Estadístico** de la DNRPA
(`tram_prov.php`), que devuelve el cuadro anual de trámites: 24 provincias x 12 meses más la
fila TOTAL. Se guarda **sólo el total país**.

### Un request trae el año entero, y el formulario POST anda por GET

La página declara `<FORM METHOD=POST>`, pero el PHP lee los parámetros por `$_REQUEST`: la
misma consulta por query string devuelve el mismo HTML. Se usa GET a propósito, para pasar por
`etl/core/http.py` y heredar sus reintentos con backoff en vez de escribir un POST a mano sin
tolerancia a un corte. Como un request cubre 12 meses, la ventana se agrupa por año (mismo
criterio que `hidrocarburos`): no hay nada que ahorrar pidiendo menos.

### Un mes sin publicar viene como 0

La tabla siempre tiene las 12 columnas; los meses que todavía no salieron valen `0`. Un cero no
es un dato: en 380 meses el mínimo del total país es **18.034** (abril-2020, cuarentena) y el
siguiente más bajo 33.874 (diciembre-2001). Así que el 0 se descarta y el mes queda como *no
publicado*; cargarlo dejaría ceros al final de la serie y arrastraría el ajuste.

Como control de lectura se verifica que **los 12 meses sumen la columna `Total`** del propio
cuadro, y la fila TOTAL se busca por su etiqueta y no por posición. Si algo no cierra, se corta:
es la señal de que el layout cambió.

### Todo entra como `provisorio`

La DNRPA no marca ningún mes como cerrado. Los registros seccionales siguen informando después
del cierre y el cuadro se corrige hacia arriba: agosto-2026 pasó de 155.246 a 155.717 (+0,3%)
entre la planilla de referencia y la lectura del 02-sep, mientras los 375 meses anteriores no se
movieron ni un trámite. Revisa el último mes, y sólo ése. Sin señal de la fuente, llamar
`definitivo` a un valor sería inventarlo.

### La planilla de referencia tiene CUATRO meses mal

`transfer_autos.xlsx` está en `data/` como referencia de calibración de X-13, **no** como fuente
de datos. Contrastada mes a mes contra el cuadro de la DNRPA (380 meses, 1995-01..2026-08),
difiere en cinco, y cuatro son un error de la planilla:

| Mes | Planilla | DNRPA | Diferencia |
|---|---|---|---|
| 2000-01 | 7.603 | 107.603 | −100.000 |
| 2008-01 | 33.191 | 133.191 | −100.000 |
| 2014-01 | 63.033 | 163.033 | −100.000 |
| 2021-01 | 32.640 | 132.640 | −100.000 |
| 2026-08 | 155.246 | 155.717 | +471 (revisión legítima) |

Las cuatro primeras son **exactamente** −100.000: se perdió el dígito de las centenas de mil de
un número de 6 cifras. Y las cuatro caen en **enero**, que es el pico estacional de la serie.
Que el equivocado sea la planilla y no el sitio lo cierran tres cosas: el cuadro de la DNRPA
cuadra su propio total anual con esos valores, los meses vecinos hacen absurda la caída
(dic-1999 79.954 → ene-2000 7.603 → feb-2000 64.306) y los 375 meses restantes coinciden dígito
a dígito. El ETL toma el dato de la DNRPA, así que la serie cargada está bien; lo que hay que
saber es que el `d11` de la planilla se calculó sobre esos cuatro eneros rotos y por eso no se
reproduce ahí (ver `scripts/calibrar_transferencias.py`).

## La fuente de acero (CAA)

`etl/datasets/acero/source.py` scrapea la página de comunicados de la Cámara Argentina del
Acero (`https://www.acero.org.ar/comunicados-cifras-2023-2-2-2/`) y elige el PDF de *Cifras*
más nuevo (por el mes/año que parsea del nombre; los `CAA-INFORME-*` son prosa y se ignoran).
El PDF de "Producción Siderúrgica Argentina" extrae limpio con `pdfplumber`: cada fila mensual
es `<Mes> <Año>` + 8 valores, de los que se toma **acero crudo** (4ª columna). Cada PDF trae
los últimos ~13 meses, así que el `run` reingesta esa ventana y `insert_if_changed` absorbe
las revisiones que la CAA hace de meses previos. La cifra del PDF se guarda como `definitivo`
(es el número oficial de la CAA); una revisión entra como snapshot `definitivo` nuevo.

El histórico profundo (acero crudo 1993→) sale de `etl/datasets/acero/data/Acero.xlsx`
(`load-history`), cuya columna `desest` es además la **referencia de calibración** de X-13.

## La fuente de aves (MAGyP)

`etl/datasets/aves/source.py` scrapea la página de "Carne Aviar" de MAGyP
(`.../areas/aves/estadistica/carne/index.php`) y elige el xlsx **"Indicadores de Oferta y
Demanda"** de mayor año. Ese Excel trae la **faena mensual** (columna *Faena SENASA*, miles
de cabezas) de todos los años desde 2016 en un solo archivo, apilado por año (fila del año +
12 filas de mes). El `run` reingesta toda esa ventana y `insert_if_changed` absorbe las
revisiones de MAGyP; la cifra se guarda como `definitivo`.

El histórico profundo (faena 1981→) sale de `etl/datasets/aves/data/Aves.xlsx`
(`load-history`), cuya columna `desest` es la **referencia de calibración**. A diferencia de
acero, la desest **no reproduce exacto** esa referencia (mejor: `mult`+`td`+`s3x5`, ~0.26%
medio); ver la nota en *Desestacionalización*.

## La fuente de leche (MAGyP)

`etl/datasets/leche/source.py` baja el Excel **`PPV021_PPV022.xlsx`** de la Dirección Nacional
de Lechería (`.../ss_lecheria/estadisticas/_01_primaria/_archivos/`). La **URL es fija** —
MAGyP pisa el mismo archivo cada mes—, así que el `run` la baja directo (con un fallback que
scrapea la página por si algún día cambiara). Se lee la hoja *Mensual* (`MES | Litros`),
producción nacional en litros desde 2015. El Excel re-publica toda la serie, así que
`insert_if_changed` absorbe revisiones; se guarda como `definitivo`.

El histórico también está en `etl/datasets/leche/data/leche.xlsx` (`load-history`), cuya
columna `desest` es la **referencia de calibración** (reproducida con error ~0).

## La fuente de bovinos (MAGyP)

La página de bovinos no linkea el xls de datos directamente. `etl/datasets/bovinos/source.py`
sigue una cadena: scrapea la página de información sectorial → encuentra el PDF **"Tablero de
Faena Bovina"** → **extrae el hipervínculo embebido** dentro del PDF (con `pdfplumber`) → baja el
xls y lo parsea. El nombre del xls cambia, pero el link del PDF siempre apunta al vigente.

El xls es formato `.xls` viejo (se lee con **`xlrd`**). El histórico profundo (1998→) sale de
`etl/datasets/bovinos/data/Bovinos.xlsx` (`load-history`), cuya columna `desest` es la
**referencia de calibración**.

### Cambio de planilla (sep-2026)

Hasta agosto de 2026 el PDF apuntaba a `Faena_Bovina_<años>_mensual.xls`, con una columna
*Mes/Año* (fecha) y otra *Producción (miles tn res con hueso)*. Desde septiembre de 2026 apunta a
`Planilla_Informe_Faena_Bovina_.xls`, con otro diseño, y el ETL falló a diario hasta adaptarlo.

La hoja *Faena por categoria* trae tres bloques apilados: *Cabezas*, *Toneladas res* y *Peso
res*. Cada bloque tiene una fila de título, una fila *Clasificación* con las categorías, una fila
por mes y una fila de cierre por año.

- La producción es la columna **"Total"** del bloque **"Toneladas res"**, dividida por 1000.
  Bloque y columna se ubican por texto, no por posición.
- Las filas de mes traen **sólo el nombre del mes, sin año**. El año sale de la fila de cierre
  de cada tramo (*Acum. Abr-Dic 2019*, *Total 2020* … *Total 2024*, *Acum 2025*, *Acum 2026*) y
  se cruza con la secuencia de meses: consecutivos dentro del tramo, cada tramo (salvo el
  primero) empieza en enero, años de cierre correlativos y *Total* con 12 meses. Cualquier
  inconsistencia de estructura hace fallar la corrida: un año mal inferido correría la serie
  entera sin que nada lo note.
- Si el formato no es ni este ni el viejo, la corrida falla con "formato desconocido". El parser
  del formato viejo se conserva porque la planilla desde 1990 (ver abajo) lo sigue usando.

Contra la base, el archivo nuevo coincide en 77 de los 89 meses 2019-04 → 2026-08 (las
diferencias de 2026 no superan el 0,1%). **Los 12 meses de 2024 no coinciden**: difieren entre
0,5% y 12,5% (2024-06: 262,3 contra 233,1). No es una revisión, es un error de la planilla:

- las 12 filas de mes de 2024 son una **copia de las de 2025**: su suma (3.143.544 tn) es la fila
  *Acum 2025*;
- la fila *Total 2024* sí trae el total real (3.178.044 tn), que coincide con la base;
- la planilla desde 1990 también coincide con la base en 2024.

Dos filtros impiden que ese error entre a la base:

1. **En `source.py`**: si la suma de los meses de un año no coincide con su fila de cierre (0,1%),
   ese año se descarta entero y la corrida lo informa como `AVISO`, sin fallar.
2. **En `run.py`**: el archivo sólo **agrega meses nuevos**. Un mes que ya tiene `definitivo` en
   la base no se reescribe. Si difiere en hasta 0,1%, cuenta como `sin_cambios`. Si difiere en
   más, se imprime `NO se pisa: archivo=… base=…` y cuenta como `saltados` en el resumen y en
   `etl_control_ejecucion`, sin fallar la corrida. `--force` no saltea esta guarda.

Consecuencia: desde sep-2026 el ETL **ya no absorbe revisiones** de meses que ya tiene. Corregir
un mes es una decisión manual.

### MAGyP publica DOS planillas de la misma serie, y no coinciden

De la misma página cuelgan dos PDFs, cada uno con su propio Excel embebido:

| PDF | Excel | Rango (último visto) |
|---|---|---|
| `Tablero_Faena_Bovino.pdf` | `Planilla_Informe_Faena_Bovina_.xls` (hasta ago-2026: `Faena_Bovina_2019-2026_mensual.xls`) | 2019-04 → **2026-08** |
| `Indicadores bovinos.pdf` (pág. 13) | `Planilla_indicadores_bovinos_desde_1990_MENSUAL.xlsx` | **1990-01** → 2026-06 |

El ETL diario usa el **primero** y así queda: es el que trae el mes más reciente, que es lo que
importa para el incremental. La planilla de 1990 se usó una sola vez para cargar los 8 años que
faltaban:

```bash
python -m etl bovinos load-history --magyp-1990   # one-off, ya aplicado: 96 meses (1990-1997)
```

**Los dos archivos se contradicen** en 4 de los 87 meses que comparten (peor caso 2019-06:
241,273 vs 234,634, un 2,75%). Por eso ese modo **sólo inserta meses anteriores al mínimo que ya
está en la base**: rellenar el solapamiento dejaría la serie flapeando, porque la corrida diaria
la volvería a pisar con los valores del Tablero al día siguiente. La regla lo vuelve además
idempotente por construcción — una segunda corrida no encuentra nada y no escribe.

Las dos planillas traen la producción en la **misma columna** (*Producción, en miles de toneladas
res con hueso*), así que el tramo 1990-1997 es homogéneo con el resto de la serie. Ojo al elegir
columna en la planilla de 1990: tiene 17 columnas y la única que dice *"toneladas equivalentes res
con hueso"* es la de **exportaciones**, otra serie — y no existe en el archivo del Tablero.

> La desestacionalizada **no** se recalculó al cargar 1990-1997: sigue arrancando en 1998.
> Extenderla cambiaría todos los valores desestacionalizados de la serie, y es una decisión aparte.

## La fuente de demanda_energia (CAMMESA)

`etl/datasets/demanda_energia/source.py` baja el Excel **"Demanda Mensual"** de CAMMESA por
URL fija (`download/demanda-mensual/?wpdmdl=41426`, el link de la página *estadística /
informe de síntesis del MEM*). Devuelve el `.xlsx` directo (no un zip), re-publicado entero
cada mes con ~1 mes de rezago. **Ojo:** existe otro link `demanda-mensual-2` (página
*gran-demanda*) que baja un zip pero **está atrasado** — no es el que se usa.

El xlsx tiene una sola hoja `DEMANDA` (unidad **MWh**), con una tabla **horizontal**: la fila
de encabezado (col A = `TIPO DEMANDA`) trae las fechas mensuales en las columnas, y debajo una
fila por tipo de demanda. Se parsea **por etiqueta de la col A**, no por número de fila —
CAMMESA agrega filas (p.ej. `MATE DISTRIBUIDOR`), que correrían un parseo posicional. Todas las
filas se guardan como series (en GWh, ÷1000), con `estado='definitivo'` (2023→). La serie
`no_residencial` (Demanda No Residencial + Demanda No Estacionalizada) es la principal; su
histórico profundo (2005→2022) sale de `etl/datasets/demanda_energia/data/energia.xlsx`
(`load-history`), cuya columna `desest` es la **referencia de calibración**.

## La fuente de hidrocarburos (Secretaría de Energía)

Desde el 2026-12-09 la única fuente es el **CKAN de `datos.energia.gob.ar`**, dataset
`produccion-de-petroleo-y-gas-por-pozo`. Hasta noviembre de 2026 era el Superset de
`estadisticas.energia.gob.ar` (charts 480/492), que desde ~2026-12-01 responde 503 en todas las
rutas; ese código queda en la historia de git. Detalle completo en el docstring de
`etl/datasets/hidrocarburos/source.py`.

Sirven dos recursos, uno por serie (*"Serie histórica de producción de petróleo / de Gas Natural
por cuenca y sub tipo de recurso (Capítulo IV)"*). La URL termina en un sufijo que cambia con cada
versión del archivo, así que **no se hardcodea**: cada corrida la resuelve con
`/api/3/action/package_show` (`source.get_recursos`) y busca el recurso por nombre normalizado. Si
no hay exactamente uno por serie, corta con `RecursoAmbiguo`. Un solo request trae la serie entera
(~30 KB, 2006→): el incremental filtra en memoria.

El CSV trae una fila por mes con una columna por cuenca, el `total`, `shale` y `tight`.
**`convencional` no es columna**: se deriva como total − shale − tight. Las cuencas no se guardan,
pero su suma tiene que dar el total (0,1% de tolerancia). Una columna desconocida o faltante
**corta** el parseo en vez de ignorarse: una cuenca o un tipo de recurso nuevo cambia la identidad
del total, e ignorarlo dejaría un número plausible y equivocado.

> **Ojo con las unidades.** Petróleo viene en m3 y gas en miles de m3; se divide por 1000 para
> llegar a las unidades publicadas: petróleo en **miles de m3**, gas en **millones de m3**.

`datos.energia.gob.ar` no completa el TCP desde la IP del server: las tres requests (package_show
y los dos CSV) van por `etl.core.proxies` (directo y, si falla, proxies AR de Webshare).

### CKAN contra el Superset

Las dos fuentes **no clasifican igual el tipo de recurso**: contra el Superset, el CKAN da tight
~+2%, convencional ±2% y shale idéntico. En el total, desde 2019, la diferencia es **+0,67% en
petróleo y −0,09% en gas**. Por eso no se mezclan: la serie 2009→ se recargó entera desde el CKAN
(`python -m etl hidrocarburos --all --force`) y la vista `_actual` muestra el CKAN en todo 2009→.
Las filas del Superset siguen en la tabla (append-only), tapadas por el snapshot más nuevo.

### El empalme: Excel hasta 2008-12, CKAN desde 2009-01

El tramo 1996-2008 sale de los Excel de referencia, cuya columna observada viene de la serie
`41.3_PC_0_A_14` / `41.3_GN_0_A_11` de datos.gob.ar — que **no es de la Secretaría de Energía**:
es el dataset 41 *"Indicadores de producción de la Industria manufacturera"* de la
**Subsecretaría de Programación Macroeconómica** (Min. Economía), una compilación secundaria.

El CKAN arranca en 2006-01, pero el petróleo de 2006-2008 da **2,7-4,5% por debajo** del Excel y
salta ~5,5 puntos entre 2008 y 2009: ese tramo no es consistente con el resto del archivo (el dato
por pozo de esos años parece incompleto). Por eso se carga desde **2009-01**, como con el Superset.
CKAN / Excel − 1, promedio anual:

| año | 2006 | 2007 | 2008 | 2009 | 2013 | 2018 | 2019 | 2020 | 2025 |
|---|---|---|---|---|---|---|---|---|---|
| petróleo | −2,7% | −3,2% | −4,5% | +1,0% | +1,4% | +1,9% | +2,0% | +2,0% | +1,1% |
| gas | +0,5% | +0,3% | +0,3% | +0,0% | +0,0% | +0,0% | −0,0% | −0,0% | −0,0% |

> **El empalme en petróleo tiene escalón**: el CKAN queda +1,0% arriba del Excel ya en 2009, así
> que unir en 2009-01 deja un salto residual de ~+1 punto. En gas el escalón es ~0. Con el
> Superset no había escalón (coincidía con el Excel al 0,000% en 2009-2013). La consecuencia
> asumida es que el d11 de petróleo no reproduce la columna `desest` de referencia de 2009 en
> adelante (1-2%), porque esa referencia se calculó sobre el otro observado; por eso la
> calibración de petróleo se mide en 1996-2008 (ver *Desestacionalización*).

En el solapamiento con el Excel (2009→) **gana el CKAN** en la vista `_actual` (`provisorio`
sobre el histórico `NULL`): es la fuente primaria (DDJJ por pozo), publica antes y absorbe las
correcciones retroactivas de las declaraciones juradas, que la compilación de Economía no.

### Backfill inicial

`load-history` carga los Excel (1996→2026, `estado=NULL`) pero **no** trae el dato primario de
2009 en adelante. Para eso está `--all`, que procesa todos los meses que trae la fuente:

```bash
python -m etl init-db hidrocarburos
python -m etl hidrocarburos load-history     # 734 filas (2 series x 367 meses)
python -m etl hidrocarburos --all            # 2 totales + 6 tipos por mes, 2009-> (CKAN)
python -m etl redesest hidrocarburos
```

Sin el `--all`, la ventana automática sólo mira los últimos meses y la vista `_actual` se queda
sirviendo el histórico del Excel en todo 2009-2026.

## La fuente de ventas_combustibles (Secretaría de Energía)

El Superset de `estadisticas.energia.gob.ar` (el que usaba `hidrocarburos` antes de pasar al
CKAN), pero por otro camino: acá **no alcanza un chart
guardado**. Los charts de los dashboards 4, 5 y 6 traen el total del mes sin abrir por producto, y
el único que abre (`slice=31`) llega truncado por `row_limit`. El desagregado se pide con un
`query_context` propio:

```
POST /api/v1/chart/data     columns = [indice_tiempo, producto, unidad]
```

Un solo request trae los 51 productos por mes desde 2010-01 (~380 KB). El endpoint acepta la
consulta sin login ni CSRF, igual que el GET. **Va con reintentos**: `http.fetch` es sólo GET, así
que `source._post_con_reintentos` importa la política de `etl.core.http` (intentos, backoff,
códigos reintentables) en vez de copiar los números — si se ajusta el backoff del repo, esto lo
hereda.

**Respaldo.** Si Superset falla (desde fines de 2026-11 da 503 en todas las rutas), `get_ventas`
cae al zip `td_ventas_mercado_1.zip` de argentina.gob.ar: el dato sale del pivot cache del xlsx
(no de la hoja visible), arranca en 2020-01, coincide exacto con Superset y la columna `fuente`
guarda la URL del zip. Detalle en el docstring de `source.py`.

### Las tres trampas

**Hay crudo adentro del dataset de ventas.** 15 de los 51 productos son petróleo por cuenca más
`Crudo importado`, y **entran en el total que muestra el chart oficial**: 6,6% del total en 2010,
~1,5% en 2022, 0 desde 2025-01. Se guardan marcados `tipo='crudo'` y quedan fuera de todos los
totales. Tomar el total del chart deja la serie 2010-2024 inflada y con una baja tendencial falsa
producida por la desaparición del crudo. Como hoy vale cero, mirando sólo los meses recientes no
se detecta.

**El mes en curso viene con `0.0`, no ausente.** El parser descarta los meses cuyo total es cero:
un mes entero en cero es el placeholder de la fuente, no un derrumbe del consumo.

**Tres unidades en la misma columna.** `(m3)`, `(Ton)` y `(miles/m3)` conviven en `cantidad`. La
unidad viene como columna aparte y vive en la dimensión; todos los totales filtran por ella.

### Producto nuevo: se ingesta Y se avisa

A diferencia de `hidrocarburos` —donde un concepto desconocido corta la corrida— acá el producto
se **guarda igual** con un slug derivado, porque perder el dato es peor, y además se registra como
**falla** para que la corrida salga con código != 0. Un refinado nuevo sin clasificar quedaría
fuera de los totales y los subestimaría en silencio. La `serie` no tiene CHECK ni FK, por el mismo
motivo que `comex`.

### Las cuatro vistas

| vista | qué trae |
|---|---|
| `_productos` | el grano: los 51 productos con su dimensión |
| `_totales` | los 6 agregados derivados |
| `_actual` | **grano + agregados**, como en el resto del repo (`tipo='agregado'` los distingue) |
| `_desest` | `gasoil`, `nafta`, `glp`, `asfaltos` ajustadas + `gasoil_mas_nafta` derivada |

`_actual` incluye los agregados a propósito. Dejarlos afuera rompía la convención del repo en un
punto concreto y medible: el join `series_actual` ↔ `series_desest` por `(dataset, serie, date)`
devolvía **cero** filas para este dataset, porque las 4 series ajustadas no tenían contraparte
observada. Con la unión, matchean 796.

### Backfill

```bash
python -m etl init-db ventas_combustibles
python -m etl ventas_combustibles --all     # 199 meses x 51 series
```

## La fuente de escrituras_caba (Colegio de Escribanos)

El sitio del Colegio es un **WordPress con la API REST expuesta**, así que
`etl/datasets/escrituras_caba/source.py` no pagina HTML: baja la categoría entera
("Estadísticas de escrituras", id **382**) en dos requests.

```
GET /wp-json/wp/v2/posts?categories=382&per_page=100&page=N
```

Cada post es el informe de un mes y **el número está en el cuerpo del texto**:

```
Actos de escrituras de compraventa                   6051
Monto involucrado                                    $ 1.068.467 millones
```

> **Verificado contra las planillas.** Los 12 meses del `.xls` "Comparativo últimos 12 meses"
> que el propio informe linkea coinciden **exactamente** con lo que dice el texto de los 12
> informes correspondientes. El texto es fuente confiable, no un resumen redondeado.

### Tres trampas

**El mes sale del TÍTULO, no de la fecha de publicación.** El informe de julio-2026 se publicó
el 2026-08-24; usar `post.date` correría toda la serie un mes. Si el título no parsea, se corta.

**Hay dos redacciones.** Los informes de octubre, noviembre y diciembre de 2019 dicen
*"Escrituras de compraventa 3265"*, sin el *"Actos de"* del resto. Con el patrón estricto esos
tres meses se perdían **en silencio**, que es peor que fallar: por eso el prefijo es opcional en
el regex.

**Los nombres de las planillas cambian entre informes** (`12-meses`, `ultimos-12-meses`,
`cantidad_de_escrituras_por_mes`, `12-meses-2022-2023`…), así que la URL no se construye por
aritmética: se leen los `<a href>` del post y se filtran por patrón. Misma lección que las
gacetillas de ADEFA en `automotriz`. Y una fila del `.xls` de julio-2026 trae la fecha como el
texto **`juk-26`** (typo de la fuente): el lector ignora las filas cuya primera celda no es una
fecha real de Excel en vez de intentar interpretarla.

### Los 6 meses sin informe

La fuente **nunca publicó** informe para 2016-04, 2016-09, 2017-01, 2022-12, 2023-01 y 2023-02.
No es un error de parseo: esos posts no existen en la categoría.

`load-history` los rellena leyendo las planillas rodantes de un informe posterior dentro de los
12 meses siguientes, y los guarda con **`estado='relleno'`** para que se distingan del número
del informe propio. Si algún día la fuente publica el informe faltante, su valor (`definitivo`)
pasa a mandar en la vista `_actual` sin que haya que borrar nada.

> La fuente **revisa**: febrero-2016 dice 1919 actos en el texto del post y 1920 en la planilla
> de un informe posterior. Son diferencias de ±1 que el modelo append-only absorbe como
> snapshot nuevo.

### Las 4 series secundarias y sus guardas

Del mismo texto salen `monto` (el informe lo publica en millones; se guarda **en pesos**, x1e6),
`hipotecas`, `monto_medio` y `monto_medio_usd`. Tienen huecos (109-120 de 120 meses) porque
dependen de la redacción de cada informe, y eso **no** es una falla. Tres guardas:

- **Guarda de mes.** El informe de octubre-2017 dice *"en **septiembre**, las escrituras
  formalizadas con hipoteca bancaria totalizaron 1.907 casos"*. Sin guarda, el dato de septiembre
  se guardaba como si fuera de octubre. Si la oración nombra un mes distinto al del informe, el
  valor se descarta.
- **Guarda de identidad.** `monto / compraventa` debe dar `monto_medio` (mediana 0,0009% sobre
  117 meses). El informe de octubre-2022 dice `$13.633` donde la cuenta da 13.632.818 — la fuente
  se comió los miles. Si el desvío supera el 20%, el valor **no entra** y la corrida lo avisa.
- **Cero informado.** Abril-2020 dice *"no hubo escrituras formalizadas con hipoteca bancaria"*:
  eso es un **0**, no un dato ausente.

> **Anomalía conocida.** El cociente `monto_medio / monto_medio_usd` reconstruye el tipo de
> cambio y da una serie coherente (14,8 en feb-2016 → 1.509,6 en jul-2026, con el salto de
> dic-2023 en su lugar) **salvo noviembre-2020**, donde da 192 $/USD contra ~80 del oficial. El
> texto dice `$15.367.022 (79.920 dólares ... tipo de cambio oficial)`: el parseo es correcto y la
> inconsistencia es de la fuente. El valor se guarda tal como se publicó.

### Backfill

```bash
python -m etl init-db escrituras_caba
python -m etl escrituras_caba load-history   # 126 meses de compraventa + las 4 secundarias
```

Este host **sí** tiene el certificado bien: va con verificación TLS activada, a diferencia de
las fuentes `.gob.ar`.

## La fuente de comex (INDEC)

`etl/datasets/comex/source.py` baja **dos** planillas `.xls` del INDEC por URL fija
(`ftp/cuadros/economia/serie_mensual_indices_expo.xls` y `..._comex.xls`, los links *Series
mensuales* del cuadro **Índices de comercio exterior**). Las dos tienen el mismo layout y una
sola hoja: fila 2 el encabezado de bloque, fila 3 `Valor | Precio | Cantidad`, fila 5 en
adelante un mes por fila. Los bloques se ubican **leyendo el encabezado**, no por número de
columna: si INDEC agrega un rubro o los reordena, el parser lo sigue encontrando.

Traen **siempre el histórico completo** (2004-01 →), así que no hay `load-history`: la primera
corrida carga los 270 meses sola, por el camino de backfill masivo.

**Las dos planillas se pisan y eso es deliberado.** El bloque de exportaciones nivel general
está en las dos y es idéntico (verificado sobre los 270 meses: diferencia 0). Se ingesta el de
la planilla de expo —que además abre los rubros— y el de la de comex se parsea **sólo para
cruzarlo**. Si algún mes deja de coincidir, es que una de las dos cambió de base o de
metodología, y entonces el dato de importaciones —que sale sólo de la de comex— dejó de ser
comparable con el resto. El ETL lo reporta como falla (dispara el mail del cron) pero igual
ingesta lo que sí pudo leer.

> **El chequeo de base es un stop-the-world.** El título de la planilla declara `base 2004=100`
> y `source._check_base` corta la corrida si deja de decirlo. INDEC ya rebaseó una vez (venía de
> base 1993): apendear valores de una base nueva sobre la serie vieja dejaría un salto de nivel
> sin marcar, que es peor que no traer el dato.

`estado` sale de la planilla: INDEC marca con asterisco el **año** provisorio (`2026*`) y esa
marca aplica a sus 12 meses. Al 2026-08 son provisorios 2024, 2025 y 2026. Cuando cierra un año,
el asterisco desaparece y los mismos meses vuelven a entrar como snapshot `definitivo`; los dos
conviven y `etl_comex_actual` prioriza el definitivo. Por eso el incremental re-lee en cada
corrida **los meses de los años provisorios** (~30) más cualquier `(serie, mes, estado)` que no
esté cargado, y no toca los ya definitivos; `--full` los revisa igual.

> El criterio del incremental es por **estado**, no por fecha. Con un `date > último cargado`
> —lo natural— el pasaje provisorio → definitivo no entraría nunca: cuando INDEC cierra 2024,
> esos meses siguen siendo viejos y quedarían fuera de la ventana, con la serie marcada
> provisoria para siempre.
