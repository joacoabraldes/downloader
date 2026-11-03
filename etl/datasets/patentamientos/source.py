"""Fuente DNRPA (datos.jus.gob.ar): microdatos de inscripciones iniciales + agregado de control.

Desde nov-2026 patentamientos sale de los **microdatos abiertos** de la DNRPA, no de SIOMAA (su
informe quedó detrás de un reCAPTCHA v3 que no se puede automatizar). Dos datasets CKAN:

1. `inscripciones-iniciales-de-autos`: una fila por inscripción inicial. Recursos:
   - un ZIP por año (`dnrpa-inscripciones-iniciales-autos-AAAA.zip`, un CSV por mes adentro).
     El del año corriente trae los meses publicados hasta la fecha;
   - el CSV del último mes (`...-AAAAMM.csv`).
   Las URLs llevan el id del recurso y cambian cuando la DNRPA lo rehace: se descubren SIEMPRE
   por la API (`package_show`), nunca se arman a mano.
2. `estadistica-de-tramites-de-automotores`, recurso "inscripciones iniciales de automotores":
   el total mensual por provincia. Se usa sólo como CONTROL del conteo (ver run.py).

La DNRPA **revisa** archivos ya publicados: los ZIP de 2025 y 2026 se rehicieron el 2026-10-07,
y el de 2024 el 2025-03-20. Por eso run.py relee el año corriente y el anterior en cada corrida
(ver `run.years_to_read`).

No hay parseo de meses en texto: el mes sale de `tramite_fecha` (ISO, `AAAA-MM-DD`).
"""
from __future__ import annotations

import datetime as dt
import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass

import pandas as pd

from etl.core import http

CKAN_API = "https://datos.jus.gob.ar/api/3/action/package_show"
MICRO_PACKAGE = "inscripciones-iniciales-de-autos"
AGG_PACKAGE = "estadistica-de-tramites-de-automotores"
TIMEOUT = 300  # los ZIP anuales pesan hasta ~18 MB

# Nombre de archivo de los recursos de microdatos: año (ZIP) o año+mes (CSV).
_MICRO_RX = re.compile(r"dnrpa-inscripciones-iniciales-autos-(\d{4})(\d{2})?\.(zip|csv)$",
                       re.IGNORECASE)

# Columnas del microdato que se usan. El resto (titular, registro, uso, ...) no se lee.
_COLS = {
    "tramite_tipo": "tramite",
    "tramite_fecha": "fecha",
    "automotor_tipo_codigo": "codigo",
    "automotor_tipo_descripcion": "descripcion",
    "automotor_marca_descripcion": "marca",
    "automotor_modelo_descripcion": "modelo_desc",
}
_AGG_COLS = ("tipo_vehiculo", "anio_inscripcion_inicial", "mes_inscripcion_inicial",
             "cantidad_inscripciones_iniciales")
KEY_COLS = ["month", "tramite", "codigo", "descripcion", "modelo"]


class FormatoInesperado(RuntimeError):
    """La API o el archivo no tienen la forma esperada. No se adivina: se corta."""


@dataclass(frozen=True)
class Resource:
    url: str
    name: str
    year: int
    month: int | None        # None = ZIP anual
    kind: str                # "zip" | "csv"
    last_modified: str       # ISO de CKAN ('' si no viene)


def package_url(package_id: str) -> str:
    return f"{CKAN_API}?id={package_id}"


def fetch_package(package_id: str) -> dict:
    """`result` de `package_show`. Falla si la API no contesta un JSON con success=true."""
    resp = http.fetch(package_url(package_id), timeout=60)
    try:
        body = resp.json()
    except ValueError:
        raise FormatoInesperado(
            f"{package_id}: la API no devolvió JSON (Content-Type "
            f"{resp.headers.get('Content-Type')!r}): {resp.text[:200]!r}") from None
    if not body.get("success") or "result" not in body:
        raise FormatoInesperado(f"{package_id}: package_show sin éxito: {str(body)[:200]}")
    return body["result"]


def micro_resources(package: dict) -> list[Resource]:
    """Recursos de microdatos del paquete, ordenados por (año, mes). Falla si no hay ninguno."""
    out = []
    for r in package.get("resources", []):
        url = r.get("url") or ""
        m = _MICRO_RX.search(url)
        if not m:
            continue
        year, month, kind = int(m.group(1)), m.group(2), m.group(3).lower()
        if (kind == "zip") != (month is None):
            continue  # un ZIP mensual o un CSV anual no son parte del esquema conocido
        out.append(Resource(url=url, name=r.get("name") or "", year=year,
                            month=int(month) if month else None, kind=kind,
                            last_modified=r.get("last_modified") or r.get("created") or ""))
    if not out:
        raise FormatoInesperado(
            f"{package.get('name')}: ningún recurso con nombre dnrpa-inscripciones-iniciales-autos-*")
    return sorted(out, key=lambda r: (r.year, r.month or 0))


def _norm(texto: str) -> str:
    sin_acentos = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return " ".join(sin_acentos.lower().split())


def aggregate_resource(package: dict) -> Resource:
    """El CSV "inscripciones iniciales de automotores" del paquete de estadística.

    Se busca por nombre (sin acentos ni mayúsculas): el mismo paquete trae otros trámites, y el
    nombre de archivo lleva el rango de fechas, que cambia cada mes.
    """
    cands = []
    for r in package.get("resources", []):
        name = _norm(r.get("name") or "")
        if ("inscripciones iniciales" in name and "automotores" in name
                and (r.get("format") or "").upper() == "CSV"):
            cands.append(r)
    if not cands:
        raise FormatoInesperado(
            f"{package.get('name')}: no hay recurso CSV 'inscripciones iniciales de automotores'")
    r = max(cands, key=lambda x: x.get("last_modified") or x.get("created") or "")
    return Resource(url=r["url"], name=r.get("name") or "", year=0, month=None, kind="csv",
                    last_modified=r.get("last_modified") or r.get("created") or "")


def download(url: str) -> bytes:
    return http.fetch(url, timeout=TIMEOUT).content


def _read_csv(raw: bytes, origen: str) -> pd.DataFrame:
    """Claves agregadas de un CSV mensual de microdatos (ver `KEY_COLS` + `n`)."""
    lineas = raw[:8192].decode("utf-8-sig", errors="replace").splitlines()
    cols = [c.strip().strip('"') for c in lineas[0].split(",")] if lineas else []
    faltan = [c for c in _COLS if c not in cols]
    if faltan:
        raise FormatoInesperado(f"{origen}: faltan columnas {faltan}")
    df = pd.read_csv(io.BytesIO(raw), dtype=str, encoding="utf-8-sig", keep_default_na=False,
                     usecols=list(_COLS))
    df = df.rename(columns=_COLS)
    for c in ("tramite", "codigo", "descripcion", "marca", "modelo_desc"):
        df[c] = df[c].str.strip()
    ym = df["fecha"].str.extract(r"^(\d{4})-(\d{2})-\d{2}")
    malas = ym[0].isna()
    if malas.any():
        ej = df.loc[malas, "fecha"].head(3).tolist()
        raise FormatoInesperado(
            f"{origen}: {int(malas.sum())} filas con tramite_fecha inválida {ej}")
    df["month"] = [dt.date(int(y), int(m), 1) for y, m in zip(ym[0], ym[1])]
    df["modelo"] = (df["marca"] + " " + df["modelo_desc"]).str.strip()
    return df.groupby(KEY_COLS, sort=False).size().rename("n").reset_index()


def read_microdata(raw: bytes, kind: str, origen: str = "") -> pd.DataFrame:
    """Claves agregadas (`KEY_COLS` + `n`) de un recurso: ZIP anual o CSV mensual."""
    if kind == "csv":
        return _read_csv(raw, origen)
    if kind != "zip":
        raise ValueError(kind)
    frames = []
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        miembros = [i for i in z.infolist() if i.filename.lower().endswith(".csv")]
        if not miembros:
            raise FormatoInesperado(f"{origen}: el ZIP no trae CSVs")
        for info in miembros:
            frames.append(_read_csv(z.read(info), f"{origen}:{info.filename}"))
    df = pd.concat(frames, ignore_index=True)
    # Un mes repartido en dos miembros (hoy no pasa) se vuelve a sumar por clave.
    return df.groupby(KEY_COLS, sort=False)["n"].sum().reset_index()


def read_aggregate(raw: bytes) -> dict[dt.date, int]:
    """{mes: inscripciones iniciales de automotores, total país} del CSV de estadística."""
    df = pd.read_csv(io.BytesIO(raw), encoding="utf-8-sig", dtype=str, keep_default_na=False)
    faltan = [c for c in _AGG_COLS if c not in df.columns]
    if faltan:
        raise FormatoInesperado(f"agregado DNRPA: faltan columnas {faltan}")
    df = df[df["tipo_vehiculo"].str.strip().str.lower() == "automotores"]
    if df.empty:
        raise FormatoInesperado("agregado DNRPA: ninguna fila con tipo_vehiculo=Automotores")
    try:
        n = pd.to_numeric(df["cantidad_inscripciones_iniciales"], errors="raise")
        y = df["anio_inscripcion_inicial"].astype(int)
        m = df["mes_inscripcion_inicial"].astype(int)
    except ValueError as e:
        raise FormatoInesperado(f"agregado DNRPA: valor no numérico ({e})") from None
    tot = n.groupby([y, m]).sum()
    return {dt.date(int(a), int(b), 1): int(v) for (a, b), v in tot.items()}
