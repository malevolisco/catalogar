# -*- coding: utf-8 -*-
"""Anotaciones de Adrian (15 dic): reportajes Horizon de AP, el 4869 de Reuters (Cuba en vez de Ucrania) y
el vocabulario (PRINCIPE ENRIQUE, PRINCESA CARLOTA, MERCADILLO DE NAVIDAD)."""
from datetime import datetime
from pathlib import Path

from extractor import Extractor
from situaciones import detectar

RAIZ = Path(__file__).resolve().parent.parent


def _ficha(headline, slug="", agencia="AP", texto="SHOTLIST:\n1. Various of street\n"):
    return {"agencia": agencia, "headline": headline, "slug": slug, "texto": texto, "fecha": "10/12/2026"}


def test_horizon_de_ap_se_reconoce_por_hz_en_el_titulo():
    for titular in ("HZ Haiti Gangs", "HZ-Iceland-Glaciers", "Haiti gangs (HZ)", "AP Horizons: life after gangs"):
        f = _ficha(titular)
        detectar(f)
        assert "horizon" in f["situaciones"]["claves"], titular
        assert "Reportaje Horizon" in f["pistas"] and "HZ no se escribe" in f["pistas"]
        assert any("Horizon" in a for a in f["avisos"])


def test_sin_hz_o_fuera_de_ap_no_es_horizon():
    for f in (_ficha("Haiti gangs shiz"), _ficha("Power cut 50hz grid", agencia="AP"), _ficha("HZ Haiti", agencia="REUTERS"),
              _ficha("Haiti", texto="SHOTLIST:\n1. HZ graffiti on wall\n")):
        detectar(f)
        assert "horizon" not in f["situaciones"]["claves"], f["headline"]
        assert "Reportaje Horizon" not in f["pistas"]


def test_horizon_no_quita_el_sin_aviso_de_restricciones():
    f = _ficha("HZ Haiti Gangs")
    detectar(f)
    assert "SIN AVISO" in f["pistas"]


def _cand(fecha, hora, slug):
    d, m, a = fecha.split("/")
    return {"fecha": fecha, "hora": hora, "rev": 0, "slug": slug, "orden": f"{a}{m}{d}{hora.replace(':', '')}"}


CUBA = _cand("12/12/2026", "10:00", "CUBA-CASTRO/ANNIVERSARY")
UCRANIA = _cand("09/12/2026", "18:00", "UKRAINE-CRISIS/KHARKIV-ATTACK")


def test_reuters_con_numero_repetido_coge_el_del_titulo_de_la_lista():
    cand, motivo = Extractor._elegir([CUBA, UCRANIA], None, None, "UKRAINE-CRISIS KHARKIV-ATTACK: Russian strike hits Kharkiv")
    assert cand is UCRANIA and motivo.startswith("coincide")
    # aunque el de Cuba sea anterior a su entrada en MediaCentral, manda el titulo
    cand, _ = Extractor._elegir([CUBA, UCRANIA], None, datetime(2026, 12, 13, 9, 0), "UKRAINE-CRISIS/KHARKIV-ATTACK")
    assert cand is UCRANIA


def test_sin_titulo_claro_sigue_como_antes():
    assert Extractor._elegir([CUBA, UCRANIA], None, None, None)[0] is CUBA                   # el mas reciente
    assert Extractor._elegir([CUBA, UCRANIA], None, None, "Russian strike hits Kharkiv")[0] is CUBA
    sin_slug = [dict(CUBA, slug=""), dict(UCRANIA, slug="")]
    assert Extractor._elegir(sin_slug, None, None, "UKRAINE-CRISIS/KHARKIV-ATTACK")[0]["fecha"] == "12/12/2026"
    # con fecha manda la fecha, como siempre
    assert Extractor._elegir([CUBA, UCRANIA], "12/12/2026", None, "UKRAINE-CRISIS/KHARKIV-ATTACK")[0] is CUBA


def test_vocabulario_en_el_criterio():
    for fichero in ("reglas_patrones.md", "reglas.md"):
        texto = (RAIZ / fichero).read_text(encoding="utf-8")
        assert "PRINCIPE ENRIQUE" in texto and "PRINCESA CARLOTA" in texto
        assert "todos los miembros de las familias reales" in texto and "PRINCIPE JORGE" in texto
        assert "MERCADILLO DE NAVIDAD, no MERCADO DE NAVIDAD" in texto


def test_vocabulario_17_dic():
    for fichero in ("reglas_patrones.md", "reglas.md", "reglas_ligeras.md"):
        texto = (RAIZ / fichero).read_text(encoding="utf-8")
        assert "ADDITIONAL SECRETARY" in texto and "SECRETARIO ADJUNTO" in texto, fichero
        assert "BIELORRUSIA" in texto, fichero


class _Pagina:
    url = "https://www.reutersconnect.com/item/x"

    def __init__(self):
        self.visitas = []

    def goto(self, url, **_):
        self.visitas.append(url)

    def wait_for_timeout(self, ms):
        pass


def _extractor(candidatos, slugs, abiertos):
    """Extractor sin navegador: la busqueda da `candidatos`; abrir uno da su slug de `slugs` (por fecha)."""
    ex = object.__new__(Extractor)
    ex._page, ex.debug, ex.reuters_xml, ex.n_miniaturas = _Pagina(), False, False, 0
    ex._caja_trae = lambda numero: True
    ex._sondear_lista = lambda numero, ms: [dict(c) for c in candidatos]
    ex._dump = lambda *a, **k: None

    def leer(cand, numero, avisos, url_lista=None):
        abiertos.append(cand["fecha"])
        return {"info": {}, "headline": "Titular", "texto": "SHOTLIST", "slug_ficha": "", "xml": None,
                "slug": slugs[cand["fecha"]]}
    ex._leer_candidato = leer
    ex.miniaturas = lambda *a, **k: []
    return ex


SLUGS = {"12/12/2026": "CUBA-CASTRO/ANNIVERSARY", "09/12/2026": "UKRAINE-CRISIS/KHARKIV-ATTACK"}
SIN_SLUG = [dict(CUBA, slug="", href=None), dict(UCRANIA, slug="", href=None)]


def test_csv_el_abierto_no_es_el_del_name_y_prueba_los_otros():
    abiertos = []
    ex = _extractor(SIN_SLUG, SLUGS, abiertos)
    ficha = ex._fetch_reuters("5663", None, None, "UKRAINE-CRISIS/KHARKIV-ATTACK: Russian strike")
    assert abiertos == ["12/12/2026", "09/12/2026"] and ficha["fecha"] == "09/12/2026"
    assert ficha["slug"] == "UKRAINE-CRISIS/KHARKIV-ATTACK" and not ficha["alerta"]
    assert any("no era el del Name" in a for a in ficha["avisos"])


def test_csv_ninguno_encaja_alerta_y_se_queda_el_elegido():
    abiertos = []
    ex = _extractor(SIN_SLUG, SLUGS, abiertos)
    ficha = ex._fetch_reuters("5663", None, None, "USA-ELECTION/DEBATE: Candidates clash")
    assert ficha["fecha"] == "12/12/2026" and abiertos[-1] == "12/12/2026"
    assert ficha["alerta"].startswith("ALERTA") and "no coincide con el Name" in ficha["alerta"]


def test_suelto_sin_fecha_el_ultimo_sin_probar_otros():
    abiertos = []
    ex = _extractor(SIN_SLUG, SLUGS, abiertos)
    ficha = ex._fetch_reuters("5663", None, None, None)
    assert abiertos == ["12/12/2026"] and ficha["fecha"] == "12/12/2026" and not ficha["alerta"]


def test_el_abierto_encaja_con_el_name_no_se_prueban_otros():
    abiertos = []
    ex = _extractor(SIN_SLUG, SLUGS, abiertos)
    ficha = ex._fetch_reuters("5663", None, None, "CUBA-CASTRO ANNIVERSARY: Havana remembers")
    assert abiertos == ["12/12/2026"] and not ficha["alerta"]


def test_la_alerta_del_script_no_borra_la_otra():
    from paginas_word import alerta_script
    ficha = {"texto": "SHOTLIST\n" + "Palabra larga de guion. " * 4000, "agencia": "REUTERS", "alerta": "ALERTA: otra"}
    alerta_script(ficha, max_paginas=1)
    assert ficha["alerta"].startswith("ALERTA: otra | ALERTA: Script cortado")


def _reuters(headline, slug, texto="SHOWS: KYIV, UKRAINE (OCTOBER 15, 2026)\n1. X\nDONETSK (DECEMBER 1, 2026)\n2. Y\n"):
    return {"agencia": "REUTERS", "headline": headline, "slug": slug, "texto": texto, "fecha": "20/12/2026"}


def test_recent_de_reuters_resumen_con_los_meses():
    from situaciones import meses_que_abarca
    f = _reuters("Ukraine war", "UKRAINE-CRISIS/RECENT")
    detectar(f)
    assert "recent" in f["situaciones"]["claves"] and "RESUMEN OCTUBRE A DICIEMBRE 2026" in f["pistas"]
    assert "SIN AVISO" in f["pistas"] and any("RECENT" in a for a in f["avisos"])
    assert meses_que_abarca("A (NOVEMBER 3, 2026) B (4 January 2027)") == "NOVIEMBRE 2026 A ENERO 2027"
    assert meses_que_abarca("A (OCT 3, 2026) B (OCTOBER 30, 2026)") == "OCTUBRE 2026"
    assert meses_que_abarca("A (RECENT)") == ""


def test_recent_solo_si_es_un_recent():
    for headline, slug, agencia in (("Recent floods kill dozens", "INDIA-FLOODS/", "REUTERS"),
                                     ("Ukraine war", "UKRAINE-CRISIS/RECENT", "AP")):
        f = dict(_reuters(headline, slug), agencia=agencia)
        detectar(f)
        assert "recent" not in f["situaciones"]["claves"], (headline, agencia)
    f = _reuters("Recent footage of Ebola outbreak", "HEALTH-EBOLA/")
    detectar(f)
    assert "recent" in f["situaciones"]["claves"]


def test_recent_en_el_criterio():
    for fichero in ("reglas_patrones.md", "reglas.md", "reglas_ligeras.md"):
        assert "RESUMEN OCTUBRE A DICIEMBRE 2026" in (RAIZ / fichero).read_text(encoding="utf-8"), fichero


def test_wrap_de_varios_envios_pide_un_comment_corto_y_redactado():
    """Adrian, 30 dic: los WRAP (resumen de varios envios) van con VARIOS RESUMEN y un COMMENT corto, sin listas."""
    texto = ("VIDEO SHOWS: WRAP OF EDITS FOLLOWING ANNOUNCEMENT\nHAVANA, CUBA (DECEMBER 28, 2026) (CUBAVISION - Access all)\n"
             "1. MINISTER ENTERING PRESS CONFERENCE ROOM\n2. (SOUNDBITE) (Spanish) CUBA'S FOREIGN MINISTER BRUNO RODRIGUEZ, SAYING:")
    for headline, slug, cuerpo in (("Reactions to strikes", "CUBA-CRISIS", texto), ("WRAP: Trump vows", "CUBA", "SHOWS: X"),
                                   ("Trump vows", "CUBA-CRISIS/WRAP", "SHOWS: X")):
        f = {"agencia": "REUTERS", "headline": headline, "slug": slug, "texto": cuerpo, "fecha": "29/12/2026"}
        detectar(f)
        assert "wrap" in f["situaciones"]["claves"] and "VARIOS RESUMEN" in f["pistas"], headline
        assert not f["acto"] and "Tipo de acto" not in f["pistas"]           # junta varios actos: ninguno manda
    for headline, slug, cuerpo in (("Protesters wrap building in flags", "FRANCE-PROTEST", "SHOWS: WRAPPED PARCELS"),
                                   ("Fashion week wraps up", "ITALY-FASHION", "SHOWS: WORKERS AT GIFT-WRAP COUNTER"),
                                   ("Shoppers", "CHRISTMAS", "SHOWS: BUBBLE-WRAP\n1. PLASTIC/WRAP\nWRAP: PAPER")):
        f = {"agencia": "REUTERS", "headline": headline, "slug": slug, "texto": cuerpo, "fecha": "29/12/2026"}
        detectar(f)
        assert "wrap" not in f["situaciones"]["claves"], headline
