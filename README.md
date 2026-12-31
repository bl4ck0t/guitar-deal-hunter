# ✦ Guitar Hub

Tu centro de búsqueda de **guitarras eléctricas usadas en Chile y EE. UU.**: junta avisos de **Facebook Marketplace**, **Mercado Libre**, **Reverb**, **Sweetwater Used** y **Guitar Center Used**, guarda fotos y descripciones, calcula el costo puesto en Chile y las revisa con las suscripciones que ya pagas: **ChatGPT** primero y **Google** de respaldo.

> El proyecto anterior ("Deal Radar", carpetas `backend/` y `frontend/`) sigue intacto. Su README quedó en `README-radar-antiguo.md`.

## Inicio rápido

Doble clic en el acceso directo **Guitar Hub** del escritorio, o en `app/Guitar Hub/Guitar Hub.exe`. Abre en su propia ventana, sin consola ni navegador. Mientras esté abierta (o minimizada) el piloto automático sigue trabajando; al cerrarla, manda lo último al celular y se detiene todo.

- El `.exe` necesita la carpeta `_internal` que está a su lado: para moverlo, mueve la carpeta completa o usa un acceso directo. Los datos se leen de `hub-data/` del proyecto; fuera del proyecto, de `%LOCALAPPDATA%\Guitar Hub\hub-data`.
- Necesita **Codex CLI (`codex`)** iniciado con tu cuenta de ChatGPT, **Antigravity CLI (`agy`)** con tu cuenta Google y el Chromium de Playwright. Si falta Chromium: `.venv\Scripts\python -m playwright install chromium`.
- Si algo falla, el detalle queda en `hub-data/app.log`, con la hora en que se abrió y se cerró y quién la cerró.
- **Si cambias el código**, cierra la app y recompila: `powershell -ExecutionPolicy Bypass -File desktop\build.ps1`.
- Alternativa sin compilar: `GuitarHub.bat` (abre en el navegador, http://127.0.0.1:8765).

### Conectar tus suscripciones

El Hub no usa API keys pagadas: llama a las CLI oficiales con tu propia sesión. En **Ajustes** ves en vivo cuánto queda de cada una (ventanas de 5 horas y semanal) y qué agente la está gastando.

- **ChatGPT**: `codex login` en una terminal, una sola vez. En Ajustes elige **Inteligente · ChatGPT + Gemini**.
- **Google**: **Ajustes → Iniciar sesión en Google** (o `agy login`) y luego **Probar conexión**.
- **Claude**: apagado. Se puede activar en Ajustes como último recurso; gasta la misma cuota que usas para trabajar.

### Qué IA usa cada agente

En modo **Inteligente** todo va primero a ChatGPT, con el modelo más barato que responde bien cada cosa (`PLAN` en `ranker.py`):

| Agentes | Modelo | Por qué |
| --- | --- | --- |
| Portero, puntaje rápido, portadas, mensajes, lectura de permutas, investigador y tasador web | `gpt-6-luna` | Lo masivo: halló lo mismo que los más caros |
| Vistazo a las fotos y observador | `gpt-6.1-terra` | Ve detalles que al más barato se le pasan |
| Evaluador, dudas con fotos, análisis a fondo, identificación, preguntas, recomendaciones, decisión final y permutas | `gpt-6.2-sol` | Lo que juzga o lees tú |
| Vara: calce y nivel de cada modelo | `gpt-6.3-astra` | El que mejor conoce los catálogos; se paga una vez por modelo |

Si ChatGPT se queda sin cuota sigue Gemini. Con menos de 15 % de ChatGPT, ese resto se guarda para lo que pidas tú: lo masivo pasa a Gemini y el trabajo de fondo espera. En modo **Solo Google Gemini** o **Google + Claude vía Google** todo usa tu plan de Google.

### Cómo se revisa cada aviso

De lo más barato a lo más caro; cada capa le ahorra trabajo a la siguiente (`revision.py`):

1. **Reglas** (gratis): qué es, qué modelo dice ser, si acepta permuta y qué pide a cambio.
2. **Portero**: decide lo que el filtro por palabras no reconoce, para que ninguna guitarra se pierda.
3. **Puntaje rápido** del texto y **vara**: calce con tus roles y nivel del modelo, con la misma escala para todos los avisos.
4. **Vistazo**: todas sus fotos en un solo mosaico; dice qué guitarra es, cómo está y cuál es la portada.
5. **A fondo**: ficha del modelo, precio usado afuera y nueva en Chile, y evaluación con sus fotos. Unas pocas por pasada, por importancia (`cola.py`).
6. **Decisión final**: compara las finalistas entre sí.

Un aviso ya revisado solo se vuelve a pagar si cambia algo que importa.

### El trato

En **Mi setup** marcas qué entregarías en permuta y en **Ajustes** el efectivo máximo. `deal.py` calcula, sin IA, con cuál de tus cosas pondrías menos plata por cada guitarra. Con **prioridad a permutas**, las que las aceptan suben y las que quedan fuera de tu tope bajan.

### Por descubrir

`scout.py` elige avisos sin tasar o con precios anómalos que tienen pistas de calidad (marca, código, fotos, puente, año) y caben en tu presupuesto. Cada pasada investiga hasta 4, repartidos entre modelos de buen nivel y posibles gangas. El agente contrasta fotos y descripción; si no puede probar el modelo lo deja como dudoso, anota qué foto pedir y no inventa un precio. No repite el mismo aviso en 14 días salvo que cambie.

### Buscar desde el celular

Con la nube configurada, el PC manda lo nuevo solo: al abrir la app, al terminar cada tarea, a los 5 minutos si editas algo y al cerrarla. Si la nube no contesta, reintenta a los 10 minutos. Se apaga en **Ajustes → Sincronización nube**.

Con **Ajustes → Solicitudes desde el iPhone** activado en el PC, los botones **Buscar nuevas**, **Revisar vigentes** e **Investigar en PC** dejan una solicitud en el servidor. El PC la consulta cada 25 segundos aproximadamente, hace la búsqueda con tu sesión de Facebook y sincroniza el resultado. Si está apagado, la solicitud espera hasta 12 horas y sobrevive a reinicios del servidor.

### Importación EE. UU. → Chile

La pestaña **Importación** reúne guitarras usadas de **Reverb**, **Sweetwater Used** y **Guitar Center Used**:

- **Buscar con Google IA**: usa `search_web` en `agy` para traer avisos reales con enlaces verificados (resolviendo las redirecciones de Google hacia Reverb/Sweetwater/Guitar Center).
- **Agregar manualmente**: pega cualquier enlace HTTPS de Reverb, Sweetwater o Guitar Center con su precio en USD, envío interno opcional, estado y origen.
- **Extensión de Chrome (`extension/`)**: ahora captura también foto en miniatura, estado y envío interno estimado en EE. UU.
- **Simulador aduanero y supuestos editables**:
  - **FOB** = precio USD + envío interno EE. UU. (Reverb por defecto usa el valor editable; Sweetwater/GC suelen ser $0).
  - **CIF** = FOB + flete aéreo Miami → Chile + seguro (%).
  - **Arancel y recargo usado**:
    - Fabricación **USA** con **TLC Chile–EE. UU.** activo → **0 %** (exige declaración de origen).
    - **FOB < US$500** → **0 %** (solo IVA 19 %).
    - Otro origen (Japón, Indonesia, Corea, México, Europa, etc.) ≥ US$500 → **6 % ad valorem + 3 % recargo usado = 9 %**.
  - **IVA 19 %** sobre `CIF + arancel + recargo usado`, más fee courier y agente de aduanas opcional (con aviso cuando FOB ≥ US$1.000).
- **Comparación automática contra Chile**: los precios importados **no contaminan** las medianas locales de Chile, y cada guitarra muestra si ahorras, es similar o sale más cara frente al mercado chileno.
- Cambiar costos de aduana, dólar u origen (`USA · TLC 0%` ↔ `Otro · 9%`) recalcula al instante **sin marcar las guitarras para re-rankear ni ensuciar el historial de bajas de precio**.

### Mercado Libre

Mercado Libre pide iniciar sesión a las visitas automáticas, así que el Hub no lo busca solo: navegas tú con el botón **↻ Mercado Libre** de la portada o desde **Búsquedas** (o con la extensión de Chrome) y el Hub guarda lo que ves y lo puntúa mientras navegas.

## Estructura

```
hub/
  config.py            rutas, defaults Google IA, supuestos importación y CDNs permitidos
  server.py            API FastAPI + interfaz web (+ endpoints /api/ai/* y /api/imports/*)
  ranker.py            instrucciones de cada agente y reparto entre ChatGPT, Gemini y Claude
  provider_balances.py lectura en vivo de las cuotas de ChatGPT, Google y Claude
  imports.py           importación USA, aduanas chilenas (TLC/FOB/IVA), búsqueda IA y cruce con Chile
  jobs.py              tareas en segundo plano y piloto automático
  relevance.py         filtro gratis: guitarra eléctrica, bajo, acústica, equipo u otra cosa
  portero.py           decide lo que ese filtro no reconoce
  scoring.py           puntaje, topes y nombre de cada modelo
  vara.py              calce y nivel de cada modelo, con una sola escala
  mejoras.py           qué cambiarle a cada modelo, cuánto cuesta y cómo queda (pestaña Upgradeables)
  catalogo.py          actualizar todo el catálogo, light o pesado (Opus o Astra)
  skills/              instrucciones de los agentes: luthier.md y potencial.md
  revision.py          reglas gratis y vistazo a las fotos
  cola.py              qué se analiza a fondo primero y cuántas por día
  equipo.py            orquestación del equipo de agentes
  deal.py              cómo conseguirías cada guitarra con tus cosas y tu tope de efectivo
  fichas.py            fichas por modelo, dólar/euro observado (mindicador.cl) y precios
  trade.py             evaluador de permutas con chat y fotos
  misetup.py           tu colección, tasaciones y roles
  scout.py             identificación de avisos sin tasar y posibles gangas
  mobile.py            cola de solicitudes del celular que ejecuta el PC
  ai_bridge.py         turno de IA del celular atendido por ChatGPT en el PC
  radar_cache.py       caché del listado y envío de solo los avisos que cambiaron
  sync.py              copia entre el PC y la nube
  cambios.py           qué vale si cambiaste algo en el PC y en el celular: siempre lo más nuevo
  migrate.py           arreglos de datos que se hacen una vez al abrir una versión nueva
  db.py                SQLite (hub-data/hub.db)
  static/
    app.js             vistas, eventos y estado de la sesión
    ranking.js         selección, filtros, grupos de repetidas y orden por pestaña
    device-cache.js    lecturas de IndexedDB, revalidación HTTP y descarte de respuestas tardías
    lightbox.js        visor de fotos común para avisos, permutas y Mi setup
    sw.js              caché de la interfaz y de las fotos en HTTPS
extension/             extensión Chrome MV3 "Guitar Hub — Capturador"
desktop/               ícono, punto de entrada y build.ps1 del .exe
tests/                 API, reglas del radar, caché e interfaz
```

### PC y móvil

FastAPI sirve los mismos módulos web al escritorio con WebView2 y a la aplicación web móvil. El servidor calcula una revisión a partir de los archivos estáticos. Al añadir un módulo, inclúyelo en `STATIC_ASSETS` de `sw.js` y en la prueba de instalación para que también esté disponible sin conexión.

- El radar filtra antes de agrupar avisos duplicados. Las permutas directas tienen prioridad en tu selección, Permutas y Todas. En Gangas se exige el descuento, en Bajaron una caída real y en 7 y 8 cuerdas el rango correspondiente.
- La API mantiene los datos vigentes. IndexedDB conserva una copia local para lectura y usa un ETag por consulta. El token de sincronización queda fuera de esa copia. El aviso junto al ranking indica cuándo se muestran datos guardados por un problema de conexión. Las notas en borrador solo viven en memoria y se pierden al recargar.
- En HTTPS, el Service Worker conserva la interfaz por revisión y hasta 480 fotos. Una actualización con la app abierta espera la acción del usuario. El escritorio local usa directamente el servidor integrado.
- El visor indica el tamaño recibido en píxeles. En la sincronización, las fotos propias y de permuta pueden reducirse a 1440 px por lado y las portadas de Facebook a 720 px. La ampliación conserva el detalle disponible.

## Pruebas

### Verificación local sin servicios externos

Con el entorno del proyecto, Node 24 y Chromium de Playwright ya disponibles, desde la raíz del repositorio se pueden ejecutar estas pruebas.

```powershell
.\.venv\Scripts\python.exe -B tests\verify_hub_offline.py
node --test tests/service_worker.test.cjs tests/web_state.test.cjs tests/radar_delta.test.cjs
.\.venv\Scripts\python.exe -B tests\ui_device_offline.py
```

El primer comando usa bases temporales y tipos de cambio simulados. El segundo prueba el Service Worker con una caché en memoria y las reglas del cliente. El tercero prueba IndexedDB y la interfaz en Chromium sin ventanas, con respuestas ficticias, dos orientaciones móviles y un tamaño de escritorio. También acepta como argumento la ruta a `_internal/hub/static` de una compilación. Safari en un iPhone físico requiere una comprobación aparte.

### Suite Python habitual

```powershell
.venv\Scripts\python -m unittest discover -s tests -p "test_hub_*.py" -v
```
