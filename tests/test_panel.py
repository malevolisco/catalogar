# -*- coding: utf-8 -*-
"""La pagina: que el JavaScript no tenga errores de sintaxis (una coma de mas deja la pagina en blanco)."""
import json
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


def _navegador(p):
    ejecutable = Path("/opt/pw-browsers/chromium")
    try:
        return p.chromium.launch(**({"executable_path": str(ejecutable)} if ejecutable.exists() else {}))
    except Exception as e:
        pytest.skip(f"sin navegador ({type(e).__name__})")


def _ver(tmp_path, aspecto, ancho=1280, cambiar=None):
    """La pagina en un navegador sin servidor: los estilos que de verdad se aplican."""
    sync = pytest.importorskip("playwright.sync_api").sync_playwright
    fichero = tmp_path / f"{aspecto}.html"
    fichero.write_text(PANEL.read_text(encoding="utf-8").replace("__ASPECTO__", aspecto), encoding="utf-8")
    with sync() as p:
        nav = _navegador(p)
        pag = nav.new_page(viewport={"width": ancho, "height": 800})
        errores = []
        pag.on("pageerror", lambda e: errores.append(str(e)))
        pag.goto(fichero.as_uri())
        pag.evaluate("document.getElementById('app').classList.remove('oculto')")
        if cambiar:
            pag.evaluate("v => ponerAspecto(v)", cambiar)
        datos = pag.evaluate("""() => ({fondo: getComputedStyle(document.body).backgroundColor,
            titulo: !!document.getElementById('w-titulo')?.offsetHeight,
            entrada: (p => { const o = p.classList.contains('oculto'); p.classList.remove('oculto');
              const t = [p.querySelector('h1').innerText, p.querySelector('p').innerText, document.getElementById('entrar').innerText]; p.classList.toggle('oculto', o); return t; })(document.getElementById('puerta')),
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
    assert normal["entrada"] == ["Catalogator", "Iniciar sesión", "Entrar"]
    assert clasico["entrada"] == ["Catalogator", "Iniciar sesión", "Aceptar"]
    assert errores == errores_clasico
    # cambiarlo con la pagina abierta deja lo mismo que abrirla ya asi
    assert _ver(tmp_path, "normal", cambiar="clasico")[0] == clasico
    assert _ver(tmp_path, "clasico", cambiar="normal")[0] == normal


# los que se ven sin abrir nada (Adrián, 01/01/2027: «lo importante a la vista, lo otro, oculto»)
A_LA_VISTA = {
    "Redacción": ["redactor", "claude_model", "claude_token", "api_key"],
    "Correo": ["correo_copia", "correo_usuario", "correo_clave", "correo_buzon_minutos"],
    "Agencias": ["reuters_usuario", "reuters_clave", "ap_usuario", "ap_clave", "ebu_usuario", "ebu_clave"],
    "Avisos e informes": ["salud_avisos", "salud_diario", "salud_hora", "informe_semanal", "informe_destinatarios"],
    "Página": ["aspecto", "servidor_clave"],
}


def test_los_ajustes_importantes_a_la_vista_y_lo_tecnico_en_avanzadas():
    import admin
    claves = [c[0] for c in admin.CAMPOS]
    assert len(claves) == len(set(claves)) == 71                    # ninguno se pierde ni se repite
    visibles = {}
    for c in admin.CAMPOS:
        if c[1] not in admin.GRUPOS_AVANZADOS:
            visibles.setdefault(c[1], []).append(c[0])
    assert visibles == A_LA_VISTA
    assert set(admin.GRUPOS_AVANZADOS) <= {c[1] for c in admin.CAMPOS}      # ninguna seccion vacia
    assert admin.ver_ajustes()["avanzados"] == admin.GRUPOS_AVANZADOS


def test_la_pagina_pliega_las_avanzadas_y_las_guarda_igual(tmp_path):
    """Las avanzadas salen plegadas pero se guardan con las demas; si una no vale, se abre su seccion y se va a ella."""
    import admin
    sync = pytest.importorskip("playwright.sync_api").sync_playwright
    datos = admin.ver_ajustes()
    fichero = tmp_path / "ajustes.html"
    fichero.write_text(PANEL.read_text(encoding="utf-8").replace("__ASPECTO__", "normal"), encoding="utf-8")
    with sync() as p:
        nav = _navegador(p)
        pag = nav.new_page(viewport={"width": 1280, "height": 800})
        pag.add_init_script("window.__datos = " + json.dumps(datos) + """; window.__guardado = [];
            window.fetch = async (url, o = {}) => {
              const dar = (d, s = 200) => new Response(JSON.stringify(d), {status: s, headers: {'Content-Type': 'application/json'}});
              if (!String(url).includes('/api/admin/ajustes')) return dar({desbloqueado: true, configurada: true});
              if (o.method !== 'POST') return dar(window.__datos);
              const v = JSON.parse(o.body).valores; window.__guardado.push(v);
              return v.servidor_puerto === 'abc' ? dar({detail: 'Puerto: tiene que ser un número'}, 400) : dar({ok: true, reiniciar: false, que: []});
            };""")
        pag.goto(fichero.as_uri())
        pag.evaluate("""() => { document.getElementById('app').classList.remove('oculto');
            document.querySelector('[data-vista=admin]').click();
            document.querySelector('#subnav-admin [data-sub=ajustes]').click(); }""")
        pag.wait_for_selector("#aj-servidor_puerto", state="attached", timeout=8000)
        visible = lambda: {c["clave"] for c in datos["campos"] if pag.locator("#aj-" + c["clave"]).is_visible()}
        a_la_vista = {c for cs in A_LA_VISTA.values() for c in cs}
        assert visible() == a_la_vista
        pag.evaluate("document.getElementById('aj-servidor_puerto').value = 'abc'")
        pag.click("#ajustes-guardar")
        pag.wait_for_function("document.activeElement.id === 'aj-servidor_puerto'")
        assert visible() == a_la_vista | {"servidor_puerto", "salud_cada_minutos"}
        pag.fill("#aj-servidor_puerto", "9000")
        pag.click("#ajustes-guardar")
        pag.wait_for_function("document.getElementById('aj-servidor_puerto').value !== '9000'")      # ya se ha vuelto a pintar
        assert pag.locator("#aj-servidor_puerto").is_visible()                                       # y sigue abierta
        guardado = pag.evaluate("window.__guardado")
        nav.close()
    assert [set(g) for g in guardado] == [{c["clave"] for c in datos["campos"]}] * 2 and guardado[1]["servidor_puerto"] == "9000"
