"""Tests offline del ETL irfcl (etl/datasets/irfcl): parseo, validaciones y respaldo FMI.

Sin red ni base. Los PDF se reemplazan por fixtures chicos con la forma de
`page.extract_words()` de pdfplumber (text, x0, x1, top), armados con la geometría medida en
los PDF reales (números alineados a la derecha bajo "Autoridades").
"""
from __future__ import annotations

import datetime as dt
import unittest

from etl.datasets.irfcl import config, run, source, validar

D = dt.date

# Geometría de temp1207.pdf: "Autoridades" 292-320, "Gobierno" 347-368, números con x1 ~331
# (Autoridades Monetarias) y ~380 (Gobierno Central).
X1_AM, X1_GC = 331.0, 380.0


def _palabras_texto(texto: str, top: float, x0: float = 60.0) -> list[dict]:
    out = []
    for t in texto.split():
        out.append({"text": t, "x0": x0, "x1": x0 + 4 * len(t), "top": top})
        x0 += 4 * len(t) + 2
    return out


def _numero(t: str, x1: float, top: float) -> dict:
    return {"text": t, "x0": x1 - 5 * len(t), "x1": x1, "top": top + 0.4}


def pagina(filas: list[tuple[str, str | None, str | None]]) -> list[dict]:
    """Palabras de una página 1 de la IRFCL: subtítulo, encabezados y `filas` (rótulo, valor en
    Autoridades Monetarias, valor en Gobierno Central)."""
    ws = _palabras_texto("(Información que deberán declarar las autoridades monetarias y otras "
                         "entidades del gobierno central)", 100.0, x0=40.0)
    ws += [
        {"text": "Autoridades", "x0": 292.2, "x1": 319.6, "top": 144.9},
        {"text": "Gobierno", "x0": 346.9, "x1": 368.0, "top": 144.9},
        {"text": "Monetarias", "x0": 293.4, "x1": 318.4, "top": 151.7},
        {"text": "Central", "x0": 349.2, "x1": 365.5, "top": 151.7},
    ]
    top = 158.0
    for rotulo, am, gc in filas:
        ws += _palabras_texto(rotulo, top)
        if am is not None:
            ws.append(_numero(am, X1_AM, top))
        if gc is not None:
            ws.append(_numero(gc, X1_GC, top))
        top += 6.7
    return ws


def filas_1026(**cambios) -> list[tuple[str, str | None, str | None]]:
    """Sección I.A de oct-26 (formato ES). `cambios` pisa (am, gc) por rótulo corto."""
    base = {
        "total": ("A. Activos de reserva oficiales", "48.565,45", None),
        "divisas": ("(1) Reservas en moneda extranjera (en divisas convertibles)", "40.487,70", None),
        "valores": ("(a) Valores", "11.513,87", None),
        "b": ("(b) total de monedas y depósitos con:", "28.973,83", None),
        "ii": ("(ii) bancos con casa matriz en el país declarante", None, None),
        "pos": ("(2) Posición de reserva del FMI", "0,00", None),
        "deg": ("(3) DEG", "56,79", None),
        "oro": ("(4) Oro (incluído depósitos de oro, oro en préstamo)5", "7.704,40", None),
        "oz": ("—volumen en millones de oro fino en onzas troy", "1,98", None),
        "otros": ("(5) otros activos de reserva (especificar)", "316,56", None),
        "deriv": ("—derivados financieros", "223,96", None),
        "B": ("B. Otros activos en moneda extranjera (especificar)", "0,00", None),
        "B_oro": ("—oro no incluído en activos de reserva oficiales", "99,99", None),
    }
    for k, (am, gc) in cambios.items():
        base[k] = (base[k][0], am, gc)
    return list(base.values())


OCT26 = {"irfcl_total": 48565.45, "irfcl_divisas": 40487.70, "irfcl_pos_fmi": 0.0,
         "irfcl_deg": 56.79, "irfcl_oro_usd": 7704.40, "irfcl_oro_oz": 1.98,
         "irfcl_otros": 316.56}
DIC18 = {"irfcl_total": 65785.76, "irfcl_divisas": 57555.82, "irfcl_pos_fmi": 372.75,
         "irfcl_deg": 4360.37, "irfcl_oro_usd": 2255.62, "irfcl_oro_oz": 1.76,
         "irfcl_otros": 1241.20}


class NumeroTest(unittest.TestCase):
    def test_formato_us(self):
        self.assertEqual(source.numero("65,785.76"), 65785.76)
        self.assertEqual(source.numero("-440.64"), -440.64)
        self.assertEqual(source.numero("1.76"), 1.76)

    def test_formato_es(self):
        self.assertEqual(source.numero("48.565,45"), 48565.45)
        self.assertEqual(source.numero("1,98"), 1.98)
        self.assertEqual(source.numero("-1.889,07"), -1889.07)

    def test_ceros_y_enteros(self):
        self.assertEqual(source.numero("0,00"), 0.0)
        self.assertEqual(source.numero("0.00"), 0.0)
        self.assertEqual(source.numero("0"), 0.0)
        self.assertEqual(source.numero("1,467"), 1467.0)       # 3 dígitos: miles
        self.assertEqual(source.numero("1.234.567"), 1234567.0)

    def test_formatos_invalidos(self):
        for t in ("12,5", "1,2345", "1.234.56,78", "1,234.567,89", "12,34.56", "abc", ""):
            with self.subTest(t=t), self.assertRaises(source.FormatoInesperado):
                source.numero(t)


class ParseTest(unittest.TestCase):
    def test_oct26_formato_es(self):
        self.assertEqual(source.parse_palabras(pagina(filas_1026())), OCT26)

    def test_dic18_formato_us(self):
        filas = filas_1026(total=("65,785.76", None), divisas=("57,555.82", None),
                           pos=("372.75", None), deg=("4,360.37", None),
                           oro=("2,255.62", None), oz=("1.76", None), otros=("1,241.20", None))
        self.assertEqual(source.parse_palabras(pagina(filas)), DIC18)

    def test_celda_vacia_no_toma_gobierno_central(self):
        # (b) vacía en Autoridades y con valor en Gobierno Central; la línea (ii) sin nada.
        # Ninguna de las dos es serie, y el valor de Gobierno Central no corre a nadie.
        filas = filas_1026(b=(None, "366,45"), deg=("56,79", "1,55"))
        self.assertEqual(source.parse_palabras(pagina(filas)), OCT26)

    def test_serie_vacia_en_autoridades_es_error(self):
        # (1) en blanco en Autoridades (como en 2001/2005) con valor en Gobierno Central.
        filas = filas_1026(divisas=(None, "40.487,70"))
        with self.assertRaisesRegex(source.FormatoInesperado, "irfcl_divisas"):
            source.parse_palabras(pagina(filas))

    def test_rotulo_faltante_es_error(self):
        filas = [f for f in filas_1026() if "volumen" not in f[0]]
        with self.assertRaisesRegex(source.FormatoInesperado, "irfcl_oro_oz"):
            source.parse_palabras(pagina(filas))

    def test_no_lee_despues_de_IA(self):
        # El "oro no incluído" de I.B no pisa ni duplica nada.
        self.assertEqual(source.parse_palabras(pagina(filas_1026()))["irfcl_oro_usd"], 7704.40)

    def test_sin_encabezados_apilados_es_error(self):
        ws = [w for w in pagina(filas_1026()) if w["text"] not in ("Monetarias",)]
        with self.assertRaises(source.FormatoInesperado):
            source.parse_palabras(ws)

    def test_url_y_fecha(self):
        self.assertEqual(source.url_pdf(D(2026, 10, 31)),
                         "https://www.bcra.gob.ar/archivos/Pdfs/PublicacionesEstadisticas/"
                         "temp1026.pdf")
        self.assertEqual(source.url_pdf(D(2007, 12, 1))[-12:], "temp1207.pdf")
        self.assertEqual(source.fin_de_mes(D(2024, 2, 1)), D(2024, 2, 29))


class SdmxTest(unittest.TestCase):
    def obj(self, obs):
        return {"data": {
            "structures": [{"dimensions": {
                "series": [{"values": [{"id": "ARG"}]},
                           {"values": [{"id": "IRFCLDT1_IRFCL65_USD"}]},
                           {"values": [{"id": "S1X"}]}, {"values": [{"id": "M"}]}],
                "observation": [{"values": [{"value": "2018-M12"}, {"value": "2026-M10"}]}]}}],
            "dataSets": [{"series": {"0:0:0:0": {"observations": obs}}}]}}

    def test_parse_y_escala(self):
        datos = source.parse_sdmx(self.obj({"0": ["65785763402.382", None], "1": ["0"]}),
                                  ["ARG", "IRFCLDT1_IRFCL65_USD", "S1X", "M"])
        self.assertEqual(datos, {D(2018, 12, 1): 65785763402.382, D(2026, 10, 1): 0.0})
        self.assertEqual(round(datos[D(2018, 12, 1)] / 1e6, 2), 65785.76)

    def test_serie_ausente(self):
        with self.assertRaises(source.FormatoInesperado):
            source.parse_sdmx(self.obj({}), ["ARG", "OTRA", "S1X", "M"])


class ValidarTest(unittest.TestCase):
    def test_suma(self):
        self.assertEqual(validar.suma(OCT26).estado, "ok")
        self.assertEqual(validar.suma(DIC18).estado, "ok")
        self.assertEqual(validar.suma({**OCT26, "irfcl_total": 48565.51}).estado, "error")
        self.assertEqual(validar.suma({**OCT26, "irfcl_total": 48565.50}).estado, "ok")

    def test_contra_246(self):
        s246 = [(D(2018, 12, 27), 66112.1), (D(2018, 12, 28), 65786.3), (D(2019, 1, 2), 1.0)]
        r = validar.contra_246(D(2018, 12, 31), 65785.76, s246)
        self.assertEqual(r.estado, "ok")             # caso real de dic-18
        self.assertEqual(validar.contra_246(D(2018, 12, 31), 65784.0, s246).estado, "error")

    def test_contra_246_mas_274_solo_en_la_ventana_deg_2009(self):
        s246 = [(D(2009, 8, 31), 45021.21), (D(2009, 12, 30), 45021.21)]
        s274 = {D(2009, 8, 31): 2458.0, D(2009, 12, 30): 2458.0}
        r = validar.contra_246(D(2009, 8, 31), 47479.03, s246, s274)
        self.assertEqual(r.estado, "ok")
        self.assertTrue(r.texto.startswith("246+274"))
        # sin 274 en esa fecha: falla como antes
        self.assertEqual(validar.contra_246(D(2009, 8, 31), 47479.03, s246, {}).estado, "error")
        self.assertEqual(validar.contra_246(D(2009, 8, 31), 47479.03, s246).estado, "error")
        # fuera de la ventana no se suma la 274
        self.assertEqual(validar.contra_246(D(2009, 12, 31), 47479.03, s246, s274).estado,
                         "error")

    def test_contra_246_sin_historia(self):
        s246 = [(D(2001, 1, 2), 1.0)]
        r = validar.contra_246(D(2000, 9, 30), 24890.0, s246)
        self.assertEqual(r.estado, "saltado")
        self.assertIn("2001-01-02", r.texto)
        viejo = validar.contra_246(D(2018, 12, 31), 1.0, [(D(2018, 11, 30), 1.0)])
        self.assertEqual(viejo.estado, "saltado")

    def test_volumen_positivo(self):
        self.assertEqual(validar.volumen(D(2000, 9, 30), 0.0, {}).estado, "error")
        self.assertEqual(validar.volumen(D(2000, 9, 30), 1.76, {}).estado, "ok")

    def test_volumen_salto_aislado(self):
        vec = {D(2018, 11, 30): 1.76, D(2019, 1, 31): 1.76}
        self.assertEqual(validar.volumen(D(2018, 12, 31), 1.98, vec).estado, "error")
        self.assertEqual(validar.volumen(D(2018, 12, 31), 1.78, vec).estado, "ok")

    def test_volumen_salto_aislado_confirmado_por_fmi(self):
        # dic-18: 1,76 entre dos meses en 1,98, y el FMI publica lo mismo -> real.
        vec = {D(2018, 11, 30): 1.98, D(2019, 1, 31): 1.98}
        r = validar.volumen(D(2018, 12, 31), 1.76, vec, confirmar=lambda f: 1.76)
        self.assertEqual(r.estado, "ok")
        self.assertEqual(validar.volumen(D(2018, 12, 31), 1.76, vec,
                                         confirmar=lambda f: 1.98).estado, "error")
        self.assertEqual(validar.volumen(D(2018, 12, 31), 1.76, vec,
                                         confirmar=lambda f: None).estado, "error")

    def test_volumen_salto_real(self):
        # 1,76 -> 1,98 que persiste: los vecinos no coinciden entre sí.
        vec = {D(2018, 11, 30): 1.76, D(2019, 1, 31): 1.98}
        self.assertEqual(validar.volumen(D(2018, 12, 31), 1.98, vec).estado, "ok")
        self.assertEqual(validar.volumen(D(2018, 12, 31), 1.76, vec).estado, "ok")
        # sin vecino siguiente (último mes) sólo se controla el signo
        self.assertEqual(validar.volumen(D(2018, 12, 31), 1.98,
                                         {D(2018, 11, 30): 1.76}).estado, "ok")

    def test_precio(self):
        pg = {D(2018, 12, 31): 1247.92, D(2026, 10, 31): 4102.37}
        ok = validar.precio(D(2018, 12, 31), 2255.62, 1.76, pg)
        self.assertEqual(ok.estado, "ok")
        self.assertAlmostEqual(ok.desvio, 2255.62 / 1.76 / 1247.92 - 1)
        self.assertEqual(validar.precio(D(2026, 10, 31), 7704.40, 1.98, pg).estado, "ok")
        # leer la línea de DEG como oro
        self.assertEqual(validar.precio(D(2026, 10, 31), 56.79, 1.98, pg).estado, "error")
        self.assertEqual(validar.precio(D(2027, 1, 31), 1.0, 1.0, pg).estado, "saltado")
        self.assertEqual(validar.precio(D(2026, 10, 31), 1.0, 1.0, None).estado, "saltado")

    def test_ceros_publicados_pasan(self):
        v = {**OCT26, "irfcl_deg": 0.0, "irfcl_divisas": OCT26["irfcl_divisas"] + 56.79}
        self.assertEqual(validar.completo(v).estado, "ok")
        self.assertEqual(validar.suma(v).estado, "ok")


class RepFalso:
    def __init__(self):
        self.infos: list[str] = []

    def info(self, t):
        self.infos.append(t)


def fmi_falso(meses: dict, error: Exception | None = None):
    def loader():
        if error:
            raise error
        return meses, {s: f"https://fmi/{s}" for s in config.CODIGOS}
    return run.Fmi(loader, log=lambda t: None)


SEP26, OCT = D(2026, 9, 30), D(2026, 10, 31)


class RespaldoTest(unittest.TestCase):
    def test_pdf_falla_y_usa_fmi(self):
        def bajar(url):
            raise RuntimeError("ConnectTimeout")
        cand, rech = run.recolectar([], [OCT], fmi=fmi_falso({OCT: OCT26}), rep=RepFalso(),
                                    bajar=bajar, dormir=lambda s: None)
        self.assertEqual(rech, {})
        self.assertEqual(cand[OCT].origen, "fmi")
        self.assertEqual(cand[OCT].fuentes["irfcl_deg"], "https://fmi/irfcl_deg")

    def test_parseo_falla_y_usa_fmi(self):
        def parsear(blob):
            raise source.FormatoInesperado("rótulos no encontrados")
        cand, _ = run.recolectar([], [OCT], fmi=fmi_falso({OCT: OCT26}), rep=RepFalso(),
                                 bajar=lambda u: b"%PDF", parsear=parsear,
                                 dormir=lambda s: None)
        self.assertEqual(cand[OCT].origen, "fmi")

    def test_pdf_y_fmi_fallan(self):
        def bajar(url):
            raise RuntimeError("caído")
        cand, rech = run.recolectar([], [OCT], fmi=fmi_falso({}, RuntimeError("503")),
                                    rep=RepFalso(), bajar=bajar, dormir=lambda s: None)
        self.assertEqual(cand, {})
        self.assertIn("FMI no disponible", rech[OCT][0])

    def test_fmi_caido_no_tira_el_pdf(self):
        pausas = []
        cand, rech = run.recolectar([D(2007, 11, 30)], [SEP26, OCT],
                                    fmi=fmi_falso({}, RuntimeError("503")), rep=RepFalso(),
                                    bajar=lambda u: u, parsear=lambda u: dict(OCT26),
                                    dormir=pausas.append)
        self.assertEqual(sorted(cand), [SEP26, OCT])
        self.assertEqual(cand[OCT].fuentes["irfcl_total"], source.url_pdf(OCT))
        self.assertIn(D(2007, 11, 30), rech)            # la historia sí se pierde
        self.assertEqual(pausas, [config.PAUSA_BCRA])   # pausa entre requests al BCRA
        self.assertGreaterEqual(config.PAUSA_BCRA, 3)

    def test_404_corta_salvo_que_el_fmi_tenga_el_mes(self):
        nov, dic = D(2026, 11, 30), D(2026, 12, 31)
        vistos = []

        def bajar(url):
            vistos.append(url)
            if url == source.url_pdf(OCT):
                return b"ok"
            raise source.NoPublicado(url)
        cand, rech = run.recolectar([], [OCT, nov, dic], fmi=fmi_falso({}), rep=RepFalso(),
                                    bajar=bajar, parsear=lambda b: dict(OCT26),
                                    dormir=lambda s: None)
        self.assertEqual(list(cand), [OCT])
        self.assertEqual(rech, {})
        self.assertEqual(len(vistos), 2)                 # dic no se pide
        cand, _ = run.recolectar([], [OCT, nov], fmi=fmi_falso({nov: OCT26}), rep=RepFalso(),
                                 bajar=bajar, parsear=lambda b: dict(OCT26),
                                 dormir=lambda s: None)
        self.assertEqual(cand[nov].origen, "fmi")

    def test_404_en_mes_viejo_es_rechazo_y_sigue(self):
        # Un hueco en el medio (2023-07..2024-05 da 404 en el BCRA) sin FMI no puede cortar
        # la corrida en silencio: se rechaza ese mes y se siguen leyendo los posteriores.
        jul23 = D(2023, 7, 31)
        meses = [D(2023, 6, 30), jul23, D(2023, 8, 31), SEP26, OCT]

        def bajar(url):
            if url == source.url_pdf(jul23):
                raise source.NoPublicado(url)
            return b"ok"
        cand, rech = run.recolectar([], meses, fmi=fmi_falso({}), rep=RepFalso(),
                                    bajar=bajar, parsear=lambda b: dict(OCT26),
                                    dormir=lambda s: None)
        self.assertEqual(list(rech), [jul23])
        self.assertIn("404", rech[jul23][0])
        self.assertEqual(sorted(cand), [m for m in meses if m != jul23])


class ValidarCandidatosTest(unittest.TestCase):
    def test_rechaza_sin_publicar_y_acepta_ceros(self):
        malo = dict(OCT26, irfcl_total=50000.0)
        cands = {
            SEP26: run.Candidato(dict(OCT26), {}, "pdf"),
            OCT: run.Candidato(malo, {}, "pdf"),
        }
        acept, rech, desv = run.validar_candidatos(
            cands, cargados={}, serie_246=[], pgold=None, rep=RepFalso())
        self.assertEqual(list(acept), [SEP26])
        self.assertEqual(acept[SEP26].valores["irfcl_pos_fmi"], 0.0)
        self.assertIn("suma", rech[OCT][0])

    def test_volumen_contra_meses_cargados(self):
        ago, sep, oct_ = D(2026, 8, 31), D(2026, 9, 30), D(2026, 10, 31)
        cargados = {ago: {"irfcl_oro_oz": 1.98}, oct_: {"irfcl_oro_oz": 1.98}}
        cands = {sep: run.Candidato(dict(OCT26, irfcl_oro_oz=1.76), {}, "pdf")}
        acept, rech, _ = run.validar_candidatos(cands, cargados=cargados, serie_246=[],
                                                pgold=None, rep=RepFalso())
        self.assertEqual(acept, {})
        self.assertIn("volumen", rech[sep][0])
        # con el FMI confirmando el 1,76 de ese mes, se publica
        fmi = fmi_falso({sep: dict(OCT26, irfcl_oro_oz=1.76)})
        acept, rech, _ = run.validar_candidatos(cands, cargados=cargados, serie_246=[],
                                                pgold=None, rep=RepFalso(), fmi=fmi)
        self.assertEqual(list(acept), [sep])


class RespaldoPorValidacionTest(unittest.TestCase):
    S246 = [(D(2026, 10, 30), 48565.0)]

    def cands(self):
        malo = dict(OCT26, irfcl_total=49000.0, irfcl_divisas=40922.25)   # suma ok, 246 no
        return {OCT: run.Candidato(malo, {s: source.url_pdf(OCT) for s in malo}, "pdf")}

    def test_pdf_rechazado_y_fmi_valido_se_carga(self):
        rep = RepFalso()
        acept, rech, _ = run.validar_candidatos(
            self.cands(), cargados={}, serie_246=self.S246, pgold=None, rep=rep,
            fmi=fmi_falso({OCT: dict(OCT26)}))
        self.assertEqual(rech, {})
        self.assertEqual(acept[OCT].origen, "fmi")
        self.assertEqual(acept[OCT].valores["irfcl_total"], 48565.45)
        self.assertEqual(acept[OCT].fuentes["irfcl_total"], "https://fmi/irfcl_total")
        self.assertTrue(any("PDF rechazado" in t and "246" in t for t in rep.infos))

    def test_fmi_tambien_falla(self):
        acept, rech, _ = run.validar_candidatos(
            self.cands(), cargados={}, serie_246=self.S246, pgold=None, rep=RepFalso(),
            fmi=fmi_falso({OCT: dict(OCT26, irfcl_total=49000.0)}))
        self.assertEqual(acept, {})
        self.assertTrue(any("respaldo FMI también falla" in m for m in rech[OCT]))

    def test_fmi_no_tiene_el_mes(self):
        acept, rech, _ = run.validar_candidatos(
            self.cands(), cargados={}, serie_246=self.S246, pgold=None, rep=RepFalso(),
            fmi=fmi_falso({}))
        self.assertEqual(acept, {})
        self.assertIn("respaldo FMI: no tiene el mes", rech[OCT])


class PlanTest(unittest.TestCase):
    def test_incremental(self):
        hist, pdf = run.planificar(ultimo=D(2026, 10, 31), hoy=D(2026, 12, 10))
        self.assertEqual(hist, [])
        self.assertEqual(pdf, [D(2026, 8, 31), D(2026, 9, 30), D(2026, 10, 31),
                               D(2026, 11, 30)])

    def test_all(self):
        hist, pdf = run.planificar(ultimo=None, hoy=D(2026, 12, 10), todo=True)
        self.assertEqual((hist[0], hist[-1]), (D(2006, 7, 31), D(2007, 11, 30)))
        self.assertEqual((pdf[0], pdf[-1]), (D(2007, 12, 31), D(2026, 11, 30)))

    def test_un_mes(self):
        self.assertEqual(run.planificar(ultimo=None, hoy=D(2026, 12, 10), mes=D(2005, 3, 1)),
                         ([D(2005, 3, 31)], []))
        self.assertEqual(run.planificar(ultimo=None, hoy=D(2026, 12, 10), mes=D(2018, 12, 1)),
                         ([], [D(2018, 12, 31)]))


if __name__ == "__main__":
    unittest.main()
