# -*- coding: utf-8 -*-
"""Todo lo que se ve y se manda va en escritura normal (Adrian, 29 dic: «eliminamos todo en mayus for good»), diga lo
que diga un config.json de antes. Por dentro la ficha sigue en mayusculas sin tildes: con ella trabaja el validador."""
import asyncio
from pathlib import Path
from unittest import mock

import config
import correo
import mediacentral
import redactor
import servidor
from test_colas import lote

RAIZ = Path(__file__).resolve().parent.parent
FICHA = {"numero": "0707", "estado": "hecha", "ENVIO": "0707 · 03/11/2026 · FRANCE-PROTEST",
         "NAME": "FRANCIA PROTESTA EN PARIS", "COMMENT": "PARIS. MANIFESTACION CONTRA LA OTAN.", "RESTRICCIONES": "SIN AVISO",
         "normal": {"NAME": "Francia Protesta en París", "COMMENT": "París. Manifestación contra la OTAN.",
                    "RESTRICCIONES": "Sin aviso"}}
CFG_VIEJO = {"presentacion": "mayusculas", "correo_presentacion": "mayusculas",
             "correo_presentacion_personas": {"ana": "mayusculas"}, "generar_normal": False,
             "documentalistas": {"Ana": {"correo": "ana@rtve.es", "presentacion": "mayusculas"}}}


def test_los_correos_van_en_escritura_normal_aunque_config_diga_mayusculas():
    cfg = config.desplegar_agenda(dict(config.DEFAULTS, **CFG_VIEJO))
    with mock.patch("correo.enviar") as enviar:
        correo.enviar_fichas(cfg, [dict(FICHA)], "Ana", "ana@rtve.es", "Asunto")
    for cuerpo in (enviar.call_args.args[3], enviar.call_args.kwargs["html"]):
        assert "Francia Protesta en París" in cuerpo and "París. Manifestación contra la OTAN." in cuerpo
        assert "Sin aviso" in cuerpo and "FRANCIA PROTESTA" not in cuerpo and "SIN AVISO" not in cuerpo


def test_una_ficha_sin_version_normal_se_pasa_antes_de_mandarla(monkeypatch):
    monkeypatch.setattr(correo, "ASEGURAR_NORMAL", correo._asegurar_normal_local)
    with mock.patch("correo.enviar") as enviar:
        correo.enviar_fichas(dict(config.DEFAULTS), [dict(FICHA, normal=None)], "", "ana@rtve.es", "Asunto")
    assert "Manifestacion contra la OTAN." in enviar.call_args.args[3]


def test_mediacentral_escribe_la_escritura_normal():
    assert mediacentral.texto_ficha(FICHA, "NAME") == "Francia Protesta en París"
    assert mediacentral.texto_ficha(dict(FICHA, normal=None), "NAME") == "FRANCIA PROTESTA EN PARIS"
    assert "presentacion" not in mediacentral.DEFAULTS


def test_el_modelo_da_siempre_la_escritura_normal(monkeypatch):
    monkeypatch.setitem(redactor.CFG, "generar_normal", False)
    assert "NAME_NORMAL:" in redactor._reglas()


def test_no_queda_donde_elegir_mayusculas():
    import admin
    panel = (RAIZ / "panel" / "index.html").read_text(encoding="utf-8")
    assert 'value="mayusculas"' not in panel and 'id="modo"' not in panel and 'id="locs-minuscula"' not in panel
    assert not {c[0] for c in admin.CAMPOS} & {"presentacion", "correo_presentacion", "generar_normal"}


def test_corregir_se_hace_sobre_lo_que_se_ve():
    # se añade una palabra con tilde: se guarda tal cual, y por dentro en mayusculas sin tildes
    datos = dict(FICHA["normal"], ENVIO=FICHA["ENVIO"], COMMENT="París. Manifestación pacífica contra la OTAN.")
    campos, normal, faltan = servidor._corregida(FICHA, datos)
    assert campos["COMMENT"] == "PARIS. MANIFESTACION PACIFICA CONTRA LA OTAN." and campos["NAME"] == FICHA["NAME"]
    assert normal["COMMENT"] == datos["COMMENT"] and normal["NAME"] == "Francia Protesta en París" and not faltan
    assert campos["ENVIO"] == FICHA["ENVIO"]
    # corregir solo una mayuscula o una tilde tambien vale
    campos, normal, faltan = servidor._corregida(FICHA, {"NAME": "Francia protesta en París"})
    assert campos["NAME"] == FICHA["NAME"] and normal["NAME"] == "Francia protesta en París" and not faltan
    # «Buena» sin tocar nada
    campos, normal, faltan = servidor._corregida(FICHA, {})
    assert (campos["COMMENT"], normal, faltan) == (FICHA["COMMENT"], FICHA["normal"], [])
    # escrito entero en mayusculas: lo pasa el modelo; mientras, las palabras que ya estaban bien se aprovechan
    campos, normal, faltan = servidor._corregida(FICHA, {"NAME": "FRANCIA GRAN PROTESTA EN PARIS"})
    assert campos["NAME"] == "FRANCIA GRAN PROTESTA EN PARIS" and faltan == ["NAME"]
    assert normal["NAME"] == "Francia Gran Protesta en París" and normal["COMMENT"] == FICHA["normal"]["COMMENT"]
    # sin restricciones
    campos, normal, faltan = servidor._corregida(dict(FICHA, RESTRICCIONES="", normal=dict(FICHA["normal"], RESTRICCIONES="")), {})
    assert (campos["RESTRICCIONES"], normal["RESTRICCIONES"]) == ("SIN AVISO", "Sin aviso") and "RESTRICCIONES" not in faltan


def test_aprobar_guarda_las_dos_versiones(monkeypatch):
    class Peticion:
        async def json(self):
            return {"COMMENT": "París. Manifestación pacífica contra la OTAN."}
    l = lote("L", ["0707"])
    ficha = l["fichas"][0]
    ficha.update({k: v for k, v in FICHA.items()}, normal=dict(FICHA["normal"]))
    ejemplos = []
    monkeypatch.setattr(servidor.ESTADO, "lotes", [l])
    monkeypatch.setattr(servidor.ESTADO, "guardar", lambda *a, **k: None)
    monkeypatch.setattr(servidor, "anadir_ejemplo", lambda c: ejemplos.append(dict(c)) or (1, None))
    monkeypatch.setattr(servidor.aprender, "encolar", lambda *a: False)
    monkeypatch.setattr(servidor, "guardar_para_entrenar", lambda *a: (0, ""))
    monkeypatch.setattr(servidor.WORKER, "normalizar_ficha", lambda *a: (_ for _ in ()).throw(AssertionError("no hace falta")))
    asyncio.run(servidor.aprobar("L", ficha["id"], Peticion()))
    assert ficha["aprobada"] and ficha["COMMENT"] == "PARIS. MANIFESTACION PACIFICA CONTRA LA OTAN."
    assert ficha["normal"]["COMMENT"] == "París. Manifestación pacífica contra la OTAN."
    assert ejemplos[0]["COMMENT"] == ficha["COMMENT"]            # los ejemplos del criterio siguen como estaban


def _modelo(monkeypatch, responde):
    def presentar(campos):
        if not responde[0]:
            raise redactor.RedactorError("sin respuesta")
        return {c: "M " + campos[c].lower() for c in correo.CAMPOS_NORMAL}, []
    monkeypatch.setattr(servidor, "presentar_normal", presentar)
    monkeypatch.setattr(servidor.ESTADO, "guardar", lambda *a, **k: None)
    monkeypatch.setattr(servidor, "log", lambda *a, **k: None)


def test_el_modelo_no_pisa_lo_que_ha_escrito_el_catalogador(monkeypatch):
    _modelo(monkeypatch, [True])
    ficha = dict(FICHA, etiqueta="0707", normal=dict(FICHA["normal"]), normal_provisional=["NAME"])
    assert servidor.Worker().normalizar_ficha(ficha) and ficha["normal_provisional"] == []
    assert ficha["normal"] == dict(FICHA["normal"], NAME="M francia protesta en paris")


def test_una_correccion_mientras_contesta_el_modelo_no_se_pierde(monkeypatch):
    ficha = dict(FICHA, etiqueta="0707", normal=dict(FICHA["normal"]), normal_provisional=["NAME", "COMMENT"])
    _modelo(monkeypatch, [True])

    def presentar(campos):                       # mientras contesta, el catalogador corrige el NAME en texto normal
        ficha["NAME"], ficha["normal"]["NAME"], ficha["normal_provisional"] = "OTRO", "Otro", ["COMMENT"]
        return {c: "del modelo" for c in correo.CAMPOS_NORMAL}, []
    monkeypatch.setattr(servidor, "presentar_normal", presentar)
    assert servidor.Worker().normalizar_ficha(ficha)
    assert ficha["normal"]["NAME"] == "Otro" and ficha["normal"]["COMMENT"] == "del modelo"


def test_si_el_modelo_no_contesta_queda_provisional_y_se_vuelve_a_pedir(monkeypatch):
    responde = [False]
    _modelo(monkeypatch, responde)
    w = servidor.Worker()
    # ficha antigua, «Buena» sin tocar nada
    campos, normal, faltan = servidor._corregida(dict(FICHA, normal=None), {})
    assert faltan == ["NAME", "COMMENT", "RESTRICCIONES"]
    ficha = dict(FICHA, etiqueta="0707", normal=normal, normal_provisional=faltan)
    assert not w.normalizar_ficha(ficha) and correo.falta_normal(ficha)
    assert correo.AVISO_PROVISIONAL in servidor._ficha_para_fuera(ficha, {"id": "L"})["avisos"]
    assert correo.AVISO_PROVISIONAL in correo.cuerpo_fichas([ficha], con_avisos=True)
    assert "servicio de redacci" not in correo.cuerpo_fichas([ficha])            # los avisos, solo a Adrian
    # volver a aprobarla sin tocarla no la da por buena
    assert servidor._corregida(ficha, {})[2] == faltan
    # al mandarla se vuelve a pedir
    responde[0] = True
    monkeypatch.setattr(correo, "ASEGURAR_NORMAL", w.asegurar_normal)
    with mock.patch("correo.enviar") as enviar:
        correo.enviar_fichas(dict(config.DEFAULTS), [ficha], "", "ana@rtve.es", "Asunto")
    assert "M francia protesta en paris" in enviar.call_args.args[3] and not correo.falta_normal(ficha)
    # y si no hay ninguna y tampoco contesta al mandar, sale la provisional, marcada
    responde[0] = False
    otra = dict(FICHA, etiqueta="0708", normal=None)
    w.asegurar_normal([otra])
    assert otra["normal"]["NAME"] == "Francia Protesta en paris" and correo.falta_normal(otra)
