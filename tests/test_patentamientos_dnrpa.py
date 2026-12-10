"""Tests offline del ETL de patentamientos (microdatos DNRPA). Sin red y sin base.

Fixtures (tests/fixtures/):
  - dnrpa_microdatos_sample.csv: 30 filas reales de 2026 (fechas movidas a ago/sep-2026) que
    cubren cada regla del mapeo, los overrides, las exclusiones, un tipo y un trámite
    desconocidos (las dos últimas filas, inventadas sobre una real).
  - ckan_*.json: respuestas de package_show recortadas de las reales (2026-11-02).
  - dnrpa_agregado_sample.csv: agregado por provincia que cierra con el sample.

Esperado del sample, sep-2026 (27 filas): autos 6, comercial_liviano 8, comercial_pesado 3,
otros_pesados 3, excluidas 5 (3 por tipo + 2 por trámite), desconocidas 2. Ago-2026 (3
filas): autos 2, comercial_liviano 1.

Regla de fuentes: total_mercado sale del agregado (config.FUENTE_AGREGADO) y las 6 de detalle
del microdato (config.FUENTE_MICRO).
"""
from __future__ import annotations

import csv
import dataclasses
import datetime as dt
import io
import json
import os
import unittest
import zipfile
from unittest import mock

from etl.core import report
from etl.datasets.patentamientos import config, load_history, mapping, purge_siomaa, run, source

FIX = os.path.join(os.path.dirname(__file__), "fixtures")
SEP, AGO, OCT = dt.date(2026, 9, 1), dt.date(2026, 8, 1), dt.date(2026, 10, 1)
URL_2026 = ("https://datos.jus.gob.ar/dataset/37c9ad39-f092-44be-9b7f-1201b3c4b7a8/resource/"
            "f854085c-73e9-447f-b725-6226b81a1caf/download/dnrpa-inscripciones-iniciales-autos-2026.zip")


def _fixture(name, mode="rb"):
    with open(os.path.join(FIX, name), mode) as f:
        return f.read()


def _package(name):
    return json.loads(_fixture(name, "r"))["result"]


def _sample_rows():
    with open(os.path.join(FIX, "dnrpa_microdatos_sample.csv"), encoding="utf-8-sig",
              newline="") as f:
        rd = csv.DictReader(f)
        return rd.fieldnames, list(rd)


def _csv_bytes(header, rows) -> bytes:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=header, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return ("﻿" + buf.getvalue()).encode("utf-8")


def _zip_by_month(header, rows) -> bytes:
    """ZIP anual como el de la DNRPA: un CSV por mes."""
    por_mes = {}
    for r in rows:
        por_mes.setdefault(r["tramite_fecha"][:7].replace("-", ""), []).append(r)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for ym, filas in sorted(por_mes.items()):
            z.writestr(f"dnrpa-inscripciones-iniciales-autos-{ym}.csv", _csv_bytes(header, filas))
    return buf.getvalue()


def _agg_csv(totales: dict) -> bytes:
    """CSV del agregado DNRPA con {mes: total}, repartido en dos provincias."""
    header = ["tipo_vehiculo", "anio_inscripcion_inicial", "mes_inscripcion_inicial",
              "provincia_inscripcion_inicial", "letra_provincia_inscripcion_inicial",
              "cantidad_inscripciones_iniciales", "provincia_id"]
    rows = []
    for d, n in sorted(totales.items()):
        rows.append(dict(zip(header, ["Automotores", d.year, d.month, "Buenos Aires", "B",
                                      n - n // 2, "06"])))
        rows.append(dict(zip(header, ["Automotores", d.year, d.month, "Córdoba", "X",
                                      n // 2, "14"])))
        rows.append(dict(zip(header, ["Motovehículos", d.year, d.month, "Córdoba", "X",
                                      999, "14"])))
    return _csv_bytes(header, rows)


def _sample_counts():
    return source.read_microdata(_fixture("dnrpa_microdatos_sample.csv"), "csv", "sample")


class MappingTest(unittest.TestCase):
    def setUp(self):
        self.m = mapping.load()

    def test_mapping_file_loads_with_version(self):
        self.assertTrue(self.m.version)
        self.assertGreater(len(self.m.pairs), 100)
        self.assertEqual(len(self.m.overrides), 3)

    def test_codes_are_not_unique_so_key_is_code_and_description(self):
        self.assertEqual(self.m.pairs[("30", "ACOPLADO")], "otros_pesados")
        self.assertEqual(self.m.pairs[("30", "FURGONETA")], "comercial_liviano")

    def test_classify_sample(self):
        res = mapping.classify(_sample_counts(), self.m)
        self.assertEqual(sorted(res), [AGO, SEP])
        sep = res[SEP]
        self.assertEqual(sep.filas, 27)
        self.assertEqual(sep.segments, {"autos": 6, "comercial_liviano": 8,
                                        "comercial_pesado": 3, "otros_pesados": 3})
        self.assertEqual(sep.excluidas, 5)
        self.assertEqual(sep.desconocidas, 2)
        tipos = {(t, c) for t, c, _, _ in sep.detalle_desconocidos}
        self.assertEqual(tipos, {("tipo", ("Z9", "TIPO NUEVO DE PRUEBA")),
                                 ("tramite", "INSCRIPCION INICIAL TRAMITE NUEVO DE PRUEBA")})
        self.assertEqual(res[AGO].segments, {"autos": 2, "comercial_liviano": 1,
                                             "comercial_pesado": 0, "otros_pesados": 0})

    def test_overrides(self):
        def seg(code, desc, modelo):
            return mapping._segment(self.m, code, desc, modelo)
        # chasis liviano -> comercial liviano; chasis pesado sigue pesado
        self.assertEqual(seg("26", "CHASIS CON CABINA", "FORD RANGER XL CC"), "comercial_liviano")
        self.assertEqual(seg("26", "CHASIS CON CABINA", "MERCEDES BENZ ATEGO 1721"),
                         "comercial_pesado")
        # ómnibus por marca; utilitario sobre van sigue liviano
        self.assertEqual(seg("15", "TRANS.DE PASAJEROS", "VOLVO/BUSSCAR B450R"),
                         "comercial_pesado")
        self.assertEqual(seg("15", "TRANS.DE PASAJEROS", "KIA CARNIVAL EX"), "comercial_liviano")
        # Etios Aibo sí; un UTV "RANGER" no (el override de chasis no aplica a UTILITARIO)
        self.assertEqual(seg("55", "UTILITARIO", "TOYOTA ETIOS AIBO"), "comercial_liviano")
        self.assertEqual(seg("55", "UTILITARIO", "POLARIS RANGER CREW 1000"), "excluido")
        self.assertIsNone(seg("Z9", "TIPO NUEVO", "X Y"))

    def test_subtotals_are_sums_of_mapped_segments(self):
        s = mapping.build_series({"autos": 6, "comercial_liviano": 8, "comercial_pesado": 3,
                                  "otros_pesados": 3})
        self.assertEqual(s["autos_cl"], 14)
        self.assertEqual(s["autos_cl_cp"], 17)
        self.assertEqual(s["total_mercado"], 20)  # no las 27 filas: excluidos fuera
        self.assertEqual(set(s), set(config.SERIES))

    def test_bad_segment_in_csv_fails(self):
        path = os.path.join(self._tmp(), "m.csv")
        with open(path, "w", encoding="utf-8") as f:
            f.write("tipo_codigo,tipo_descripcion,segment,rule\n05,SEDAN,autitos,x\n")
        with self.assertRaises(mapping.MappingError):
            mapping.load(csv_path=path)

    def _tmp(self):
        import tempfile
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        return d


class DiscoveryTest(unittest.TestCase):
    def test_micro_resources_from_ckan(self):
        res = source.micro_resources(_package("ckan_inscripciones_iniciales.json"))
        self.assertEqual([(r.year, r.month, r.kind) for r in res],
                         [(2018, None, "zip"), (2024, None, "zip"), (2025, None, "zip"),
                          (2026, None, "zip"), (2026, 9, "csv")])  # el PDF se ignora
        r2026 = [r for r in res if r.year == 2026 and r.kind == "zip"][0]
        self.assertEqual(r2026.url, URL_2026)
        self.assertTrue(r2026.last_modified.startswith("2026-10-07"))

    def test_no_resources_fails(self):
        with self.assertRaises(source.FormatoInesperado):
            source.micro_resources({"name": "x", "resources": [{"url": "https://a/b.pdf"}]})

    def test_aggregate_resource_is_the_automotores_csv(self):
        r = source.aggregate_resource(_package("ckan_estadistica_tramites.json"))
        self.assertIn("estadistica-inscripciones-iniciales-automotores", r.url)

    def test_years_to_read(self):
        res = source.micro_resources(_package("ckan_inscripciones_iniciales.json"))
        hoy = dt.date(2026, 11, 2)
        self.assertEqual(run.years_to_read(res, hoy, history=False), [2025, 2026])
        self.assertEqual(run.years_to_read(res, hoy, history=True), [2018, 2024, 2025, 2026])
        # un ZIP viejo rehecho hace poco entra
        tocado = [dataclasses.replace(r, last_modified="2026-10-20T00:00:00")
                  if r.year == 2018 else r for r in res]
        self.assertEqual(run.years_to_read(tocado, hoy, history=False), [2018, 2025, 2026])
        # en enero, sin recursos del año nuevo, sigue el anterior
        self.assertEqual(run.years_to_read(res, dt.date(2027, 1, 5), history=False), [2026])


class ReadTest(unittest.TestCase):
    def test_zip_and_csv_give_same_counts(self):
        header, rows = _sample_rows()
        z = source.read_microdata(_zip_by_month(header, rows), "zip", "z")
        c = _sample_counts()
        self.assertEqual(int(z["n"].sum()), 30)
        self.assertEqual(int(c["n"].sum()), 30)

    def test_missing_columns_fail(self):
        with self.assertRaises(source.FormatoInesperado):
            source.read_microdata(b"tramite_tipo,tramite_fecha\nA,2026-09-01\n", "csv", "x")

    def test_bad_date_fails(self):
        header, rows = _sample_rows()
        rows[0]["tramite_fecha"] = "01/09/2026"
        with self.assertRaises(source.FormatoInesperado):
            source.read_microdata(_csv_bytes(header, rows), "csv", "x")

    def test_aggregate_sums_provinces_and_filters_type(self):
        agg = source.read_aggregate(_fixture("dnrpa_agregado_sample.csv"))
        self.assertEqual(agg, {AGO: 3, SEP: 27})  # la fila de motovehículos no cuenta

    def test_collect_newer_csv_replaces_month_of_zip(self):
        header, rows = _sample_rows()
        zip_res = source.Resource("u/zip", "z", 2026, None, "zip", "2026-10-01T00:00:00")
        csv_res = source.Resource("u/csv", "c", 2026, 9, "csv", "2026-10-07T00:00:00")
        sep_solo = [r for r in rows if r["tramite_fecha"].startswith("2026-09")][:5]
        blobs = {"u/zip": _zip_by_month(header, rows), "u/csv": _csv_bytes(header, sep_solo)}
        counts, origen, fuera = run.collect([zip_res, csv_res], [2026], fetch=blobs.__getitem__)
        self.assertEqual(fuera, {})
        self.assertIs(origen[SEP], csv_res)
        self.assertIs(origen[AGO], zip_res)
        self.assertEqual(int(counts.loc[counts["month"] == SEP, "n"].sum()), 5)


class PlanTest(unittest.TestCase):
    def setUp(self):
        self.m = mapping.load()
        self.res = mapping.classify(_sample_counts(), self.m)
        r = source.Resource("u", "n", 2026, None, "zip", "2026-10-07")
        self.origen = {AGO: r, SEP: r}

    def _plan(self, agg, m=None):
        return {p.month: p for p in run.build_plan(self.res, self.origen, agg, m or self.m)}

    def test_matching_aggregate_loads(self):
        p = self._plan({AGO: 3, SEP: 27})[SEP]
        self.assertTrue(p.load)
        self.assertEqual(p.series["total_mercado"], 20)
        self.assertEqual(p.parametros["mapeo_version"], self.m.version)
        self.assertEqual(p.parametros["url"], "u")
        self.assertEqual(p.parametros["desvio_agregado"], 0.0)
        # brecha del detalle: agregado 27 vs suma de segmentos 20 (+35%) -> aviso, se carga igual
        self.assertEqual(p.parametros["total_detalle"], 20)
        self.assertEqual(p.parametros["brecha_agregado"], 0.35)
        self.assertTrue(any("brecha detalle" in a for a in p.avisos))
        # los desconocidos por debajo del umbral se avisan, no desaparecen
        self.assertTrue(any("TIPO NUEVO DE PRUEBA" in a for a in p.avisos))

    def test_unknown_over_threshold_blocks_month(self):
        estricto = dataclasses.replace(self.m, filas_min=1, fraccion=0.0)
        p = self._plan({AGO: 3, SEP: 27}, estricto)
        self.assertFalse(p[SEP].load)
        self.assertIn("desconocido", p[SEP].errores[0])
        self.assertTrue(p[AGO].load)

    def test_aggregate_deviation(self):
        self.assertFalse(self._plan({SEP: 25})[SEP].load)           # +8%: falla
        p = self._plan({SEP: 1000})                                  # muy lejos
        self.assertFalse(p[SEP].load)
        self.assertTrue(self._plan({})[SEP].load)                    # sin agregado: aviso
        self.assertTrue(any("sin dato en el agregado" in a for a in self._plan({})[SEP].avisos))

    def test_aggregate_warning_band(self):
        # filas 27 vs agregado 27,08 no es entero: se arma con un mes grande
        res = {SEP: dataclasses.replace(self.res[SEP], filas=10030)}
        plan = run.build_plan(res, self.origen, {SEP: 10000}, self.m)[0]   # +0,30%
        self.assertTrue(plan.load)
        self.assertTrue(any(a.startswith("AVISO") for a in plan.avisos))

    def test_detail_gap_inside_measured_band_is_silent(self):
        segs = {"autos": 7000, "comercial_liviano": 2000, "comercial_pesado": 600,
                "otros_pesados": 400}
        res = {SEP: dataclasses.replace(self.res[SEP], filas=10040, segments=segs,
                                        detalle_desconocidos=[], desconocidas=0)}
        ok = run.build_plan(res, self.origen, {SEP: 10040}, self.m)[0]       # brecha +0,40%
        self.assertTrue(ok.load)
        self.assertEqual(ok.avisos, [])
        self.assertEqual(ok.parametros["brecha_agregado"], 0.004)
        # brecha anormal (+2%) con el conteo de filas en orden: aviso, pero se carga
        res[SEP] = dataclasses.replace(res[SEP], filas=10200)
        raro = run.build_plan(res, self.origen, {SEP: 10200}, self.m)[0]
        self.assertTrue(raro.load)
        self.assertTrue(any("AVISO brecha detalle" in a for a in raro.avisos))

    def test_measured_exception_has_its_own_cap(self):
        feb18 = dt.date(2018, 2, 1)
        base = dataclasses.replace(self.res[SEP], month=feb18, filas=10171)
        origen = {feb18: self.origen[SEP]}
        ok = run.build_plan({feb18: base}, origen, {feb18: 10000}, self.m)[0]        # +1,71%
        self.assertTrue(ok.load)
        mal = dataclasses.replace(base, filas=10300)                                 # +3%
        self.assertFalse(run.build_plan({feb18: mal}, origen, {feb18: 10000}, self.m)[0].load)

    def test_missing_months(self):
        no_pub, huecos = run.missing_months({AGO, SEP}, dt.date(2026, 7, 1), dt.date(2026, 11, 1))
        self.assertEqual(no_pub, [OCT, dt.date(2026, 11, 1)])
        self.assertEqual(huecos, [dt.date(2026, 7, 1)])

    def test_missing_months_only_checks_years_read(self):
        # leídos 2021 (ZIP rehecho), 2025 y 2026: 2022-2024 no se leyeron y no son huecos
        publicados = set(run.window.month_range(dt.date(2021, 1, 1), dt.date(2021, 12, 1)))
        publicados |= set(run.window.month_range(dt.date(2025, 1, 1), SEP))
        no_pub, huecos = run.missing_months(publicados, dt.date(2021, 1, 1), OCT,
                                            years={2021, 2025, 2026})
        self.assertEqual(huecos, [])
        self.assertEqual(no_pub, [OCT])
        # un mes que falta dentro de un año leído sigue siendo hueco
        no_pub, huecos = run.missing_months(publicados - {dt.date(2021, 6, 1)},
                                            dt.date(2021, 1, 1), OCT, years={2021, 2025, 2026})
        self.assertEqual(huecos, [dt.date(2021, 6, 1)])


class IngestTest(unittest.TestCase):
    """run.ingest de punta a punta con CKAN, descargas y base falsos."""

    def setUp(self):
        report.reset_failures()
        header, rows = _sample_rows()
        # ene..jul-2026 con las 3 filas de agosto, para que la ventana no tenga huecos.
        extra = []
        for mes in range(1, 8):
            for r in rows:
                if r["tramite_fecha"].startswith("2026-08"):
                    r2 = dict(r)
                    r2["tramite_fecha"] = r2["fecha_inscripcion_inicial"] = f"2026-{mes:02d}-01"
                    extra.append(r2)
        # 2025 completo con las mismas filas: el incremental exige que CKAN liste el año anterior.
        filas_2025 = []
        for mes in range(1, 13):
            for r in rows:
                if r["tramite_fecha"].startswith("2026-08"):
                    f = f"2025-{mes:02d}-01"
                    filas_2025.append(dict(r, tramite_fecha=f, fecha_inscripcion_inicial=f))
        micro = _package("ckan_inscripciones_iniciales.json")
        micro["resources"] = [r for r in micro["resources"]
                              if r["url"].endswith(("-2026.zip", "-2025.zip"))]
        url_2025 = next(r["url"] for r in micro["resources"] if r["url"].endswith("-2025.zip"))
        self.packages = {source.MICRO_PACKAGE: micro,
                         source.AGG_PACKAGE: _package("ckan_estadistica_tramites.json")}
        self.agg_url = source.aggregate_resource(self.packages[source.AGG_PACKAGE]).url
        # Agregado completo 2018-01..2026-09: 3 por mes donde el microdato trae 3 filas (2025 y
        # ene..ago-2026), 27 en sep-2026 y 100 en los años que el incremental no lee.
        self.agg = {d: 100 for d in run.window.month_range(config.HISTORY_START, SEP)}
        self.agg.update({d: 3 for d in run.window.month_range(dt.date(2025, 1, 1), AGO)})
        self.agg[SEP] = 27
        self.blobs = {URL_2026: _zip_by_month(header, rows + extra),
                      url_2025: _zip_by_month(header, filas_2025),
                      self.agg_url: _agg_csv(self.agg)}
        self.inserts = []

        def fake_insert(conn, **kw):
            self.inserts.append(kw)
            return "nuevo"
        p1 = mock.patch.object(run.db, "insert_if_changed", side_effect=fake_insert)
        p2 = mock.patch.object(run, "_keys_otra_fuente",
                               return_value={("autos", SEP), ("total_mercado", SEP)})
        p1.start(), p2.start()
        self.addCleanup(mock.patch.stopall)
        self.addCleanup(report.reset_failures)

    def _ingest(self, today, mapping_obj=None):
        rep = report.Report("patentamientos", "test")
        with mock.patch.object(run.mapping, "load", return_value=mapping_obj or mapping.load()):
            plan = run.ingest(None, rep, history=False, today=today,
                              fetch_package=self.packages.__getitem__,
                              fetch=self.blobs.__getitem__, verbose=False)
        return rep, plan

    def _detalle(self):
        return [k for k in self.inserts if k["key_vals"][0] != "total_mercado"]

    def _total(self):
        return {k["key_vals"][1]: k for k in self.inserts if k["key_vals"][0] == "total_mercado"}

    def test_loads_published_months_and_october_is_not_published(self):
        rep, plan = self._ingest(dt.date(2026, 11, 2))
        self.assertEqual(report.failures(), [])
        self.assertEqual(rep.counts["no_publicado"], 2)               # 2026-10: total y detalle
        total = self._total()
        # total_mercado: el agregado entero desde HISTORY_START (105 meses), no sólo la ventana
        self.assertEqual(sorted(total), list(run.window.month_range(config.HISTORY_START, SEP)))
        self.assertEqual(len(self._detalle()), (12 + 9) * 6)          # 2025 + ene..sep-2026 x 6
        self.assertEqual(total[SEP]["row"]["valor"], 27.0)            # agregado, no la suma (20)
        self.assertEqual(total[SEP]["fuente"], config.FUENTE_AGREGADO)
        self.assertEqual(total[SEP]["estado"], "definitivo")
        self.assertTrue(total[SEP]["force"])                          # fila vigente de otra fuente
        self.assertFalse(total[AGO]["force"])
        self.assertEqual(total[SEP]["extra"]["parametros"].adapted["url"], self.agg_url)
        sep = {k["key_vals"][0]: k for k in self._detalle() if k["key_vals"][1] == SEP}
        self.assertEqual(sorted(sep), sorted(config.DETALLE))
        self.assertEqual(sep["autos_cl_cp"]["row"]["valor"], 17.0)
        self.assertEqual(sep["autos"]["estado"], "definitivo")
        self.assertEqual(sep["autos"]["fuente"], config.FUENTE_MICRO)
        self.assertTrue(sep["autos"]["force"])                         # fila vigente no DNRPA
        self.assertFalse(sep["comercial_liviano"]["force"])
        params = sep["autos"]["extra"]["parametros"].adapted
        self.assertEqual(params["url"], URL_2026)
        self.assertEqual(params["mapeo_version"], mapping.load().version)
        self.assertEqual(params["total_detalle"], 20)

    def test_month_only_in_aggregate_loads_only_total_and_does_not_fail(self):
        # La DNRPA publicó octubre en el agregado y todavía no en el microdato.
        self.agg[OCT] = 46390
        self.blobs[self.agg_url] = _agg_csv(self.agg)
        rep, _ = self._ingest(dt.date(2026, 11, 24))
        self.assertEqual(report.failures(), [])
        oct_ = [k for k in self.inserts if k["key_vals"][1] == OCT]
        self.assertEqual(len(oct_), 1)
        self.assertEqual(oct_[0]["key_vals"][0], "total_mercado")
        self.assertEqual(oct_[0]["row"]["valor"], 46390.0)
        self.assertEqual(oct_[0]["fuente"], config.FUENTE_AGREGADO)
        self.assertEqual(rep.counts["no_publicado"], 1)               # sólo el detalle de oct
        self.assertFalse(any(k["key_vals"][1] == OCT for k in self._detalle()))

    def test_aggregate_gap_is_a_failure_for_total_only(self):
        del self.agg[dt.date(2020, 4, 1)]
        self.blobs[self.agg_url] = _agg_csv(self.agg)
        self._ingest(dt.date(2026, 11, 2))
        fallas = report.failures()
        self.assertEqual(len(fallas), 1)
        self.assertIn("2020-04", fallas[0])
        self.assertIn("total_mercado", fallas[0])
        self.assertEqual(len(self._detalle()), (12 + 9) * 6)          # el detalle se carga igual

    def test_microdata_down_still_loads_total(self):
        def micro_caido(pkg):
            if pkg == source.MICRO_PACKAGE:
                raise ConnectionError("timeout")
            return self.packages[pkg]
        rep = report.Report("patentamientos", "test")
        plan = run.ingest(None, rep, history=False, today=dt.date(2026, 11, 2),
                          fetch_package=micro_caido, fetch=self.blobs.__getitem__)
        self.assertEqual(plan, [])
        self.assertEqual(len(report.failures()), 1)
        self.assertIn("microdatos", report.failures()[0])
        self.assertEqual(len(self._total()), 105)
        self.assertEqual(self._detalle(), [])

    def test_aggregate_down_still_loads_detail(self):
        def agg_caido(url):
            if url == self.agg_url:
                raise ConnectionError("timeout")
            return self.blobs[url]
        rep = report.Report("patentamientos", "test")
        with mock.patch.object(run.mapping, "load", return_value=mapping.load()):
            plan = run.ingest(None, rep, history=False, today=dt.date(2026, 11, 2),
                              fetch_package=self.packages.__getitem__, fetch=agg_caido,
                              verbose=False)
        self.assertEqual(len(report.failures()), 1)
        self.assertIn("agregado", report.failures()[0])
        self.assertEqual(self._total(), {})
        self.assertEqual(len(self._detalle()), (12 + 9) * 6)
        self.assertTrue(all(p.parametros["agregado_dnrpa"] is None for p in plan))

    def test_old_zip_revision_does_not_flag_unread_years_as_gaps(self):
        # CKAN marca el ZIP de 2018 como rehecho hace poco: se leen 2018, 2025 y 2026, salteando
        # 2019-2024. Esos años no son huecos (antes fallaba cada día durante REVISION_DIAS).
        header, rows = _sample_rows()
        agosto = [r for r in rows if r["tramite_fecha"].startswith("2026-08")]

        def anio(y):
            filas = []
            for mes in range(1, 13):
                for r in agosto:
                    f = f"{y}-{mes:02d}-01"
                    filas.append(dict(r, tramite_fecha=f, fecha_inscripcion_inicial=f))
            return _zip_by_month(header, filas)
        micro = _package("ckan_inscripciones_iniciales.json")
        micro["resources"] = [r for r in micro["resources"] if r["url"].endswith(".zip")
                              and not r["url"].endswith("-2024.zip")]
        for r in micro["resources"]:
            if r["url"].endswith("-2018.zip"):
                r["last_modified"] = "2026-10-20T00:00:00"
                self.blobs[r["url"]] = anio(2018)
            elif r["url"].endswith("-2025.zip"):
                self.blobs[r["url"]] = anio(2025)
        self.packages[source.MICRO_PACKAGE] = micro
        self.agg.update({d: 3 for d in run.window.month_range(dt.date(2018, 1, 1),
                                                                dt.date(2018, 12, 1))})
        self.blobs[self.agg_url] = _agg_csv(self.agg)
        rep, _ = self._ingest(dt.date(2026, 11, 2))
        self.assertEqual(report.failures(), [])
        self.assertEqual(rep.counts["no_publicado"], 2)                # sólo 2026-10 (total+det.)
        meses = {k["key_vals"][1] for k in self._detalle()}
        self.assertEqual(len(meses), 12 + 12 + 9)
        self.assertFalse(any(2019 <= d.year <= 2024 for d in meses))

    def test_missing_expected_year_is_a_failure(self):
        # CKAN deja de listar 2026: sin este control el incremental leería sólo 2025 y saldría
        # en verde sin cargar nada.
        micro = _package("ckan_inscripciones_iniciales.json")
        micro["resources"] = [r for r in micro["resources"] if "2026" not in r["url"]]
        self.packages[source.MICRO_PACKAGE] = micro
        self._ingest(dt.date(2026, 11, 2))
        self.assertTrue(any("2026: CKAN no lista" in f for f in report.failures()))

    def test_current_month_is_ignored(self):
        self._ingest(dt.date(2026, 9, 15))  # sep-2026 en curso: no se carga (ni el total)
        self.assertFalse(any(k["key_vals"][1] == SEP for k in self.inserts))
        self.assertIn(AGO, self._total())
        self.assertEqual(report.failures(), [])

    def test_unknown_over_threshold_fails_run_and_skips_month(self):
        estricto = dataclasses.replace(mapping.load(), filas_min=1, fraccion=0.0)
        self._ingest(dt.date(2026, 11, 2), estricto)
        fallas = report.failures()
        self.assertEqual(len(fallas), 1)
        self.assertIn("2026-09", fallas[0])
        self.assertFalse(any(k["key_vals"][1] == SEP for k in self._detalle()))
        self.assertTrue(any(k["key_vals"][1] == AGO for k in self._detalle()))
        self.assertIn(SEP, self._total())          # el total no depende de la clasificación

    def test_source_down_is_a_failure(self):
        def caida(_):
            raise ConnectionError("timeout")
        self.packages = {source.MICRO_PACKAGE: None}
        rep = report.Report("patentamientos", "test")
        plan = run.ingest(None, rep, history=False, today=dt.date(2026, 11, 2),
                          fetch_package=caida, fetch=caida)
        self.assertIsNone(plan)
        self.assertEqual(len(report.failures()), 2)   # agregado y microdatos


class FakeConn:
    """Conexión falsa: `responder(sql, params)` devuelve las filas de cada consulta."""

    def __init__(self, responder=lambda sql, params: []):
        self.responder = responder
        self.log = []  # ("execute", sql, params) | ("commit",) | ("rollback",)

    def cursor(self):
        conn = self

        class Cur:
            rowcount = 0

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params=None):
                conn.log.append(("execute", sql, params))
                self._rows = list(conn.responder(sql, params))

            def fetchall(self):
                return self._rows

            def fetchone(self):
                return self._rows[0] if self._rows else None

            def copy_expert(self, sql, f):
                conn.log.append(("copy", sql, None))
        return Cur()

    def commit(self):
        self.log.append(("commit",))

    def rollback(self):
        self.log.append(("rollback",))

    def close(self):
        self.log.append(("close",))

    def sqls(self):
        return [e[1] for e in self.log if e[0] == "execute"]


def _full_coverage(hasta=dt.date(2018, 3, 1), hasta_detalle=None):
    """Cobertura DNRPA completa: total_mercado hasta `hasta`, detalle hasta `hasta_detalle`."""
    total = set(run.window.month_range(config.HISTORY_START, hasta))
    det = set(run.window.month_range(config.HISTORY_START, hasta_detalle or hasta))
    cov = {s: set(det) for s in config.DETALLE}
    cov[config.MAIN_SERIE] = total
    return cov


class CoverageTest(unittest.TestCase):
    def test_full_coverage_has_no_gaps(self):
        cob = run.coverage_gaps(_full_coverage())
        self.assertEqual(cob.ultimo_total, dt.date(2018, 3, 1))
        self.assertEqual(cob.ultimo_detalle, dt.date(2018, 3, 1))
        self.assertEqual(cob.faltan, {})
        self.assertFalse(cob.vacia)

    def test_detail_shorter_than_total_is_not_a_gap(self):
        cob = run.coverage_gaps(_full_coverage(dt.date(2018, 4, 1), dt.date(2018, 2, 1)))
        self.assertEqual(cob.ultimo_total, dt.date(2018, 4, 1))
        self.assertEqual(cob.ultimo_detalle, dt.date(2018, 2, 1))
        self.assertEqual(cob.faltan, {})

    def test_gap_and_missing_series_are_reported(self):
        cov = _full_coverage()
        cov["autos"].discard(dt.date(2018, 2, 1))
        cov["total_mercado"].discard(dt.date(2018, 2, 1))
        del cov["otros_pesados"]
        faltan = run.coverage_gaps(cov).faltan
        self.assertEqual(faltan["autos"], [dt.date(2018, 2, 1)])
        self.assertEqual(faltan["total_mercado"], [dt.date(2018, 2, 1)])
        self.assertEqual(len(faltan["otros_pesados"]), 3)

    def test_no_dnrpa_rows(self):
        self.assertTrue(run.coverage_gaps({}).vacia)
        # detalle del microdato sin el total del agregado (regla vieja): falta load-history
        cov = _full_coverage()
        del cov["total_mercado"]
        self.assertTrue(run.coverage_gaps(cov).vacia)

    def test_dnrpa_months_counts_each_series_only_with_its_own_source(self):
        conn = FakeConn()
        run.dnrpa_months(conn)
        sql = conn.sqls()[0]
        self.assertIn(config.fuente_esperada_sql(), sql)
        self.assertIn(f"when serie = 'total_mercado' then '{config.FUENTE_AGREGADO}'",
                      config.fuente_esperada_sql())
        self.assertEqual(config.fuente_esperada("total_mercado"), config.FUENTE_AGREGADO)
        self.assertEqual(config.fuente_esperada("autos"), config.FUENTE_MICRO)

    def test_purgable_is_only_non_dnrpa_detail_after_last_microdata_month(self):
        cob = run.coverage_gaps(_full_coverage(dt.date(2018, 4, 1), dt.date(2018, 3, 1)))
        abr, mar = dt.date(2018, 4, 1), dt.date(2018, 3, 1)
        self.assertTrue(run.es_purgable(("autos", abr, "Informe SIOMAA"), cob))
        self.assertTrue(run.es_purgable(("autos", abr, None), cob))
        self.assertFalse(run.es_purgable(("autos", mar, "Informe SIOMAA"), cob))
        self.assertFalse(run.es_purgable(("total_mercado", abr, "Informe SIOMAA"), cob))
        self.assertFalse(run.es_purgable(("autos", abr, config.FUENTE_AGREGADO), cob))

    def test_collect_drops_rows_outside_the_resource_period(self):
        header, rows = _sample_rows()
        # un CSV "de septiembre" con filas de agosto: las de agosto no cuentan
        csv_res = source.Resource("u/csv", "c", 2026, 9, "csv", "2026-10-07T00:00:00")
        counts, origen, fuera = run.collect([csv_res], [2026],
                                            fetch={"u/csv": _csv_bytes(header, rows)}.__getitem__)
        self.assertEqual(sorted(origen), [SEP])
        self.assertEqual(fuera, {"csv": 3})
        self.assertEqual(int(counts["n"].sum()), 27)

    def test_collect_drops_rows_from_another_year_and_before_history(self):
        header, rows = _sample_rows()
        viejas = [dict(r, tramite_fecha="2017-12-15") for r in rows[:2]]
        zip_res = source.Resource("u/z", "z", 2026, None, "zip", "2026-10-07T00:00:00")
        z17 = source.Resource("u/z17", "z17", 2017, None, "zip", "2018-02-01T00:00:00")
        blobs = {"u/z": _zip_by_month(header, rows + viejas),
                 "u/z17": _zip_by_month(header, viejas)}
        counts, origen, fuera = run.collect([zip_res, z17], [2017, 2026], fetch=blobs.__getitem__)
        self.assertEqual(sorted(origen), [AGO, SEP])
        self.assertEqual(fuera, {"z": 2, "z17": 2})  # año ajeno / antes de 2018-01


class RunGuardTest(unittest.TestCase):
    """Sin el histórico DNRPA completo, el incremental falla sin cargar nada."""

    def setUp(self):
        report.reset_failures()
        self.addCleanup(report.reset_failures)

    def _guard(self, cov, otras=(), desest_viejas=()):
        def responder(sql, params):
            if sql == run.DESEST_PREVIA_SQL:
                return [(d,) for d in desest_viejas]
            if config.ACTUAL_VIEW in sql:
                return list(otras)
            return []
        conn = FakeConn(responder)
        with mock.patch.object(run, "dnrpa_months", return_value=cov):
            return run.guard_problems(conn), conn

    def test_guard_ok_with_full_dnrpa_history(self):
        problemas, conn = self._guard(_full_coverage())
        self.assertEqual(problemas, [])
        self.assertIn(run.DESEST_PREVIA_SQL, conn.sqls())

    def test_guard_blocks_without_dnrpa_rows(self):
        problemas, _ = self._guard({})
        self.assertIn("load-history", problemas[0])

    def test_guard_blocks_detail_without_aggregate_total(self):
        cov = _full_coverage()
        del cov["total_mercado"]       # sólo el total_mercado viejo del microdato
        problemas, _ = self._guard(cov)
        self.assertEqual(len(problemas), 1)
        self.assertIn("agregado", problemas[0])
        self.assertIn("load-history", problemas[0])

    def test_guard_ok_with_detail_shorter_than_total(self):
        problemas, _ = self._guard(_full_coverage(dt.date(2018, 4, 1), dt.date(2018, 3, 1)))
        self.assertEqual(problemas, [])

    def test_guard_blocks_partial_load(self):
        cov = _full_coverage()
        cov["autos"].discard(dt.date(2018, 2, 1))
        problemas, _ = self._guard(cov)
        self.assertTrue(any(p.startswith("autos:") for p in problemas))

    def test_guard_blocks_siomaa_detail_after_last_microdata_month_until_purge(self):
        # total del agregado hasta 2018-04, detalle hasta 2018-03 y el detalle de 2018-04 todavía
        # SIOMAA vigente: bloquea, y el remedio es purge_siomaa (el detalle queda más corto)
        cov = _full_coverage(dt.date(2018, 4, 1), dt.date(2018, 3, 1))
        otras = [(s, dt.date(2018, 4, 1), "Informe SIOMAA") for s in config.DETALLE]
        problemas, _ = self._guard(cov, otras=otras)
        self.assertEqual(len(problemas), 1)
        self.assertIn("6 filas de detalle de otra fuente", problemas[0])
        self.assertIn("purge_siomaa", problemas[0])

    def test_guard_blocks_total_from_another_source(self):
        # un total_mercado vigente del microdato (o de SIOMAA) no es la fuente esperada
        problemas, _ = self._guard(_full_coverage(), otras=[
            ("total_mercado", dt.date(2018, 2, 1), config.FUENTE_MICRO)])
        self.assertEqual(len(problemas), 1)
        self.assertIn("fuente DNRPA esperada", problemas[0])

    def test_guard_blocks_siomaa_current_rows_and_old_desest(self):
        problemas, _ = self._guard(_full_coverage(),
                                   otras=[("autos", dt.date(2018, 2, 1), "Informe SIOMAA")],
                                   desest_viejas=[dt.date(2022, 12, 1)])
        self.assertEqual(len(problemas), 2)

    def test_old_desest_message_asks_for_redesest(self):
        problemas, _ = self._guard(_full_coverage(), desest_viejas=[dt.date(2022, 12, 1)])
        self.assertEqual(len(problemas), 1)
        self.assertIn("anteriores a la serie DNRPA", problemas[0])
        self.assertIn("redesest", problemas[0])

    def test_desest_marker_does_not_depend_on_x13_start(self):
        # la marca es temporal (desest vs primer snapshot DNRPA del mes), no `start` del toml
        sql = run.DESEST_PREVIA_SQL
        self.assertNotIn("desde", sql)
        self.assertIn("d.ingested_at < coalesce((select min(o.ingested_at)", sql)
        self.assertIn("'infinity'", sql)  # desest de un mes sin ningún observado DNRPA: vieja
        # cada serie contra SU fuente: total_mercado contra el agregado, el detalle contra el
        # microdato (un total desestacionalizado sobre el microdato queda como previo)
        self.assertIn(config.fuente_esperada_sql("o.serie"), sql)
        conn = FakeConn()
        with conn.cursor() as cur:
            run.desest_previa_dnrpa(cur)
        self.assertEqual(conn.log[0][2], (config.ESTADO,))

    def test_run_refuses_while_guard_fails(self):
        conn = mock.Mock()
        with mock.patch.object(run.db, "get_conn", return_value=conn), \
             mock.patch.object(run, "guard_problems", return_value=["autos: faltan"]), \
             mock.patch.object(run, "ingest") as ingest:
            run.main([])
        ingest.assert_not_called()
        self.assertEqual(len(report.failures()), 1)
        self.assertIn("load-history", report.failures()[0])
        conn.close.assert_called_once()

    def test_run_proceeds_after_reload(self):
        conn = mock.Mock()
        with mock.patch.object(run.db, "get_conn", return_value=conn), \
             mock.patch.object(run, "guard_problems", return_value=[]), \
             mock.patch.object(run, "ingest") as ingest:
            run.main(["--no-desest"])
        ingest.assert_called_once()
        self.assertEqual(report.failures(), [])

    def test_desest_skipped_for_gaps_is_a_failure(self):
        res = {"tag": "autos", "status": "skipped", "n": 0, "mode": None,
               "reason": "la serie tiene huecos mensuales", "outdir": None}
        rep = report.Report("patentamientos", "test")
        with mock.patch.object(run.desest_params, "build_jobs", return_value=[("autos", {})]), \
             mock.patch.object(run.seasonal, "deseasonalize", return_value=res), \
             mock.patch.object(run.seasonal, "run_desest") as rd:
            run.run_desest(None, rep)
        rd.assert_called_once()
        self.assertEqual(len(report.failures()), 1)

    def test_desest_skipped_without_x13_is_not_a_failure(self):
        res = {"tag": "autos", "status": "skipped", "n": 0, "mode": None,
               "reason": "x13as no encontrado (setear X13PATH)", "outdir": None}
        rep = report.Report("patentamientos", "test")
        with mock.patch.object(run.desest_params, "build_jobs", return_value=[("autos", {})]), \
             mock.patch.object(run.seasonal, "deseasonalize", return_value=res), \
             mock.patch.object(run.seasonal, "run_desest"):
            run.run_desest(None, rep)
        self.assertEqual(report.failures(), [])


class LoadHistoryTest(unittest.TestCase):
    """load_history.main con base y X-13 falsos."""

    def setUp(self):
        report.reset_failures()
        self.addCleanup(report.reset_failures)

    def _main(self, *, obs=(), cov=None, viejas=(), argv=()):
        conn = FakeConn(lambda sql, params: [(dt.datetime(2026, 11, 8, 12),)]
                        if sql == "select now()" else [])
        with mock.patch.object(load_history.db, "get_conn", return_value=conn), \
             mock.patch.object(load_history.run, "ingest", return_value=[]), \
             mock.patch.object(load_history, "non_dnrpa_current", return_value=list(obs)), \
             mock.patch.object(load_history.run, "dnrpa_months",
                               return_value=_full_coverage() if cov is None else cov), \
             mock.patch.object(load_history.seasonal, "x13_available", return_value=True), \
             mock.patch.object(load_history.run, "run_desest") as rd, \
             mock.patch.object(load_history, "stale_desest", return_value=list(viejas)) as st:
            load_history.main(list(argv))
        return conn, rd, st

    def test_happy_path_runs_x13_with_cutoff_taken_after_commit(self):
        conn, rd, st = self._main()
        rd.assert_called_once()
        self.assertEqual(report.failures(), [])
        # commit -> select now() -> commit, ANTES de X-13; el cutoff es ese now()
        i = conn.log.index(("execute", "select now()", None))
        self.assertEqual(conn.log[i - 1], ("commit",))
        self.assertEqual(conn.log[i + 1], ("commit",))
        self.assertEqual(st.call_args[0][1], dt.datetime(2026, 11, 8, 12))

    def test_non_dnrpa_current_rows_block_x13(self):
        # total_mercado SIOMAA de un mes que el agregado todavía no trae: esperar, es falla
        _, rd, _ = self._main(obs=[("total_mercado", dt.date(2026, 10, 1), "Informe SIOMAA")])
        rd.assert_not_called()
        self.assertEqual(len(report.failures()), 1)
        self.assertIn("2026-10", report.failures()[0])

    def test_purgable_detail_skips_x13_without_failing(self):
        # detalle SIOMAA después del último mes del microdato: no es falla; el paso siguiente
        # es purge_siomaa + redesest, y X-13 no corre sobre una serie con dos fuentes
        cov = _full_coverage(dt.date(2018, 4, 1), dt.date(2018, 3, 1))
        obs = [(s, dt.date(2018, 4, 1), "Informe SIOMAA") for s in config.DETALLE]
        with mock.patch("builtins.print") as pr:
            _, rd, _ = self._main(obs=obs, cov=cov)
        rd.assert_not_called()
        self.assertEqual(report.failures(), [])
        self.assertTrue(any("purge_siomaa" in str(c) for c in pr.call_args_list))

    def test_gap_blocks_x13(self):
        cov = _full_coverage()
        cov["autos"].discard(dt.date(2018, 2, 1))
        _, rd, _ = self._main(cov=cov)
        rd.assert_not_called()
        self.assertEqual(len(report.failures()), 1)

    def test_stale_desest_after_fit_fails(self):
        self._main(viejas=[("autos", dt.date(2026, 10, 1))])
        self.assertEqual(len(report.failures()), 1)
        self.assertIn("purge_siomaa", report.failures()[0])

    def test_stale_desest_query_uses_strict_less_than_cutoff(self):
        conn = FakeConn()
        load_history.stale_desest(conn, "T0")
        sql, params = conn.log[0][1], conn.log[0][2]
        self.assertIn("ingested_at < %s", sql)
        self.assertEqual(params, ("T0",))


class PurgeTest(unittest.TestCase):
    def _conn(self, vigentes=(), posteriores=()):
        def responder(sql, params):
            if sql.startswith("select serie, date, fuente") and config.ACTUAL_VIEW in sql:
                return list(vigentes)
            if "date > %(ultimo)s" in sql:
                return [(d,) for d in posteriores]
            if sql == run.DESEST_PREVIA_SQL:
                return []
            return []
        return FakeConn(responder)

    def test_refuses_before_load_history(self):
        with mock.patch.object(purge_siomaa.run, "dnrpa_months", return_value={}):
            motivos = purge_siomaa.check_preconditions(self._conn())
        self.assertIn("load-history", motivos[0])

    def test_refuses_with_gaps_current_siomaa_or_later_siomaa(self):
        cov = _full_coverage()
        cov["autos"].discard(dt.date(2018, 2, 1))
        with mock.patch.object(purge_siomaa.run, "dnrpa_months", return_value=cov):
            self.assertTrue(purge_siomaa.check_preconditions(self._conn()))
        with mock.patch.object(purge_siomaa.run, "dnrpa_months", return_value=_full_coverage()):
            self.assertTrue(purge_siomaa.check_preconditions(self._conn(
                vigentes=[("autos", dt.date(2018, 2, 1), "Informe SIOMAA")])))
            self.assertTrue(purge_siomaa.check_preconditions(
                self._conn(posteriores=[dt.date(2018, 4, 1)])))
            self.assertEqual(purge_siomaa.check_preconditions(self._conn()), [])

    def test_allows_purging_siomaa_detail_after_last_microdata_month(self):
        # total del agregado hasta oct, detalle del microdato hasta sep, detalle de oct SIOMAA:
        # se puede purgar (el detalle termina en sep). El total nunca se acorta.
        cov = _full_coverage(dt.date(2018, 4, 1), dt.date(2018, 3, 1))
        vig = [(s, dt.date(2018, 4, 1), "Informe SIOMAA") for s in config.DETALLE]
        conn = self._conn(vigentes=vig)
        with mock.patch.object(purge_siomaa.run, "dnrpa_months", return_value=cov):
            self.assertEqual(purge_siomaa.check_preconditions(conn), [])
        q = next((sql, p) for sql, p in ((e[1], e[2]) for e in conn.log if e[0] == "execute")
                 if "date > %(ultimo)s" in sql)
        self.assertIn("serie = %(total)s", q[0])                  # sólo el total se protege así
        self.assertEqual(q[1]["ultimo"], dt.date(2018, 4, 1))     # contra el último del agregado

    def test_refuses_siomaa_total_after_last_aggregate_month(self):
        cov = _full_coverage(dt.date(2018, 4, 1), dt.date(2018, 3, 1))
        with mock.patch.object(purge_siomaa.run, "dnrpa_months", return_value=cov):
            motivos = purge_siomaa.check_preconditions(
                self._conn(posteriores=[dt.date(2018, 5, 1)]))
        self.assertEqual(len(motivos), 1)
        self.assertIn("acortaría el total", motivos[0])

    def test_both_dnrpa_sources_are_kept(self):
        # el purge no borra ni el agregado ni el microdato (tampoco el total_mercado viejo del
        # microdato, que queda como historia)
        self.assertIn("fuente is distinct from %(micro)s", purge_siomaa.WHERE_OBS)
        self.assertIn("fuente is distinct from %(agregado)s", purge_siomaa.WHERE_OBS)
        self.assertIn("o.fuente in (%(micro)s, %(agregado)s)", purge_siomaa.WHERE_DESEST)
        self.assertEqual(purge_siomaa.PARAMS, {"micro": config.FUENTE_MICRO,
                                               "agregado": config.FUENTE_AGREGADO})

    def test_main_refuses_without_deleting(self):
        conn = self._conn()
        with mock.patch.object(purge_siomaa.db, "get_conn", return_value=conn), \
             mock.patch.object(purge_siomaa.run, "dnrpa_months", return_value={}), \
             self.assertRaises(SystemExit) as cm:
            purge_siomaa.main(["--yes"])
        self.assertEqual(cm.exception.code, 1)
        self.assertFalse(any(q.startswith("delete") for q in conn.sqls()))
        self.assertFalse(any(e[0] == "copy" for e in conn.log))

    def test_purge_locks_before_backup_and_delete_in_one_transaction(self):
        import tempfile
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        conn = self._conn()
        with mock.patch.object(purge_siomaa.run, "dnrpa_months", return_value=_full_coverage()), \
             mock.patch.object(purge_siomaa, "backup", return_value=os.path.join(d, "b.csv")):
            path, _, _, viejas = purge_siomaa.purge(conn, d)
        qs = conn.sqls()
        self.assertTrue(qs[0].startswith("set local lock_timeout = '30s'"))
        self.assertTrue(qs[1].startswith("lock table etl_patentamientos in exclusive mode"))
        self.assertEqual([q.split()[0] for q in qs[-3:-1]], ["delete", "delete"])
        self.assertEqual(qs[-1], run.DESEST_PREVIA_SQL)  # control de desest DESPUÉS de borrar
        self.assertEqual(viejas, 0)
        self.assertEqual(conn.log[-1], ("commit",))
        self.assertNotIn(("commit",), conn.log[:-1])

    def test_purge_reports_desest_from_another_fit(self):
        def responder(sql, params):
            if sql == run.DESEST_PREVIA_SQL:
                return [(dt.date(2022, 12, 1),)] * 329
            return [(0,)] if sql.startswith("select count(*)") else []
        conn = FakeConn(responder)
        with mock.patch.object(purge_siomaa.run, "dnrpa_months", return_value=_full_coverage()), \
             mock.patch.object(purge_siomaa, "backup", return_value="/tmp/x.csv"):
            *_, viejas = purge_siomaa.purge(conn, "/tmp")
        self.assertEqual(viejas, 329)

    def test_lock_timeout_aborts_cleanly(self):
        import psycopg2.errors

        def responder(sql, params):
            if sql.startswith("lock table"):
                raise psycopg2.errors.LockNotAvailable("timeout")
            return []
        conn = FakeConn(responder)
        with self.assertRaises(purge_siomaa.Rechazo) as cm:
            purge_siomaa.purge(conn, "/tmp")
        self.assertIn("30s", str(cm.exception))
        self.assertFalse(any(q.startswith("delete") for q in conn.sqls()))

    def test_restore_command_uses_postgres_env_and_stops_on_error(self):
        cmd = purge_siomaa.restore_command("/b/x.csv")
        first = cmd.splitlines()[0]
        self.assertIn('PGHOST="${PGHOST:-$POSTGRES_HOST}"', first)
        self.assertIn('PGPASSWORD="${PGPASSWORD:-$POSTGRES_PASSWORD}"', first)
        self.assertIn("-v ON_ERROR_STOP=1", first)
        self.assertIn("\\copy r from '/b/x.csv' with csv header", cmd)
        self.assertIn("overriding system value", cmd)

    def test_restore_command_only_inserts_missing_rows(self):
        cmd = purge_siomaa.restore_command("/b/x.csv")
        sql = cmd.split("<<'SQL'\n", 1)[1]
        self.assertNotIn("delete", sql.lower())                    # no pisa filas posteriores
        self.assertNotIn("truncate", sql.lower())
        self.assertIn("create temp table r (like etl_patentamientos) on commit drop;", sql)
        self.assertIn("where not exists (select 1 from etl_patentamientos t where t.id = r.id)",
                      sql)
        self.assertIn("on conflict do nothing;", sql)              # desest nueva de ese mes
        self.assertEqual(sql.splitlines()[0], "begin;")
        self.assertEqual(sql.splitlines()[-2:], ["commit;", "SQL"])

    def test_backup_is_fsynced_with_its_directory(self):
        import tempfile
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))

        class Cur:
            def copy_expert(self, sql, f):
                f.write("id,serie\n1,autos\n2,autos\n")

            def execute(self, sql, params=None):
                pass

            def fetchone(self):
                return (2,)
        sincronizados = []
        real_fsync = os.fsync

        def fsync(fd):
            sincronizados.append(os.path.realpath(f"/proc/self/fd/{fd}"))
            real_fsync(fd)
        with mock.patch.object(purge_siomaa.os, "fsync", side_effect=fsync):
            path = purge_siomaa.backup(Cur(), d)
        self.assertEqual(sincronizados, [os.path.realpath(path), os.path.realpath(d)])
        with mock.patch.dict(os.environ, {"POSTGRES_PASSWORD": "s3cr3t", "PGPASSWORD": "s3cr3t"}):
            self.assertNotIn("s3cr3t", purge_siomaa.restore_command("/b/x.csv"))


class CorrerTest(unittest.TestCase):
    """etl.__main__._correr: `--help` (SystemExit 0) no registra falla ni fila de control."""

    def setUp(self):
        report.reset_failures()
        self.addCleanup(report.reset_failures)

    def _correr(self, code):
        from etl import __main__ as cli
        mod = mock.Mock()
        mod.main.side_effect = SystemExit(code)
        with mock.patch.object(cli.importlib, "import_module", return_value=mod), \
             mock.patch.object(cli.control, "registrar") as reg, \
             self.assertRaises(SystemExit):
            cli._correr("x", ["--help"], dataset="patentamientos", comando="run")
        return reg

    def test_exit_zero_or_none_is_not_recorded(self):
        for code in (0, None):
            self._correr(code).assert_not_called()
        self.assertEqual(report.failures(), [])

    def test_exit_nonzero_is_recorded(self):
        self._correr(2).assert_called_once()
        self.assertEqual(len(report.failures()), 1)

    def test_exit_zero_after_failures_is_recorded(self):
        from etl import __main__ as cli
        mod = mock.Mock()

        def main(rest):
            report.record_failure("x / run: falla previa")
            raise SystemExit(0)

        mod.main.side_effect = main
        with mock.patch.object(cli.importlib, "import_module", return_value=mod), \
             mock.patch.object(cli.control, "registrar") as reg:
            cli._correr("x", [], dataset="patentamientos", comando="run")
        reg.assert_called_once()
        self.assertEqual(len(report.failures()), 1)


if __name__ == "__main__":
    unittest.main()
