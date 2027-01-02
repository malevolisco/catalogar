# -*- coding: utf-8 -*-
"""
servidor.py - Servidor web propio de catalogar. Sustituye a worker.py (cola de Issues de GitHub).

Arranca en el portatil de casa, solo escucha en 127.0.0.1 (nadie de la red local lo ve), y se
publica hacia fuera con Tailscale Funnel. Sirve la pagina panel/index.html y una API que la
pagina usa para: meter numeros de envio o una lista de MediaCentral, ver las fichas segun salen, aprobarlas
o corregirlas, y gestionar reglas y fichas aprobadas.

Uso:
    python servidor.py                 (puerto y clave en config.json: servidor_puerto, servidor_clave)
    python servidor.py --puerto 8765

Todo lo que se sube queda en la carpeta cola/ de este PC. Nunca sale de aqui.
"""
import os
import re
import sys
import json
import time
import secrets
import argparse
import threading
import traceback
from datetime import datetime, timedelta
from pathlib import Path

# La consola de Windows usa cp1252 y revienta al escribir ideogramas o el espacio ancho U+3000:
# un log con el headline de un envio chino tumbaria el hilo que lo escribe.
for _flujo in ("stdout", "stderr"):
    try:
        getattr(sys, _flujo).reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from fastapi import FastAPI, Request, UploadFile, File, Form, HTTPException
from fastapi.responses import JSONResponse, HTMLResponse, Response
import uvicorn

from playwright.sync_api import sync_playwright

from config import cargar_config, ConfigError
from extractor import Extractor, NeedsLogin, NotFound, AntiBot, abrir_contexto, BASE, AP_BASE, EBU_BASE, reuters_login
from redactor import (redactar, validar, configurar, RedactorError, ModeloNoDisponible, presentar_normal, version_normal,
                      normalizar as normalizar_texto,
                      localizadores as sacar_localizadores, LOCALIZADORES_VERSION,
                      anadir_ejemplo, listar_ejemplos, quitar_ejemplo, salud_ejemplos,
                      anadir_regla, listar_reglas_extra, REGLAS_EXTRA_PATH)
from correo import (enviar_lote, enviar_seleccion, enviar_fichas, analizar_reparto, enviar, CorreoError,
                    CAMPOS_NORMAL, falta_normal, avisos_de, es_para_mi, es_mio, es_formal, nombre_saludo, cabecera_fichas,
                    adorno_para, cuerpo_aviso_html, resolver_destino, _norm)
from buzon import leer as leer_buzon, asunto_respuesta, nota_adjuntos, MARCA as MARCA_CORREO, BuzonError
from listas import leer_lista, leer_texto, resumen as resumen_lista, resumen_agencias, agencia_de, ListaError
import paginas_word
import listas
from actos import huella_fotogramas, guardar_para_entrenar, siguen_igual
from catalogar import guardar_csv, FECHA_RE
import admin
import aprender
import imagenes
import consumo
import redactor as _redactor
import salud
from visor import VISOR

BASE_DIR = Path(__file__).resolve().parent
COLA_DIR = BASE_DIR / "cola"
ESTADO_PATH = COLA_DIR / "estado.json"
ARCHIVO_PATH = COLA_DIR / "archivo_hechas.json"   # fichas hechas de lotes borrados: se siguen copiando al instante
ARCHIVO_MAX = 5000
PANEL_PATH = BASE_DIR / "panel" / "index.html"
MAX_LOTES_EN_PANEL = 40
FALLOS_SEGUIDOS_PAUSA = 3      # redacciones fallidas seguidas a partir de las que se pausa la cola 5 min
CAMPOS = ("ENVIO", "NAME", "COMMENT", "RESTRICCIONES")

CFG = {}
app = FastAPI(title="catalogar", docs_url=None, redoc_url=None)
ARRANCADO = datetime.now()


def log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


# ====================================================================== estado compartido
class Estado:
    """Lotes y fichas, protegidos con un cerrojo y guardados en cola/estado.json tras cada cambio."""

    def __init__(self):
        self.lock = threading.RLock()
        self.lotes = []
        self.trabajando = None            # texto: que se esta haciendo ahora (una o varias fichas a la vez)
        self.en_marcha = {}               # id de ficha -> "lote: etiqueta", las que se extraen o redactan ahora
        self.sesion_agencia = "sin abrir"  # sin abrir | abierta | caducada
        self.modelo_parado = ""           # texto: por que el modelo no atiende y hasta cuando (o "")
        self.archivo = []                 # lotes borrados, solo con sus fichas hechas (ARCHIVO_PATH)
        self.cargar()

    def cargar(self):
        if ESTADO_PATH.exists():
            try:
                lotes = json.loads(ESTADO_PATH.read_text(encoding="utf-8"))
                if not isinstance(lotes, list) or not all(isinstance(l, dict) and "fichas" in l for l in lotes):
                    raise ValueError("no es una lista de lotes")
                self.lotes = lotes
            except Exception as e:
                # no se pisa: se aparta con fecha para poder recuperar los lotes a mano
                aparte = ESTADO_PATH.with_name(f"estado.corrupto-{datetime.now():%Y%m%d_%H%M%S}.json")
                try:
                    ESTADO_PATH.replace(aparte)
                    donde = f"apartado como {aparte.name}"
                except OSError:
                    donde = "no se ha podido apartar"
                log(f"estado.json no se ha podido leer ({type(e).__name__}: {str(e)[:80]}); {donde}, se empieza vacio")
                self.lotes = []
        try:
            self.archivo = json.loads(ARCHIVO_PATH.read_text(encoding="utf-8")) if ARCHIVO_PATH.exists() else []
        except (OSError, ValueError):
            self.archivo = []
        # lo que se quedo "en curso" al apagar el servidor vuelve a pendiente
        for lote in self.lotes:
            if lote["estado"] == "en curso":
                lote["estado"] = "pendiente"
            for f in lote["fichas"]:
                if f["estado"] == "en curso":
                    f["estado"] = "pendiente"

    def guardar(self):
        """Escribe estado.json. En Windows el antivirus o OneDrive tienen el fichero abierto un momento
        y el reemplazo falla con PermissionError: se reintenta, y si aun asi no se puede se anota y se
        sigue (lo de memoria esta bien y se guardara en el siguiente cambio), nunca se tumba el worker."""
        with self.lock:
            texto = json.dumps(self.lotes, ensure_ascii=False, indent=1)
            for intento in range(5):
                try:
                    COLA_DIR.mkdir(exist_ok=True)
                    tmp = ESTADO_PATH.with_suffix(".tmp")
                    tmp.write_text(texto, encoding="utf-8")
                    tmp.replace(ESTADO_PATH)
                    return True
                except OSError as e:
                    ultimo = e
                    time.sleep(0.3 * (intento + 1))
            log(f"No se ha podido guardar estado.json ({type(ultimo).__name__}: {str(ultimo)[:120]}); se reintenta en el siguiente cambio")
            return False

    def nuevo_lote(self, tipo, nombre, fichas, **extra):
        """Crea el lote completo de una vez (reparto, responder_a, nota... van en extra): el worker
        puede cogerlo en cuanto esta en la lista, y no debe verlo a medio rellenar."""
        with self.lock:
            lote = {
                "id": datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + secrets.token_hex(2),
                "tipo": tipo, "nombre": nombre,
                "creado": datetime.now().strftime("%d/%m/%Y %H:%M"),
                "estado": "pendiente", "mensaje": "",
                "fichas": fichas,
                "reparto": "", "envios": [], "responder_a": "", "asunto_origen": "", "nota": "",
                "formal": False, "rehacer": False,
            }
            lote.update(extra)
            self.lotes.insert(0, lote)
            self.guardar()
            return lote

    def lote(self, id_lote):
        with self.lock:
            return next((l for l in self.lotes if l["id"] == id_lote), None)

    def ya_hecha(self, numero, fecha="", salvo_lote=None, creado=""):
        """La ficha hecha mas reciente de ese numero de envio en cualquier lote (menos salvo_lote).
        Con fecha, solo vale una hecha con esa misma fecha. Sin fecha, AP y EBU son unicos y vale la
        ultima. Los numeros de Reuters se reutilizan (el mismo Edit No vuelve cada pocos dias), asi que
        sin fecha vale la hecha reciente: la que es de los ultimos ya_hecha_dias dias (3 por defecto),
        por la fecha de la agencia o, en las fichas antiguas que no la guardaban, por el dia del lote.
        Con creado (cuando entro en MediaCentral, "dd/mm/aaaa HH:MM"), la ventana de dias se cuenta
        desde ese momento y no vale una hecha con fecha de agencia posterior a el."""
        limite = None
        momento = None
        if creado:
            try:
                momento = datetime.strptime(creado.strip()[:16], "%d/%m/%Y %H:%M")
            except ValueError:
                momento = None
        if not fecha and agencia_de(numero) == "Reuters":
            limite = (momento or datetime.now()) - timedelta(days=int(CFG.get("ya_hecha_dias") or 3))

        def fecha_agencia(f):
            try:
                return datetime.strptime((f.get("fecha") or "").strip(), "%d/%m/%Y")
            except ValueError:
                return None

        def reciente(lote, f):
            for texto, formato in ((f.get("fecha"), "%d/%m/%Y"), (lote.get("creado"), "%d/%m/%Y %H:%M")):
                try:
                    return datetime.strptime((texto or "").strip(), formato) >= limite.replace(hour=0, minute=0)
                except ValueError:
                    continue
            return False

        with self.lock:
            for lote in self.lotes + self.archivo:            # el mas nuevo primero; luego lo borrado de la cola
                if lote["id"] == salvo_lote:
                    continue
                for f in lote["fichas"]:
                    if not (f["estado"] == "hecha" and f.get("numero") == numero and f.get("NAME")):
                        continue
                    if fecha and (f.get("fecha") or "") != fecha:
                        continue
                    if limite and not reciente(lote, f):
                        continue
                    if momento and limite:
                        fa = fecha_agencia(f)
                        if fa and fa > momento:               # de un envio posterior al que entro en MediaCentral
                            continue
                    return lote, f
        return None, None

    def aprobada_previa(self, numero, slug, salvo_lote=None):
        """La ficha aprobada mas reciente del mismo numero o del mismo slug (otra version del mismo asunto), con
        lo que se corrigio del borrador del modelo, para que la redaccion respete esas decisiones. O None."""
        slug = " ".join((slug or "").upper().split())
        with self.lock:
            for lote in self.lotes + self.archivo:
                if lote["id"] == salvo_lote:
                    continue
                for f in lote["fichas"]:
                    if f["estado"] != "hecha" or not f.get("aprobada") or not f.get("NAME"):
                        continue
                    suyo = f.get("slug") or ((f.get("ENVIO") or "").split("·")[2:3] or [""])[0]
                    mismo_slug = bool(slug) and " ".join(suyo.upper().split()) == slug
                    # Reuters reutiliza los Edit No: ahi el numero solo vale con el mismo slug; AP y EBU son unicos
                    mismo_numero = f.get("numero") == numero and (agencia_de(numero) != "Reuters" or mismo_slug)
                    if mismo_numero or mismo_slug:
                        final = {c: f.get(c, "") for c in ("NAME", "COMMENT", "RESTRICCIONES")}
                        return {**final, "cambios": _redactor.cambios_correccion(f.get("borrador"), final)}
        return None

    def archivar(self, lote):
        """Al borrar un lote, sus fichas hechas pasan al archivo: si vuelve a pedirse ese envio, se copia al
        instante en vez de volver a la agencia y al modelo. Se guardan las ARCHIVO_MAX fichas mas recientes."""
        hechas = [f for f in lote["fichas"] if f["estado"] == "hecha" and f.get("NAME")]
        if not hechas:
            return
        with self.lock:
            self.archivo.insert(0, {"id": "archivo-" + lote["id"], "nombre": lote.get("nombre", ""),
                                    "creado": lote.get("creado", ""), "estado": "hecho", "fichas": hechas})
            total, recortado = 0, []
            for l in self.archivo:
                if total >= ARCHIVO_MAX:
                    break
                recortado.append(l)
                total += len(l["fichas"])
            self.archivo = recortado
            texto = json.dumps(self.archivo, ensure_ascii=False)
        try:
            tmp = ARCHIVO_PATH.with_suffix(".tmp")
            tmp.write_text(texto, encoding="utf-8")
            os.replace(tmp, ARCHIVO_PATH)
        except OSError as e:
            log(f"No se ha podido guardar el archivo de fichas hechas ({type(e).__name__})")

    def empezar(self, clave, texto):
        with self.lock:
            self.en_marcha[clave] = texto
            self.trabajando = " · ".join(self.en_marcha.values())

    def terminar(self, clave):
        with self.lock:
            self.en_marcha.pop(clave, None)
            self.trabajando = " · ".join(self.en_marcha.values()) or None

    def siguiente_ficha(self):
        """La siguiente ficha que hacer, ya marcada "en curso" (y su lote), o None. Reparte el turno: del lote
        que menos fichas tiene en marcha, y a igualdad el mas antiguo; asi dos encargos que llegan a la vez
        avanzan a la par en vez de esperar uno a que acabe el otro. No coge un numero que ya se este haciendo
        en otro lote (al acabar, ese se copia sin volver a redactarlo). Devuelve (lote, ficha, es_el_primero)."""
        with self.lock:
            en_marcha = {f.get("numero") for l in self.lotes for f in l["fichas"] if f["estado"] == "en curso"}
            mejor = None
            for orden, lote in enumerate(reversed(self.lotes)):          # el mas antiguo primero
                if lote["estado"] not in ("pendiente", "en curso"):
                    continue
                ficha = next((f for f in lote["fichas"] if f["estado"] == "pendiente"
                              and f.get("numero") not in en_marcha), None)
                if ficha is None:
                    continue
                ocupadas = sum(1 for f in lote["fichas"] if f["estado"] == "en curso")
                if mejor is None or ocupadas < mejor[0]:
                    mejor = (ocupadas, lote, ficha)
            if mejor is None:
                return None
            _, lote, ficha = mejor
            primero = lote["estado"] == "pendiente"
            lote["estado"] = "en curso"
            ficha["estado"] = "en curso"
            ficha["fase"] = "agencia"            # primero el navegador la lee; luego pasa a "redaccion"
            self.guardar()
            return lote, ficha, primero

    def lote_sin_nada_que_hacer(self):
        """Un lote pendiente que ya no tiene fichas por hacer (todas hechas o con error): se cierra."""
        with self.lock:
            for lote in reversed(self.lotes):
                if lote["estado"] == "pendiente" and not any(f["estado"] in ("pendiente", "en curso") for f in lote["fichas"]):
                    lote["estado"] = "en curso"
                    return lote
        return None

    def resumen(self):
        with self.lock:
            return {
                "trabajando": self.trabajando,
                "modelo_parado": self.modelo_parado,
                "sesion_agencia": self.sesion_agencia,
                "pendientes": sum(1 for l in self.lotes for f in l["fichas"] if f["estado"] == "pendiente"),
                "ejemplos": len(listar_ejemplos()),
                "reglas": len(listar_reglas_extra()),
                "modelo": CFG.get("claude_model", ""),
                "criterio": CFG.get("reglas", "reglas.md"),
                "buzon": float(CFG.get("correo_buzon_minutos") or 0),
                "worker_vivo": WORKER.is_alive() if WORKER is not None else False,
            }


ESTADO = Estado()
WORKER = None          # el hilo de trabajo; se crea mas abajo, cuando existe la clase


def reparte_por_catalogador(peticion):
    """Por correo, cada ficha va al catalogador de su fila solo si la lista la manda Adrian (correo_copia) o alguien
    de "correo_reparten" (por defecto Silvia: su nombre en la agenda, o la primera palabra de el); a cualquier otro se
    le contesta con todas, sin repartir (Adrian, 24 dic: «quitame para todos EXCEPTO PARA MI, lo de que identifique el
    catalogador para mandarlo automaticamente... responde solo a quien te envie el mail» y «A SILVIA TAMBIEN
    DEJASELO»)."""
    de = ((peticion or {}).get("de") or "").strip().lower()
    if es_para_mi(CFG, de):
        return True
    if not de:
        return False
    quienes = {" ".join(_norm(n).split()) for n in (CFG.get("correo_reparten") or [])}
    for nombre, direccion in (CFG.get("documentalistas") or {}).items():
        palabras = _norm(nombre).split()
        if str(direccion or "").strip().lower() == de and palabras and (
                " ".join(palabras) in quienes or palabras[0] in quienes):
            return True
    return False


def ficha_vacia(etiqueta, headline="", numero="", fecha="", creado=""):
    return {"id": secrets.token_hex(4), "etiqueta": etiqueta, "headline": headline,
            "numero": numero, "fecha": fecha, "creado": creado, "fila": None, "estado": "pendiente",
            "ENVIO": "", "NAME": "", "COMMENT": "", "RESTRICCIONES": "",
            "avisos": [], "alerta": "", "error": "", "aprobada": False, "segundos": 0, "normal": None,
            "para": ""}      # a quien mandarsela sola al terminar (viene del catalogador de la lista)


# ====================================================================== sesion de agencias
# Todo lo que toca el navegador (catalogar, comprobar sesion, abrir la ventana de login) lo hace el hilo del
# Worker: Playwright no admite que el navegador lo maneje mas de un hilo. Desde fuera solo se le encargan
# tareas con WORKER.encargar(...).
import queue


def credenciales_agencias():
    """Usuario y contraseña de cada agencia para entrar sola si caduca la sesion (login_auto)."""
    if not CFG.get("login_auto", True):
        return {}
    return {a: (str(CFG.get(f"{a}_usuario") or "").strip(), str(CFG.get(f"{a}_clave") or ""))
            for a in ("reuters", "ap", "ebu") if CFG.get(f"{a}_usuario") and CFG.get(f"{a}_clave")}


ENVIOS_PRUEBA = 2               # envios ya hechos de cada agencia con los que se prueba que la sesion sirve de verdad
ENVIOS_PRUEBA_DIAS = 20         # solo recientes: los viejos pueden haber desaparecido de la agencia


def envios_de_prueba(agencia, cuantos=ENVIOS_PRUEBA, ahora=None):
    """Los ultimos envios de esa agencia ya hechos leyendo la web (no el CSV): [(numero, fecha), ...]. Con la
    fecha real, Reuters no se confunde con otro envio del mismo numero."""
    ahora = ahora or datetime.now()
    candidatos = []
    with ESTADO.lock:
        for l in ESTADO.lotes:
            for f in l.get("fichas", []):
                numero = str(f.get("numero") or "")
                if (f.get("estado") != "hecha" or not numero or f.get("texto_csv") or f.get("copiada")
                        or agencia_de(numero) != agencia):
                    continue
                cuando = None
                for texto, formato in ((f.get("creado"), "%d/%m/%Y %H:%M"), (l.get("creado"), "%d/%m/%Y %H:%M"),
                                       (f.get("fecha"), "%d/%m/%Y")):
                    try:
                        cuando = datetime.strptime(str(texto or "").strip()[:16], formato)
                        break
                    except ValueError:
                        continue
                if cuando and ahora - cuando <= timedelta(days=ENVIOS_PRUEBA_DIAS):
                    candidatos.append((cuando, numero, f.get("fecha") or ""))
    elegidos, vistos = [], set()
    for _, numero, fecha in sorted(candidatos, reverse=True):
        if numero not in vistos:
            vistos.add(numero)
            elegidos.append((numero, fecha))
    return elegidos[:cuantos]


def _motivo(e):
    return f"{type(e).__name__}: {str(e).splitlines()[0][:120]}" if str(e) else type(e).__name__


def _probar_envios(ex, envios):
    """Intenta abrir los envios de prueba. None si alguno se abre con texto; si no, por que han fallado.
    NeedsLogin y AntiBot salen tal cual (el extractor ya ha intentado entrar solo)."""
    fallos = []
    for numero, fecha in envios:
        try:
            ficha = ex.fetch(numero, fecha or None)
        except (NeedsLogin, AntiBot):
            raise
        except Exception as e:
            fallos.append(f"{numero}: {_motivo(e)}")
            continue
        if (ficha or {}).get("texto"):
            return None
        fallos.append(f"{numero}: se abre sin texto")
    return "; ".join(fallos)


def _entrar_otra_vez(ex, agencia, url):
    """La portada parecia buena pero los envios no se abren: se va a la pagina de entrada y se inicia sesion
    con el usuario y la contraseña guardados. True si ha entrado."""
    try:
        ex._page.goto(reuters_login() if agencia == "Reuters" else url, wait_until="domcontentloaded")
        ex._page.wait_for_timeout(2500)
    except Exception:
        pass
    return ex._login_auto(agencia)


def comprobar_sesion():
    """Abre el navegador y comprueba que la sesion de las agencias (Reuters, AP y EBU) sirve DE VERDAD: entra en
    la portada y abre uno de los ultimos envios ya hechos de esa agencia. Si el envio no se abre, la sesion se da
    por caducada: inicia sesion sola (usuario y contraseña del panel) y lo vuelve a probar. Sin envios recientes
    de esa agencia, solo la portada. Devuelve None si todo bien, o el texto del problema. Cierra el navegador al
    terminar. SOLO desde el hilo del Worker."""
    ex = Extractor(headless=CFG["headless"], oculto=CFG.get("navegador_oculto", True), canal=CFG.get("navegador", "auto"), ruta=CFG.get("navegador_ruta"),
                   miniaturas=0, espera_login=0, solo_texto=CFG.get("agencias_solo_texto", True),
                   reuters_xml=CFG.get("reuters_xml", True), ap_datos=CFG.get("ap_datos", True),
                   credenciales=credenciales_agencias())
    try:
        ex.open()
        VISOR.conectar(ex._ctx, "comprobando la sesión")
        agencias = [("Reuters", BASE), ("AP", AP_BASE)]
        if CFG.get("ebu", True):
            agencias.append(("EBU", EBU_BASE))
        for agencia, url in agencias:
            ex._page.goto(url, wait_until="domcontentloaded")
            ex._page.wait_for_timeout(2500)
            ex._comprobar_acceso(agencia, url)
            envios = envios_de_prueba(agencia)
            if not envios:
                log(f"Sesion de {agencia}: sin envios recientes con los que probar, solo se ha mirado la portada.")
                continue
            fallo = _probar_envios(ex, envios)
            if fallo is None:
                continue
            log(f"Sesion de {agencia}: la portada abre pero los envios de prueba no ({fallo}); inicio sesion otra vez.")
            if not _entrar_otra_vez(ex, agencia, url):
                return (f"Sesion de {agencia} caducada: no se abre ningun envio ({fallo}) y el inicio de sesion "
                        "automatico no ha podido: " + (ex.login_fallido or "no hay usuario y contraseña guardados en el panel"))
            fallo = _probar_envios(ex, envios)
            if fallo is None:
                log(f"Sesion de {agencia}: renovada, ya se abren los envios.")
            else:
                # ha entrado bien y aun asi no se abren: sera de esos envios (retirados...), no de la sesion
                log(f"Sesion de {agencia}: iniciada, pero los envios de prueba siguen sin abrirse ({fallo}); "
                    "se da la sesion por buena.")
        return None
    except (NeedsLogin, AntiBot) as e:
        return str(e)
    except Exception as e:
        return f"No se pudo comprobar ({type(e).__name__}: {str(e).splitlines()[0][:120]})"
    finally:
        VISOR.desconectar()
        try:
            ex.close()
        except Exception:
            pass


def ventana_login(terminar, limite_minutos=10):
    """Abre Chrome con las agencias para iniciar sesion a mano y espera a que se cierre la ventana, a que
    terminar() devuelva True (boton del panel) o a que se agote el tope de tiempo. SOLO desde el hilo del Worker.

    IMPORTANTE: mientras esta ventana este abierta, el Worker esta parado aqui y la cola NO avanza. Por eso
    hay un tope: si nadie la cierra (o si el navegador se mata desde fuera y no nos enteramos), se sale sola."""
    oculto = bool(CFG.get("navegador_oculto", True)) and not CFG.get("headless")
    log("Login de agencias: abriendo Reuters, AP y EBU. " + ("Inicia sesion en la pestaña Navegador de la pagina y pulsa Ya he iniciado sesion."
        if oculto else "Inicia sesion en las pestañas y cierra la ventana (o pulsa el boton del panel)."))
    pendientes = ESTADO.resumen().get("pendientes", 0)
    if pendientes:
        log(f"Login de agencias: OJO, hay {pendientes} envio(s) en cola parados hasta que termine el login.")
    pw = ctx = None
    try:
        pw = sync_playwright().start()
        ctx, _ = abrir_contexto(pw, headless=False, canal=CFG.get("navegador", "auto"), ruta=CFG.get("navegador_ruta"),
                                oculto=oculto)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        VISOR.conectar(ctx, "inicio de sesión")
        # una agencia que no carga (caida, red lenta) no tumba el login de las demas: su pestaña se queda
        # abierta con el error y se puede recargar a mano
        # Reuters, directamente a su pagina de entrada (la portada no siempre la ofrece); AP lleva sola a la suya
        for i, url in enumerate([reuters_login(), AP_BASE] + ([EBU_BASE] if CFG.get("ebu", True) else [])):
            try:
                (page if i == 0 else ctx.new_page()).goto(url, timeout=45000)
            except Exception as e:
                log(f"Login de agencias: {url} no ha cargado ({str(e).splitlines()[0][:120]}); recargala en su pestaña")
        VISOR.conectar(ctx, "inicio de sesión")       # con las tres pestañas ya abiertas, se enseña la primera
        t0 = time.time()
        while not terminar():
            fin = time.time() + 1
            while time.time() < fin and not terminar():
                VISOR.bombear(100)                    # clics y teclas de la pestaña Navegador, e imagenes
            if not VISOR.activo:
                time.sleep(1)
            if limite_minutos and (time.time() - t0) > limite_minutos * 60:
                log(f"Login de agencias: {limite_minutos:g} minuto(s) sin terminar; cierro la ventana y sigo con la cola.")
                break
            try:
                paginas = ctx.pages
                if not paginas or all(p.is_closed() for p in paginas):   # ventana cerrada (o navegador muerto)
                    break
            except Exception:
                break
    except Exception as e:
        log(f"Login de agencias: fallo al abrir el navegador ({type(e).__name__}: {str(e).splitlines()[0][:160]})")
    finally:
        VISOR.desconectar()
        for cerrar in ((ctx.close if ctx else None), (pw.stop if pw else None)):
            try:
                if cerrar:
                    cerrar()
            except Exception:
                pass
        log("Login de agencias: ventana cerrada, sesion guardada en perfil_chromium.")


# ====================================================================== worker
_CERROJO_CSV = threading.Lock()
# fallos pasajeros: el navegador se cerro o se colgo, la pagina tardo, Claude no contesto a tiempo o
# devolvio algo a medias. La ficha vuelve a la cola dentro del mismo lote (reintentos_auto veces) en vez de
# quedarse en error para "Volver a intentarlo" despues
RECUPERABLE_RE = re.compile(
    r"TargetClosed|has been closed|browser has disconnected|Connection closed|Execution context was destroyed|"
    r"Navigation failed|net::ERR_|Timeout|timed out|no respondio en|No se han encontrado las lineas|"
    r"corto la respuesta|Frame was detached|Target crashed|Page crashed", re.I)
ESPERA_AGENCIA = 10 * 60      # sesion de agencia caducada: cada cuanto se vuelve a probar sola
# sin red (router apagado, sin DNS): no es la sesion de la agencia, y no se avisa por correo de sesion caducada
SIN_RED_RE = re.compile(r"net::ERR_(NAME_NOT_RESOLVED|INTERNET_DISCONNECTED|NETWORK_CHANGED|ADDRESS_UNREACHABLE|"
                        r"CONNECTION_TIMED_OUT|PROXY_CONNECTION_FAILED|NETWORK_ACCESS_DENIED|NAME_RESOLUTION_FAILED)")


class Worker(threading.Thread):
    """El hilo del navegador: atiende los encargos (comprobar, login), saca de las agencias la siguiente ficha
    (repartiendo el turno entre lotes) y la pasa a uno de los hilos de redaccion, que trabajan a la vez."""

    def __init__(self):
        super().__init__(daemon=True)
        self.ex = None
        self.parar = False
        self.encargos = queue.Queue()       # tareas de navegador pedidas desde fuera: comprobar, login, cerrar
        self.login_activo = False
        self.login_terminar = False
        self.pausa_hasta = 0             # el modelo no atiende (limite de uso, caida): no se cogen lotes hasta entonces
        self.pausa_motivo = ""
        self.fallos_seguidos = 0         # redacciones fallidas una tras otra sin motivo reconocido
        self.aviso_sesion_mandado = False   # ya se ha avisado por correo de que Claude Code no tiene sesion
        # varias fichas a la vez: el navegador es uno (este hilo), pero mientras una ficha se redacta ya se
        # extrae la siguiente, y hasta "colas" fichas se redactan a la vez en sus propios hilos. Se fija en
        # run(): el Worker se crea al importar, antes de leer config.json, y aqui CFG aun esta vacio
        self.colas = 1
        self.huecos = None
        self.redaccion = queue.Queue()
        self.pausa_agencia_hasta = 0     # sesion de agencia caducada: se reintenta sola cada ESPERA_AGENCIA
        self.ultima_comprobacion = time.time()   # la sesion se comprueba al arrancar y cada comprobar_sesion_horas
        self.aviso_agencia_mandado = False

    # ---------------- encargos desde otros hilos
    def encargar(self, tipo, esperar=0):
        """Pide al Worker una tarea de navegador. Con esperar>0 bloquea hasta tener resultado (o hasta el tope)."""
        listo = threading.Event()
        caja = {"resultado": None}
        self.encargos.put((tipo, listo, caja))
        if esperar:
            listo.wait(esperar)
        return caja["resultado"] if listo.is_set() else "ocupado"

    def _atender_encargo(self, tipo, listo, caja):
        try:
            if tipo == "cerrar":
                self.cerrar_navegador()
                ESTADO.sesion_agencia = "sin abrir"
                caja["resultado"] = None
            elif tipo in ("comprobar", "comprobar_arranque"):
                self.cerrar_navegador()
                ESTADO.sesion_agencia = "comprobando"
                problema = comprobar_sesion()       # si caduco y hay usuario y contraseña, entra sola (acceso.py)
                self.ultima_comprobacion = time.time()
                caja["resultado"] = problema
                if problema and SIN_RED_RE.search(problema):
                    self.sin_internet(problema)        # router apagado o sin DNS: ni es la sesion ni se avisa
                elif problema:
                    log(f"Sesion de agencias: {problema}")
                    if tipo == "comprobar_arranque" and CFG.get("login_al_arrancar", True) and not credenciales_agencias():
                        ESTADO.sesion_agencia = "caducada"
                        self.encargos.put(("login", threading.Event(), {"resultado": None}))
                    else:
                        self.sesion_caducada(problema)     # la cola espera, se reintenta sola y te llega un correo
                else:
                    ESTADO.sesion_agencia = "comprobada"
                    log("Sesion de agencias: correcta en Reuters, AP" + (" y EBU." if CFG.get("ebu", True) else "."))
                    if self.pausa_agencia_hasta:
                        self.pausa_agencia_hasta = 0
                        log("Sesion de agencias: vuelve a funcionar, la cola sigue.")
                    if self.aviso_agencia_mandado:
                        self.aviso_agencia_mandado = False
            elif tipo == "login":
                self.cerrar_navegador()
                self.login_activo, self.login_terminar = True, False
                ESTADO.sesion_agencia = "login en curso"
                try:
                    ventana_login(lambda: self.login_terminar,
                                  float(CFG.get("login_espera_minutos", 10) or 0))
                finally:
                    self.login_activo = False
                    ESTADO.sesion_agencia = "sin abrir"
                    if self.pausa_agencia_hasta:
                        self.pausa_agencia_hasta = 0
                        log("Sesion de agencias: login hecho, la cola sigue.")
                caja["resultado"] = None
        except Exception as e:
            caja["resultado"] = f"{type(e).__name__}: {str(e).splitlines()[0][:160]}"
            log(f"Encargo {tipo}: {caja['resultado']}")
        finally:
            listo.set()

    # ---------------- navegador (solo para numeros de envio o fotogramas)
    def abrir_navegador(self):
        if self.ex is not None:
            return self.ex
        # fotogramas: los que se mandan al modelo (miniaturas) o, si son mas, los que se sacan solo para
        # reconocer la escena y, al aprobar la ficha, aprender de ella (escenas_fotogramas)
        para_escenas = int(CFG.get("escenas_fotogramas", 0) or 0) if CFG.get("escenas", True) else 0
        fotogramas = max(int(CFG.get("miniaturas", 0) or 0), para_escenas)
        if fotogramas and CFG.get("escenas", True):
            try:
                import escenas as _escenas
                if _escenas.hay_modelo():
                    _escenas.precargar()
            except ImportError as e:              # falta numpy/onnxruntime: se sigue sin clasificador
                log(f"Clasificador de escenas no disponible ({e.name}): pip install numpy onnxruntime pillow")
        self.ex = Extractor(headless=CFG["headless"], oculto=CFG.get("navegador_oculto", True), canal=CFG.get("navegador", "auto"),
                            ruta=CFG.get("navegador_ruta"), miniaturas=fotogramas, espera_login=0,
                            solo_texto=CFG.get("agencias_solo_texto", True), reuters_xml=CFG.get("reuters_xml", True),
                            ap_datos=CFG.get("ap_datos", True), credenciales=credenciales_agencias())
        self.ex.open()
        VISOR.conectar(self.ex._ctx, "trabajo")
        ESTADO.sesion_agencia = "abierta"
        return self.ex

    def cerrar_navegador(self):
        if self.ex is not None:
            VISOR.desconectar()
            try:
                self.ex.close()
            except Exception:
                pass
            self.ex = None

    def sesion_caducada(self, motivo):
        """La agencia pide iniciar sesion (o salta el antibot): la cola se para, se reintenta sola cada
        ESPERA_AGENCIA y, la primera vez, te llega un correo para que inicies sesion desde la pagina."""
        ESTADO.sesion_agencia = "caducada"
        self.pausa_agencia_hasta = time.time() + ESPERA_AGENCIA
        log(f"Sesion de agencia caducada o antibot: {motivo}. La cola espera y se vuelve a probar a las "
            f"{datetime.fromtimestamp(self.pausa_agencia_hasta):%H:%M}.")
        self.cerrar_navegador()
        self.avisar_agencia(str(motivo))

    def sin_internet(self, motivo):
        """La comprobacion no ha llegado a las agencias porque no hay red: la cola espera y se vuelve a probar
        como con la sesion caducada, pero sin correo (no hay nada que hacer en la agencia, y sin red tampoco
        saldria)."""
        ESTADO.sesion_agencia = "sin internet"
        self.pausa_agencia_hasta = time.time() + ESPERA_AGENCIA
        log(f"Sin conexion a internet: no se puede entrar en las agencias ({str(motivo)[:160]}). La cola espera y "
            f"se vuelve a probar a las {datetime.fromtimestamp(self.pausa_agencia_hasta):%H:%M}.")
        self.cerrar_navegador()

    def _a_la_cola(self, ficha):
        with ESTADO.lock:
            ficha["estado"], ficha["error"] = "pendiente", ""
            ESTADO.guardar()

    def avisar_agencia(self, motivo):
        """Un correo a tu direccion (correo_copia) la primera vez que caduca la sesion de una agencia."""
        if self.aviso_agencia_mandado or not (CFG.get("correo_copia") and CFG.get("correo_usuario") and CFG.get("correo_clave")):
            return
        self.aviso_agencia_mandado = True
        pendientes = ESTADO.resumen().get("pendientes", 0)
        texto = ("Oye: la sesion de las agencias ha caducado y Catalogator no puede entrar.\n\n"
                 f"Motivo: {motivo[:300]}\n"
                 f"Envios esperando: {pendientes}\n\n"
                 f"No se pierde nada: la cola esta en pausa y se vuelve a probar sola cada {ESPERA_AGENCIA // 60} minutos.\n\n"
                 "Para que siga ya:\n"
                 "1. Abre la pagina de Catalogator (tambien desde el movil o el trabajo).\n"
                 "2. Admin → Iniciar sesion. En la pestaña Navegador veras Reuters, AP y EBU: entra en la que lo pida.\n"
                 "3. Pulsa «Ya he iniciado sesion». La cola sigue sola.\n"
                 + ("" if credenciales_agencias() else
                    "\nSi guardas el usuario y la contraseña de cada agencia en Admin → Ajustes → Agencias, la "
                    "proxima vez entrara sola y solo te escribira si no lo consigue.\n"))
        try:
            enviar(CFG, CFG["correo_copia"], "Catalogator: sesion de agencias caducada", texto)
            log(f"Aviso de sesion de agencias caducada mandado a {CFG['correo_copia']}")
        except Exception as ex:
            log(f"No se ha podido mandar el aviso de sesion de agencias ({type(ex).__name__})")

    # ---------------- bucle
    def run(self):
        self.colas = max(1, min(4, int(CFG.get("colas") or 1)))
        self.huecos = threading.Semaphore(self.colas)
        log(f"Worker en marcha ({self.colas} ficha(s) a la vez).")
        for n in range(1, self.colas + 1):
            threading.Thread(target=self._bucle_redaccion, name=f"redaccion-{n}", daemon=True).start()
        threading.Thread(target=self._bucle_copias, name="copias", daemon=True).start()
        while not self.parar:
            try:
                self._vuelta()
            except Exception:
                # ultima red: si algo se escapa de la vuelta (incluido el propio manejo de errores),
                # se anota y se sigue; un worker muerto con el servidor vivo es lo peor que puede pasar
                log("Fallo inesperado del worker, se sigue:\n" + traceback.format_exc()[-1500:])
                time.sleep(5)

    def _vuelta(self):
        if VISOR.activo:
            VISOR.bombear(250)                       # el navegador de trabajo abierto y parado: se puede tocar
        if self._encargo(espera=0):              # primero los encargos de navegador, sin esperar si no hay
            return
        if self.pausa_hasta and time.time() < self.pausa_hasta:
            self._encargo(espera=2)                  # el modelo no atiende: se espera sin tocar la cola
            return
        if self.pausa_hasta:
            self.pausa_hasta, self.pausa_motivo = 0, ""
            ESTADO.modelo_parado = ""
            log("Se vuelve a intentar con el modelo.")
        if self.pausa_agencia_hasta and time.time() < self.pausa_agencia_hasta:
            self._encargo(espera=2)                  # sesion caducada: se espera (un login la levanta antes)
            return
        if self.pausa_agencia_hasta:
            self.pausa_agencia_hasta = 0
            ESTADO.sesion_agencia = "sin abrir"      # se abre el navegador de nuevo y se prueba
            log("Sesion de agencias: se vuelve a probar.")
        # un hueco libre: si ya hay "colas" fichas en marcha, se espera a que acabe alguna
        if not self.huecos.acquire(timeout=0.01 if VISOR.activo else 0.5):
            return
        elegido = ESTADO.siguiente_ficha()
        if elegido is None:
            self.huecos.release()
            lote = ESTADO.lote_sin_nada_que_hacer()
            if lote is not None:
                self._comprobar_fin(lote)
            elif self._toca_comprobar():
                log("Sesion de agencias: comprobacion periodica.")
                self._atender_encargo("comprobar", threading.Event(), {"resultado": None})
            else:
                self._encargo(espera=2)              # nada que hacer: se espera a un encargo o a la cola
            return
        lote, ficha, primero = elegido
        if primero:
            log(f"Lote {lote['id']} ({lote['tipo']}): {len(lote['fichas'])} ficha(s)")
        entregada = False
        try:
            entregada = self._extraer(lote, ficha)   # si la pasa a redaccion, el hueco lo libera ese hilo
        except Exception as e:
            log("Fallo al extraer:\n" + traceback.format_exc()[-1500:])
            self.marcar_error(ficha, f"Fallo inesperado: {type(e).__name__}: {str(e).splitlines()[0][:160]}")
        finally:
            if not entregada:
                ESTADO.terminar(ficha["id"])
                self.huecos.release()
                self._comprobar_fin(lote)

    def _bucle_copias(self):
        """Lo ya hecho sale al instante: cada segundo mira las fichas pendientes y, si ese envio ya esta hecho
        (en la cola o en el archivo), lo copia sin esperar turno, ni navegador, ni modelo. Asi un encargo de
        cosas ya catalogadas se contesta en segundos aunque los redactores esten ocupados."""
        vistas = set()
        while not self.parar:
            try:
                for lote, ficha in self._copiables(vistas):
                    if not self.volcar_hecha(lote, ficha):
                        with ESTADO.lock:          # (no deberia pasar) vuelve a la cola normal
                            ficha["estado"] = "pendiente"
                    self._comprobar_fin(lote)
            except Exception:
                log("Fallo al copiar fichas ya hechas:\n" + traceback.format_exc()[-1200:])
            time.sleep(1)

    def _copiables(self, vistas):
        """Fichas pendientes con copia, ya marcadas "en curso" (y su lote) para que nadie mas las coja."""
        salida = []
        with ESTADO.lock:
            for lote in ESTADO.lotes:
                if lote["estado"] not in ("pendiente", "en curso") or lote.get("rehacer"):
                    continue
                for f in lote["fichas"]:
                    if f["estado"] != "pendiente" or f["id"] in vistas:
                        continue
                    vistas.add(f["id"])
                    origen, hecha = ESTADO.ya_hecha(f["numero"], f.get("fecha") or "", salvo_lote=lote["id"],
                                                    creado=f.get("creado") or "")
                    if hecha:
                        lote["estado"] = "en curso"
                        f["estado"] = "en curso"
                        salida.append((lote, f))
        return salida

    def _toca_comprobar(self):
        """Con la cola quieta, cada comprobar_sesion_horas (2) se mira si la sesion de las agencias sigue viva,
        para enterarse (y entrar sola) antes de que llegue un encargo y se quede esperando."""
        horas = float(CFG.get("comprobar_sesion_horas", 2) or 0)
        return bool(horas) and not ESTADO.en_marcha and not self.login_activo \
            and time.time() - self.ultima_comprobacion >= horas * 3600

    def _encargo(self, espera):
        """Atiende un encargo de navegador si lo hay, esperando hasta 'espera' segundos. True si atendio uno."""
        try:
            # con el navegador a la vista, la espera la hace bombear (que atiende los clics al momento)
            encargo = self.encargos.get(timeout=0.01 if VISOR.activo else espera) if espera else self.encargos.get_nowait()
        except queue.Empty:
            return False
        self._atender_encargo(*encargo)
        return True

    def _bucle_redaccion(self):
        """Uno de los hilos que redactan: coge una ficha ya extraida, la redacta y deja libre su hueco."""
        while True:
            lote, ficha, datos, t0 = self.redaccion.get()
            try:
                if self.pausa_hasta and time.time() < self.pausa_hasta:
                    with ESTADO.lock:                # el modelo esta en pausa: vuelve a la cola sin gastar llamada
                        ficha["estado"], ficha["error"] = "pendiente", ""
                        ESTADO.guardar()
                else:
                    self.redactar_y_guardar(lote, ficha, datos, t0)
            except Exception as e:
                log("Fallo inesperado al redactar:\n" + traceback.format_exc()[-1500:])
                self.marcar_error(ficha, f"Fallo inesperado: {type(e).__name__}: {str(e).splitlines()[0][:160]}")
            finally:
                ESTADO.terminar(ficha["id"])
                self.huecos.release()
                try:
                    self._comprobar_fin(lote)
                except Exception:
                    log("Fallo al cerrar el lote:\n" + traceback.format_exc()[-1500:])

    def _comprobar_fin(self, lote):
        """Cuando a un lote ya no le queda nada en marcha: si quedan fichas y el modelo esta en pausa, vuelve a
        pendiente tal cual (lo hecho, hecho) y se retoma despues sin mandar correos; si no queda nada, se cierra
        y se mandan sus correos. Solo un hilo lo cierra."""
        with ESTADO.lock:
            if lote["estado"] != "en curso" or any(f["estado"] == "en curso" for f in lote["fichas"]):
                return
            if any(f["estado"] == "pendiente" for f in lote["fichas"]):
                if self.pausa_hasta or self.pausa_agencia_hasta:
                    lote["estado"] = "pendiente"
                    ESTADO.guardar()
                return
            lote["estado"] = "hecho"
            ESTADO.guardar()
        self._terminar_lote(lote)

    def _terminar_lote(self, lote):
        if lote.get("parado"):
            # parado a mano desde la pagina: ni respuesta al buzon ni reparto automatico,
            # que lo que haya salido se manda cuando se quiera con "Volver a repartir"
            log(f"Lote {lote['id']} parado a mano: {sum(1 for f in lote['fichas'] if f['estado'] == 'hecha')} ficha(s) hechas.")
            return
        log(f"Lote {lote['id']} terminado.")
        # Los correos de despues del lote: un fallo aqui no es un fallo del lote (las fichas estan hechas)
        try:
            if lote.get("responder_a"):
                responder_peticion(lote)
            if any(f.get("para") for f in lote["fichas"]):
                enviar_por_catalogador(lote)
            if (lote.get("reparto") or "").strip():
                if any(e.get("origen") == "reparto" and e.get("ok") for e in lote.get("envios") or []):
                    # ya se repartio una vez (esto es un reintento): no se manda todo otra vez;
                    # lo nuevo se manda a mano con "Volver a repartir" o "Enviar seleccion"
                    log("  reparto ya hecho antes: no se repite (usa Volver a repartir si hace falta)")
                else:
                    enviar_correos(lote)
        except Exception:
            log("Fallo al mandar los correos del lote:\n" + traceback.format_exc()[-1200:])

    def volcar_hecha(self, lote, ficha):
        """Si ese envio ya se catalogo en otro lote, se copia la ficha tal cual en vez de volver a
        entrar en la agencia y gastar una llamada al modelo. Devuelve True si se ha copiado."""
        origen, hecha = ESTADO.ya_hecha(ficha["numero"], ficha.get("fecha") or "", salvo_lote=lote["id"],
                                        creado=ficha.get("creado") or "")
        if not hecha or (ficha.get("con_localizadores") and hecha.get("localizadores_v") != LOCALIZADORES_VERSION):
            return False                         # la de antes no tiene estos localizadores (o son de antes): se rehace
        with ESTADO.lock:
            for c in CAMPOS:
                ficha[c] = hecha.get(c, "")
            if hecha.get("localizadores_v") == LOCALIZADORES_VERSION:
                ficha["localizadores"] = list(hecha.get("localizadores") or [])
                ficha["localizadores_v"] = LOCALIZADORES_VERSION
            ficha["normal"] = hecha.get("normal")
            ficha["normal_provisional"] = list(hecha.get("normal_provisional") or [])
            ficha["avisos"] = list(hecha.get("avisos") or [])
            ficha["headline"] = hecha.get("headline", "")
            ficha["fecha"] = hecha.get("fecha", "") or ficha.get("fecha", "")
            ficha["aprobada"] = bool(hecha.get("aprobada"))
            ficha["alerta"] = hecha.get("alerta", "")
            ficha["script_paginas"] = hecha.get("script_paginas")
            ficha["fotogramas"] = hecha.get("fotogramas") or []
            ficha["borrador"] = hecha.get("borrador")
            ficha["estado"] = "hecha"
            ficha["segundos"] = 0
            ficha["copiada"] = origen.get("creado", "")          # de cuando es la que se copia
            ESTADO.guardar()
        log(f"  {ficha['etiqueta']}: ya estaba hecha ({origen.get('creado', '')}), se vuelca sin volver a redactar")
        return True

    def redactar_y_guardar(self, lote, ficha, datos, t0):
        t_redaccion = time.time()
        try:
            campos, avisos, _ = redactar(datos, model=CFG["claude_model"], extra_args=CFG["claude_extra_args"],
                                         timeout=CFG["claude_timeout"], acortar=CFG.get("acortar_comment", True))
        except ModeloNoDisponible as e:
            self.pausar_modelo(ficha, e)
            return None, None
        except RedactorError as e:
            self.fallos_seguidos += 1
            if self.fallos_seguidos >= FALLOS_SEGUIDOS_PAUSA:
                # tres seguidas sin motivo reconocido: algo pasa con el modelo, no con las fichas
                self.pausar_modelo(ficha, ModeloNoDisponible(
                    f"{self.fallos_seguidos} redacciones seguidas han fallado ({str(e).splitlines()[0][:160]})", 5 * 60))
                self.fallos_seguidos = 0
                return None, None
            motivo = "Redaccion: " + str(e).splitlines()[0][:300]
            if not self._reintentar(ficha, motivo):
                self.marcar_error(ficha, motivo)
            return None, None
        except Exception as e:
            self.marcar_error(ficha, f"{type(e).__name__}: {str(e).splitlines()[0][:300]}")
            return None, None
        self.fallos_seguidos = 0
        self.aviso_sesion_mandado = False
        avisos = list(avisos) + list(datos.get("avisos", []))
        locs = None
        if ficha.get("con_localizadores"):
            # para el panel (pestaña Localizadores) y los correos a Adrian (correo.cuerpo_fichas); ni MediaCentral ni fichas.csv
            try:
                locs, avisos_locs = sacar_localizadores(datos, timeout=CFG["claude_timeout"])
                avisos += avisos_locs                    # p. ej. los planos que el modelo no ha devuelto
            except Exception as e:
                log(f"  {ficha['etiqueta']}: localizadores sin sacar ({type(e).__name__}: {str(e).splitlines()[0][:120]})")
                avisos.append("No se han podido sacar los localizadores (el servicio de redacción no ha contestado o ha "
                              "dado un error). La ficha está bien; vuelve a subir la lista para intentarlo otra vez.")
                locs = None
        with ESTADO.lock:
            if locs is not None:
                ficha["localizadores"] = locs
                ficha["localizadores_v"] = LOCALIZADORES_VERSION
            elif ficha.get("con_localizadores"):
                ficha["localizadores_fallo"] = True                # el panel dice que mire el aviso
            for c in CAMPOS:
                ficha[c] = campos.get(c, "")
            if campos.get("NORMAL"):
                ficha["normal"] = campos["NORMAL"]        # viene de la misma llamada al modelo
                ficha["normal_provisional"] = campos.get("NORMAL_PROVISIONAL") or []
            ficha["avisos"] = avisos
            ficha["fotogramas"] = huella_fotogramas(datos.get("miniaturas"))   # para entrenar al aprobarla
            ficha["borrador"] = {c: campos.get(c, "") for c in CAMPOS}         # lo del modelo, para aprender al aprobarla
            ficha["estado"] = "hecha"
            ficha["segundos"] = round(time.time() - t0)
            ficha["t_redaccion"] = round(time.time() - t_redaccion)
            ESTADO.guardar()
        consumo.contar_item()
        try:
            with _CERROJO_CSV:                   # varias fichas a la vez: una linea cada una, sin mezclarse
                guardar_csv(campos, avisos)
        except OSError as e:                     # fichas.csv abierto en Excel, disco lleno...: la ficha ya esta
            log(f"  {ficha['etiqueta']}: no se ha podido anotar en fichas.csv ({type(e).__name__}); la ficha esta en la pagina")
        en_marcha = len(ESTADO.en_marcha)
        log(f"  {ficha['etiqueta']}: hecha en {ficha['segundos']} s (agencia {ficha.get('t_agencia', 0)} s, "
            f"redaccion {ficha['t_redaccion']} s" + (", con segunda pasada para acortar el COMMENT"
                                                      if getattr(_redactor.HILO, "acortado", False) else "")
            + (f"; {en_marcha} a la vez" if en_marcha > 1 else "") + ")")
        if not ficha.get("normal"):           # no vino en la generacion: segunda pasada
            t1 = time.time()
            if self.normalizar_ficha(ficha):
                log(f"  {ficha['etiqueta']}: version normal en {time.time() - t1:.0f} s")
        return campos, avisos

    def normalizar_ficha(self, ficha):
        """Version en escritura normal de NAME, COMMENT y RESTRICCIONES (segunda llamada al modelo). Si la ficha ya
        tiene una con campos provisionales, solo se cambian esos: lo que ha escrito el catalogador no se toca. True si
        no queda nada por pasar."""
        origen = {c: ficha.get(c, "") for c in CAMPOS_NORMAL}
        try:
            normal, avisos = presentar_normal(origen)
        except RedactorError as e:
            log(f"  {ficha['etiqueta']}: no se pudo normalizar ({str(e).splitlines()[0][:120]})")
            return False
        with ESTADO.lock:
            pedidos = list(ficha.get("normal_provisional") or []) if ficha.get("normal") else list(CAMPOS_NORMAL)
            # si mientras contestaba se ha corregido la ficha otra vez, esa respuesta ya no vale para lo corregido
            buenos = [c for c in pedidos if ficha.get(c, "") == origen[c]]
            ficha["normal"] = dict(ficha.get("normal") or {}, **{c: normal[c] for c in buenos})
            ficha["normal_provisional"] = [c for c in pedidos if c not in buenos]
            if avisos and buenos:
                ficha["avisos"] = list(ficha.get("avisos", [])) + avisos
            ESTADO.guardar()
            return not ficha["normal_provisional"]

    def asegurar_normal(self, fichas):
        """Antes de mandar: la version normal de las fichas que no la tienen (o la tienen provisional). Con el modelo; si
        no responde, sin el (las palabras en minuscula, siglas y comienzos de frase bien; los nombres propios
        tambien en minuscula), y queda como provisional."""
        for f in fichas:
            if not falta_normal(f) or self.normalizar_ficha(f):
                continue
            if not f.get("normal"):
                normal, _ = version_normal(f, {})
                with ESTADO.lock:
                    f["normal"], f["normal_provisional"] = normal, list(CAMPOS_NORMAL)
                    ESTADO.guardar()
            log(f"  {f.get('etiqueta', '')}: version normal hecha sin el modelo (revisa nombres propios)")

    def _reintentar(self, ficha, motivo):
        """Si el fallo es pasajero y quedan reintentos, la ficha vuelve a la cola de su lote. True si vuelve."""
        maximo = int(CFG.get("reintentos_auto", 2) or 0)
        hechos = int(ficha.get("reintentos") or 0)
        if not RECUPERABLE_RE.search(motivo) or hechos >= maximo:
            return False
        with ESTADO.lock:
            ficha["reintentos"] = hechos + 1
            ficha["estado"], ficha["error"] = "pendiente", ""
            ESTADO.guardar()
        log(f"  {ficha['etiqueta']}: fallo pasajero ({motivo[:140]}); se reintenta ({hechos + 1} de {maximo})")
        return True

    def marcar_error(self, ficha, mensaje):
        with ESTADO.lock:
            ficha["estado"] = "error"
            ficha["error"] = mensaje
            ESTADO.guardar()
        log(f"  {ficha['etiqueta']}: ERROR {mensaje}")

    # ---------------- avisos y pausas del modelo
    def avisar_sin_sesion(self, motivo):
        """Un correo a tu direccion (correo_copia) la primera vez que Claude Code pierde la sesion: trabajando
        en remoto, si no, nadie se entera hasta que faltan las fichas."""
        if self.aviso_sesion_mandado or not (CFG.get("correo_copia") and CFG.get("correo_usuario") and CFG.get("correo_clave")):
            return
        self.aviso_sesion_mandado = True
        texto = ("Catalogator no puede redactar: Claude Code ha perdido la sesion.\n\n"
                 f"Motivo: {motivo[:300]}\n\n"
                 "La cola esta en pausa y se vuelve a probar sola cada 10 minutos. Para arreglarlo:\n"
                 "1. En el equipo de Catalogator, en una ventana de comandos: claude setup-token\n"
                 "2. Entra con tu cuenta y copia el token que te da.\n"
                 "3. Pagina de Catalogator → Admin → Ajustes → Redaccion → Token de Claude Code: pegalo y Guardar.\n"
                 "Con eso la sesion dura un año. (O pon ahi mismo una clave de la API, para que redacte con ella mientras.)\n")
        try:
            enviar(CFG, CFG["correo_copia"], "Catalogator: Claude Code sin sesion", texto)
            log(f"Aviso de sesion caducada mandado a {CFG['correo_copia']}")
        except Exception as ex:
            log(f"No se ha podido mandar el aviso de sesion caducada ({type(ex).__name__})")

    def pausar_modelo(self, ficha, e):
        """El modelo no atiende (limite de uso, caida, sesion de Claude Code caducada): la ficha vuelve a
        pendiente y el worker deja la cola quieta hasta que pase la espera, o hasta que alguien lo arregle."""
        with ESTADO.lock:
            ficha["estado"], ficha["error"] = "pendiente", ""
            ESTADO.guardar()
        if e.espera is None:
            # sin sesion de Claude Code: se vuelve a probar sola cada 10 minutos (y al guardar un token en Ajustes)
            self.pausa_hasta = time.time() + 10 * 60
            if "no esta instalado" in str(e):
                cuando = "hasta que se instale Claude Code o se elija otro cerebro: se prueba sola cada 10 minutos"
            else:
                cuando = ("hasta que vuelva la sesion de Claude Code: se prueba sola cada 10 minutos. Para que no vuelva a "
                          "pasar, pon un token en Admin → Ajustes → Redaccion (claude setup-token)")
            self.avisar_sin_sesion(str(e))
        else:
            self.pausa_hasta = time.time() + e.espera
            cuando = f"hasta las {datetime.fromtimestamp(self.pausa_hasta):%H:%M}"
        self.pausa_motivo = str(e).splitlines()[0][:300]
        ESTADO.modelo_parado = f"{self.pausa_motivo} · en pausa {cuando}"
        log(f"MODELO NO DISPONIBLE: {self.pausa_motivo}\n  La cola se queda en pausa {cuando}.")

    def _extraer(self, lote, ficha):
        """Saca de la agencia una ficha (ya "en curso") y la pasa a un hilo de redaccion. Devuelve True si la
        ha pasado (el hueco lo libera ese hilo al acabar); False si ha terminado aqui (copiada o con error)."""
        if not lote.get("rehacer") and self.volcar_hecha(lote, ficha):
            return False
        if ficha.get("texto_csv"):
            # la lista de MediaCentral ya trae el texto de la agencia: ni navegador ni sesion
            ESTADO.empezar(ficha["id"], f"{lote['nombre']}: {ficha['etiqueta']}")
            return self._a_redaccion(lote, ficha, datos_de_csv(ficha), time.time(), "del CSV")
        if ESTADO.sesion_agencia == "caducada" or self.pausa_agencia_hasta:
            if not self.pausa_agencia_hasta:       # la comprobo caducada otro (al arrancar, Comprobar sesion)
                self.sesion_caducada("la comprobacion de la sesion dice que ha caducado")
            self._a_la_cola(ficha)                 # se hara en cuanto vuelva la sesion
            return False
        ESTADO.empezar(ficha["id"], f"{lote['nombre']}: {ficha['etiqueta']}")
        t0 = time.time()
        try:
            datos = self.abrir_navegador().fetch(ficha["numero"], ficha["fecha"] or None,
                                                 creado=ficha.get("creado") or None,
                                                 titulo=ficha.get("headline") or None)
        except (NeedsLogin, AntiBot) as e:
            self.sesion_caducada(e)
            self._a_la_cola(ficha)                 # no es un error de la ficha: se reintenta sola
            return False
        except NotFound as e:
            self.marcar_error(ficha, str(e))
            return False
        except ValueError as e:                # numero o fecha mal escritos: no es cosa del navegador
            self.marcar_error(ficha, str(e))
            return False
        except Exception as e:
            motivo = f"Extraccion: {type(e).__name__}: {str(e).splitlines()[0][:200]}"
            self.cerrar_navegador()                # se abre de nuevo, limpio, con la siguiente ficha
            if not self._reintentar(ficha, motivo):
                self.marcar_error(ficha, motivo)
            return False
        if self.aviso_agencia_mandado:
            self.aviso_agencia_mandado = False
            log("Sesion de agencias: vuelve a funcionar.")
        return self._a_redaccion(lote, ficha, datos, t0, "de la agencia")

    def _a_redaccion(self, lote, ficha, datos, t0, origen):
        """La ficha ya tiene su texto (de la agencia o del CSV): pasa a un hilo de redaccion."""
        if not lote.get("rehacer") and datos.get("fecha") and not ficha.get("fecha"):
            # sin fecha pedida, Reuters solo se copia de los ultimos dias (repite numeros); ahora la agencia ha
            # dicho la fecha real del envio: si con ese numero y esa fecha ya hay ficha, es el mismo y se copia
            ficha["fecha"] = datos["fecha"]
            if self.volcar_hecha(lote, ficha):
                return False
        if not lote.get("rehacer"):
            datos["aprobada_previa"] = ESTADO.aprobada_previa(ficha["numero"], datos.get("slug"), salvo_lote=lote["id"])
        with ESTADO.lock:
            ficha["slug"] = datos.get("slug", "") or ficha.get("slug", "")
            ficha["headline"] = datos.get("headline", "")
            ficha["fecha"] = datos.get("fecha") or ficha.get("fecha", "")   # la real: con ella se reconoce despues
            ficha["alerta"] = datos.get("alerta", "")
            ficha["script_paginas"] = datos.get("script_paginas")
            ficha["fase"] = "redaccion"          # el navegador queda libre para la siguiente
            ESTADO.guardar()
        # el navegador es uno: si leer la agencia tarda tanto como redactar, las fichas no se juntan
        log(f"  {ficha['etiqueta']}: leida {origen} en {time.time() - t0:.0f} s, pasa a redactarse")
        if datos.get("alerta"):
            log(f"  {ficha['etiqueta']}: {datos['alerta']}")
        ficha["t_agencia"] = round(time.time() - t0)     # lo que ha tardado la agencia (el resto es redaccion)
        self.redaccion.put((lote, ficha, datos, t0))
        return True


def datos_de_csv(ficha):
    """Lo que daria la agencia, sacado de la fila de la lista de MediaCentral: Name ("USA-MAMDANI LULA-PRESSER:
    MAMDANI PRAISES ...") da el slug y el titular; Cont. o Comments, el texto. La fecha es la pedida o la de
    entrada en MediaCentral."""
    from situaciones import detectar
    slug, _, headline = (ficha.get("headline") or "").partition(": ")
    if not headline:
        slug, headline = "", slug
    datos = {"agencia": agencia_de(ficha["numero"]).upper(), "numero": ficha["numero"],
             "fecha": ficha.get("fecha") or (ficha.get("creado") or "").split(" ")[0],
             "slug": slug.strip(), "headline": headline.strip(), "texto": ficha["texto_csv"],
             "miniaturas": [], "fuente_texto": "csv",
             "avisos": [f"Texto de la agencia sacado de la columna {ficha.get('texto_csv_col') or 'Comments'} "
                        "de la lista, sin abrir la web"]}
    try:
        detectar(datos)
    except Exception as e:
        datos["avisos"].append(f"No se pudieron detectar las situaciones ({type(e).__name__})")
    return datos


def enviar_correos(lote, reparto=None, formal=None):
    """Reparte y manda por correo las fichas hechas del lote. Guarda el resultado en lote['envios']."""
    texto = reparto if reparto is not None else lote.get("reparto", "")
    formal = lote.get("formal", False) if formal is None else formal
    sin_repartir = []
    try:
        envios, sin_repartir = enviar_lote(CFG, lote, texto, formal)
    except CorreoError as e:
        envios = [{"a": "", "etiqueta": "reparto", "fichas": [], "ok": False, "error": str(e)}]
    for e in envios:
        e["origen"] = "reparto"
    with ESTADO.lock:
        # se sustituyen solo los envios del reparto anterior: los de la lista (por catalogador) y la
        # respuesta al buzon se conservan
        lote["envios"] = [e for e in (lote.get("envios") or []) if e.get("origen") != "reparto"] + envios
        lote["sin_repartir"] = sin_repartir          # no se manda a nadie: se ve en la pagina y aqui
        lote["enviado"] = datetime.now().strftime("%d/%m/%Y %H:%M")
        ESTADO.guardar()
    for e in envios:
        log(f"  correo a {e['etiqueta'] or e['a']}: " + ("enviado" if e["ok"] else "FALLO " + e["error"]))
        admin.anotar_correo("enviado", e["a"], e.get("etiqueta", ""), len(e.get("fichas") or []), lote, "reparto",
                            ok=e["ok"], error=e.get("error", ""), formal=formal)
    if sin_repartir:
        log(f"  sin repartir ({len(sin_repartir)}), quedan en la pagina: " + ", ".join(sin_repartir))
    return envios


def _direccion_de(destino):
    """La direccion a la que resuelve un destino (nombre de la agenda, 'yo' o direccion), o ''."""
    r = resolver_destino(destino, CFG.get("documentalistas") or {}, CFG.get("correo_copia") or "")
    return (r[1] if r else "").lower()


def _ya_enviada(ficha, destino):
    """True si esa ficha ya se le mando a ese destino (por direccion; los apuntes antiguos, por etiqueta)."""
    direccion = _direccion_de(destino)
    for e in ficha.get("enviada") or []:
        if e.get("direccion"):
            if e["direccion"].lower() == direccion:
                return True
        elif _norm(e.get("a", "")) == _norm(destino):
            return True
    return False


def _anotar_enviada(fichas, etiqueta, direccion):
    cuando = datetime.now().strftime("%d/%m/%Y %H:%M")
    with ESTADO.lock:
        for f in fichas:
            f.setdefault("enviada", []).append({"a": etiqueta, "direccion": direccion, "cuando": cuando})


def enviar_por_catalogador(lote):
    """Las fichas que la lista traia asignadas a alguien (columna Catalogador -> "catalogadores" de
    config.json) se le mandan solas al terminar el lote, cada persona las suyas. Las que son para
    "yo" no se mandan: se quedan en la pagina, que es lo acordado."""
    grupos = {}
    for f in lote["fichas"]:
        if f["estado"] == "hecha" and f.get("para") and not _ya_enviada(f, f["para"]):
            grupos.setdefault(f["para"], []).append(f)      # (al reintentar un lote no se repite lo mandado)
    envios = []
    for destino, fichas in grupos.items():
        if es_mio(CFG, destino):          # "yo", tu nombre de la agenda o tu direccion: no se manda
            log(f"  {len(fichas)} ficha(s) a tu nombre: se quedan en la pagina, no se mandan")
            continue
        try:
            etiqueta, direccion, formal = enviar_seleccion(CFG, fichas, destino, lote.get("nombre", ""),
                                                           formal=lote.get("formal", False))
            envios.append({"a": direccion, "etiqueta": etiqueta, "fichas": [f["etiqueta"] for f in fichas],
                           "ok": True, "error": "", "formal": formal, "origen": "lista"})
            log(f"  correo a {etiqueta} ({direccion}): {len(fichas)} ficha(s) de su lista" + (" · formal" if formal else ""))
            admin.anotar_correo("enviado", direccion, etiqueta, len(fichas), lote, "lista", formal=formal)
            _anotar_enviada(fichas, etiqueta, direccion)
        except CorreoError as e:
            envios.append({"a": destino, "etiqueta": destino, "fichas": [], "ok": False, "error": str(e),
                           "formal": False, "origen": "lista"})
            log(f"  correo a {destino}: FALLO {e}")
            admin.anotar_correo("enviado", destino, destino, len(fichas), lote, "lista", ok=False, error=str(e))
    with ESTADO.lock:
        lote["envios"] = (lote.get("envios") or []) + envios
        lote["enviado"] = datetime.now().strftime("%d/%m/%Y %H:%M")
        ESTADO.guardar()


def _de_otro(ficha, destino):
    """True si la ficha tiene dueño (columna Catalogador de la lista) y no es quien pidio el lote."""
    para = ficha.get("para") or ""
    return bool(para) and _direccion_de(para) != _direccion_de(destino)


def responder_peticion(lote):
    """Devuelve al remitente las fichas del lote que pidio por correo, en el orden en que las mando.
    Las que la lista asigna a otra persona (columna Catalogador) no van en la respuesta: se las manda
    enviar_por_catalogador a su dueño. El remitente recibe las suyas y las que no tienen dueño.
    Tono segun es_formal: formal a quien no esta en la agenda, informal a la agenda (salvo correo_formal)."""
    destino = lote["responder_a"]
    # en un reintento solo van las fichas que aun no se le han mandado: las de la primera respuesta ya las tiene
    hechas = [f for f in lote["fichas"] if f["estado"] == "hecha" and not _ya_enviada(f, destino) and not _de_otro(f, destino)]
    fallidas = [f for f in lote["fichas"] if f["estado"] == "error" and not _de_otro(f, destino)]
    ajenas = [f for f in lote["fichas"] if _de_otro(f, destino)]
    if not hechas and not fallidas:
        log(f"  respuesta a {destino}: nada nuevo que mandar" + (f" ({len(ajenas)} ficha(s) de otros catalogadores van a sus dueños)" if ajenas else ""))
        return
    peticion = {"asunto": lote.get("asunto_origen", "")}
    nombre = nombre_saludo(CFG, "", destino)
    formal = es_formal(CFG, nombre, destino)
    # los AVISOS y el motivo tecnico de los fallos solo van si quien pidio eres tu, y nunca en formal
    detalle = es_para_mi(CFG, destino) and not formal
    lineas = []
    if lote.get("nota"):
        lineas.append(lote["nota"])
    if ajenas:
        mio = nombre_saludo(CFG, "", CFG.get("correo_copia") or "") or "el archivo"
        duenos = sorted({mio if es_mio(CFG, f.get("para") or "") else (f.get("para") or "").strip() for f in ajenas})
        lineas.append(f"{len(ajenas)} ficha(s) de la lista son de otros catalogadores ({', '.join(duenos)}) "
                      "y les llegan a ellos.")
    if fallidas:
        if detalle:
            lineas.append("No han salido: " + ", ".join(f"{f['etiqueta']} ({f.get('error','')[:70]})" for f in fallidas))
        else:
            lineas.append("No han salido: " + ", ".join(f["etiqueta"] for f in fallidas) + ".")
    if formal:
        cabecera = cabecera_fichas(len(hechas), False, formal=True)
    else:
        s = "" if len(hechas) == 1 else "s"
        cabecera = f"{len(hechas)} ficha{s} lista{s} para pegar." + (" Si alguna trae AVISOS, revisala con mas cuidado." if detalle else "")
    asunto = asunto_respuesta(peticion, hechas, fallidas, formal)
    envio = {"a": destino, "etiqueta": "respuesta", "fichas": [f["etiqueta"] for f in hechas],
             "ok": False, "error": "", "formal": formal, "origen": "respuesta"}
    try:
        if hechas:
            enviar_fichas(CFG, hechas, nombre, destino, asunto, forzar_formal=formal, cabecera=cabecera, lineas_extra=lineas)
        else:
            enviar(CFG, destino, asunto, "No ha salido ninguna ficha.\n" + "\n".join(lineas) + "\n")
        envio["ok"] = True
        _anotar_enviada(hechas, "respuesta", destino)
        log(f"  respuesta a {destino}: {len(hechas)} ficha(s)" + (" · formal" if formal else ""))
        admin.anotar_correo("enviado", destino, "respuesta", len(hechas), lote, "respuesta", formal=formal)
    except CorreoError as e:
        envio.update({"fichas": [], "error": str(e)})
        log(f"  respuesta a {destino}: FALLO {e}")
        admin.anotar_correo("enviado", destino, "respuesta", len(hechas), lote, "respuesta", ok=False, error=str(e))
    with ESTADO.lock:
        lote["envios"] = (lote.get("envios") or []) + [envio]
        ESTADO.guardar()


def avisar_sin_envios(peticion, nota):
    """Contesta a un correo cuya lista no ha dado ningun numero. Sin esto el remitente se queda
    esperando una respuesta que no va a llegar, sin saber que su fichero no servia."""
    nombre = nombre_saludo(CFG, "", peticion["de"])
    formal = es_formal(CFG, nombre, peticion["de"])
    saludo, despedida = adorno_para(CFG, nombre, formal)
    if formal:
        explicacion = "No se ha encontrado ningun numero de envio en el correo, por lo que no se ha catalogado nada."
        como = ("Los numeros pueden ir escritos en el propio correo o en una lista de MediaCentral adjunta (.csv o .xlsx), "
                "al principio de la columna Name: Reuters, 4 cifras; AP, 7; EBU, tipo 2026_10420363.")
    else:
        explicacion = "De ese correo no ha salido ningun numero de envio, asi que no he catalogado nada."
        como = ("La lista tiene que llevar el numero al principio de la columna Name (Reuters de 4 cifras, AP de 7 "
                "o EBU tipo 2026_10420363). Tambien vale escribir los numeros sueltos en el propio correo.")
    cuerpo = "\n\n".join(p for p in (saludo, explicacion, nota, como, despedida) if p) + "\n"
    html = cuerpo_aviso_html([explicacion, nota, como], saludo, despedida, formal) if CFG.get("correo_html", True) else None
    try:
        enviar(CFG, peticion["de"], f"{MARCA_CORREO} sin envios que catalogar", cuerpo, html=html)
        log(f"Buzon: aviso a {peticion['de']} (la lista no traia numeros)" + (" · formal" if formal else ""))
        admin.anotar_correo("recibido", peticion["de"], "", 0, None, "sin envios", asunto=peticion.get("asunto", ""),
                            detalle="no traia numeros: se le ha avisado")
    except CorreoError as e:
        log(f"Buzon: no se pudo avisar a {peticion['de']} ({e})")
        admin.anotar_correo("recibido", peticion["de"], "", 0, None, "sin envios", asunto=peticion.get("asunto", ""),
                            ok=False, error=f"no traia numeros y no se le ha podido avisar: {e}")


class Buzon(threading.Thread):
    """Mira la bandeja de la cuenta de catalogar cada X minutos y encola lo que llega por correo."""

    def __init__(self):
        super().__init__(daemon=True)
        self.parar = False
        self.ultimo = ""

    def run(self):
        minutos = float(CFG.get("correo_buzon_minutos") or 0)
        if minutos <= 0:
            # antes se salia en silencio y no habia forma de saber por que no llegaba nada
            log("Buzon: apagado. Para encenderlo, pon en config.json \"correo_buzon_minutos\": 5 y reinicia.")
            return
        if not (CFG.get("correo_usuario") and CFG.get("correo_clave")):
            log("Buzon: apagado. Faltan correo_usuario o correo_clave en config.json.")
            return
        log(f"Buzon: mirando el correo cada {minutos:g} minuto(s).")
        while not self.parar:
            try:
                peticiones, rechazados, errores = leer_buzon(CFG)
                for e in errores:
                    log(f"Buzon: correo que no se ha podido leer, {e} (se deja como leido)")
                for p in peticiones:
                    reparto = reparte_por_catalogador(p)
                    nota = nota_adjuntos(p, reparto)
                    if not p["numeros"]:
                        # el correo traia lista pero no ha salido ningun numero de ella: se contesta
                        # diciendo por que y no se encola nada, para no dejarlo esperando una respuesta
                        avisar_sin_envios(p, nota)
                        continue
                    # el titulo que trae la lista se guarda para reconocer la ficha en el panel; la fuente
                    # para redactar es la web de la agencia, salvo que Cont. o Comments traigan ya su texto
                    titulos, destinos = {}, {}
                    creados, textos, columnas, con_locs = {}, {}, {}, set()
                    for a in p["adjuntos"]:
                        for e in a["envios"]:
                            titulos.setdefault(e["numero"], e["etiqueta"])
                            if e.get("texto") and e["numero"] not in textos:
                                textos[e["numero"]] = e["texto"]
                                columnas[e["numero"]] = e.get("columna", "")
                            if e.get("para") and reparto:
                                destinos.setdefault(e["numero"], e["para"])
                            if e.get("creado"):
                                creados.setdefault(e["numero"], e["creado"])
                            if e.get("localizadores"):
                                con_locs.add(e["numero"])
                    fichas = []
                    for n in p["numeros"]:
                        # la fecha escrita junto al numero manda; si no, la comun del correo si la hay
                        f = ficha_vacia(n, titulos.get(n, ""), n, p["fechas"].get(n) or p["fecha"], creados.get(n, ""))
                        f["para"] = destinos.get(n, "")
                        f["texto_csv"] = textos.get(n, "")
                        f["texto_csv_col"] = columnas.get(n, "")
                        f["con_localizadores"] = n in con_locs
                        fichas.append(f)
                    nombre = f"correo de {p['nombre']}: " + ", ".join(p["numeros"][:3]) + (" ..." if len(p["numeros"]) > 3 else "")
                    lotes = crear_lotes("correo", nombre, fichas, responder_a=p["de"], asunto_origen=p["asunto"], nota=nota)
                    admin.anotar_correo("recibido", p["de"], p.get("nombre", ""), len(fichas), lotes[0], "peticion",
                                        asunto=p["asunto"], detalle=nota)
                    log(f"Buzon: {len(fichas)} envio(s) de {p['de']}" + (f" en {len(lotes)} lotes" if len(lotes) > 1 else "")
                        + (" (correo con mas de 2000 numeros: recortado)" if p["de_mas"] else "")
                        + (f" · {nota}" if nota else ""))
                if rechazados:
                    nuevo = ", ".join(sorted(set(rechazados)))
                    if nuevo != self.ultimo:
                        log(f"Buzon: correos ignorados de {nuevo} (remitente no permitido; se quedan sin leer)")
                        admin.anotar_correo("ignorado", nuevo, "", 0, None, "remitente no permitido")
                        self.ultimo = nuevo
            except BuzonError as e:
                log(f"Buzon: {e}")
            except Exception as e:
                log(f"Buzon: fallo inesperado ({type(e).__name__}: {str(e)[:120]})")
            for _ in range(int(minutos * 60)):
                if self.parar:
                    return
                time.sleep(1)


BUZON = Buzon()
WORKER = Worker()
import correo as _correo
_correo.ASEGURAR_NORMAL = WORKER.asegurar_normal     # antes de mandar, la version normal con el modelo


# ====================================================================== autenticacion
SESIONES = set()
FALLOS = {}            # por direccion del cliente: {"n": intentos seguidos, "hasta": bloqueado hasta}


def _cliente(request):
    """Direccion de quien llama. Funnel entra por 127.0.0.1 y pone la real en X-Forwarded-For."""
    reenviada = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    return reenviada or (request.client.host if request.client else "?")


async def _json(request):
    """El cuerpo JSON de la peticion, o 400 si no lo es (en vez de un 500 con traza en la consola)."""
    try:
        datos = await request.json()
    except Exception:
        raise HTTPException(400, "El cuerpo de la peticion no es JSON")
    if not isinstance(datos, dict):
        raise HTTPException(400, "El cuerpo de la peticion tiene que ser un objeto JSON")
    return datos
COOKIE = "catalogar_sesion"


def autenticado(request):
    return request.cookies.get(COOKIE) in SESIONES


@app.middleware("http")
async def exigir_clave(request: Request, call_next):
    ruta = request.url.path
    if ruta.startswith("/api/") and not autenticado(request):
        return JSONResponse({"error": "sin sesion"}, status_code=401)
    if admin.ruta_protegida(ruta) and not admin.desbloqueado(request):
        return JSONResponse({"error": "admin bloqueado", "detail": "Admin está bloqueado: escribe su contraseña"},
                            status_code=403)
    return await call_next(request)


@app.post("/login")
async def login(request: Request):
    quien = _cliente(request)
    fallos = FALLOS.setdefault(quien, {"n": 0, "hasta": 0.0})
    if time.time() < fallos["hasta"]:
        raise HTTPException(429, "Demasiados intentos; espera un momento")
    datos = await _json(request)
    clave = (datos.get("clave") or "").strip()
    # se compara en bytes: compare_digest no admite cadenas con ñ o tildes
    if not clave or not secrets.compare_digest(clave.encode("utf-8"), str(CFG["servidor_clave"]).encode("utf-8")):
        fallos["n"] += 1
        fallos["hasta"] = time.time() + min(2 ** fallos["n"], 60)
        if len(FALLOS) > 500:                                  # que no crezca sin fin con bots
            FALLOS.clear()
        log(f"Clave incorrecta ({quien})")
        raise HTTPException(401, "Clave incorrecta")
    FALLOS.pop(quien, None)
    token = secrets.token_urlsafe(32)
    SESIONES.add(token)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(COOKIE, token, httponly=True, samesite="strict", secure=request.url.scheme == "https",
                    max_age=60 * 60 * 24 * 30)
    return resp


@app.post("/logout")
async def logout(request: Request):
    SESIONES.discard(request.cookies.get(COOKIE))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE)
    return resp


# ====================================================================== pagina y API
@app.get("/", response_class=HTMLResponse)
def pagina():
    if not PANEL_PATH.exists():
        return HTMLResponse("<p>Falta panel/index.html</p>", status_code=500)
    # la huella va dentro de la pagina: si el servidor se actualiza, la pagina abierta lo ve y se recarga
    html = PANEL_PATH.read_text(encoding="utf-8").replace("__HUELLA_PANEL__", huella_panel()).replace("__ASPECTO__", aspecto())
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


_HUELLA = {"marca": None, "huella": ""}


def aspecto():
    """El aspecto de la pagina (Admin → Ajustes): "clasico", estilo Win 98, o "normal", que es todo lo demas."""
    return "clasico" if CFG.get("aspecto") == "clasico" else "normal"


def huella_panel():
    """Huella de panel/index.html (cambia con cada version que lo toca; se recalcula solo si cambia el fichero), con
    «-clasico» detras si es el aspecto elegido: con eso las paginas abiertas lo cambian sin recargarse."""
    try:
        marca = PANEL_PATH.stat().st_mtime_ns
    except OSError:
        return ""
    if _HUELLA["marca"] != marca:
        import hashlib
        _HUELLA.update(marca=marca, huella=hashlib.sha1(PANEL_PATH.read_bytes()).hexdigest()[:12])
    return _HUELLA["huella"] + ("-clasico" if aspecto() == "clasico" else "")


@app.get("/api/estado")
def estado():
    return ESTADO.resumen()


MINIATURAS_DIR = BASE_DIR / "miniaturas"
MINIATURAS_TIPOS = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}


def _elegir_miniaturas(rutas):
    """Las (como mucho) dos que se ensenan junto a la ficha: sin el primer fotograma ni el ultimo (como el
    clasificador de escenas: suelen ser negro o cartela), el primero y el ultimo de los que quedan."""
    medio = rutas[1:-1] if len(rutas) > 2 else rutas
    return medio[:1] + medio[-1:] if len(medio) > 1 else medio


def _ficha_al_panel(f):
    """La ficha tal cual menos las rutas de sus fotogramas (el navegador no las necesita): en su lugar cuantas
    miniaturas se pueden pedir y una marca para que una ficha rehecha no ensene las de antes. Sin mirar el disco
    (esto va cada 5 s): si una ya no esta, el panel la oculta."""
    huella = f.get("fotogramas") or []
    if not huella:
        return f
    g = {k: v for k, v in f.items() if k != "fotogramas"}
    g["miniaturas_n"] = len(_elegir_miniaturas(huella))
    g["miniaturas_v"] = str(huella[0].get("mtime", "")) if isinstance(huella[0], dict) else ""
    return g


@app.get("/api/lotes")
def lotes():
    # se convierte a JSON dentro del cerrojo: fuera, el worker puede tocar una ficha mientras se
    # recorre y eso da un 500 intermitente ("dictionary changed size during iteration")
    with ESTADO.lock:
        vista = [dict(l, fichas=[_ficha_al_panel(f) for f in l.get("fichas", [])])
                 for l in ESTADO.lotes[:MAX_LOTES_EN_PANEL]]
        cuerpo = json.dumps({"lotes": vista, **ESTADO.resumen(), "panel": huella_panel()}, ensure_ascii=False)
    return Response(cuerpo, media_type="application/json")


@app.get("/api/miniatura/{id_lote}/{id_ficha}/{n}")
def miniatura(id_lote: str, id_ficha: str, n: int):
    """Un fotograma de una ficha hecha, para verlo a su lado en el panel. Solo si sigue siendo de esa ficha
    (Reuters repite numeros y miniaturas/<numero>/ se sobrescribe) y si es una imagen dentro de miniaturas/."""
    with ESTADO.lock:
        l = ESTADO.lote(id_lote)
        f = next((x for x in (l or {}).get("fichas", []) if x.get("id") == id_ficha), None)
        huella = list((f or {}).get("fotogramas") or [])
    elegidas = _elegir_miniaturas(siguen_igual(huella))
    if not 0 <= n < len(elegidas):
        raise HTTPException(404, "Sin miniatura")
    ruta = elegidas[n].resolve()
    tipo = MINIATURAS_TIPOS.get(ruta.suffix.lower())
    if not tipo or not ruta.is_relative_to(MINIATURAS_DIR.resolve()) or not ruta.is_file():
        raise HTTPException(404, "Sin miniatura")
    try:
        datos = ruta.read_bytes()
    except OSError:
        raise HTTPException(404, "Sin miniatura")
    return Response(datos, media_type=tipo, headers={"Cache-Control": "private, max-age=86400",
                                                     "X-Content-Type-Options": "nosniff"})


def crear_lotes(tipo, nombre, fichas, **extra):
    """Crea el lote, o varios si pasa de lote_max_envios: lo que sobra se trocea en lotes seguidos
    (nombre (1/4), (2/4)...), nunca se descarta. Se crean en orden, asi que el 1 se hace primero y, si
    viene del buzon, cada trozo contesta en cuanto termina. Devuelve la lista de lotes."""
    tam = max(1, int(CFG.get("lote_max_envios") or 90))
    trozos = [fichas[i:i + tam] for i in range(0, len(fichas), tam)] or [[]]
    if len(trozos) == 1:
        return [ESTADO.nuevo_lote(tipo, nombre, fichas, **extra)]
    lotes = []
    for i, trozo in enumerate(trozos, 1):
        marca = f" ({i}/{len(trozos)})"
        datos = dict(extra)
        if datos.get("asunto_origen"):
            datos["asunto_origen"] = datos["asunto_origen"] + marca
        nota = datos.get("nota") or ""
        datos["nota"] = (nota + " · " if (nota and i == 1) else "") + \
            (f"Troceado en {len(trozos)} lotes de hasta {tam} ({len(fichas)} envios)" if i == 1 else f"Trozo {i} de {len(trozos)}")
        lotes.append(ESTADO.nuevo_lote(tipo, nombre + marca, trozo, **datos))
    log(f"{nombre}: {len(fichas)} envios, troceados en {len(trozos)} lotes de hasta {tam}")
    return lotes


def _lote_de(lotes):
    """{numero: id del lote} para quien tenga que seguir las fichas (el relleno de MediaCentral)."""
    return {f["numero"]: l["id"] for l in lotes for f in l["fichas"]}


def _ficha_para_fuera(f, lote):
    """Lo que necesita un programa de fuera (el relleno de MediaCentral) de una ficha."""
    claves = ("numero", "fecha", "creado", "estado", "error", "ENVIO", "NAME", "COMMENT", "RESTRICCIONES",
              "normal", "avisos", "alerta", "headline")
    return dict({k: f.get(k) for k in claves}, avisos=avisos_de(f), lote=lote["id"])


@app.get("/api/localizadores")
def localizadores_guardados():
    """Las fichas que piden localizadores, de todos los lotes guardados (en Fichas solo caben los ultimos
    MAX_LOTES_EN_PANEL): asi no se pierden de vista. Solo lo que pinta la pestaña Localizadores."""
    claves = ("id", "etiqueta", "headline", "NAME", "normal", "estado", "localizadores", "localizadores_fallo")
    with ESTADO.lock:
        items = [{"lote": l["id"], "creado": l.get("creado", ""), "f": {k: f.get(k) for k in claves}}
                 for l in ESTADO.lotes for f in l.get("fichas", []) if f.get("con_localizadores")]
        texto = json.dumps({"items": items}, ensure_ascii=False)
    return Response(texto, media_type="application/json")


@app.get("/api/ficha")
def buscar_ficha(numero: str, fecha: str = "", lote: str = ""):
    """La ficha de un numero de envio, para el relleno de MediaCentral.
    Con lote: la de ese lote, este como este (para seguir una que se acaba de encargar).
    Sin lote: la hecha que vale para ese numero (misma regla que "ya hecha": un Reuters sin fecha solo si
    es de hoy); si no la hay, la que este en cola o en curso; si tampoco, {"estado": "no"}."""
    numero = numero.strip().upper()
    with ESTADO.lock:
        if lote:
            l = ESTADO.lote(lote)
            f = next((x for x in (l or {}).get("fichas", []) if x.get("numero") == numero), None)
            if f is None:
                raise HTTPException(404, "Ese numero no esta en ese lote")
            cuerpo = _ficha_para_fuera(f, l)
        else:
            l, f = ESTADO.ya_hecha(numero, fecha.strip())
            if f is None:
                l, f = next(((x, y) for x in ESTADO.lotes for y in x["fichas"]
                             if y.get("numero") == numero and y["estado"] in ("pendiente", "en curso")), (None, None))
            cuerpo = _ficha_para_fuera(f, l) if f else {"estado": "no", "numero": numero}
        texto = json.dumps(cuerpo, ensure_ascii=False)
    return Response(texto, media_type="application/json")


@app.post("/api/lotes/lista")
async def subir_lista(fichero: UploadFile = File(...), reparto: str = Form(""), fecha: str = Form(""),
                      formal: str = Form(""), rehacer: str = Form(""), localizadores: str = Form("")):
    """Lista de trabajo: el CSV o el Excel que se exporta de la busqueda de MediaCentral.
    Solo se saca de el que envios hay que hacer; las fichas se leen luego de la web de la agencia.
    Un Excel de fichas (columnas NAME y CONT) no va aqui: eso es python catalogar.py --excel."""
    nombre = Path(fichero.filename or "lista.csv").name
    if not nombre.lower().endswith((".csv", ".txt", ".tsv", ".xlsx")):
        raise HTTPException(400, "Solo se admiten listas .csv, .txt o .xlsx")
    contenido = await fichero.read()
    if len(contenido) > 20 * 1024 * 1024:
        raise HTTPException(400, "El fichero pasa de 20 MB")
    fecha = fecha.strip()
    if fecha and not FECHA_RE.match(fecha):
        raise HTTPException(400, "La fecha debe ser DD/MM/AAAA")
    try:
        envios, descartes, aviso = leer_lista(nombre, contenido)
    except ListaError as e:
        raise HTTPException(400, str(e))
    if reparto.strip():
        _comprobar_reparto(reparto)
    # el titulo de la lista es solo etiqueta para reconocer la ficha en el panel, nunca fuente
    fichas = []
    for e in envios:
        f = ficha_vacia(e["numero"], e["etiqueta"], e["numero"], fecha, e.get("creado", ""))
        f["para"] = e.get("para", "")
        f["texto_csv"] = e.get("texto", "")
        f["texto_csv_col"] = e.get("columna", "")
        # la casilla «Con localizadores» los pide para toda la lista; sin ella, las filas que los piden en Comments
        f["con_localizadores"] = bool(e.get("localizadores")) or _es_formal(localizadores)
        fichas.append(f)
    nota = resumen_lista(envios, descartes) + ((". " + aviso) if aviso else "")
    lotes = crear_lotes("lista", nombre, fichas, nota=nota, rehacer=_es_formal(rehacer),
                        reparto=reparto.strip(), formal=_es_formal(formal) if reparto.strip() else False)
    log(f"Lista recibida: {nombre} · {nota}")
    return {"id": lotes[0]["id"], "lotes": len(lotes), "lote_de": _lote_de(lotes), "fichas": len(fichas),
            "aviso": aviso, "descartes": descartes[:20], "total_descartes": len(descartes)}


@app.post("/api/lotes/numeros")
async def subir_numeros(request: Request):
    """Caja de numeros de la pagina. Vale cualquier texto: "3213 2314", "3213,2314", "hazme el 7612 y el 7613",
    "AP4681323", "0611=06/09/2026". Se queda con los numeros de envio y cada uno va a su agencia."""
    datos = await _json(request)
    fecha_comun = (datos.get("fecha") or "").strip()
    if fecha_comun and not FECHA_RE.match(fecha_comun):
        raise HTTPException(400, "La fecha debe ser DD/MM/AAAA")
    trabajos, ignorados = leer_texto(datos.get("texto") or "")
    if not trabajos:
        raise HTTPException(400, "No he encontrado ningun numero de envio: Reuters lleva 4 cifras (0624), "
                                 "AP 7 (4681323) y EBU es tipo 2026_10420363"
                                 + (". Ignorado: " + "; ".join(ignorados) if ignorados else ""))
    trabajos = [(n, f or fecha_comun) for n, f in trabajos]
    reparto = (datos.get("reparto") or "").strip()
    if reparto:
        _comprobar_reparto(reparto)
    fichas = [ficha_vacia(n, "", n, f) for n, f in trabajos]
    if _es_formal(datos.get("localizadores")):           # casilla «Con localizadores»
        for f in fichas:
            f["con_localizadores"] = True
    nombre = ", ".join(n for n, _ in trabajos[:3]) + (" ..." if len(trabajos) > 3 else "")
    lotes = crear_lotes("numeros", nombre, fichas, rehacer=_es_formal(datos.get("rehacer")),
                        reparto=reparto or "", formal=_es_formal(datos.get("formal")) if reparto else False)
    agencias = resumen_agencias([n for n, _ in trabajos])
    log(f"Numeros recibidos: {nombre} ({agencias})" + (f" · ignorado: {'; '.join(ignorados)}" if ignorados else ""))
    return {"id": lotes[0]["id"], "lotes": len(lotes), "lote_de": _lote_de(lotes), "fichas": len(fichas),
            "agencias": agencias, "ignorados": ignorados}


def _es_formal(valor):
    """Una casilla de la pagina (Formal, Rehacer, Con localizadores): llega como true/false (JSON) o "1"/"" (formulario)."""
    return str(valor).strip().lower() in ("1", "true", "si", "on")


def _comprobar_reparto(texto):
    reglas, errores = analizar_reparto(texto, CFG.get("documentalistas") or {}, CFG.get("correo_copia") or "")
    if errores:
        raise HTTPException(400, "Reparto mal escrito: " + " · ".join(errores))
    if not reglas:
        raise HTTPException(400, "El reparto esta vacio")


@app.get("/api/agenda")
def agenda():
    personas = CFG.get("documentalistas") or {}
    return {"documentalistas": personas, "copia": CFG.get("correo_copia") or "",
            "formales": [n for n, d in personas.items() if es_formal(CFG, n, d)],   # los de correo_formal
            "correo_configurado": bool(CFG.get("correo_servidor") and CFG.get("correo_usuario") and CFG.get("correo_clave"))}


@app.post("/api/lotes/{id_lote}/enviar")
async def enviar_lote_ahora(id_lote: str, request: Request):
    """Manda (o vuelve a mandar) las fichas hechas de un lote segun un reparto."""
    datos = await _json(request)
    lote = ESTADO.lote(id_lote)
    if lote is None:
        raise HTTPException(404, "No existe ese lote")
    if lote["estado"] == "en curso":
        raise HTTPException(409, "El lote todavia se esta catalogando")
    reparto = (datos.get("reparto") or lote.get("reparto") or "").strip()
    if not reparto:
        raise HTTPException(400, "Escribe un reparto")
    _comprobar_reparto(reparto)
    with ESTADO.lock:
        lote["reparto"] = reparto
        if "formal" in datos:
            lote["formal"] = _es_formal(datos["formal"])
        ESTADO.guardar()
    envios = enviar_correos(lote, reparto)
    return {"envios": envios}


@app.post("/api/enviar")
async def enviar_seleccion_api(request: Request):
    """Manda por correo una seleccion de fichas de cualquier lote: {fichas: [{lote, ficha}], a: "andrea", nota: "",
    formal: false}. "a" es un nombre de la agenda, "yo" o una direccion cualquiera (esa, siempre en formal)."""
    datos = await _json(request)
    destino = (datos.get("a") or "").strip()
    if not destino:
        raise HTTPException(400, "Falta a quien enviar")
    fichas, refs = [], []
    with ESTADO.lock:
        for ref in datos.get("fichas") or []:
            lote = ESTADO.lote(ref.get("lote", ""))
            f = next((x for x in lote["fichas"] if x["id"] == ref.get("ficha")), None) if lote else None
            if f and f["estado"] == "hecha":
                fichas.append(f); refs.append(f)
    if not fichas:
        raise HTTPException(400, "No hay fichas hechas en la seleccion")
    try:
        etiqueta, direccion, formal = enviar_seleccion(CFG, fichas, destino, (datos.get("nota") or "").strip(),
                                                       formal=_es_formal(datos.get("formal")))
    except CorreoError as e:
        raise HTTPException(502, str(e))
    _anotar_enviada(refs, etiqueta, direccion)
    with ESTADO.lock:
        ESTADO.guardar()
    log(f"Correo a {etiqueta} ({direccion}): {len(fichas)} ficha(s) seleccionadas" + (" · formal" if formal else ""))
    admin.anotar_correo("enviado", direccion, etiqueta, len(fichas), None, "seleccion", formal=formal)
    return {"a": etiqueta, "direccion": direccion, "fichas": len(fichas), "formal": formal}


@app.delete("/api/lotes/{id_lote}")
def borrar_lote(id_lote: str):
    with ESTADO.lock:
        lote = ESTADO.lote(id_lote)
        if lote is None:
            raise HTTPException(404, "No existe ese lote")
        if lote["estado"] == "en curso":
            raise HTTPException(409, "Ese lote se esta procesando ahora")
        ESTADO.lotes.remove(lote)
        ESTADO.guardar()
    ESTADO.archivar(lote)
    return {"ok": True}


PARADA = "Parada a mano desde la pagina"


@app.post("/api/lotes/{id_lote}/parar")
def parar(id_lote: str):
    """Para un lote: lo que esta en cola no se hace. La ficha que se este redactando en ese momento
    termina (una llamada al modelo no se corta a medias, es un minuto). Lo parado se puede volver a
    poner en cola con Volver a intentarlo."""
    with ESTADO.lock:
        lote = ESTADO.lote(id_lote)
        if lote is None:
            raise HTTPException(404, "No existe ese lote")
        n = 0
        for f in lote["fichas"]:
            if f["estado"] == "pendiente":
                f["estado"], f["error"] = "error", PARADA
                n += 1
        lote["parado"] = True
        if lote["estado"] == "pendiente":            # aun no habia empezado: no hay nada que esperar
            lote["estado"] = "hecho"
        ESTADO.guardar()
    log(f"Lote {lote['id']} parado desde la pagina: {n} ficha(s) quedan sin hacer.")
    return {"paradas": n, "en_curso": any(f["estado"] == "en curso" for f in lote["fichas"])}


@app.post("/api/lotes/{id_lote}/reintentar")
def reintentar(id_lote: str):
    """Vuelve a poner en cola las fichas con error de un lote."""
    with ESTADO.lock:
        lote = ESTADO.lote(id_lote)
        if lote is None:
            raise HTTPException(404, "No existe ese lote")
        if lote["estado"] == "en curso":
            # si se pone en pendiente a medias, el worker lo recorre dos veces y manda los correos dos veces
            raise HTTPException(409, "El lote esta en curso: espera a que termine (o paralo) y reintenta despues")
        n = 0
        for f in lote["fichas"]:
            if f["estado"] == "error":
                f["estado"], f["error"] = "pendiente", ""
                f["reintentos"] = 0                  # a mano: vuelve a tener sus reintentos automaticos
                n += 1
        if n or any(f["estado"] == "pendiente" for f in lote["fichas"]):
            lote["estado"] = "pendiente"
            lote["mensaje"] = ""
            lote["parado"] = False
        ESTADO.guardar()
    if WORKER is not None and WORKER.pausa_hasta:
        # Volver a intentarlo tambien levanta la pausa del modelo (limite, caida, login): se prueba ya
        WORKER.pausa_hasta = time.time()
        log("Pausa del modelo levantada a mano: se vuelve a intentar.")
    if WORKER is not None and WORKER.pausa_agencia_hasta:
        WORKER.pausa_agencia_hasta = time.time()  # y la de la sesion de agencias: se prueba ya
        log("Pausa por sesion de agencias levantada a mano: se vuelve a intentar.")
    return {"reintentadas": n}


def _corregida(ficha, datos):
    """Las correcciones del panel, que se escriben sobre la escritura normal. Devuelve (campos, normal, sin_normal):
    campos, la version interna (mayusculas sin tildes: con ella trabajan el validador, los ejemplos y lo que se
    aprende); normal, la que se ve y se manda, tal como la ha escrito el catalogador; sin_normal, los campos
    que tiene que pasar el modelo a escritura normal (escritos enteros en mayusculas, sin version normal o con una
    provisional): hasta que conteste, en normal va una provisional."""
    limpio = lambda c: " ".join(str(datos.get(c) or "").split())
    antes = ficha.get("normal") or {}
    provisionales = ficha.get("normal_provisional") or []
    campos = {"ENVIO": limpio("ENVIO") or " ".join((ficha.get("ENVIO") or "").split())}
    normal, sin_normal = {}, []
    for c in ("NAME", "COMMENT", "RESTRICCIONES"):
        escrito = limpio(c)
        guardado = " ".join((ficha.get(c) or "").split())
        if not escrito or escrito in (guardado, " ".join((antes.get(c) or "").split())):      # sin tocar
            campos[c] = guardado
            normal[c] = "" if c in provisionales else antes.get(c) or ""
        else:
            campos[c] = normalizar_texto(escrito)
            normal[c] = escrito if escrito != escrito.upper() else ""
        if not normal[c] and campos[c]:
            sin_normal.append(c)
    if not campos["RESTRICCIONES"]:
        campos["RESTRICCIONES"], normal["RESTRICCIONES"] = "SIN AVISO", "Sin aviso"
    if sin_normal:                        # mientras contesta el modelo (o si no contesta), sin el
        reserva, _ = version_normal(campos, antes)
        normal.update({c: reserva[c] for c in sin_normal})
    return campos, normal, sin_normal


@app.post("/api/fichas/{id_lote}/{id_ficha}/buena")
async def aprobar(id_lote: str, id_ficha: str, request: Request):
    """Aprueba la ficha tal cual o con las correcciones que vengan en el cuerpo."""
    datos = await _json(request)
    with ESTADO.lock:
        lote = ESTADO.lote(id_lote)
        ficha = next((f for f in lote["fichas"] if f["id"] == id_ficha), None) if lote else None
        if ficha is None:
            raise HTTPException(404, "No existe esa ficha")
        campos, normal, sin_normal = _corregida(ficha, datos)
        try:
            n, aviso = anadir_ejemplo(campos)
        except ValueError as e:
            raise HTTPException(400, str(e))
        ficha["normal"], ficha["normal_provisional"] = normal, sin_normal
        for c in CAMPOS:
            ficha[c] = campos[c]
        ficha["aprobada"] = True
        ficha["avisos"] = validar(campos)
        ESTADO.guardar()
        foto = {"numero": ficha.get("numero"), "fecha": ficha.get("fecha"), "fotogramas": ficha.get("fotogramas")}
        borrador = ficha.get("borrador")
    log(f"Ficha aprobada: {campos['ENVIO'][:50]} (total {n})")
    # si se ha corregido, se estudia la correccion por si enseña una regla (Reglas → Sugerencias)
    aprendiendo = aprender.encolar(borrador, campos, campos["ENVIO"])
    # lo que se ha escrito todo en mayusculas lo pasa el modelo a escritura normal (con sus nombres propios)
    if sin_normal:
        threading.Thread(target=WORKER.normalizar_ficha, daemon=True, args=(ficha,)).start()
    # sus fotogramas pasan a ser ejemplo de su tipo de acto (entrenar_escenas.py los recoge)
    try:
        copiados, motivo = guardar_para_entrenar(foto, campos)
        if copiados:
            log(f"  {copiados} fotograma(s) guardados para entrenar el reconocimiento de escenas")
        elif foto["fotogramas"]:
            log(f"  fotogramas no guardados para entrenar: {motivo}")
    except Exception as e:                       # entrenar es un extra: nunca estropea una aprobacion
        log(f"  no se han podido guardar los fotogramas para entrenar ({type(e).__name__})")
    return {"total": n, "aviso": aviso, "avisos": ficha["avisos"], "aprendiendo": aprendiendo}


@app.post("/api/fichas/{id_lote}/{id_ficha}/normalizar")
def normalizar(id_lote: str, id_ficha: str):
    """Pide al modelo la version en escritura normal de una ficha ya hecha."""
    with ESTADO.lock:
        lote = ESTADO.lote(id_lote)
        ficha = next((f for f in lote["fichas"] if f["id"] == id_ficha), None) if lote else None
        if ficha is None or ficha["estado"] != "hecha":
            raise HTTPException(404, "No existe esa ficha o todavia no esta hecha")
    if not WORKER.normalizar_ficha(ficha):
        raise HTTPException(502, "El servicio de redacción no ha contestado, así que la ficha se queda como estaba. "
                                 "Espera unos minutos y vuelve a pulsar «Pasar a texto normal».")
    return {"normal": ficha["normal"], "avisos": ficha["avisos"]}


@app.get("/api/reglas")
def reglas():
    return {"reglas": listar_reglas_extra()}


@app.post("/api/reglas")
async def nueva_regla(request: Request):
    datos = await _json(request)
    try:
        linea = anadir_regla(datos.get("texto") or "")
    except ValueError as e:
        raise HTTPException(400, str(e))
    log("Regla anadida")
    return {"regla": linea, "reglas": listar_reglas_extra()}


@app.delete("/api/reglas/{indice}")
def borrar_regla(indice: int):
    lista = listar_reglas_extra()
    if not 1 <= indice <= len(lista):
        raise HTTPException(404, f"No hay regla {indice}")
    cabecera = [l for l in REGLAS_EXTRA_PATH.read_text(encoding="utf-8").splitlines() if l.startswith("#")]
    quedan = [r for i, r in enumerate(lista, 1) if i != indice]
    REGLAS_EXTRA_PATH.write_text("\n".join(cabecera + quedan) + "\n", encoding="utf-8")
    return {"reglas": quedan}


@app.get("/api/ejemplos")
def ejemplos():
    return {"ejemplos": listar_ejemplos()}


@app.get("/api/ejemplos/salud")
def ejemplos_salud():
    return {"salud": salud_ejemplos()}


@app.post("/api/ejemplos/quitar-repetidas")
def quitar_repetidas():
    """Quita las aprobadas que tienen otra mas nueva casi igual (se queda la nueva)."""
    quitadas = [n for n, d in salud_ejemplos().items() if d["estado"] == "repetida" and not n.startswith("#")]
    for n in quitadas:
        quitar_ejemplo(n)
    if quitadas:
        log(f"Fichas aprobadas repetidas quitadas: {', '.join(quitadas)}")
    return {"quitadas": quitadas, "ejemplos": listar_ejemplos()}


@app.post("/api/ejemplos/podar")
async def podar(request: Request):
    """Retira las aprobadas que no son valiosas (redactor.podar_ejemplos). {simular: true} solo dice cuales."""
    datos = await _json(request)
    retiradas = _redactor.podar_ejemplos(simular=bool(datos.get("simular")))
    if retiradas and not datos.get("simular"):
        log(f"Aprobadas retiradas por la poda: {', '.join(r['numero'] for r in retiradas)}")
    return {"retiradas": retiradas, "ejemplos": listar_ejemplos()}


@app.get("/api/ejemplos/retiradas")
def ver_retiradas():
    return {"retiradas": _redactor.leer_retiradas()}


@app.post("/api/ejemplos/recuperar/{numero}")
def recuperar(numero: str):
    if not _redactor.recuperar_ejemplo(numero):
        raise HTTPException(404, "No hay ninguna retirada con ese numero")
    log(f"Aprobada {numero} recuperada de las retiradas")
    return {"ejemplos": listar_ejemplos(), "retiradas": _redactor.leer_retiradas()}


@app.delete("/api/ejemplos/{numero}")
def borrar_ejemplo(numero: str):
    if not quitar_ejemplo(numero):
        raise HTTPException(404, "No hay ninguna ficha aprobada con ese numero")
    return {"ejemplos": listar_ejemplos()}


@app.post("/api/navegador/login")
def login_agencias():
    """Pide al Worker que abra en el PC de casa la ventana de inicio de sesion de las agencias."""
    if WORKER.login_activo:
        raise HTTPException(409, "Ya hay una ventana de inicio de sesion abierta")
    WORKER.encargar("login")
    ESTADO.sesion_agencia = "login pendiente" if ESTADO.trabajando else "login en curso"
    return {"ok": True, "nota": "Si hay un envio redactandose, la ventana se abre al terminar ese envio."}


@app.post("/api/navegador/login/terminar")
def login_terminar():
    """El usuario ya ha iniciado sesion: el Worker cierra la ventana y guarda el perfil."""
    if not WORKER.login_activo:
        raise HTTPException(409, "No hay ningun inicio de sesion en curso")
    WORKER.login_terminar = True
    return {"ok": True}


@app.post("/api/navegador/comprobar")
def comprobar_agencias():
    """Comprueba la sesion de las agencias sin catalogar nada: abre un envio reciente de cada una (espera hasta
    4 minutos: si el Worker esta con otro envio, primero lo termina)."""
    if WORKER.login_activo:
        raise HTTPException(409, "Hay un inicio de sesion en curso")
    resultado = WORKER.encargar("comprobar", esperar=240)
    if resultado == "ocupado":
        raise HTTPException(503, "El Worker esta redactando; la comprobacion se hara en cuanto termine el envio actual")
    return {"ok": resultado is None, "problema": resultado}


@app.post("/api/navegador/reabrir")
def reabrir_navegador():
    """Cierra el navegador del Worker para que lo abra de nuevo con la sesion nueva."""
    WORKER.encargar("cerrar")
    return {"ok": True}


# ====================================================================== administracion (admin.py)
admin.iniciar(globals())
app.include_router(admin.router)
aprender.iniciar(globals())
app.include_router(aprender.router)
imagenes.iniciar(globals())
app.include_router(imagenes.router)
consumo.iniciar(globals())
app.include_router(consumo.router)
salud.iniciar(globals())
app.include_router(salud.router)


# ====================================================================== arranque
def main():
    global CFG
    ap = argparse.ArgumentParser(description="Servidor web de catalogar")
    ap.add_argument("--puerto", type=int, default=None)
    args = ap.parse_args()
    try:
        CFG = cargar_config()
    except ConfigError as e:
        print(e)
        return 1
    CFG.setdefault("servidor_puerto", 8765)
    CFG.setdefault("servidor_clave", "")
    configurar(CFG)
    paginas_word.configurar(CFG)
    listas.configurar(CFG)
    if len(CFG["servidor_clave"]) < 12:
        print("Pon en config.json una clave de al menos 12 caracteres: \"servidor_clave\": \"...\"")
        sys.exit(1)
    puerto = args.puerto or int(CFG["servidor_puerto"])
    COLA_DIR.mkdir(exist_ok=True)
    # deja claro en el arranque con que criterio se va a redactar
    ruta_reglas = Path(__file__).resolve().parent / CFG.get("reglas", "reglas.md")
    if ruta_reglas.exists():
        log(f"Criterio: {ruta_reglas.name} ({ruta_reglas.stat().st_size // 1024} KB) · "
            f"{len(listar_reglas_extra())} ajuste(s) en reglas_extra.md · {len(listar_ejemplos())} ficha(s) aprobada(s)")
    else:
        log(f"AVISO: no existe {ruta_reglas.name}; se usara reglas.md (la version antigua congelada). "
            f"Revisa la linea \"reglas\" de config.json.")
    WORKER.start()
    BUZON.start()
    if CFG.get("comprobar_sesion_al_arrancar", True):
        ESTADO.sesion_agencia = "comprobando"
        WORKER.encargar("comprobar_arranque")
    log(f"Servidor en http://127.0.0.1:{puerto}  (Ctrl+C para parar)")

    def _anunciar_direccion():
        time.sleep(3)                          # el lanzador publica con Tailscale justo antes de arrancar
        url, motivo = admin.direccion_fuera()
        log(f"Direccion para entrar desde fuera: {url}" if url else f"Sin direccion de fuera: {motivo}")
    threading.Thread(target=_anunciar_direccion, daemon=True).start()
    try:
        uvicorn.run(app, host="127.0.0.1", port=puerto, log_level="warning")
    finally:
        WORKER.parar = True
        BUZON.parar = True
        WORKER.cerrar_navegador()


if __name__ == "__main__":
    main()
