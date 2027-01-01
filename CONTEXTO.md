# CONTEXTO DE CATALOGATOR (leer esto en lugar de toda la conversacion)

Ultima actualizacion: 6 oct 2026. Si algo de aqui no coincide con el codigo, manda el codigo.

## Que es
Herramienta del archivo de RTVE (Adrian, documentalista) que convierte material de agencias
(Reuters, AP, EBU) en fichas de archivo: ENVIO, NAME, COMMENT, RESTRICCIONES. Se llama **Catalogator**.

## Como esta montada
- `servidor.py`: servidor FastAPI + panel web (`panel/index.html`, diseño claro con pestañas Fichas / Reglas / Fichas aprobadas;
  el del repositorio era uno antiguo que hablaba con GitHub y se sustituyo el 4 oct) + un unico hilo de trabajo (cola en `cola/estado.json`).
- Buzon IMAP/SMTP: recibe peticiones por correo y responde con las fichas a quien escribe; solo si escribe Adrian o Silvia se
  reparten por catalogador (las de otros catalogadores van a ellos).
- `redactor.py`: redacta con `claude -p` (Claude Code) o con API key. Sesion: `claude_token` (de `claude setup-token`, un año)
  va como CLAUDE_CODE_OAUTH_TOKEN (y se quita ANTHROPIC_API_KEY del entorno); sin sesion, `api_reserva` redacta con la API
  si hay api_key, o la cola se pausa 10 min y reintenta sola, con un correo de aviso a correo_copia. Si el modelo no esta disponible
  (limite de uso, 429/529/503, login) pausa la cola en vez de marcar errores en cascada.
- `extractor.py`, `listas.py`, `catalogar.py`: sacan el texto del envio. En los CSV se usa la columna Created
  (fecha y hora) para elegir el envio correcto de Reuters ("ultimo enviado antes de entrar en MediaCentral + 30 min").
- `situaciones.py` (situaciones), `actos.py` (reconocimiento de actos), `escenas.py` + `entrenar_escenas.py`
  (clasificador de escenas con CLIP ONNX), `paginas_word.py` (medida de paginas: Reuters linea a linea, AP un solo parrafo).
- `mediacentral.py`: rellena MediaCentral (Avid) con Playwright. Doble clic en el item, se guarda solo al pasar al
  siguiente, campos Name / Titulo / Comments / Catalogador aprendidos por fila (el editor solo existe al hacer clic).
  Las restricciones NO se automatizan (proceso complejo con pestañas y desplegables).
- Criterio editorial: `reglas_patrones.md` (reglas de la herramienta, van en la app), `reglas_extra.md` y `ejemplos.md`
  (del usuario, se editan desde el panel, nunca se pisan al actualizar). `criterio.py`: los cambios de Adrian sobre el
  criterio base (editar/quitar/añadir lineas) van en `criterio_cambios.json` (suyo) y se aplican encima al redactar; si una
  version nueva cambia una linea tocada, el cambio queda "suelto" y el panel pregunta.
- Prompt dinamico (6 oct): el system es fijo (criterio + Mis reglas + escritura normal, cacheable); las fichas aprobadas
  van en el user y solo las `ejemplos_por_ficha` (8) mas parecidas al envio (`redactor.elegir_ejemplos`, palabras comunes
  por raiz de 6 letras pesadas por rareza). `aprender.py`: "Pasar al criterio" (el modelo propone sitio, texto y lineas
  que sobran; se aplica con criterio.anadir/quitar) y sugerencias al aprobar una ficha corregida (borrador del modelo en
  `ficha["borrador"]`, cola/sugerencias.json, pestaña Reglas → Sugerencias; nunca se añaden solas).
- Consolidacion (6 oct): una regla de Mis reglas con mas de `reglas_auto_dias` (3) pasa sola al criterio (aprender.consolidar_una,
  cada hora; solo añade, no quita lineas) y sale de Mis reglas; registro en cola/consolidadas.json con Deshacer.
  Salud de las aprobadas (redactor.salud_ejemplos): repetida (otra mas nueva casi igual: no entra), revisar (avisos del
  validador: mitad de peso), sin_uso (30 dias sin elegirse, cola/ejemplos_uso.json), valiosa. Filtro y "Quitar las repetidas".
- `imagenes.py` (6 oct): pestaña Imagenes. Categorias = tipos de acto + propias (`escenas_clases.json`), subir/pegar/mover/
  quitar imagenes (`escenas/<clase>/`), entrenar en segundo plano con `entrenar_escenas.entrenar()` (boton o solo, cada
  10 min si cambio la firma de imagenes, `escenas_entreno.json`). Las imagenes viajan en la copia de datos.
  `escenas_modelo` (6 oct): "ligero" (vision_model_quantized.onnx de Xenova, ~90 MB) por defecto o "completo" (352 MB);
  si el ligero no baja, usa el completo. El npz guarda la variante y no se usa con la otra (se reentrena solo: la firma
  la incluye); cache de vectores por variante. No verificado desde aqui (huggingface bloqueado en el entorno de Claude).
- Cerebro intercambiable (6 oct): `redactor` = claude_code | api | openai. `llamar_openai` (chat/completions, imagenes como
  data URL); con `openai_url` de Azure manda cabecera api-key. Por la jefa (seguridad / IA de la casa); Claude sigue por defecto.
- `consumo.py` (6 oct): cada minuto trafico de red (psutil o /proc/net/dev) y vatios (Pi 5: vcgencmd pmic_read_adc,
  "medido"; si no, reposo+carga*cpu, "estimado") por horas en cola/consumo.json (90 dias); contar_item() al redactar.
  Caja "Consumo" en Admin, `precio_kwh` en Ajustes → Opciones avanzadas → Consumo y cálculos.
- `salud.py` (7 oct): chequeo cada `salud_cada_minutos` (trabajo, redaccion, agencias, buzon, errores nuevos, disco,
  memoria, temperatura); arreglos solos (worker muerto 2 veces: exit 75; disco < 1 GB: borra miniaturas > 14 dias);
  correo a correo_copia solo al cambiar de estado. Diario "sigo vivo" a `salud_hora`; lunes, informe semanal a
  correo_copia + `informe_destinatarios` (aprobadas sin tocar = borrador igual a lo aprobado). cola/salud.json.
- Varias a la vez (8 oct): Worker = hilo del navegador (encargos + extraccion, un solo Chromium); `colas` (3) hilos
  redaccion-N redactan en paralelo (Semaphore de huecos). ESTADO.siguiente_ficha reparte el turno (lote con menos en
  curso, a igualdad el mas antiguo; no repite un numero en marcha). _comprobar_fin cierra el lote una vez (o lo
  devuelve a pendiente si hay pausa). redactor: AVISOS_LLAMADA por hilo, carpeta_trabajo() por hilo, registrar_uso
  con cerrojo; guardar_csv con _CERROJO_CSV. ficha["fase"]: "agencia" mientras la lee el navegador, "redaccion" al pasarla (el panel
  dice "leyendo la agencia" o "redactando"; el log apunta "leida de la agencia en N s"). Pruebas en tests/test_colas.py. OJO: WORKER se crea al importar (CFG
  vacio): colas y huecos se fijan en run(). Sesion de agencia caducada (NeedsLogin/AntiBot): la ficha vuelve a
  pendiente, pausa_agencia_hasta (ESPERA_AGENCIA 10 min, un login o Volver a intentarlo la levantan) y un correo.
- Login automatico (8 oct): `acceso.py` (generico: usuario/contraseña en uno o dos pasos, boton de portada; para
  ante codigo de verificacion; un intento por agencia cada 30 min). Extractor(credenciales=...) lo usa en
  _comprobar_acceso antes de NeedsLogin; config reuters_/ap_/ebu_usuario y _clave (secretos), login_auto.
  Probado solo contra paginas de imitacion (tests/test_acceso.py): falta probarlo en las agencias reales.
  AP sin sesion no redirige: ensena la portada con "please sign in" y un boton (SIN_SESION_RE en _is_login, solo
  en la portada). Reuters: reuters_login() = /login?url64=. Sesion comprobada al arrancar y cada
  comprobar_sesion_horas (2) con la cola quieta (Worker._toca_comprobar); si falla y hay credenciales, pausa +
  correo en vez de abrir la ventana de login. Capturas de los fallos en debug/capturas (30) y
  GET /api/admin/diagnostico (zip con capturas + registro, sin config). Visor en Linux: calidad 45, 1 de cada 2.
  Comprobar sesion (27 nov, Adrian: "que busque item e intente hacerlo"): ademas de la portada abre de verdad
  los 2 ultimos envios hechos de cada agencia (envios_de_prueba: web, no CSV ni copiadas, <=20 dias, con su fecha);
  si no abre ninguno, a la pagina de entrada + _login_auto y otra vez; entra pero siguen sin abrir = sesion buena.
  AP con otra fecha (8 dic, Haiti pedido con el 4/12, AP lo da del 27/11): AP guarda la primera llegada y
  actualiza con el mismo Story No; ya no es NO ENCONTRADO sino aviso (extractor.aviso_fecha_ap). Reuters, igual.
  Anotaciones 15 dic: Horizon de AP (HZ en titular/slug) -> situaciones "horizon", pista PISTA_HORIZON (mas mimo).
  Reuters con numero repetido sin fecha (4869: Cuba en vez de Ucrania): manda el slug del Name de la lista
  (Extractor._por_slug, titulo= en fetch). Criterio: PRINCIPE ENRIQUE, PRINCESA CARLOTA, MERCADILLO DE NAVIDAD.
  Reuters repetido (17 dic, Adrian: "ceñirse siempre al numero y por contexto al name... si va suelto, sin fecha,
  el ultimo"): con Name de lista, tras abrir se comprueba (_encaja); si no es, se prueban los otros dias y si
  ninguno, ALERTA. Suelto sin fecha: el mas reciente, sin comprobar.
  RECENT de Reuters (21 dic, nota del equipo): RECENT en slug o "Recent footage..." -> situaciones "recent",
  meses_que_abarca() de las datelines -> pista "RESUMEN OCTUBRE A DICIEMBRE 2026"; criterio D4. Los de Ucrania y
  Oriente Medio no van a ARCA (se quedan en AP), pero se catalogan igual y sin aviso (Adrian).
  Todo en escritura normal (29 dic, Adrian: «eliminamos todo en mayus for good», «con minusculas me refiero a texto
  normalizado»): pagina, correos (Raspberry y nube), localizadores y MediaCentral, sin ajuste para volver. Fuera
  presentacion, correo_presentacion(_personas), generar_normal, PERSONAS_NORMALIZADO y las casillas; si siguen en un
  config.json no cuentan. Por dentro (validador, ejemplos.md, aprender, fichas.csv, consola y Excel) la ficha sigue en
  mayusculas sin tildes. Localizadores: LOCALIZADORES_MINUSCULA siempre; version 6, los de antes se rehacen.
  Corregir en el panel es sobre lo que se ve: servidor._corregida saca de ahi la version interna. Si el modelo no
  contesta, la normal se hace sin el y queda apuntada en ficha["normal_provisional"] (campos): aviso, boton «Pasar a
  texto normal» y se vuelve a pedir al mandarla por correo.
  WRAP y COMMENT acortado (30 dic, Adrian: "inadmisible"; un WRAP de Cuba salio como lista de nombres): situaciones
  "wrap" -> PISTA_WRAP (VARIOS RESUMEN, COMMENT corto con todos los que hablan en una frase) y no fija el acto.
  acortar_comment junta a los que hablan y comment_roto() rechaza listas de nombres o sin descriptor (se reintenta y, si
  no, queda el largo con su aviso). Si se acorta, la escritura normal del COMMENT se pide otra vez (presentar_normal):
  la que venia era del largo; si falla, NORMAL_PROVISIONAL. La normal se saca al final, tras quitar_rotulos.
  Buzon (24 dic, Adrian: "quitame para todos EXCEPTO PARA MI, lo de que identifique el catalogador... responde
  solo a quien te envie el mail"; "A SILVIA TAMBIEN DEJASELO"): reparte_por_catalogador(p) = es_para_mi(remitente) o
  agenda en correo_reparten (defecto ["Silvia"], por nombre o primera palabra); si no, ninguna
  ficha lleva "para" y todo va en la respuesta al remitente. La nube ya contestaba solo al remitente.
  Timbre al minuto (28 dic, «que revise cada minuto»): nube.ESPERA_RASPBERRY 45 y el timbre a los 45+15 s sin leer
  (antes 90 y 90+30). Hay que volver a pegar nube_timbre.gs en Apps Script.
- Agilidad (9 oct): hilo "copias" (Worker._bucle_copias) copia cada segundo las pendientes que ya estan hechas, sin
  turno ni navegador ni modelo. Al borrar un lote, sus hechas van a cola/archivo_hechas.json (ESTADO.archivo,
  5000 fichas) y ya_hecha busca tambien ahi. Registro "hecha en X s (agencia A s, redaccion R s, ...)".
- Poda de aprobadas (9 oct): redactor.podar_ejemplos retira repetidas, las de "revisar" con avisos graves
  (AVISO_LEVE_RE no cuenta) y sin_uso; nunca las citadas en los # de ejemplos.md (protegidas) ni por debajo de
  MIN_APROBADAS (20). A cola/ejemplos_retirados.json, recuperables. Cada noche tras la copia (poda_aprobadas).
  Arreglado: pedirSalud estaba repetida en el panel (la de Admin pisaba la de Aprobadas); prueba que lo vigila.
- Correcciones y reutilizacion (12 oct): tras extraer, si la ficha no traia fecha se copia con la fecha real de la
  agencia (Reuters sin fecha fuera de ya_hecha_dias ya no se redacta otra vez). ESTADO.aprobada_previa (mismo numero
  en AP/EBU, mismo slug en Reuters) + redactor.cambios_correccion (diff borrador/aprobada) -> bloque "ESTE MISMO
  ENVIO YA SE APROBO ASI" en el prompt. Pista de mudo: SIN SONIDO no en capturas/redes. ficha["slug"] se guarda.
- Reintentos (12 oct): Worker._reintentar devuelve la ficha a pendiente dentro del lote si el fallo casa con
  RECUPERABLE_RE (navegador cerrado, timeout, Claude sin respuesta o a medias), hasta reintentos_auto (2);
  "Volver a intentarlo" pone el contador a 0.
- Buzon y firmas (16 oct): _sin_firma(cuerpo, nombre) corta tambien en despedida sola en su linea (si antes hubo un
  numero), pie de RTVE o linea que empieza por el nombre del remitente; _RUIDO_RE quita [cid:...] (el logo de
  Outlook dio un 9631 falso), enlaces, correos y telefonos. tests/test_buzon.py.
- Reuters por identificador (16 oct): si la busqueda por numero no da candidatos, _buscar_por_id escribe en la
  caja el identificador tag:reuters.com,AAAA:newsml_RW{numero}{ddmmaaaa}RP1 (sin revision: no hace falta),
  fecha pedida o ultimos DIAS_POR_ID (7) dias, tope TOPE_POR_ID 90 s. Abrir /all?id= sin busqueda NO vale
  (Reuters lo borra). Comprobado a mano con 9631: el 13/10 da 1 resultado, otro dia 0.
- Localizadores (6 nov): Comments con LOCALIZADOR(ES) ("TRATAR AGENCIA CON LOCALIZADORES") -> envio["localizadores"]
  (listas.LOCALIZADORES_RE) -> ficha["con_localizadores"] (lista del panel y buzon). Tras redactar,
  redactor.localizadores(datos) -> (locs [{"plano","texto"}], avisos). Desde el 7 nov (v3, por el 5455: 32 planos
  y salieron 5) EL CODIGO lee la estructura: shotlist_planos parte el TEXTO ENTERO (no extraer_script, que cortaba
  Reuters) en planos numerados con la dateline que los precede (Reuters "LUGAR (NOVEMBER 3, 2026) (FUENTE - restr.)",
  RELEASED; AP "Lugar - 3 November 2026"): lugar, fecha DD/MM/AAAA, restriccion (ACCESS ALL no es), SOUNDBITE, quien
  habla, la cita. SOUNDBITES seguidos de ciudadanos (actos.es_ciudadano, sin cargo) en la misma dateline = un item
  "11-12" (TESTIMONIOS DE VOTANTES, sin nombres ni lo que dicen; peticion de Adrian). El modelo solo redacta:
  una linea por ID "ID|LUGAR|PAIS|TEXTO|RESTRICCION" o "ID|NO" (solo planos de imagen; declaraciones y grupos nunca).
  Los ID que faltan (o declaracion con NO) se piden otra vez una vez; si siguen faltando, aviso "Faltan los
  localizadores de los planos ..." y la respuesta cruda en debug/localizadores_<numero>.txt. Lectura tolerante
  ("8.", "|" de mas, ```). Sin planos numerados: el metodo libre de antes (LOCALIZADORES_LIBRE_SYSTEM).
  El codigo compone "Kiev. 12 de octubre de 2026. Texto. [Restricción.]" (fecha_en_letra; el pais entre parentesis
  cuando cambia; restricciones con la tabla de la seccion 5 del criterio). ficha["localizadores_v"]=
  LOCALIZADORES_VERSION: una ficha hecha con otra version se rehace al subir la lista otra vez. Un fallo deja la
  ficha hecha con aviso.
  En el panel: pestaña Localizadores (envios plegables, <details>; los pide a /api/localizadores, que da
  los de TODOS los lotes guardados, no solo los MAX_LOTES_EN_PANEL de Fichas), #localizadores/<lote>/<ficha>, y en
  la ficha un enlace «Ver localizadores» en las notas: ni _ficha_para_fuera (MediaCentral), ni fichas.csv.
  tests/test_localizadores.py. Por correo solo a Adrian (28 dic, «si el correo lo mando yo... me conteste con
  locators... solo yo»): correo.cuerpo_fichas(_html) los añade con los AVISOS (con_avisos = es_para_mi y no
  formal), de la Raspberry o de la nube; la nube solo los saca si escribe Adrian y la fila los pide en Comments.
- Catalogador desconocido por correo (23 nov, «no lo dejes sin contestar»): buzon._de_adjunto llama a
  listas.leer_lista(..., desconocidos_al_remitente=True): la fila de un catalogador que no esta en "catalogadores" se
  hace sin dueño (para "") y va en la respuesta al remitente; nota_adjuntos lo dice (solo si escribe Adrian o
  alguien de correo_reparten, Silvia: a los demas no se les reparte ni se les habla de catalogadores). Desde el panel, como antes
  (se salta, «ya la tiene X»). La nube ya contestaba todo al remitente.
- Varios hablan en el mismo acto (11 nov, «cortito y al pie», «se aplica a todo»): reglas_patrones.md (B, parrafo
  VARIOS HABLAN EN EL MISMO ACTO) y reglas_ligeras.md: una frase con el acto, los que hablan y los temas
  (COMPARECENCIA CONJUNTA DE X, CARGO, CON Y, CARGO, SOBRE ... Y SOBRE ...), nunca una por persona, sin protocolo
  (visita, ceremonia, guardia de honor, saludos); recursos con valor propio siguen primero. actos: descriptor
  COMPARECENCIA CONJUNTA. Localizadores: un localizador (rango) para los que hablan en el mismo acto;
  LOCALIZADORES_VERSION = 5.
- Reglas de localizadores de Adrian (11 nov): reglas_localizadores.md (su texto tal cual; va en el paquete,
  empaquetar.INCLUIR), SOLO para localizadores: no cambia reglas.md/reglas_patrones.md ni nada del NAME/COMMENT. El
  system de redactor.localizadores = _FORMA_LOCALIZADORES (mecanica + AJUSTES DE ADRIAN: votantes seguidos juntos,
  sin nombres pero con lo esencial, DECLARACIONES DE VOTANTES QUE DICEN QUE...) + LOCALIZADORES_SYSTEM (por planos:
  ID|PAIS|CIUDAD|TEXTO|RESTRICCION, rangos 6-8 para juntar planos seguidos, ID|NO solo imagen) o
  LOCALIZADORES_LIBRE_SYSTEM + reglas_localizadores.md + criterio_vigente() entero como referencia. El codigo compone
  (_componer_lineas): País. Ciudad. Fecha. Texto. [Restr.] quitando lo que no cambia (dateline que no es lugar: sin
  pais y el siguiente lo repite), fecha "3 de noviembre de 2026" (Adrian eligio dia en cifra) o "Fecha reciente sin
  especificar" (dateline RECENT), y un item final {"pie": True, "texto": "Restricciones: ..."}; la restriccion del
  plano en "restriccion" (negrita en el panel). Numero solo en el panel (Adrian: al copiar sin numero); en el
  correo a Adrian van sin numero, separados por una linea en blanco.
  LOCALIZADORES_VERSION = 8. Desde el 30 dic (Adrian: «la restriccion a parte... yo pongo un in/out y simplemente sea
  pegar la restriccion»; «en las imagenes fijas o fotos no pongas Sin sonido») la restriccion es un item propio
  {"solo_restriccion": True, "plano": "7-18"}, uno por tramo seguido con la misma y delante de su primer localizador;
  y _sin_sonido_en_fijas quita «Sin sonido.» de fotos, satelite y capturas aunque el modelo lo ponga. Tampoco llevan
  «Imágenes de archivo.» (Adrian: «solo con la fecha vale»; _sin_marca_de_archivo la quita si hay fecha). RELEASED ON en la dateline.
- Casilla «Con localizadores» (11 nov, encima de «Rehacer las ya hechas»): /api/lotes/numeros (JSON localizadores)
  y /api/lotes/lista (Form localizadores) ponen con_localizadores a todas las fichas; sin ella, solo las filas con
  TRATAR AGENCIA CON LOCALIZADORES.
- Miniaturas en el panel (10 nov, peticion de Adrian: «un thumbnail al lado de la nota hecha... o un par», en el
  panel): GET /api/miniatura/<lote>/<ficha>/<n> (n 0-1) sirve dos de los fotogramas ya guardados al redactar
  (ficha["fotogramas"], sin el primero ni el ultimo) solo si actos.siguen_igual (Reuters reutiliza numeros) y solo
  .jpg/.png dentro de miniaturas/ (ruta resuelta), con nosniff. /api/lotes manda miniaturas_n/_v en vez de las
  rutas. panel: .cuerpo-ficha con .fotos-ficha a la derecha (debajo en movil), se quitan si fallan. Sin imagen
  cuando el texto viene de Cont./Comments ni en la nube. tests/test_miniaturas.py.
  Fotogramas (11 nov, 6597 y AP 4696362 salian sin): Extractor.miniaturas, con menos de 3, en AP con la ventana
  lib-video-detail quita el bloqueo sin recargar y repide las <img>; en Reuters _ver_completa; luego hasta
  ESPERA_FOTOGRAMAS_MS (8 s) baja por la pagina cada 500 ms. Si no: linea "[fotogramas] ..." en el registro y copia
  debug/<numero>_sinfotos.* (las VOLCADOS_SIN_FOTOS = 10 ultimas), que van en el zip de Diagnostico (fotogramas/).
  6512 (11 nov, «fotos de otra noticia», quiza de una actualizacion): Reuters coge primero la tira del XML
  (reuters_xml.leer -> imagenes/aspecto; Extractor._fotogramas_xml baja rend:thumbnailgrid con page.request y la
  parte con pillow por el aspecto); si no, de la pagina solo las <img> con numero+fecha (p. ej. 651207112026) en la
  URL, y si ninguna, como antes con linea y copia debug/<n>_fotospagina.*. AP: solo "lib-video-detail img".
  tests/test_fotogramas.py.
- Nube de respaldo (28 oct): nube.pendientes coge, ademas de los +csv, los correos a la direccion normal
  UNSEEN, sin CatalogarRechazado ni CatalogatorNubeNoRespaldo, de entre ESPERA_RASPBERRY (45 s desde el 28 dic; 90 s desde el 10 nov; antes 15 min) y
  RESPALDO_HORAS (24 h) por INTERNALDATE. atender(respaldo=True): si es peticion de alguien permitido con alguna
  fila con texto (Cont./Comments), marca \Seen + CatalogatorNubeRespaldo ANTES de redactar (la Raspberry busca
  UNSEEN: no contesta dos veces) y contesta igual que un +csv; si no, NoRespaldo y sin leer para la Raspberry.
  El timbre suena tambien por correos con adjunto sin leer al minuto (ULTIMO_RESPALDO; hay que volver a pegarlo).
  Requiere la Raspberry con correo_buzon_minutos = 1 (marca leido en la misma vuelta): Adrian pidio «al minuto». Mismos correos;
  solo el aviso de fallo tras dos intentos dice "mas tarde" en vez de "sin el +csv".
- Columna Cont. (27 oct): en las listas de MediaCentral (listas.leer_lista, Raspberry) y en la nube
  (nube.fichas_de_tabla), si la columna «Cont.» trae el texto de la agencia (texto_agencia) manda sobre Comments
  y no se abre la web; si no, Comments; si tampoco, la web como siempre. El envio lleva "columna" y la ficha
  texto_csv_col, para el aviso «sacado de la columna X». Correos sin cambios.
- Catalogator en la nube (17 oct, NUBE.md): .github/workflows/nube.yml corre nube.py en GitHub (el cron de
  10 min es solo respaldo: GitHub lo retrasa 2-6 h). Lo arranca el timbre (27 oct, nube_timbre.gs): Apps Script
  en la cuenta de Gmail de Catalogator, cada minuto busca correos a +csv posteriores a ULTIMO_AVISO (hora del
  ultimo correo avisado) y cambia el texto del issue 64 con GITHUB_TOKEN (fine-grained, solo Issues read/write,
  en Propiedades del script); nube.yml arranca con issues: edited solo si es el 64 y lo cambia el dueño. NUNCA
  una llave con permiso de Actions: workflow_dispatch corre el release.yml de la ref que se pida, y las etiquetas
  viejas tienen la version metida en bash (publicaria lo que quisiera; PC y Raspberry lo instalan). release.yml
  a mano solo corre en main y valida la version (nunca ${{ }} dentro de run). tests/test_nube.py.
  Lee por IMAP (UIDs) los correos de la ultima semana a la direccion +csv (buzon.es_para_nube) sin la marca
  CatalogatorNubeHecho; cada fila del CSV/Excel de MediaCentral (Name + Comments) es una ficha con Comments
  como texto de agencia (menos de 120 caracteres = sin texto, se descarta); detectar situaciones + redactar
  (motor api u openai, 3 hilos) y contesta con correo.enviar_fichas, igual que responder_peticion. Fallo:
  marca CatalogatorNubeFallo y reintenta; al segundo avisa y marca hecho. Lo aprendido llega por cerebro.py:
  la Raspberry se manda cada noche (nube_cerebro, salud.py, tras la poda) "[Catalogación] Cerebro para la
  nube" con cerebro.zip (ejemplos.md, reglas_extra.md, criterio_cambios.json, cola/ejemplos_uso.json y
  config.json sin secretos); la nube usa el ultimo y borra los anteriores de la bandeja. Boton en Admin
  "Mandar a la nube ahora" (/api/admin/nube/cerebro). La Raspberry marca los +csv con CatalogarNube y no los
  toca. Secretos de GitHub: CATALOGATOR_CORREO, CATALOGATOR_CLAVE y CATALOGATOR_CLAUDE_TOKEN (suscripcion:
  Claude Code se instala con npm al hacer falta; _API_KEY u _OPENAI_KEY si se prefiere pagar por uso); sin
  ellos nube.py no hace nada. El registro de Actions es publico: solo cuentas, la salida de los modulos se
  silencia. tests/test_nube.py.
- Robustez (7 oct): copias de seguridad (salud.py: cada noche en copias/, 7; lunes por correo sin config.json ni
  broma; pieza "Copia de seguridad" en Salud). Vuelta atras (catalogator.py): si tras actualizar el servidor no
  arranca, restaurar_anterior() desde _anterior/ y VERSION_MALA para no reinstalarla. Pruebas: tests/ (pytest),
  pruebas.yml en cada PR y paso "Pruebas" en release.yml: si falla, no se publica.
- Aspecto clasico (1 ene 2027, Adrian: «como quedaria con una estetica de win 98? sobria»; «a elegir en Admin»): ajuste
  `aspecto` (normal | clasico), servidor.aspecto() lo pone en `<html data-aspecto>` y al final de la huella, asi las paginas
  abiertas cambian sin recargarse (ponerAspecto). En panel/index.html va al final de la cabeza (`<style id="aspecto-clasico" media="not all">`, se enciende
  solo con "clasico") y un script al final con los adornos. Va por encima de los demas estilos: si se añade algo nuevo al
  panel, mirar tambien como queda ahi. Sin marcas ni iconos de Microsoft. tests/test_panel.py.
- Escritura normal (6 oct): `redactor.fusionar_normal` arma la version en minusculas palabra a palabra (lo que el modelo
  cambia se pasa a minuscula sin el), nunca deja un campo en mayusculas. Antes de mandar se
  genera la version normal si falta (`correo.ASEGURAR_NORMAL` = `Worker.asegurar_normal`).
- Solo texto (6 oct, `agencias_solo_texto`): Network.setBlockedURLs en la pagina de trabajo (video, imagenes, letras,
  medidores; conserva la cache). Se quita al pedir login/antibot y si no hay fotogramas en la pagina.
- Reuters por XML (6 oct, `reuters_xml`): en la ficha abierta se pulsa el boton XML (NewsML-G2) y `reuters_xml.py` saca
  guion, restricciones (usageTerms), duracion, Edit No, version y slug; si falla o el Edit No no cuadra, texto de la pagina.
  Probado con el XML real que mando Adrian y una pagina simulada; falta probarlo en Reuters Connect.
- AP por sus datos (6 oct, `ap_datos`): la pagina de AP recibe /v1/nrsearch/search/item/details con el envio entero
  (script.nitf, rightsline, title=slug, headline, arrivaldatetime, renditions.totalduration, sources); `ap_json.py` lo
  convierte en el texto de la ficha. La busqueda (/v1/nrsearch/search) NO trae el guion. Se sigue abriendo la ficha (la
  peticion de detalles lleva listas de productos de la cuenta; no se imita).
- Admin con contraseña propia (6 oct): `admin_clave_hash` en config.json (pbkdf2), se crea al entrar la primera vez; el
  middleware de servidor.py devuelve 403 "admin bloqueado" a /api/admin/* (salvo direccion, clave, entrar, crear-clave)
  sin desbloquear (8 h por sesion; boton Bloquear). Olvidada: borrar esa linea de config.json. Estado rehecho (cuatro
  piezas de salud, acciones agrupadas, Este equipo, copia, contraseña) y boton "No tocar nunca jamás" (grito sintetizado
  con WebAudio, sin grabaciones, y moonwalk). Ahora "BOTÓN PROHIBIDO", de cristal casi transparente;
  grito y frase cambian cada vez (títulos de canciones + datos de la cola que ya tiene la página).
  Bailarin SVG articulado, 10 etapas (J5 1970 a HIStory 1996, Thriller zombi) y 6 numeros (moonwalk, puntas, giro, inclina,
  zombi, asoma) por distintos lados (figuraMJ/numeroMJ/bailarMJ). Boton: cuadrado con P en la esquina. Clic derecho en el boton:
  panel para subir mp3/gif propios (broma/archivos/, fuera del repo y del zip de la app, viaja en la copia); si hay, se usan.
- Ajustes por secciones (01/01/2027): `admin.CAMPOS` en orden de pantalla; las secciones de `GRUPOS_AVANZADOS` salen plegadas en
  "Opciones avanzadas". Un ajuste nuevo, por defecto, a las avanzadas. No cambiar el nombre de Redacción, Correo ni Agencias: los
  citan los correos de aviso, `catalogator.py` e `instalar_pi.sh`.
- `admin.py`: pestaña Admin (estado, registro en vivo, ajustes de config.json con agenda y Probar correo, historial de
  correos en `cola/correos.jsonl`, estadisticas), reiniciar (sale con codigo 75 y el lanzador lo relanza) y `/local?t=`
  (la ventana de escritorio entra sin clave con el token de CATALOGATOR_TOKEN_LOCAL).
  La direccion de fuera (`tailscale funnel status --json`) sale arriba con boton Copiar y en Admin → Estado con la
  clave, que solo se entrega a peticiones de este PC (sin X-Forwarded-For).

## El exe (lo nuevo)
- `catalogator.py`: lanzador. Abre una ventana de escritorio propia (pywebview + WebView2) con el panel, sin navegador;
  si no puede, la ventana tkinter de antes con el navegador (`--clasica` la fuerza). Desde fuera, Tailscale + clave.
  El navegador de agencias trabaja fuera de la pantalla (`navegador_oculto`, no headless) y se ve y se maneja desde la
  pestaña **Navegador** del panel (`visor.py`: imagen en directo por Page.startScreencast + clics/teclas reenviados; todo lo
  de Playwright lo hace el hilo del Worker en `VISOR.bombear()`). El login de agencias tambien va ahi. "Sacar la ventana
  real" la trae a la pantalla si algo no responde.
  La imagen llega como MJPEG (`/api/visor/directo`, ~20 cuadros/s, ~0,2 s de tecla a imagen); si falla, sondeo.
- Aspecto (4 oct): barra lateral oscura con iconos, cabecera con titulo de seccion, icono propio `catalogator.ico`
  (lo usa catalogator.spec) y pantalla de arranque a juego. EXE_MIN = v2026.10.04.6 por el icono y el arranque. Se baja de GitHub Releases `catalogator-app.zip` y se actualiza solo al abrir.
  La app vive en `%LOCALAPPDATA%\Catalogator\app`; los datos del usuario no se tocan; copia de seguridad en `_anterior/`.
- `empaquetar.py` hace el zip de la app; `catalogator.spec` compila con PyInstaller; `.github/workflows/release.yml`
  compila en Windows al publicar una etiqueta `v*` (o a mano con "Run workflow" indicando la version).
- `EXE_MIN` = version minima del exe que admite esta app.
- El `config.json` NO va dentro del exe (llevaria contraseñas): se crea en el primer arranque con valores por defecto
  y una clave aleatoria, y las actualizaciones no lo sobreescriben.

## Raspberry Pi (5 oct)
Adrian va a pasar Catalogator a una Pi 4 de 4 GB para no depender del PC (correo con numeros → fichas por correo).
`instalar_pi.sh` (rehecho, se lanza con curl | bash): Chromium del sistema, venv, Claude Code, Tailscale, servicio
`catalogator.service` (xvfb-run + `catalogator.py --consola --servicio`, al reiniciar sale con 75 y systemd lo relanza y
actualiza) y `catalogator-noche.timer` (05:10). Datos del PC → Pi con Admin → Estado → Descargar/Cargar copia (los perfiles
del navegador no viajan; en la Pi se inicia sesion en la pestaña Navegador). Guia para Adrian: `RASPBERRY.md`.
OJO: si PC y Pi miran el buzon a la vez, contestan los dos.

## Reglas de trabajo de Adrian (fijas)
- Respuestas en español (en ingles si escribe en ingles, corrigiendo solo gramatica y vocabulario).
- Codigo siempre entero, nunca fragmentos. Varios ficheros = un zip; un solo fichero = suelto.
- Instrucciones tecnicas: comandos exactos + una frase de lo que hace cada uno. Sin jerga densa y sin tono infantil.
- Al cambiar codigo o reglas: dejar todo en su sitio, sin duplicados ni restos que contradigan lo nuevo. Revisar SIEMPRE antes de entregar.
- No sabe programar; tiene Python en Windows.
- GitHub lo lleva Claude de principio a fin: cambios, pull request, unirla a `main` y publicar version (Actions).
  Adrian solo sube lo que existe unicamente en su PC (nunca `config.json`, `cola`, `perfil_*`) y prueba el exe.

## Estado
HECHO: reconocimiento de actos, MediaCentral (doble clic, autoguardado, campos por fila), falsos positivos de KILL,
rotulos y cortesia, Created en CSV, pausa por modelo no disponible, reglas editoriales nuevas (daños, NAME mas corto,
formula de COMMENT, testimonios cortos, visitas, Groenlandia; 5 oct: MODA en el NAME, GUERRA solo para material
de combate (aviso en redactor si sobra o falta), sin nombres de quien llega en photocall/desfile/llegadas salvo reyes
y presidentes relevantes, preposiciones justas en el NAME sin pasar de 65, principio de ruido en la busqueda;
6 oct, por indicacion de su jefa: jefes de Estado y de Gobierno en el NAME siempre CARGO APELLIDO (PRESIDENTE ZELENSKI;
dos del mismo cargo, PRESIDENTES ZELENSKI Y MACRON), y en photocall/llegadas el COMMENT nombra hasta unos seis, no la lista entera), respuestas por correo sin fichas de otros catalogadores,
lanzador Catalogator completo (probado con un servidor GitHub simulado), primera compilacion en GitHub Actions,
panel nuevo, app de escritorio con Admin y criterio editable (4 oct), prompt dinamico, sugerencias aprendidas y pestaña
Imagenes (6 oct; probado en Linux con modelo simulado: el CLIP real no se puede bajar desde el entorno de Claude).

PRIMERA COMPILACION (4 oct): correcta. Release `v2026.10.04` publicada con `Catalogator.exe` (~103 MB, lleva Python,
Playwright, onnxruntime y numpy dentro) y `catalogator-app.zip` (33 ficheros). Avisos sin importancia: `onnx`, `pytest`
y `tzdata` no encontrados (no se usan). Se renombro `main.yml` -> `release.yml` y se subieron checkout@v5 / setup-python@v6
(las versiones anteriores usan Node 20, que GitHub retira). Dentro del exe Playwright NO tiene su Chromium propio
(en modo compilado lo busca dentro del exe): `extractor.py` y `mediacentral.py` abren Chrome o Edge, que si funcionan.
PRIMERA PRUEBA EN EL PC (4 oct): el exe instala y arranca, pero `servidor.py` cae con `No module named 'actos'`:
`actos.py` nunca se subio al repositorio. Ademas `empaquetar.py` dejaba fuera `escenas.py` (excluia el prefijo
"escenas"; ahora "escenas/" y "escenas_"). `empaquetar.py` comprueba ahora que todo lo que se importa esta en el zip
o instalado, y si no, para la compilacion con el nombre del fichero que falta.

## Pendiente
1. Instalar la Raspberry (RASPBERRY.md) cuando Adrian la encuentre; probar alli login en agencias y un correo real.
2. Probar en Windows la version de escritorio (v2026.10.04.6): ventana propia, Admin, criterio editable, pestaña Navegador
   (login de agencias dentro de la app).
   No se puede ver desde Linux: la ventana se probo con un pywebview simulado.
3. Decidir repositorio publico o privado (privado exige token de solo lectura en el exe).
4. CSV: Adrian dijo "ahora no me reconoce los csv, hasta ayer si"; no se pudo reproducir con los tres CSV reales. Falta el mensaje exacto y el fichero.
5. `ejemplos.md` tiene fichas aprobadas que contradicen reglas nuevas (RECURSOS en NAME, SECUELAS): revisar.
6. Limpiar del repositorio ficheros antiguos que `empaquetar.py` mete en el zip (`bueno.py`, `worker.py`, `login.py`, `regla.py`, `volcar.py`, `atajo_catalogar_v46.md`…).
7. Seguridad: regenerar el token de GitHub y la contraseña de aplicación de Gmail que se compartieron antes.
8. Revisar `config.json` del usuario: agenda de documentalistas, `lote_max_envios`, `claude_extra_args: []`.
9. Ideas sueltas: etiquetas de valor frente a VALORAR de AP, idioma de las declaraciones, excepcion de titulos de rango militar.

## Lo que NO se puede comprobar desde el entorno de Claude (Linux)
La compilacion real en Windows y la pantalla real de MediaCentral: se prueban con simulaciones.

## Como mantener este fichero
Al terminar cada tarea: mover lo hecho de "Pendiente" a "Hecho", añadir decisiones nuevas, mantenerlo por debajo de ~100 lineas.
