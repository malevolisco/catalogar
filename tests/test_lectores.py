# -*- coding: utf-8 -*-
"""Los lectores del XML de Reuters y de los datos de AP, con fichas de muestra."""
from pathlib import Path
import pytest

import ap_json
import reuters_xml

XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<newsMessage xmlns="http://iptc.org/std/nar/2006-10-01/" xmlns:x="http://www.w3.org/1999/xhtml">
 <itemSet>
  <packageItem version="3">
   <itemMeta><firstCreated>2026-10-06T10:00:00Z</firstCreated></itemMeta>
   <rightsInfo><usageTerms>No use Spain</usageTerms></rightsInfo>
   <contentMeta><altId type="idType:editNumber">7612</altId><slugline>USA-HASTERT/</slugline>
    <headline>Former speaker dies</headline></contentMeta>
  </packageItem>
  <newsItem><contentSet><inlineXML><x:html><x:body><x:p>SHOWS: WASHINGTON</x:p><x:p>1. VARIOUS</x:p>
  </x:body></x:html></inlineXML>
  <remoteContent contenttype="video/mpeg" duration="125"/></contentSet></newsItem>
 </itemSet>
</newsMessage>"""


def test_reuters_xml():
    d = reuters_xml.leer(XML)
    assert (d["numero"], d["rev"], d["fecha"], d["duracion"]) == ("7612", "3", "06/10/2026", "00:02:05")
    assert d["guion"] == ["SHOWS: WASHINGTON", "1. VARIOUS"] and d["restricciones"] == "No use Spain"


def test_reuters_xml_malo():
    with pytest.raises(ValueError):
        reuters_xml.leer(b"<no-es-reuters/>")


def test_ap_json():
    fuente = {"editorialid": "4681323", "title": "US Hastert", "headline": "Hastert dies",
              "arrivaldatetime": "2026-10-06T10:00:00Z", "rightsline": "No access Spain",
              "renditions": [{"totalduration": 90000}], "sources": [{"name": "AP"}],
              "script": {"nitf": "<p>SHOTLIST</p><p>1. Wide</p>"}}
    respuesta = {"Items": [{"_source": fuente}]}
    d = ap_json.leer(ap_json.item_de(respuesta, "4681323"))
    assert (d["numero"], d["fecha"], d["duracion"]) == ("4681323", "06/10/2026", "00:01:30")
    assert "SHOTLIST" in d["texto"] and "No access Spain" in d["texto"]


def test_identificador_de_reuters():
    from datetime import datetime
    import extractor
    dia = datetime(2026, 10, 13)
    assert extractor.reuters_ident("9631", dia, "4") == "tag:reuters.com,2026:newsml_RW963113102026RP1:4"
    assert extractor.reuters_ident("9631", dia) == "tag:reuters.com,2026:newsml_RW963113102026RP1"


def test_plan_b_de_reuters_busca_por_identificador():
    """Sin resultados por numero: escribe el identificador de cada dia en la caja, del mas reciente hacia atras."""
    from datetime import datetime
    import extractor
    ex = object.__new__(extractor.Extractor)
    escritos = []
    ex._buscar_a_mano = lambda numero, texto=None: escritos.append(texto) or True
    ex._sondear_lista = lambda numero, ms: ([{"fecha": "13/10/2026", "rev": "4"}]
                                           if escritos[-1].endswith("RW963113102026RP1") else [])
    ex._is_login = lambda: False
    ex.captura = lambda nombre: None
    cands = ex._buscar_por_id("9631", "", creado=datetime(2026, 10, 16, 9, 0))
    assert cands and cands[0]["rev"] == "4"
    assert escritos == [f"tag:reuters.com,2026:newsml_RW9631{d}102026RP1" for d in (16, 15, 14, 13)]
    escritos.clear()
    assert ex._buscar_por_id("9631", "13/10/2026") and len(escritos) == 1


def test_la_lista_trae_el_texto_de_la_agencia_en_comments():
    from listas import leer_lista
    script = ("VIDEO SHOWS: PARIS, FRANCE (OCTOBER 16, 2026) (REUTERS - ACCESS ALL) 1. WIDE OF PROTESTERS BLOCKING "
              "THE SCHOOL ENTRANCE 2. POLICE PUSHING PROTESTERS BACK STORY: Police pushed back protesters.")
    csv = ('Name,Catalogador,Comments,Notas Internas,Created\n'
           f'"0707 FRANCE-PROTEST: Police push back",,"{script}",,"16.10.2026 10:40:20 +02:00"\n'
           '"4359 USA-MAMDANI: MAMDANI PRAISES LULA",,"TRATAR AGENCIAS",,"16.10.2026 10:50:00 +02:00"\n'
           '"4360 USA-X: Y",,"' + "TEXTO EN ESPAÑOL YA CATALOGADO POR LA DOCUMENTALISTA SOBRE LA MANIFESTACION " * 3 + '",,""\n')
    envios, _, _ = leer_lista("Search Results.csv", csv.encode("utf-8"))
    textos = {e["numero"]: e["texto"] for e in envios}
    assert textos["0707"] == script
    assert textos["4359"] == "" and textos["4360"] == ""      # una nota o un texto en español: se va a la web


def test_cont_manda_sobre_comments_y_sin_texto_se_va_a_la_web():
    from listas import leer_lista
    cont = ("VIDEO SHOWS: PARIS, FRANCE (OCTOBER 16, 2026) (REUTERS - ACCESS ALL) 1. WIDE OF PROTESTERS BLOCKING "
            "THE SCHOOL ENTRANCE 2. POLICE PUSHING PROTESTERS BACK STORY: Police pushed back protesters.")
    otro = cont.replace("PARIS", "LYON")
    csv = ('Name,Catalogador,Comments,Cont.,Created\n'
           f'"0707 FRANCE-PROTEST: Police push back",,"{otro}","{cont}","16.10.2026 10:40:20 +02:00"\n'
           f'"0708 FRANCE-X: Y",,"{otro}","TRATAR AGENCIAS",""\n'
           '"0709 FRANCE-Z: W",,"TRATAR AGENCIAS","",""\n')
    envios, _, _ = leer_lista("Search Results.csv", csv.encode("utf-8"))
    por = {e["numero"]: (e["texto"], e["columna"]) for e in envios}
    assert por["0707"] == (cont, "Cont.")                    # Cont. manda
    assert por["0708"] == (otro, "Comments")                 # Cont. sin texto de agencia: el de Comments
    assert por["0709"] == ("", "")                           # ninguno: a la web de la agencia, como siempre


def test_ap_con_otra_fecha_no_es_no_encontrado():
    """AP no repite numeros: el de Haiti (llegada 27/11, actualizado el 2/12, pedido con el 4/12) se hace con aviso."""
    from extractor import aviso_fecha_ap
    aviso = aviso_fecha_ap("4712345", "04/12/2026", "27/11/2026")
    assert "04/12/2026" in aviso and "27/11/2026" in aviso and "4712345" in aviso
    assert aviso_fecha_ap("4712345", "27/11/2026", "27/11/2026") == ""
    assert aviso_fecha_ap("4712345", None, "27/11/2026") == ""
    assert aviso_fecha_ap("4712345", "04/12/2026", "") == ""
    fuente = (Path(__file__).resolve().parent.parent / "extractor.py").read_text(encoding="utf-8")
    assert "NO ENCONTRADO EN ESA FECHA. El envio" not in fuente           # ya no se descarta por la fecha
