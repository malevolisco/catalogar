# -*- coding: utf-8 -*-
"""El repositorio es publico: lo que lleva contraseñas, sesiones o datos de la gente no se puede subir ni por descuido."""
import shutil
import subprocess
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
PRIVADOS = [
    "config.json", "config.tmp", "catalogator.json", "mediacentral.json", "mediacentral_registro.csv",
    "sesion.json", "perfil_chromium/Default/Cookies", "perfil_mediacentral/Default/Cookies",
    "catalogator-datos-20270102-0900.zip", "catalogator-diagnostico-20270102-0900.zip", "cerebro.zip",
    "copias/catalogator-datos-20270102-0300.zip", "_antes_de_la_copia/config.json", "debug/volcado.html",
    "cola/correos.jsonl", "cola/ejemplos_uso.json", "cola/estado.tmp", "cola/consumo.json",
]
DEL_REPOSITORIO = ["config.example.json", "mediacentral.example.json", "cola/estado.json", "config.py", "ejemplos.md"]


@pytest.mark.skipif(not shutil.which("git") or not (RAIZ / ".git").exists(), reason="sin el repositorio de git")
def test_lo_privado_no_se_puede_subir():
    def ignorados(rutas):
        # --no-index: lo que dice .gitignore, aunque el fichero ya este en el repositorio
        r = subprocess.run(["git", "check-ignore", "--no-index", *rutas], cwd=RAIZ, capture_output=True, text=True)
        assert r.returncode in (0, 1), r.stderr
        return set(r.stdout.split())
    assert ignorados(PRIVADOS) == set(PRIVADOS)
    assert ignorados(DEL_REPOSITORIO) == set()
    subidos = subprocess.run(["git", "ls-files", "--", *PRIVADOS], cwd=RAIZ, capture_output=True, text=True).stdout
    assert subidos == ""
