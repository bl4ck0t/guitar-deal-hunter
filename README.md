# ✦ Guitar Hub

Tu centro de búsqueda de **guitarras eléctricas usadas en Chile y EE. UU.**: junta avisos de **Facebook Marketplace**, **Mercado Libre**, **Reverb**, **Sweetwater Used** y **Guitar Center Used**, guarda fotos y descripciones, calcula el costo puesto en Chile y usa tu suscripción de **Google (Antigravity CLI `agy`)** de forma inteligente y eficiente.

> El proyecto anterior ("Deal Radar", carpetas `backend/` y `frontend/`) sigue intacto. Su README quedó en `README-radar-antiguo.md`.

## Inicio rápido

Doble clic en el acceso directo **Guitar Hub** del escritorio, o en `app/Guitar Hub/Guitar Hub.exe`. Abre en su propia ventana, sin consola ni navegador. Mientras esté abierta (o minimizada) el piloto automático sigue trabajando; al cerrarla, se detiene todo.

- El `.exe` necesita la carpeta `_internal` que está a su lado: para moverlo, mueve la carpeta completa o usa un acceso directo. Los datos se leen de `hub-data/` del proyecto; fuera del proyecto, de `%LOCALAPPDATA%\Guitar Hub\hub-data`.
- Necesita **Antigravity CLI (`agy`)** iniciado con tu cuenta Google y el Chromium de Playwright. Si falta Chromium: `.venv\Scripts\python -m playwright install chromium`.
- Si algo falla al abrir, el detalle queda en `hub-data/app.log`.
- **Si cambias el código**, cierra la app y recompila: `powershell -ExecutionPolicy Bypass -File desktop\build.ps1`.
- Alternativa sin compilar: `GuitarHub.bat` (abre en el navegador, http://127.0.0.1:8765).

### Conectar Google (Antigravity CLI)

Guitar Hub llama a la CLI `agy` usando tu sesión de Google — **no necesita API keys aparte** ni suscripciones separadas de Anthropic u OpenAI:

1. En el Hub: **Ajustes → Iniciar sesión en Google** (o `agy login` en terminal).
2. Pulsa **Probar conexión**.
3. En **Cuota de tu plan Google** verás en vivo las ventanas de **5 horas y semanal** de **Google Gemini** y de **Claude vía Google**.

### Enrutamiento eficiente de modelos

En modo **Auto: Google + Claude vía Google** (por defecto):

| Rol / agente | Modelo por defecto | Por qué |
| --- | --- | --- |
| Filtro rápido (lotes de texto) y portadas (miniaturas) | `gemini-4-hydrogen-low` | Máximo ahorro de cuota y baja latencia para alto volumen |
| Observador ciego de fotos y mensajes al vendedor | `gemini-4-hydrogen-medium` | Buena precisión visual y redacción rápida |
| Investigador web, tasador internacional, preguntas y parser de permutas | `gemini-helium-medium` | Búsqueda web sólida (`search_web`) con gasto equilibrado |
| Evaluador, análisis a fondo, contador de cuerdas y recomendaciones | `gemini-helium-high` | Análisis profundo con fotos y fichas |
| Orquestador final y juez de permutas | `claude-opus-5-5-medium` (vía Google si cuota 3p ≥ 10 %) → respaldo automático `gemini-4-neon-high` | Usa lo mejor en decisiones clave y cae solo a Google si se agota la cuota 3p |

En modo **Solo Google Gemini**, todas las tareas usan exclusivamente modelos Gemini. Ante cualquier error de cuota o límite (`429`, `RESOURCE_EXHAUSTED`), el enrutador cae en cascada a un modelo Google más liviano sin botar la tarea.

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

Mercado Libre pide iniciar sesión a las visitas automáticas, así que el Hub no lo busca solo: navegas tú desde **Búsquedas → Abrir ML** (o con la extensión de Chrome) y el Hub guarda lo que ves y lo puntúa mientras navegas.

## Estructura

```
hub/
  config.py            rutas, defaults Google IA, supuestos importación y CDNs permitidos
  server.py            API FastAPI + interfaz web (+ endpoints /api/ai/* y /api/imports/*)
  ranker.py            Antigravity CLI (agy), enrutador con fallback, visión, search_web y prompts
  provider_balances.py lectura en vivo de cuotas desde `agy usage --json`
  imports.py           importación USA, aduanas chilenas (TLC/FOB/IVA), búsqueda IA y cruce con Chile
  jobs.py              tareas en segundo plano y piloto automático
  equipo.py            orquestación del equipo de agentes
  fichas.py            fichas por modelo, dólar/euro observado (mindicador.cl) y precios
  trade.py             evaluador de permutas con chat y fotos
  misetup.py           tu colección, tasaciones y roles
  db.py                SQLite (hub-data/hub.db)
  static/              interfaz web (estética espacial oscura inspirada en Antigravity)
extension/             extensión Chrome MV3 "Guitar Hub — Capturador"
desktop/               ícono, punto de entrada y build.ps1 del .exe
tests/                 pruebas unitarias (test_hub_*.py)
```

## Pruebas

```powershell
.venv\Scripts\python -m unittest discover -s tests -p "test_hub_*.py" -v
```
