# API Series de Tiempo del Estado (`apis.datos.gob.ar`)

Evaluación de la API oficial de series de tiempo de la Argentina como fuente para este repo.
Hecha en **agosto de 2026**, a partir de la skill `indec` (ver el final).

Las dos preguntas que se contestan acá:

1. ¿Sirve para **reemplazar** alguno de los scrapers de PDF/Excel que ya tenemos? → **No.**
2. ¿Qué series **nuevas** conviene sumar? → Nueve, listadas abajo.

## Qué es

`https://apis.datos.gob.ar/series/api` — API pública de la Dirección Nacional de Datos e
Información Pública. Sin API key, sin autenticación, con documentación oficial y política de
no romper compatibilidad desde 2017. Agrega series de INDEC, BCRA, Ministerio de Economía,
Secretaría de Trabajo y organismos provinciales.

Su índice de búsqueda reportaba **30.922 series** al momento de esta evaluación.

## 1. No reemplaza ningún scraper nuestro

Era la hipótesis atractiva —cambiar PDFs frágiles por una API oficial— y no se sostiene. El
detalle, dataset por dataset:

| Nuestro dataset | Serie más parecida en la API | Por qué no sirve como reemplazo |
|---|---|---|
| `acero` | `359.3_ACERO_CRUDUDO__11` (Cámara Argentina del Acero, 1965→) | Es la misma serie, pero **no incorpora las revisiones** de la Cámara (ver abajo) |
| `cemento` | `38.3_CEM_1994_M_7` | Otro concepto (ventas al mercado interno, no despacho nacional) y va un mes atrás del nuestro |
| `automotriz` | `41.3_AA_0_A_23` | Dos meses atrás del nuestro, y no es producción de ADEFA sino automotores del Ministerio de Economía |
| `bovinos` | `41.3_FCV_0_A_18` | Métrica distinta: faena en cabezas, no producción en toneladas res con hueso |
| `leche`, `aves`, `granos`, `demanda_energia` | `AGRO_*` / índices IPI | Las series físicas están **discontinuadas** (terminan entre 2016 y 2020); lo vigente son índices, no niveles |

### La evidencia del acero

Comparando `359.3_ACERO_CRUDUDO__11` contra `etl_acero_actual`, cinco de los seis últimos meses
coinciden exacto. Enero-2026 no:

```
mes         API      nuestro
2026-01   351.400   345.200   <-- difiere
2026-02   272.200   272.200
2026-03   387.400   387.400
2026-04   375.600   375.600
2026-05   399.400   399.400
2026-06   346.300   346.300
```

Ese `351.400` es **exactamente el valor que tiene nuestro `Acero.xlsx` histórico** (estado NULL)
para enero-2026. El PDF vigente de la Cámara dice `345.200`, y es el que nuestra vista `_actual`
prioriza porque entra como `definitivo`.

O sea: la Cámara revisó enero a la baja, **nuestro ETL tomó la revisión y la API no**. Migrar el
scraper a la API no sería un empate, sería perder revisiones.

> Conclusión operativa: los scrapers se quedan como están. Esta API es **complemento**, no
> reemplazo. Si alguien vuelve a proponer la migración, el contraejemplo es enero-2026.

## 2. Series nuevas que conviene sumar

Ninguna de estas está hoy en el repo. Todas son mensuales y están al día:

| Indicador | ID | Rango | Por qué encaja |
|---|---|---|---|
| ISAC construcción, nivel general | `33.2_ISAC_NIVELRAL_0_M_18_63` | 2012-01 → 2026-06 | Es el agregado natural de `cemento` |
| IPI manufacturero, serie original | `453.1_SERIE_ORIGNAL_0_0_14_46` | 2016-01 → 2026-06 | Agrega `acero` y `automotriz` |
| IPC nacional, nivel general | `148.3_INIVELNAL_DICI_M_26` | 2016-12 → 2026-06 | Deflactor para todo lo demás |
| Exportaciones totales (USD MM) | `74.3_IET_0_M_16` | 1992-01 → 2026-06 | Macro, 34 años de historia |
| Importaciones totales (USD MM) | `74.3_IIT_0_M_25` | 1992-01 → 2026-06 | Ídem |
| Ventas en supermercados | `455.1_VENTAS_TOTLOS_0_M_30_43` | 2017-01 → 2026-05 | Consumo efectivo, para contrastar con el `icc` |
| Ventas en centros de compras | `458.1_TOTALTAL_ABRI_M_5_38` | 2017-01 → 2026-05 | Ídem |
| RIPTE | `158.1_REPTE_0_0_5` | 1994-07 → 2026-05 | Salarios |
| Salario mínimo, vital y móvil | `57.1_SMVMM_0_M_34` | 1965-01 → 2026-08 | La serie más fresca del catálogo |

El par **supermercados + centros de compras** es el de mayor valor marginal: el `icc` mide lo que
la gente *dice* que va a consumir y estas dos miden lo que efectivamente consumió. Juntas valen
más que por separado.

> El EMAE nivel general existe (la familia `11.3_*` está al día a 2026-05) pero el buscador no
> devuelve el ID del nivel general con ninguna de las consultas probadas; hay que fijarlo a mano
> antes de usarlo. No lo dimos por identificado.

## 3. Forma del ETL

A diferencia del resto del repo —un scraper por fuente, porque cada fuente es un PDF o un Excel
distinto— acá es **una sola API, un solo parser, N series por configuración**. Un único dataset
con la lista de IDs en su `config.py` cubre las nueve de arriba, y sumar una décima no es escribir
código sino agregar una línea.

Es, por lejos, el ETL más barato que se puede agregar a este repo.

> **Estado al 2026-09-18:** la API ya no es la única fuente del dataset. Para 8 de las 15 series
> la primaria es un cuadro del INDEC de URL fija y la API quedó de respaldo: el CSV del índice de
> salarios (`SERIES_CSV`) y la planilla `balanmensual.xls` para `expo_total`, `impo_total` y
> `saldo_total` (`SERIES_XLS`). El motivo es la trampa de abajo sobre atraso y versiones viejas.
>
> **Estado al 2026-11-02:** son 10 de 15. Se sumaron dos, por las dos trampas nuevas de abajo:
>
> - `ipc_nacional`: primaria el CSV largo del INDEC
>   `indec.gob.ar/ftp/cuadros/economia/serie_ipc_divisiones.csv` (Codigo `0`, Region `Nacional`),
>   en `SERIES_CSV`. La API cortaba en 2026-08 con septiembre publicado el 13-oct.
> - `ripte`: primaria la publicación de la Secretaría de Trabajo
>   (`argentina.gob.ar/trabajo/seguridadsocial/ripte`): la página linkea un PDF con la serie
>   completa desde 1994-07, de nombre variable (`ripte_<mes>_<año>-*.pdf`), que se descubre en cada
>   corrida (`SERIES_PDF`, `source_pdf.py`). La API vació la serie.
>
> Las mediciones del solapamiento están en `config.py`.
>
> **Más tarde el 2026-11-02:** `ipc_nacional` pasó a tener TRES fuentes, en este orden:
>
> 1. la **API REST del INDEC** (`api.indec.gob.ar/v1/ipc_nacional`, filtros `codigo=eq.0`,
>    `region=eq.Nacional`, `tipo_de_indicador=eq.Indice`), en `SERIES_INDEC_API`
>    (`source_indec_api.py`);
> 2. el CSV largo del INDEC de arriba (`SERIES_CSV`). Si la API del INDEC cubrió la serie, el CSV
>    sólo suma los meses posteriores al último de la API (la API está en BETA y puede quedar un mes
>    atrás) y lo avisa con una línea `AVISO`, que no es falla; si no la cubrió, la trae entera. En
>    ningún caso pisa los meses que la API ya escribió;
> 3. la API de datos.gob.ar (`148.3_INIVELNAL_DICI_M_26`).
>
> Contra lo guardado, la API del INDEC trae los mismos 118 meses (2016-12..2026-09): 111
> iguales, 7 de 2024 que difieren ≤ 0,0005 porque trae 4 decimales donde lo guardado tenía 3, y
> 2019-04 en 213,0517 como el CSV. La columna `fuente` dice cuál de las tres entró cada fila.

## 4. API REST del INDEC (`api.indec.gob.ar/v1`)

API propia del INDEC, distinta de la de datos.gob.ar. Es un **PostgREST**: cada endpoint es una
tabla larga que se filtra por query string (`campo=eq.valor`, `order=`, `limit`/`offset`).

- **Requiere token.** Header `Authorization: Bearer <token>`; sin él responde 401. El ETL lo lee
  de `INDEC_API_TOKEN`, que tiene que estar en el entorno del **crontab** junto con las
  `POSTGRES_*`. Si falta, la fuente se saltea con un aviso y `ipc_nacional` sale del CSV: no es
  falla. El token no se loguea ni se guarda: `fuente` lleva la URL de la consulta sin él. Se le
  recortan los espacios de los bordes (un `\n` final del crontab no rompe nada) y si trae
  espacios o caracteres de control en el medio se rechaza, como falla, sin mostrar el valor: con
  un `\r` adentro, requests arma un error con el header `Bearer <token>` completo. Por lo mismo,
  los errores de red/HTTP de esta fuente se registran sólo con el tipo y el status, y los de
  validación con el token tachado.
- **Está en BETA.** El OpenAPI (`https://api.indec.gob.ar/api/openapi?v=2`, clave `spec`)
  documenta `indice_salarios`, que devuelve 404 `PGRST205`. Por eso la respuesta se valida
  estricto (lista de objetos, campos presentes, filas dentro del filtro, período `aaaamm` que
  cuadra con `anio`/`mes`, valor numérico, un valor por mes, base dic-2016 = 100) y cualquier
  desvío es falla de la corrida con caída al CSV.
- **Paginación.** Con `Prefer: count=exact` manda `Content-Range: 0-99/118`; se pagina con
  `offset` hasta el total, siempre con `order=periodo.asc`.
- `ipc_nacional` trae, por mes, región y código, cuatro `tipo_de_indicador`: `Indice`, `v_m`,
  `v_ia` y `v_acum`. Se guarda sólo `Indice`.

Sumar otra serie de esta API es una entrada más en `SERIES_INDEC_API` (endpoint, filtros que
dejen una fila por mes, campo a guardar), sin código.

**IPIM (2026-11-13).** Las 7 `ipim_*` salen del endpoint `sipm_precios_mayoristas` con
`indicador=eq.IPIM&tipo_de_indicador=eq.Indice&codigo_apertura=eq.<código>` (NG, N, I, 1, 2, D,
E): cada filtro deja 130 filas, una por mes, 2015-12..2026-09, con 2015-12 = 100 exacto. El
endpoint también trae IPIB e IPP (`indicador`) y las variaciones (`v_m`, `v_ia`, `v_acum`,
`incidencia`); no se guardan. El código `3` (Sector, importados) repite `I` y no se suma. La API
sólo publica la base **dic-2015=100**: la historia base 1993=100 no está. A diferencia de
`ipc_nacional`, estas series **no tienen respaldo** (no hay id en datos.gob.ar ni CSV detrás):
`id_api` queda en NULL en la dimensión, y sin token o con la API caída la corrida marca falla.

## 5. Trampas verificadas

Cinco cosas que aparecieron al probarla y que hay que tener en cuenta al implementar:

- **Devuelve `403` con el User-Agent por defecto** de `urllib` y de `requests`. Hay que mandar uno
  explícito. Es la primera pared contra la que se choca cualquiera.
- **El buscador matchea solo título y descripción, nunca IDs**, y la relevancia es pobre: buscar
  "turistas internacionales" devuelve reservas del BCRA. Los IDs se fijan en config; no se
  descubren en runtime.
- **Hay basura en el catálogo, y la API la sirve.** `359.2_ACERO_CRUDUDO__11` no sólo declara un
  rango que va de **2065 a 2126**: al pedirle el último dato devuelve un valor fechado
  **2126-04**. No alcanza con confiar en los metadatos; hay que validar las fechas al parsear y
  descartar lo que caiga fuera de un rango razonable.
- **Va atrás del organismo, y a veces con una versión vieja del dato.** El 2026-09-18 el INDEC
  publicó el comercio exterior de agosto a las 16:00 y la API seguía en julio (julio lo había
  traído el 16-sep, un mes después del INDEC). Peor: contra la planilla vigente del INDEC, la API
  tenía expo e impo de 2016, 2017, 2022 y 2023 sin las revisiones (hasta 149 USD M en un mes).
  Antes de dar un ETL por roto, o un número por firme, contrastar contra el cuadro del organismo.
  Lo mismo con el IPC: el 2026-11-02 la API seguía en agosto con septiembre publicado hacía tres
  semanas, y tenía 2019-04 en 212,96 cuando el INDEC publica 213,05.
- **Puede vaciar una serie sin aviso.** Desde oct-2026 `158.1_REPTE_0_0_5` (RIPTE) devuelve
  `{"data": [], "count": 0}`, aunque su metadata siga declarando datos hasta 2026-07. Y el CSV de
  la distribución en datos.gob.ar tampoco sirve de reemplazo: trae 2026-08 con el valor de 2026-06
  repetido. Por eso el ETL trata una serie que vuelve vacía y ya tenía historia como FALLA de la
  corrida, no como "no publicado".

## 6. La skill `indec`

Vive en `.claude/skills/indec/`. Envuelve esta misma API y trae un catálogo de series conocidas,
documentación de endpoints y un CLI (`scripts/fetch_indec.py`).

Se instaló **a mano** (copiando los archivos del repo `gauss314/skills`): el instalador oficial
`npx skills add` exige Node ≥ 22.20 y el servidor corre Node 18.19. Actualizar el Node de la
máquina que ejecuta todos los ETL no se justificaba para esto.

Como no pasó por el instalador, **no hay lockfile ni marca de versión**. Queda anotado acá:

| | |
|---|---|
| Origen | `https://github.com/gauss314/skills`, subcarpeta `skills/indec` |
| Commit vendorizado | `52c9d96c7882` (2026-06-05) |
| Copiado el | 2026-08-12 |

Para actualizarla, re-copiar esa subcarpeta sobre `.claude/skills/indec/` y actualizar el commit
de arriba. Conviene volver a auditar el script si cambió.

El script se auditó antes de usarlo: importa solo la stdlib y `requests`, apunta a una única URL
(la API oficial) y escribe a disco únicamente cuando se le pasa `--output`. Sin `subprocess`,
`exec` ni `pickle`.

> La skill declara "~4250 series"; la API reportaba 30.922. El número de la skill quedó viejo.

---

Los **14 IDs citados en este documento se verificaron contra la API** el 2026-08-12: los catorce
resuelven y sus últimos datos son los que figuran en las tablas. Para revalidarlos:

```bash
curl -s -H 'User-Agent: Mozilla/5.0' \
  'https://apis.datos.gob.ar/series/api/series/?ids=33.2_ISAC_NIVELRAL_0_M_18_63&last=1&format=json'
```
