# -*- coding: utf-8 -*-
"""El repositorio es publico: lo que lleva contraseñas, sesiones o datos de la gente no se puede subir ni por descuido."""
import ast
import shutil
import subprocess
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
PRIVADOS = [
    "config.json", "config.tmp", "catalogator.json", "mediacentral.json", "mediacentral_registro.csv",
    "sesion.json", "perfil_chromium/Default/Cookies", "perfil_mediacentral/Default/Cookies", "_ventana/Default/Cookies",
    "catalogator-datos-20270102-0900.zip", "catalogator-diagnostico-20270102-0900.zip", "cerebro.zip",
    "copias/catalogator-datos-20270102-0300.zip", "_antes_de_la_copia/config.json", "debug/volcado.html",
    "cola/correos.jsonl", "cola/ejemplos_uso.json", "cola/estado.tmp", "cola/consumo.json",
    "catalogator.log", "fichas.csv", "salida/lote.xlsx", "comparacion/a.md", "miniaturas/4683779/1.jpg",
    "fotogramas_prueba/1.jpg", "escenas/playa/1.jpg", "escenas_auto/playa/1.jpg", "escenas_modelo.npz", "escenas_clases.json",
    "escenas_entreno.json", "criterio_cambios.tmp", "claude_ws/x", "modelos/clip.onnx", "_anterior/servidor.py",
]
DEL_REPOSITORIO = ["config.example.json", "mediacentral.example.json", "cola/estado.json", "config.py", "escenas.py", "ejemplos.md",
                   "reglas_extra.md", "criterio_cambios.json"]


def _datos_del_usuario():
    """DATOS_USUARIO de catalogator.py: lo que el actualizador nunca sustituye (sin importarlo, que abre ventanas)."""
    arbol = ast.parse((RAIZ / "catalogator.py").read_text(encoding="utf-8"))
    return next(ast.literal_eval(n.value) for n in arbol.body
                if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "DATOS_USUARIO")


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
    # y un dato del usuario nuevo tambien se protege, salvo los que el repositorio lleva a proposito
    llevados = {"ejemplos.md", "reglas_extra.md", "criterio_cambios.json"}
    datos = {d if "." in d else d + "/x" for d in _datos_del_usuario() if d not in llevados}
    assert ignorados(sorted(datos)) == datos
