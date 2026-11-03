"""Clasificación de los microdatos DNRPA en los 4 segmentos del mercado 4W y armado de las series.

Las reglas son DATOS, no código: `mapping.toml` (versión, trámites, overrides, umbral) y
`mapping_types.csv` (segmento por par código/descripción). Ver el header del .toml.

Regla de conteo (calibrada, ver README *La fuente de patentamientos*):
  - Cada fila del microdato es UNA inscripción inicial. No se pondera por
    `titular_porcentaje_titularidad`: el archivo trae un solo titular por vehículo (las filas con
    50% no tienen la fila del socio) y el conteo simple reproduce el agregado de la DNRPA.
  - El mes es el de `tramite_fecha`.
  - Total del mercado = suma de los 4 segmentos mapeados, NO el total de filas: los excluidos
    (trámites raros, cuatriciclos, casas rodantes, trailers livianos) no son mercado 4W.

La entrada es un DataFrame ya agregado por clave (ver `source.read_microdata`): columnas
`month` (date, primer día), `tramite`, `codigo`, `descripcion`, `modelo` ("marca modelo") y `n`.
Agregar antes de clasificar baja ~600.000 filas por año a unas decenas de miles de claves.
"""
from __future__ import annotations

import csv
import datetime as dt
import os
import re
import tomllib
from dataclasses import dataclass, field

import pandas as pd

_DIR = os.path.dirname(__file__)
MAPPING_TOML = os.path.join(_DIR, "mapping.toml")
MAPPING_CSV = os.path.join(_DIR, "mapping_types.csv")

SEGMENTS = ["autos", "comercial_liviano", "comercial_pesado", "otros_pesados"]
EXCLUDED = "excluido"
_VALID_SEGMENTS = set(SEGMENTS) | {EXCLUDED}

# Subtotales: igual que la Tabla 1 de SIOMAA, acumulativos.
SUBTOTALS = {
    "autos_cl": ["autos", "comercial_liviano"],
    "autos_cl_cp": ["autos", "comercial_liviano", "comercial_pesado"],
    "total_mercado": SEGMENTS,
}

# Cuántos ejemplos de marca/modelo se muestran por desconocido.
_EJEMPLOS = 3


class MappingError(RuntimeError):
    """El archivo de mapeo está mal formado. No se adivina: se corta."""


@dataclass(frozen=True)
class Override:
    descripcion: re.Pattern
    modelo: re.Pattern
    segment: str


@dataclass(frozen=True)
class Mapping:
    version: str
    tramites_validos: frozenset
    tramites_excluidos: frozenset
    pairs: dict            # (codigo, descripcion) -> segmento
    overrides: tuple       # Override, en orden
    fraccion: float
    filas_min: int

    def umbral(self, filas_mes: int) -> float:
        """Filas desconocidas toleradas en un mes de `filas_mes` filas."""
        return max(self.filas_min, self.fraccion * filas_mes)


@dataclass
class MonthResult:
    month: dt.date
    filas: int = 0                       # filas del microdato del mes (todas)
    segments: dict = field(default_factory=lambda: {s: 0 for s in SEGMENTS})
    excluidas: int = 0
    desconocidas: int = 0
    # [(tipo, clave, n, ejemplos)]: tipo = "tipo" o "tramite"
    detalle_desconocidos: list = field(default_factory=list)

    def series(self) -> dict[str, int]:
        """Las 7 series: los 4 segmentos más los subtotales."""
        return build_series(self.segments)


def build_series(segments: dict[str, int]) -> dict[str, int]:
    out = {s: int(segments.get(s, 0)) for s in SEGMENTS}
    for name, parts in SUBTOTALS.items():
        out[name] = sum(out[p] for p in parts)
    return out


def load(toml_path: str = MAPPING_TOML, csv_path: str = MAPPING_CSV) -> Mapping:
    with open(toml_path, "rb") as f:
        cfg = tomllib.load(f)
    try:
        version = str(cfg["version"])
        validos = frozenset(cfg["tramites_validos"])
        excluidos = frozenset(cfg["tramites_excluidos"])
        umbral = cfg["desconocidos"]
        fraccion, filas_min = float(umbral["fraccion"]), int(umbral["filas_min"])
    except KeyError as e:
        raise MappingError(f"{os.path.basename(toml_path)}: falta la clave {e}") from None
    if validos & excluidos:
        raise MappingError(f"trámites en las dos listas: {sorted(validos & excluidos)}")

    overrides = []
    for i, ov in enumerate(cfg.get("overrides", [])):
        if ov.get("segment") not in _VALID_SEGMENTS:
            raise MappingError(f"override #{i + 1}: segmento inválido {ov.get('segment')!r}")
        overrides.append(Override(re.compile(ov["descripcion"]), re.compile(ov["modelo"]),
                                  ov["segment"]))

    pairs: dict = {}
    with open(csv_path, newline="", encoding="utf-8") as f:
        for n, row in enumerate(csv.DictReader(f), start=2):
            key = (row["tipo_codigo"].strip(), row["tipo_descripcion"].strip())
            seg = row["segment"].strip()
            if seg not in _VALID_SEGMENTS:
                raise MappingError(f"{os.path.basename(csv_path)}:{n}: segmento inválido {seg!r}")
            if key in pairs and pairs[key] != seg:
                raise MappingError(f"{os.path.basename(csv_path)}:{n}: par repetido {key}")
            pairs[key] = seg
    if not pairs:
        raise MappingError(f"{os.path.basename(csv_path)} está vacío")
    return Mapping(version, validos, excluidos, pairs, tuple(overrides), fraccion, filas_min)


def _segment(m: Mapping, codigo: str, descripcion: str, modelo: str) -> str | None:
    """Segmento de una clave, o None si el par (código, descripción) no está mapeado."""
    seg = m.pairs.get((codigo, descripcion))
    if seg is None:
        return None
    for ov in m.overrides:
        if ov.descripcion.search(descripcion) and ov.modelo.search(modelo):
            seg = ov.segment
    return seg


def _ejemplos(modelos) -> str:
    vistos = sorted({x.strip() for x in modelos if x and x.strip()})
    return ", ".join(vistos[:_EJEMPLOS])


def classify(counts: pd.DataFrame, m: Mapping) -> dict[dt.date, MonthResult]:
    """{mes: MonthResult} a partir de las claves agregadas (ver docstring del módulo)."""
    out: dict[dt.date, MonthResult] = {}
    if counts.empty:
        return out
    for month, grupo in counts.groupby("month", sort=True):
        res = MonthResult(month=month, filas=int(grupo["n"].sum()))
        tram_desc: dict = {}
        tipo_desc: dict = {}
        for tramite, codigo, desc, modelo, n in grupo[
                ["tramite", "codigo", "descripcion", "modelo", "n"]].itertuples(index=False):
            n = int(n)
            if tramite in m.tramites_excluidos:
                res.excluidas += n
                continue
            if tramite not in m.tramites_validos:
                tram_desc.setdefault(tramite, [0, []])
                tram_desc[tramite][0] += n
                tram_desc[tramite][1].append(modelo)
                res.desconocidas += n
                continue
            seg = _segment(m, codigo, desc, modelo)
            if seg is None:
                tipo_desc.setdefault((codigo, desc), [0, []])
                tipo_desc[(codigo, desc)][0] += n
                tipo_desc[(codigo, desc)][1].append(modelo)
                res.desconocidas += n
            elif seg == EXCLUDED:
                res.excluidas += n
            else:
                res.segments[seg] += n
        for clave, (n, modelos) in sorted(tram_desc.items(), key=lambda kv: -kv[1][0]):
            res.detalle_desconocidos.append(("tramite", clave, n, _ejemplos(modelos)))
        for clave, (n, modelos) in sorted(tipo_desc.items(), key=lambda kv: -kv[1][0]):
            res.detalle_desconocidos.append(("tipo", clave, n, _ejemplos(modelos)))
        out[month] = res
    return out
