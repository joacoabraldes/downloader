"""ETL incremental de las series de organismos públicos (INDEC y otros -> Postgres).

TRES fuentes, con prioridad explícita:

  1. Cuadros del organismo — PRIMARIA para las series que listan esas configs. Publican antes
     que la API, y en comercio exterior además traen la versión revisada que la API no tiene.
       - API REST del INDEC (`source_indec_api.py`, `config.SERIES_INDEC_API`): ipc_nacional y
         las 7 `ipim_*`. Las `ipim_*` no tienen respaldo (ni CSV ni id en datos.gob.ar).
         Necesita `INDEC_API_TOKEN`; sin él se saltea (aviso, no falla). Va ANTES que el CSV:
         si la API del INDEC cubrió la serie, el CSV sólo suma los meses posteriores al último
         de la API (`despues_de` en `_cargar_cuadros`, con aviso); si no la cubrió, el CSV la
         trae entera. En los dos casos no pisa los meses que la API ya escribió (`no_pisar`).
       - CSV (`source_csv.py`, `config.SERIES_CSV`): las 5 del índice de salarios e ipc_nacional.
       - XLS (`source_xls.py`, `config.SERIES_XLS`): expo_total, impo_total y saldo_total;
         desde el 2026-12-10 también isac, ipi_manufacturero, ventas_supermercados y
         ventas_centros_compras (y la desest oficial de isac e ipi, ver `cargar_desest_oficial`).
       - PDF (`source_pdf.py`, `config.SERIES_PDF`): ripte, de la Secretaría de Trabajo (la API
         vació esa serie en oct-2026).
       - HTML (`source_html.py`, `config.SERIES_HTML`): smvm, de la página del Consejo del
         Salario (desde el 2026-12-10; la API está caída desde el 2026-12-05). La página no
         muestra todo el cronograma: la API COMPLEMENTA los meses posteriores al último de la
         página (`complemento_api`, ver `_complemento_api`).
  2. API de series de tiempo (`source.py`, `config.SERIES_META`) — primaria para todo el resto y
     RESPALDO de las anteriores: cubre una serie del grupo 1 sólo si su cuadro no estuvo, y aun
     así NO pisa los meses que ya escribió el cuadro (ver `del_cuadro` en `main`).

La prioridad la decide quién ESCRIBE, no quién escribió último: `run.py` saca del pedido a la API
las series que los cuadros ya cubrieron. `etl_datos_gob_actual` desempata por `ingested_at desc` y
no tiene un CASE de precedencia por fuente, así que si las dos escribieran el mismo mes el ganador
dependería del orden de ejecución. La columna `fuente` deja registrado por cuál entró cada fila.

FUENTE VACÍA. Si una fuente responde bien pero sin un solo dato de una serie que la base ya
tiene, es FALLA de la corrida (`_fuente_vacia`), no `no_publicado`: una serie mensual no deja de
existir. Sólo una serie sin historia, o un `--desde` que filtró todo, queda en `no_publicado`.

ESTADO de la serie observada:
  - 'definitivo'  la API del INDEC, el CSV, la API y los meses SIN marca de la planilla XLS.
  - 'provisorio'  los meses que la planilla XLS marca como provisorios ('*' en el año) o
                  estimados ('e' en el mes). Ver `cargar_xls`.
`insert_if_changed` absorbe las revisiones de los organismos.

No hay `load_history`: la API devuelve la serie completa, así que la primera corrida carga todo
el histórico y las siguientes sólo agregan el período nuevo.

Las series se guardan tal como las publica el organismo. Sobre eso la corrida agrega la serie
desestacionalizada, que llega por DOS rutas excluyentes y ambas terminan en la misma fila
(estado='desestacionalizado'), distinguibles por `fuente` y `parametros`:

  - X-13 propio, sobre la serie REAL y no la nominal — las 2 de ventas y expo/impo (el saldo
    NO: puede ser negativo). Se configura en el bloque [datos_gob] de etl/series_desest.toml.
  - la ajustada que publica el propio organismo — `DESEST_OFICIAL` en config.py. Si INDEC ya la
    calcula, no le corremos X-13 encima.

Sumar una serie = agregar una fila a `SERIES_META` en config.py. No hay que tocar este archivo.

Flags:
  --force          insertar snapshot aunque no haya cambiado
  --serie NOMBRE   correr sólo esa serie (repetible)
  --desde YYYY-MM  ignorar los meses anteriores
"""
from __future__ import annotations

import argparse
import datetime as dt

import requests
from psycopg2.extras import Json

from etl.core import db, desest_params, report, seasonal
from . import config, source, source_csv, source_html, source_indec_api, source_pdf, source_xls


def _mes(texto: str) -> dt.date:
    y, m = map(int, texto.split("-"))
    return dt.date(y, m, 1)


def sincronizar_dimension(conn) -> None:
    """Upsert de `etl_datos_gob_series` desde config.SERIES_META (única fuente de verdad).

    `dias_max_dato` sale de config.DIAS_MAX_DATO: es el umbral de frescura POR SERIE que lee la
    vista `etl_datos_gob_salud`.

    `deflactable` NO se declara en config: se deriva de `deflactor`. Es la columna que expone
    `etl_datos_gob_actual` desde antes de que hubiera dos deflactores, y de esa vista cuelgan las
    unificadas de schema_unified.sql; se la sigue escribiendo para no romper ese contrato, pero
    la verdad es el nombre del índice.
    """
    desconocidos = {meta[4] for meta in config.SERIES_META.values()
                    if meta[4] is not None} - config.DEFLACTORES
    if desconocidos:
        # Un typo acá no rompe nada visible: el JOIN de la vista _real sale vacío y la serie
        # aparece sin valor real, indistinguible de una que no se deflacta a propósito.
        raise ValueError(f"deflactor(es) desconocido(s) en SERIES_META: {sorted(desconocidos)}. "
                         f"Opciones: {sorted(config.DEFLACTORES)}")
    sin_umbral = set(config.SERIES_META) - set(config.DIAS_MAX_DATO)
    sobrantes = set(config.DIAS_MAX_DATO) - set(config.SERIES_META)
    if sin_umbral or sobrantes:
        # Una serie sin umbral no rompe nada visible: `etl_datos_gob_salud` la mostraría en `ok`
        # para siempre, que es justo la ceguera que ese umbral existe para evitar.
        raise ValueError(f"DIAS_MAX_DATO no cuadra con SERIES_META. Sin umbral: "
                         f"{sorted(sin_umbral)}; sobrantes: {sorted(sobrantes)}")
    filas = [(serie, meta[0], meta[1], meta[2], meta[3], meta[4], meta[4] is not None, i,
              config.REAL_DESDE.get(serie), config.DIAS_MAX_DATO[serie])
             for i, (serie, meta) in enumerate(config.SERIES_META.items(), start=1)]
    with conn.cursor() as cur:
        cur.executemany(
            """insert into etl_datos_gob_series
                 (serie, id_api, nombre, unidad, organismo, deflactor, deflactable, orden,
                  real_desde, dias_max_dato)
               values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               on conflict (serie) do update set
                 id_api = excluded.id_api, nombre = excluded.nombre, unidad = excluded.unidad,
                 organismo = excluded.organismo, deflactor = excluded.deflactor,
                 deflactable = excluded.deflactable,
                 orden = excluded.orden, real_desde = excluded.real_desde,
                 dias_max_dato = excluded.dias_max_dato""",
            filas)
    conn.commit()


def _series_con_historia(conn, series) -> set[str]:
    """Series que YA tienen al menos un dato observado en la base (cualquier estado menos desest)."""
    with conn.cursor() as cur:
        cur.execute(f"select distinct serie from {config.TABLE} "
                    f"where serie = any(%s) and estado <> 'desestacionalizado'", (list(series),))
        return {r[0] for r in cur.fetchall()}


def _fuente_vacia(rep, serie: str, origen: str, con_historia: set[str]) -> None:
    """La fuente respondió bien pero no trajo NI UN dato de la serie (antes de aplicar `--desde`).

    Si la serie nunca tuvo datos, es legítimo: todavía no se publicó, `no_publicado`.

    Si ya tenía historia, NO lo es: una serie mensual no deja de existir, la vació la fuente. Es
    lo que pasó con `ripte` (158.1_REPTE_0_0_5) en oct-2026: la API empezó a devolver
    `{"data": [], "count": 0}`, esto lo contaba como `no_publicado`, la corrida salía verde y
    la serie se fue poniendo vieja sin que nadie se enterara hasta que saltó la frescura. Ahora es
    FALLA de la corrida: queda en `etl_control_ejecucion.fallas`, el exit code sale != 0 y el cron
    manda el mail el mismo día.
    """
    if serie in con_historia:
        rep.note(serie, f"ERROR {origen} vino VACÍA y la base ya tiene historia de la serie: la "
                        f"fuente la vació o cambió de formato", status="saltado", failure=True)
    else:
        rep.note(serie, f"{origen} sin datos", status="no_publicado")


def _cargar_cuadros(conn, rep, series, cuadros: dict, leer, tipo: str, *, con_historia,
                    desde=None, force=False, no_pisar=frozenset(), despues_de=None,
                    ultimos=None, describir_error=str,
                    respaldo="a la API de respaldo") -> set[str]:
    """Carga cuadros primarios de valor único por mes (CSV del INDEC, PDF de Trabajo).

    `leer(cuadro)` devuelve ({serie: [(mes, valor)]}, descartes[, url_efectiva]). Devuelve el
    conjunto de series que quedaron cubiertas. Las que NO estén ahí las tiene que cubrir la API,
    que para estas series es el respaldo.

    Un cuadro que se cae NO aborta la corrida: se avisa y esas series vuelven al carril de la
    API. Perder dos meses de adelanto es mucho mejor que quedarse sin serie, y el dato de la API
    es el mismo número (ver las mediciones en config.SERIES_CSV / SERIES_PDF).

    `no_pisar`: (serie, mes) que este cuadro NO escribe porque la fila vigente ya viene de una
    fuente de más prioridad. Es el caso del CSV del IPC cuando hace de respaldo de la API del
    INDEC: sin esto, con la API caída un día, el CSV reescribiría con 3 decimales los meses que
    la API trae con 4 (2024-04..11, difieren 0,0005), y al día siguiente la API los volvería a
    escribir. El respaldo trae los meses que falten, no revierte a la primaria. Si todos los
    meses están protegidos, la serie igual queda cubierta: la base ya la tiene completa.

    `despues_de`: {serie: mes} de las series que ya cubrió una fuente de más prioridad. De esas
    el cuadro sólo escribe los meses POSTERIORES a `mes` (el último que trajo la otra fuente), y
    avisa cuando los hay: la otra fuente va atrasada. Es el CSV del IPC detrás de la API del
    INDEC, que está en BETA y puede quedarse un mes atrás del CSV. `no_pisar` sigue valiendo.

    `ultimos`: si se pasa un dict, se llena con {serie: último mes que trajo la fuente}, antes de
    filtrar por `desde`. Es lo que `main` le pasa al CSV como `despues_de`.

    `describir_error(e)`: texto del error de un cuadro caído para el log y la base. La API del
    INDEC pasa uno que no incluye el token (`source_indec_api.describir_error`).

    `respaldo` es sólo el texto del aviso: a qué fuente caen las series si este cuadro se cae.
    """
    despues_de = despues_de or {}
    cubiertas: set[str] = set()
    for nombre, cuadro in cuadros.items():
        pedidas = {s for s in cuadro["columnas"].values() if s in series}
        if not pedidas:
            continue
        try:
            por_serie, descartes, *efectiva = leer(cuadro)
        except (requests.RequestException, ValueError) as e:
            # FALLA de la corrida, no un aviso suelto. Antes esto era `rep.info`, que sólo
            # imprime: la caída no llegaba a `etl_control_ejecucion.fallas` ni al exit code, y el
            # cron salía verde para siempre mientras las series volvían en silencio a la API
            # atrasada —justo lo que este cambio existe para evitar—.
            #
            # Que la corrida quede en 'falla' NO significa que no entró nada: la API cubre estas
            # series unas líneas más abajo y el dato sigue siendo válido, sólo más viejo. Es el
            # mismo criterio que el resto del repo, donde una fuente caída marca falla aunque el
            # dataset cargue parcialmente.
            #
            # El except es ACOTADO a propósito: `requests.RequestException` (red/HTTP) y el
            # `ValueError` que levantan los parsers ante formato inesperado. Un TypeError o un
            # KeyError son bugs NUESTROS y tienen que tumbar la corrida con su traceback, no
            # disfrazarse de "el INDEC estaba caído".
            caen = sorted(pedidas - despues_de.keys())
            ya = sorted(pedidas & despues_de.keys())
            rep.error(f"cuadro '{nombre}' no disponible ({describir_error(e)})"
                      + (f"; caen {respaldo}: {', '.join(caen)}" if caen else "")
                      + (f"; ya cubiertas por una fuente de más prioridad: {', '.join(ya)}"
                         if ya else ""))
            continue
        if efectiva:
            rep.info(f"{tipo}/{nombre}: {efectiva[0]}")
        for d in descartes:
            rep.info(f"{tipo}/{nombre}: descartado -> {d}")
        for serie in sorted(pedidas):
            filas = por_serie.get(serie) or []
            if not filas:
                # Columna vacía: la serie cae a la API, pero si ya tenía historia es falla.
                _fuente_vacia(rep, serie, f"cuadro '{nombre}'", con_historia)
                continue
            if ultimos is not None:
                ultimos[serie] = filas[-1][0]
            if serie in despues_de:
                corte = despues_de[serie]
                filas = [(f, v) for f, v in filas if f > corte]
                if not filas:
                    # Cubierta por la otra fuente y este cuadro no va adelante: nada que hacer.
                    cubiertas.add(serie)
                    continue
                # No es falla: el dato que hay es válido, sólo que la otra fuente va atrasada.
                rep.info(f"AVISO {serie}: {tipo} va adelantado a la fuente de más prioridad "
                         f"(que llega a {corte:%Y-%m}); se suman {filas[0][0]:%Y-%m}.."
                         f"{filas[-1][0]:%Y-%m} desde el {tipo}")
            if desde:
                filas = [(f, v) for f, v in filas if f >= desde]
            if not filas:
                rep.note(serie, f"cuadro '{nombre}' sin datos desde {desde:%Y-%m}",
                         status="no_publicado")
                continue
            antes = len(filas)
            filas = [(f, v) for f, v in filas if (serie, f) not in no_pisar]
            if antes != len(filas):
                rep.info(f"{serie}: {tipo} sin tocar {antes - len(filas)} meses que ya trae "
                         f"una fuente de más prioridad")
            if not filas:
                rep.note(serie, f"cuadro '{nombre}' no trae ningún mes nuevo", status="sin_cambios")
                cubiertas.add(serie)
                continue
            for fecha, valor in filas:
                rep.tally(db.insert_if_changed(
                    conn, table=config.TABLE, key_cols=config.KEY_COLS,
                    key_vals=[serie, fecha], value_cols=config.VALUE_COLS,
                    row={"valor": valor}, estado="definitivo",
                    fuente=cuadro["url"], force=force,
                ))
            cubiertas.add(serie)
            rep.info(f"{serie:24} {len(filas):>4} meses  "
                     f"{filas[0][0]:%Y-%m}..{filas[-1][0]:%Y-%m}  ult={filas[-1][1]:g}  "
                     f"[{tipo}]")
    return cubiertas


def cargar_indec_api(conn, rep, series, *, con_historia=frozenset(), desde=None,
                     force=False, ultimos=None) -> set[str]:
    """API REST del INDEC (`config.SERIES_INDEC_API`): hoy, ipc_nacional y las `ipim_*`.

    Sin `INDEC_API_TOKEN` en el entorno se saltea con un aviso y NO es falla: la serie sale del
    CSV, como antes de que existiera esta fuente. Con token, cualquier error (HTTP, forma de la
    respuesta, base) sí es falla de la corrida, igual que un cuadro caído, y la serie cae al CSV.
    Las series sin respaldo (`ipim_*`) no caen a ningún lado: `main` las registra como falla
    también sin token, porque esa corrida no las trae de ninguna fuente.
    Un token mal formado (espacios o caracteres de control en el medio) también es falla.

    Los errores de esta fuente NUNCA se interpolan crudos: pasan por
    `source_indec_api.describir_error`, que no incluye el token.
    """
    pedidas = sorted(s for s in config.INDEC_API_POR_SERIE if s in series)
    if not pedidas:
        return set()
    try:
        tok = source_indec_api.token()
    except ValueError as e:   # el mensaje no trae el valor del token
        rep.error(f"api INDEC: {e}; caen a su respaldo, si tienen: {', '.join(pedidas)}")
        return set()
    if not tok:
        rep.info(f"api INDEC: sin {source_indec_api.ENV_TOKEN} en el entorno, se saltea; "
                 f"caen a su respaldo, si tienen: {', '.join(pedidas)}")
        # Las que no tienen respaldo (`ipim_*`: ni cuadro detrás ni id en datos.gob.ar) se quedan
        # sin cargar. Para ellas la falta del token SÍ es falla: si no, la corrida sale verde y
        # la serie envejece hasta que salta la frescura, que es lo que pasó con ripte.
        for serie in pedidas:
            if serie in config.SIN_RESPALDO:
                rep.note(serie, f"sin {source_indec_api.ENV_TOKEN}: la API del INDEC es su única "
                                f"fuente", status="saltado", failure=True)
        return set()
    return _cargar_cuadros(conn, rep, series, config.SERIES_INDEC_API,
                           source_indec_api.get_cuadro, "api INDEC", con_historia=con_historia,
                           desde=desde, force=force, ultimos=ultimos,
                           describir_error=source_indec_api.describir_error,
                           respaldo="a su respaldo, si tienen")


def cargar_csv(conn, rep, series, *, con_historia=frozenset(), desde=None,
               force=False, no_pisar=frozenset(), despues_de=None) -> set[str]:
    """Cuadros CSV del INDEC (`config.SERIES_CSV`): índice de salarios e IPC nacional."""
    return _cargar_cuadros(conn, rep, series, config.SERIES_CSV, source_csv.leer_cuadro,
                           "csv INDEC", con_historia=con_historia, desde=desde, force=force,
                           no_pisar=no_pisar, despues_de=despues_de)


def cargar_pdf(conn, rep, series, *, con_historia=frozenset(), desde=None,
               force=False) -> set[str]:
    """Publicaciones PDF (`config.SERIES_PDF`): el RIPTE de la Secretaría de Trabajo.

    En la base, `fuente` es la página de la publicación (fija) y no el PDF, que cambia de nombre
    todos los meses: así `CUADRO_POR_SERIE` sigue reconociendo las filas del cuadro. La URL del
    PDF leído queda en el log.
    """
    return _cargar_cuadros(conn, rep, series, config.SERIES_PDF, source_pdf.get_cuadro,
                           "pdf Trabajo", con_historia=con_historia, desde=desde, force=force)


def cargar_html(conn, rep, series, *, con_historia=frozenset(), desde=None,
                force=False, ultimos=None) -> set[str]:
    """Páginas HTML (`config.SERIES_HTML`): el SMVM del Consejo del Salario.

    `fuente` es la página (fija); la resolución vigente y su link quedan en el log.
    """
    return _cargar_cuadros(conn, rep, series, config.SERIES_HTML, source_html.get_cuadro,
                           "html Trabajo", con_historia=con_historia, desde=desde, force=force,
                           ultimos=ultimos)


def _complemento_api(conn, rep, serie: str, ultimo: dt.date, *, desde=None, force=False,
                     protegidos=frozenset()) -> None:
    """La API suma los meses POSTERIORES a `ultimo` de una serie que ya cubrió su cuadro.

    Para cuadros que no muestran la serie entera hacia adelante (`complemento_api` en la config):
    la página del SMVM corta en dic-2026 aunque la Res. 4/2026 fija hasta abr-2027. Sin esto,
    con la página arriba la API no se consultaría nunca y un mes que sólo ella trae no entraría.

    No pelea con el cuadro por construcción: nunca escribe un mes <= `ultimo` (el cuadro manda
    ahí) ni uno de `protegidos` (fila vigente que ya vino del cuadro, por si la página un día
    muestra menos meses que antes). Si después el cuadro publica esos meses, los escribe él.

    La API caída o vacía es un AVISO y no una falla: la primaria ya cubrió la serie, y una API
    muerta no tiene que poner roja cada corrida (lo está desde el 2026-12-05).
    """
    serie_id = config.SERIES_META[serie][0]
    try:
        filas, descartes = source.get_serie(serie_id)
    except (requests.RequestException, ValueError) as e:
        rep.info(f"AVISO {serie}: complemento de la API no disponible ({e}); quedan los meses "
                 f"del cuadro, hasta {ultimo:%Y-%m}")
        return
    for d in descartes:
        rep.info(f"{serie}: descartado -> {d}")
    filas = [(f, v) for f, v in filas
             if f > ultimo and (serie, f) not in protegidos and (not desde or f >= desde)]
    if not filas:
        rep.info(f"{serie}: la API no trae meses posteriores a {ultimo:%Y-%m} del cuadro")
        return
    for fecha, valor in filas:
        rep.tally(db.insert_if_changed(
            conn, table=config.TABLE, key_cols=config.KEY_COLS,
            key_vals=[serie, fecha], value_cols=config.VALUE_COLS,
            row={"valor": valor}, estado="definitivo",
            fuente=source.url_serie(serie_id), force=force,
        ))
    rep.info(f"{serie:24} {len(filas):>4} meses  {filas[0][0]:%Y-%m}..{filas[-1][0]:%Y-%m}  "
             f"ult={filas[-1][1]:g}  [complemento API, después del cuadro]")


def _actual_por_mes(conn, series) -> dict[tuple[str, dt.date], tuple[str | None, str | None]]:
    """(serie, mes) -> (estado, fuente) de la fila que HOY muestra `etl_datos_gob_actual`."""
    with conn.cursor() as cur:
        cur.execute(f"select serie, date, estado, fuente from {config.ACTUAL_VIEW} "
                    f"where serie = any(%s)", (list(series),))
        return {(s, d): (e, f) for s, d, e, f in cur.fetchall()}


def cargar_xls(conn, rep, series, *, con_historia=frozenset(), desde=None,
               force=False, desest=None) -> set[str]:
    """Carga las planillas .xls del INDEC (`config.SERIES_XLS`), fuente PRIMARIA de esas series.

    Mismo contrato que `_cargar_cuadros`: devuelve las series cubiertas, y una planilla caída es
    `rep.error` (falla de la corrida) y esas series caen a la API de respaldo.

    ESTADO. La planilla marca sus meses: '*' en la celda del año (todo el año provisorio; hoy
    2024, 2025 y 2026) y 'e' pegada al mes (estimado; hoy agosto-2026). Un mes con cualquiera de
    las dos marcas entra 'provisorio'; sin marca, 'definitivo'. Se juntan las dos marcas en un solo
    estado porque para el consumidor significan lo mismo —el INDEC lo va a revisar— y porque el
    repo no tiene un estado 'estimado' en ningún otro dataset. La 'e' de la leyenda dice "para
    exportaciones", pero la marca está en la FILA y el saldo depende de la expo; además ese mes cae
    en un año con '*', así que las tres series quedan provisorias igual.

    POR QUÉ `etl_datos_gob_actual` SIGUE SIN CASE DE PRECEDENCIA (definitivo > provisorio, como en
    cemento): acá el 'definitivo' de la API es VIEJO. La API no marca nada y trae 'definitivo'
    para meses que el INDEC todavía llama provisorios, con una versión anterior del número
    (julio-2026 de impo: 6.738,68 en la API, 6.755,73 revisado en la planilla). Un CASE haría ganar
    ese número viejo sobre la revisión más nueva. Se queda `ingested_at desc`: gana lo último
    publicado por la fuente primaria, y el estado es un atributo de esa fila, no un rango.

    Lo que eso exige, y resuelve el `forzar` de abajo: cuando el INDEC le saca la marca a un mes
    SIN cambiar el número, `insert_if_changed` compara contra el último snapshot de (clave,
    'definitivo') —el de la API, con el mismo valor— y devuelve 'sin_cambios'. La fila vigente
    seguiría siendo la 'provisorio' para siempre. Por eso, si el estado que trae la planilla es
    distinto del que muestra hoy la vista, se inserta aunque el valor no haya cambiado. El caso
    inverso —un mes 'definitivo' de la API que la planilla marca provisorio— no lo necesita (no hay
    snapshot 'provisorio' previo, entra 'nuevo'), pero sí lo necesita si ya hubo uno.

    `desest`: si se pasa un dict, se llena con {serie: (filas, fuente, archivo)} de las columnas
    `desest` de las planillas leídas (la desest oficial de isac e ipi). No se escribe acá: es otro
    carril, y lo escribe `cargar_desest_oficial`.
    """
    cubiertas: set[str] = set()
    for nombre, cuadro in config.SERIES_XLS.items():
        pedidas = {s for s in cuadro["columnas"].values() if s in series}
        if not pedidas:
            continue
        try:
            por_serie, por_serie_desest, descartes, archivo = source_xls.get_cuadro(cuadro)
            vigente = _actual_por_mes(conn, pedidas)
            # Planilla vieja servida por una caché: pasa todas las validaciones de formato pero
            # termina antes de lo que ella misma ya cargó. Se rechaza entera, porque sus valores
            # podrían ser una versión anterior de meses ya revisados.
            ya_cargado = max((f for (_, f), (_, fu) in vigente.items() if fu == cuadro["url"]),
                             default=None)
            trae = max((f for filas in por_serie.values() for f, _, _ in filas), default=None)
            if ya_cargado and (trae is None or trae < ya_cargado):
                raise ValueError(f"trae hasta {trae}, pero la base ya tiene hasta {ya_cargado} "
                                 f"de esta misma planilla (¿versión vieja en caché?)")
        except (requests.RequestException, ValueError) as e:
            # Mismo criterio y mismo except acotado que `_cargar_cuadros`: falla de la corrida, y las
            # series caen a la API. Un bug nuestro (TypeError, KeyError) tiene que tumbar la
            # corrida con su traceback.
            rep.error(f"planilla '{nombre}' no disponible ({e}); "
                      f"caen a la API de respaldo: {', '.join(sorted(pedidas))}")
            continue
        if archivo != cuadro["url"]:
            rep.info(f"xls/{nombre}: {archivo}")
        for d in descartes:
            rep.info(f"xls/{nombre}: descartado -> {d}")
        if desest is not None:
            for serie, filas in por_serie_desest.items():
                if serie in series and filas:
                    desest[serie] = (filas, cuadro["url"], archivo)
        for serie in sorted(pedidas):
            filas = por_serie.get(serie) or []
            if not filas:
                _fuente_vacia(rep, serie, f"planilla '{nombre}'", con_historia)
                continue
            if desde:
                filas = [(f, v, e) for f, v, e in filas if f >= desde]
            if not filas:
                rep.note(serie, f"planilla '{nombre}' sin datos desde {desde:%Y-%m}",
                         status="no_publicado")
                continue
            for fecha, valor, estado in filas:
                previo = vigente.get((serie, fecha))
                forzar = force or (previo is not None and previo[0] != estado)
                rep.tally(db.insert_if_changed(
                    conn, table=config.TABLE, key_cols=config.KEY_COLS,
                    key_vals=[serie, fecha], value_cols=config.VALUE_COLS,
                    row={"valor": valor}, estado=estado,
                    fuente=cuadro["url"], force=forzar,
                ))
            cubiertas.add(serie)
            provisorios = sum(1 for *_, e in filas if e == "provisorio")
            rep.info(f"{serie:24} {len(filas):>4} meses  "
                     f"{filas[0][0]:%Y-%m}..{filas[-1][0]:%Y-%m}  ult={filas[-1][1]:g} "
                     f"({filas[-1][2]})  provisorios={provisorios}  [xls INDEC]")
    return cubiertas


def cargar_desest_oficial(conn, series, *, desde=None, del_cuadro=None) -> list[dict]:
    """Baja las desestacionalizadas que publica el propio organismo (config.DESEST_OFICIAL).

    `del_cuadro`: {serie: (filas, fuente, archivo)} que ya trajo una planilla del INDEC (ver
    `cargar_xls`). Esas series salen de ahí y NO se piden a la API, que queda de respaldo: si la
    planilla no estuvo, la serie no aparece en el dict y se baja de la API como antes. `fuente`
    es la URL fija del cuadro (la página del tema), y el archivo leído va en `parametros`.

    Entran por el mismo carril que el X-13 propio —estado='desestacionalizado' bajo el slug de la
    serie base— para que caigan en `valor_desest` de la vista de consumo. Lo que las distingue es
    `fuente` (URL de la API, no 'census x13') y `parametros` ({"origen": "indec"}).

    UPSERT y no `insert_if_changed`: sobre estado='desestacionalizado' hay un unique index parcial
    por (serie, date), así que este carril NO es append-only. Un snapshot nuevo lo violaría.

    Devuelve resultados con la forma de `seasonal._result` para que los reporte el bloque
    `[dataset / desest]`, que es donde se cuentan los upserts de ESE carril. Reportarlos con
    `rep.info` dejaba las filas escritas sin aparecer en ningún contador de la corrida.
    """
    resultados: list[dict] = []
    del_cuadro = del_cuadro or {}
    nota = ("serie desestacionalizada publicada por el organismo; "
            "no es una corrida X-13 de este repo")
    for serie, serie_id in config.DESEST_OFICIAL.items():
        if serie not in series:
            continue
        if serie in del_cuadro:
            filas, fuente, archivo = del_cuadro[serie]
            params = Json({"origen": "indec", "cuadro": archivo, "nota": nota})
            descartes = []
        else:
            try:
                filas, descartes = source.get_serie(serie_id)
            except Exception as e:
                resultados.append(seasonal._result(serie, "error",
                                                   reason=f"bajando desest oficial {serie_id}: {e}"))
                continue
            params = Json({"origen": "indec", "id_api": serie_id, "nota": nota})
            fuente = source.url_serie(serie_id)
            # Respaldo: no pisar los meses que ya escribió la planilla. Este carril es UPSERT, así
            # que sin este filtro un día sin planilla devolvería toda la serie a la versión de la
            # API (difiere en todos los meses, hasta 0,55 % en isac) y cambiaría `fuente`.
            cuadros = config.CUADRO_POR_SERIE.get(serie, frozenset())
            if cuadros:
                with conn.cursor() as cur:
                    cur.execute(
                        f"""select date from {config.TABLE}
                            where serie = %s and estado = 'desestacionalizado'
                              and fuente = any(%s)""",
                        (serie, list(cuadros)))
                    protegidos = {r[0] for r in cur.fetchall()}
                antes = len(filas)
                filas = [(f, v) for f, v in filas if f not in protegidos]
                if antes != len(filas):
                    print(f"  {serie} (desest oficial): respaldo API sin tocar "
                          f"{antes - len(filas)} meses que ya trae la planilla")
        for d in descartes:
            print(f"  {serie} (desest oficial): descartado -> {d}")
        if desde:
            filas = [(f, v) for f, v in filas if f >= desde]
        if not filas:
            resultados.append(seasonal._result(serie, "skipped",
                                               reason="desest oficial sin datos"))
            continue
        with conn.cursor() as cur:
            for fecha, valor in filas:
                cur.execute(
                    f"""insert into {config.TABLE} (serie, date, valor, estado, fuente, parametros)
                        values (%s, %s, %s, 'desestacionalizado', %s, %s)
                        on conflict (serie, date) where estado = 'desestacionalizado'
                        do update set valor = excluded.valor, fuente = excluded.fuente,
                                      parametros = excluded.parametros, ingested_at = now()""",
                    (serie, fecha, valor, fuente, params))
        conn.commit()
        resultados.append(seasonal._result(serie, "ok", n=len(filas), mode="indec"))
    return resultados


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="etl datos_gob",
                                 description="ETL de la API oficial de series de tiempo")
    ap.add_argument("--force", action="store_true", help="insertar aunque no cambie")
    ap.add_argument("--serie", action="append", metavar="NOMBRE",
                    help="correr sólo esa serie (repetible)")
    ap.add_argument("--desde", metavar="YYYY-MM", type=_mes,
                    help="cargar sólo desde ese mes (default: toda la serie)")
    ap.add_argument("--no-desest", action="store_true",
                    help="saltear la desestacionalización X-13")
    ap.add_argument("--x13-out", metavar="DIR",
                    help="guardar la salida de X-13 (html/factores/diagnósticos) en DIR")
    args = ap.parse_args(argv)

    series = args.serie or config.SERIES
    desconocidas = [s for s in series if s not in config.SERIES_META]
    if desconocidas:
        ap.error(f"serie(s) desconocida(s): {', '.join(desconocidas)}. "
                 f"Opciones: {', '.join(config.SERIES)}")

    # INVARIANTE: ninguna serie puede tener a la vez X-13 propio y desest oficial. Las dos
    # escriben (serie, date, estado='desestacionalizado') y el unique index parcial deja UNA sola
    # fila: la última en correr pisaría a la otra sin ruido, y `valor_desest` mezclaría orígenes
    # según el orden de ejecución. Se valida acá, antes de tocar la base y la red.
    solapadas = sorted({s for s, _ in desest_params.jobs_for("datos_gob")}
                       & set(config.DESEST_OFICIAL))
    if solapadas:
        ap.error(f"serie(s) con desest duplicada: {', '.join(solapadas)}. Están en DESEST_OFICIAL "
                 f"(config.py) y en el bloque [datos_gob] de etl/series_desest.toml. Va una sola: "
                 f"si el organismo publica la ajustada, sacarla del toml.")

    # Una columna `desest` de una planilla es la desest OFICIAL de esa serie: tiene que estar en
    # DESEST_OFICIAL, que es lo que el chequeo de arriba cruza contra el toml.
    sin_oficial = sorted({s for c in config.SERIES_XLS.values() for s in c.get("desest", {}).values()}
                         - set(config.DESEST_OFICIAL))
    if sin_oficial:
        ap.error(f"columna(s) `desest` en SERIES_XLS de serie(s) que no están en DESEST_OFICIAL: "
                 f"{', '.join(sin_oficial)}")

    rep = report.Report("datos_gob", "run")
    rep.info(f"fuente: {source.BASE} | series: {len(series)}")
    conn = db.get_conn()
    try:
        sincronizar_dimension(conn)

        # PRIMERO los cuadros del INDEC (CSV y XLS): son la fuente primaria de las series que
        # listan config.SERIES_CSV y config.SERIES_XLS. Lo que cubran NO se vuelve a pedir a la
        # API, y así la prioridad queda decidida por quién ESCRIBE y no por quién escribió último. `etl_datos_gob_actual` desempata por `ingested_at desc`
        # y no tiene un CASE de precedencia por fuente: si las dos escribieran el mismo mes, el
        # ganador dependería del orden de ejecución, que es exactamente lo que no queremos.
        con_historia = _series_con_historia(conn, series)
        kw = dict(con_historia=con_historia, desde=args.desde, force=args.force)
        # La API del INDEC va antes que todo. El CSV corre igual para sus series, pero:
        #  - de las que la API cubrió, sólo suma los meses POSTERIORES al último de la API (la
        #    API está en BETA y puede quedar atrás del CSV; sin esto, el mes nuevo no entraba y
        #    la corrida salía verde), con un AVISO cuando pasa;
        #  - de las que no cubrió, trae todo como respaldo;
        #  - en los dos casos, no pisa los meses que la API del INDEC ya dejó vigentes.
        ultimos_indec_api: dict[str, dt.date] = {}
        cubiertas = cargar_indec_api(conn, rep, series, ultimos=ultimos_indec_api, **kw)
        despues_de = {s: ultimos_indec_api[s] for s in cubiertas}
        de_indec_api = [s for s in series if s in config.INDEC_API_POR_SERIE]
        urls_indec_api = {c["url"] for c in config.SERIES_INDEC_API.values()}
        no_pisar = {k for k, (_, fuente) in _actual_por_mes(conn, de_indec_api).items()
                    if fuente in urls_indec_api} if de_indec_api else set()
        cubiertas |= cargar_csv(conn, rep, series, no_pisar=no_pisar, despues_de=despues_de,
                                **kw)
        desest_cuadro: dict = {}
        cubiertas |= cargar_xls(conn, rep, series, desest=desest_cuadro, **kw)
        cubiertas |= cargar_pdf(conn, rep, series, **kw)
        ultimos_html: dict[str, dt.date] = {}
        de_html = cargar_html(conn, rep, series, ultimos=ultimos_html, **kw)
        cubiertas |= de_html
        # Cuadros que no muestran toda la serie hacia adelante: la API suma lo posterior.
        complementar = [s for s in sorted(de_html)
                        if config.SERIES_HTML[config.HTML_POR_SERIE[s]].get("complemento_api")
                        and config.SERIES_META[s][0] is not None and s in ultimos_html]
        respaldo = [s for s in series if s not in cubiertas and s in config.CUADRO_POR_SERIE]
        # Meses que la fila vigente ya trae del cuadro primario: el respaldo NO los toca. Sin
        # esto, con la planilla caída la API volvería a escribir su versión VIEJA de 2022-2023
        # (difiere hasta 149 USD M por mes, ver SERIES_XLS): `insert_if_changed` la compara contra
        # el último 'definitivo', que es el del cuadro, ve un cambio y la inserta como la más
        # nueva. El respaldo existe para traer meses que el cuadro no tiene, no para revertirlo.
        vigilar = respaldo + complementar
        del_cuadro = {k for k, (_, fuente) in _actual_por_mes(conn, vigilar).items()
                      if fuente in config.CUADRO_POR_SERIE[k[0]]} if vigilar else set()
        for serie in complementar:
            _complemento_api(conn, rep, serie, ultimos_html[serie], desde=args.desde,
                             force=args.force, protegidos=del_cuadro)
        for serie in series:
            if serie in cubiertas:
                continue
            serie_id = config.SERIES_META[serie][0]
            if serie_id is None:
                # Serie sin id en datos.gob.ar (las `ipim_*`): no hay respaldo que pedir. Su única
                # fuente ya dejó registrado por qué no la cubrió (sin token, API caída, vacía o
                # `--desde` que filtró todo); ver `cargar_indec_api`.
                continue
            if serie in config.CUADRO_POR_SERIE:
                # "no la cubrió", no "no existe el cuadro": se llega acá por tres caminos —el
                # cuadro se cayó, la columna vino vacía, o `--desde` filtró todas sus filas—.
                rep.info(f"{serie}: el cuadro del INDEC no la cubrió, se usa la API de respaldo")
            try:
                filas, descartes = source.get_serie(serie_id)
            except Exception as e:
                rep.note(serie, f"ERROR bajando {serie_id}: {e}", status="saltado", failure=True)
                continue
            for d in descartes:
                # Un dato tirado se avisa: es una anomalía de la fuente, no ruido nuestro.
                rep.info(f"{serie}: descartado -> {d}")
            if not filas:
                _fuente_vacia(rep, serie, f"la API ({serie_id})", con_historia)
                continue
            if args.desde:
                filas = [(f, v) for f, v in filas if f >= args.desde]
            if serie in config.CUADRO_POR_SERIE and filas:
                antes = len(filas)
                filas = [(f, v) for f, v in filas if (serie, f) not in del_cuadro]
                if antes != len(filas):
                    rep.info(f"{serie}: respaldo API sin tocar {antes - len(filas)} meses que ya "
                             f"trae la fuente primaria")
                if not filas:
                    rep.note(serie, "la API no trae ningún mes que no tenga ya el cuadro",
                             status="sin_cambios")
                    continue
            if not filas:
                rep.note(serie, "sin datos" + (f" desde {args.desde:%Y-%m}" if args.desde else ""),
                         status="no_publicado")
                continue
            for fecha, valor in filas:
                rep.tally(db.insert_if_changed(
                    conn, table=config.TABLE, key_cols=config.KEY_COLS,
                    key_vals=[serie, fecha], value_cols=config.VALUE_COLS,
                    row={"valor": valor}, estado="definitivo",
                    fuente=source.url_serie(serie_id), force=args.force,
                ))
            rep.info(f"{serie:24} {len(filas):>4} meses  "
                     f"{filas[0][0]:%Y-%m}..{filas[-1][0]:%Y-%m}  ult={filas[-1][1]:g}")
        # Se BAJA acá (es un GET a la API) pero se REPORTA en el bloque de desest, porque escribe
        # en ese carril y sus upserts se cuentan ahí. `--force` no viaja: este camino siempre
        # upsertea, no tiene el fast-path de "si no cambió no escribas" que `--force` saltea.
        desest_oficial = ([] if args.no_desest
                          else cargar_desest_oficial(conn, series, desde=args.desde,
                                                     del_cuadro=desest_cuadro))
        rep.summary()

        # X-13 sobre la serie REAL (ver la clave `view` en etl/series_desest.toml). A diferencia
        # del resto del repo NO se condiciona a `rep.changed`: el insumo es la serie deflactada,
        # así que un mes nuevo del IPC cambia toda la serie real aunque las ventas no se hayan
        # movido, y la desest quedaría vieja.
        if not args.no_desest:
            seasonal.run_desest(conn, "datos_gob",
                                desest_params.build_jobs("datos_gob", keep_dir=args.x13_out),
                                extra=desest_oficial)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
