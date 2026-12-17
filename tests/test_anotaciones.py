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
