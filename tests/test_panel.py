# -*- coding: utf-8 -*-
"""La pagina: que el JavaScript no tenga errores de sintaxis (una coma de mas deja la pagina en blanco)."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PANEL = Path(__file__).resolve().parent.parent / "panel" / "index.html"


@pytest.mark.skipif(not shutil.which("node"), reason="sin node en este equipo")
def test_javascript_del_panel(tmp_path):
    js = "\n".join(re.findall(r"<script>(.*?)</script>", PANEL.read_text(encoding="utf-8"), re.S))
    fichero = tmp_path / "panel.js"
    fichero.write_text(js, encoding="utf-8")
    r = subprocess.run(["node", "--check", str(fichero)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[:500]


def test_sin_funciones_repetidas():
    # dos "function x" con el mismo nombre: la segunda pisa a la primera sin que nadie lo note
    # (le paso a pedirSalud: las marcas de salud de las aprobadas dejaron de cargarse)
    nombres = re.findall(r"(?:async\s+)?function\s+(\w+)\s*\(", PANEL.read_text(encoding="utf-8"))
    repetidas = sorted({n for n in nombres if nombres.count(n) > 1})
    assert not repetidas, f"funciones repetidas en el panel: {repetidas}"


def _servida(monkeypatch, valor):
    import servidor
    monkeypatch.setitem(servidor.CFG, "aspecto", valor)
    return servidor.pagina().body.decode("utf-8"), servidor.huella_panel()


def test_el_aspecto_clasico_solo_si_se_elige(monkeypatch):
    normal, huella = _servida(monkeypatch, "normal")
    clasica, huella_clasica = _servida(monkeypatch, "clasico")
    assert 'data-aspecto="normal"' in normal and 'data-aspecto="clasico"' in clasica
    assert huella and huella_clasica == huella + "-clasico"        # asi lo ven las paginas abiertas
    assert '<style id="aspecto-clasico" media="not all">' in normal     # apagado: lo enciende el script de la cabeza
    # cualquier otra cosa en config.json es el de siempre, y no se cuela en la pagina
    for raro in ('"><script>x</script>', "", None, "CLASICO"):
        rara, h = _servida(monkeypatch, raro)
        assert rara == normal and h == huella


def test_el_aspecto_se_elige_en_admin_y_va_dentro_de_la_pagina():
    import admin
    campo = next(c for c in admin.CAMPOS if c[0] == "aspecto")
    assert [o[0] for o in campo[5]] == ["normal", "clasico"] and campo[6] is False
    panel = PANEL.read_text(encoding="utf-8")
    piel = panel[panel.index('<style id="aspecto-clasico"'):panel.index("</head>")]
    assert not re.search(r"url\((?![\"']?data:)|@import", piel)          # nada de fuera: sin internet se ve igual
    assert "location.reload" not in panel[panel.index('api("POST", "/api/admin/ajustes"'):panel.index('$("correo-probar")')]


def _ver(tmp_path, aspecto, ancho=1280, cambiar=None):
    """La pagina en un navegador sin servidor: los estilos que de verdad se aplican."""
    sync = pytest.importorskip("playwright.sync_api").sync_playwright
    fichero = tmp_path / f"{aspecto}.html"
    fichero.write_text(PANEL.read_text(encoding="utf-8").replace("__ASPECTO__", aspecto), encoding="utf-8")
    with sync() as p:
        ejecutable = Path("/opt/pw-browsers/chromium")
        try:
            nav = p.chromium.launch(**({"executable_path": str(ejecutable)} if ejecutable.exists() else {}))
        except Exception as e:
            pytest.skip(f"sin navegador ({type(e).__name__})")
        pag = nav.new_page(viewport={"width": ancho, "height": 800})
        errores = []
        pag.on("pageerror", lambda e: errores.append(str(e)))
        pag.goto(fichero.as_uri())
        pag.evaluate("document.getElementById('app').classList.remove('oculto')")
        if cambiar:
            pag.evaluate("v => ponerAspecto(v)", cambiar)
        datos = pag.evaluate("""() => ({fondo: getComputedStyle(document.body).backgroundColor,
            titulo: !!document.getElementById('w-titulo')?.offsetHeight,
            columnas: [...document.querySelectorAll('.w-cols')].filter(c => getComputedStyle(c).display !== 'none').length,
            ancho: document.documentElement.scrollWidth})""")
        nav.close()
    return datos, errores


def test_el_aspecto_de_siempre_no_se_entera_del_clasico(tmp_path):
    normal, errores = _ver(tmp_path, "normal")
    assert not normal["titulo"] and normal["columnas"] == 0 and normal["fondo"] != "rgb(0, 128, 128)"
    clasico, errores_clasico = _ver(tmp_path, "clasico")
    assert clasico["titulo"] and clasico["columnas"] >= 1 and clasico["fondo"] == "rgb(0, 128, 128)"
    movil, _ = _ver(tmp_path, "clasico", 390)
    assert clasico["ancho"] == 1280 and movil["ancho"] == 390            # nada desborda
    assert errores == errores_clasico
    # cambiarlo con la pagina abierta deja lo mismo que abrirla ya asi
    assert _ver(tmp_path, "normal", cambiar="clasico")[0] == clasico
    assert _ver(tmp_path, "clasico", cambiar="normal")[0] == normal
