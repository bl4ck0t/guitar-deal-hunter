# Deal Radar

Radar local: busca Facebook Marketplace y contrasta precios publicados de usados en Reverb/eBay. Interfaz en español, historial de ejecuciones, actualización por URL y evidencia de cada puntuación. El arsenal y análisis anteriores siguen disponibles en otra pestaña.

## Inicio en Windows

Requiere Python 3.11+ y Node.js 20+. En este equipo ya se creó .venv y se instalaron las dependencias y Chromium.

```powershell
# Instalación desde cero
py -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements-lock.txt
.venv/Scripts/python.exe -m playwright install chromium
cd frontend
npm ci
cd ..
# Solo si no existe .env:
Copy-Item .env.example .env
```

**Modo público por defecto: no requiere login ni claves de API.** Facebook, Reverb y eBay se consultan en contextos de navegador nuevos, sin cargar cookies o perfiles guardados. Las credenciales anteriores no intervienen en las búsquedas del radar.

El acceso anónimo de cada sitio puede estar limitado. Los HTTP 401/403/429 y las verificaciones detienen esa fuente; no se eluden controles. La app conserva resultados de las fuentes que funcionen, muestra el motivo del bloqueo y enlaces para abrir las búsquedas públicas. Sin tres referencias válidas no inventa una puntuación.

Prueba real del 5 de septiembre de 2026: Facebook entregó 24 tarjetas sin sesión; Reverb y eBay respondieron 403. Por tanto, la lectura pública de Facebook quedó verificada, pero la obtención real de comparables internacionales sigue limitada por esos bloqueos. Sus parsers se verifican con fixtures, no se presentan como conexiones exitosas.

```powershell
# Servicios en segundo plano, registros *.log
.\start.ps1

# Alternativa en dos terminales:
.venv/Scripts/python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
cd frontend
npm run dev
```

Abre [Deal Radar](http://localhost:5173). El radar no requiere Ollama; el análisis anterior sí.

## Uso y ranking

1. Selecciona categoría e indica marca/modelo: Fender Player Stratocaster. Añade serie, país o variante cuando aparezcan en los títulos.
2. Indica ciudad, presupuesto y CLP/USD. El cambio se guarda con la evaluación; no se actualiza automáticamente.
3. Ajusta la reserva sobre referencia (15% inicial) y reparación estimada.
4. Ejecuta y abre los comparables de cada anuncio.

Se exigen todas las palabras de la consulta y se excluyen accesorios conocidos. Esto no identifica modelos exactamente: variantes distintas pueden compartir título. Se recogen tarjetas; no se inspecciona cada publicación ni se autentican instrumentos.

Se requieren tres comparables. Se descartan valores fuera de 0,5–1,5 veces la mediana y se exigen tres restantes. Dispersión mayor al 80% de la mediana impide puntuar.

```text
referencia = mediana de usados USD × cambio CLP/USD
referencia conservadora = referencia × (1 − reserva% / 100)
diferencia = referencia conservadora − precio local − reparación
diferencia% = diferencia / referencia conservadora × 100
puntuación = diferencia% limitada a [−100, 100] × factor de confianza
```

El factor es 0,8 con cinco valores o más y dispersión ≤40%; en otro caso 0,5. Confianza máxima «media»: son precios publicados, no ventas cerradas. No incluye flete, impuestos ni garantía de reventa. La reserva es configurable; no reemplaza una comparación individual de condición.

Si un proveedor falla se conserva la evidencia del otro. Sin evidencia suficiente hay anuncios sin puntuación. Las fotos son originales de las tarjetas.

**Ver evidencia** muestra fichas internacionales con foto, estado y ubicación declarados, extracto disponible, precio USD y CLP, diferencia directa con Facebook y enlace original. Los datos ausentes se muestran como «sin informar». Los resúmenes se construyen con campos del proveedor, sin inventar características. El envío a Chile e impuestos se indican como no cotizados; no se confunden con el precio base. Los comparables extremos se señalan fuera del rango.

La experiencia es una aplicación aparte con anuncios de Marketplace y comparables; no es un iframe de Facebook ni una extensión que modifique su página.

## Arquitectura y extensión

| Módulo | Responsabilidad |
| --- | --- |
| backend/app/radar/facebook.py | Lectura anónima, scroll, precio CLP y URL canónica |
| backend/app/radar/categories.py | Categorías, exclusiones y coincidencia |
| backend/app/radar/public_market.py | Lectura pública y extracción de usados USD |
| backend/app/radar/pricing.py | Contrato PriceProvider, coordinación y valoración |
| backend/app/radar/api.py | Validación, tareas, historial y consulta |
| backend/app/radar/models.py | Tablas radar_runs y radar_listings |
| frontend/src/components/Radar.jsx | Búsqueda, seguimiento, ranking y evidencia |

Para otra categoría agrega una Category a CATEGORIES: aparecerá en el selector. «Otros objetos» ya usa eBay. Para otro proveedor implementa PriceProvider.search() y registra su instancia en PROVIDERS: entrega precio USD, URL, título, fuente, fecha y base de precio. Para otra fuente local adapta su salida al diccionario de facebook.search() y conéctala en el orquestador.

La base previa no se borra: se crean tablas nuevas con create_all. **No ejecutes la antigua migración 002 sobre datos que quieras conservar:** elimina listings. El radar no la necesita.

Diseñado para una instancia local con un worker y una búsqueda activa. Las tareas viven en el proceso; al reiniciar se marcan fallidas y deben repetirse. Cada URL conserva su última evaluación, no una serie histórica. Un anuncio actualizado pasa a la ejecución más reciente; permanecen los conteos históricos. No se detectan anuncios vendidos o vencidos automáticamente.

## API y pruebas

| Método | Ruta | Función |
| --- | --- | --- |
| GET | /api/radar/config | Categorías y modo público de acceso |
| POST | /api/radar/search | Crea ejecución, devuelve 202 e ID |
| GET | /api/radar/runs | Últimas 20 ejecuciones y errores |
| GET | /api/radar/listings | Ranking; filtros category, run_id, limit |
| PUT | /api/radar/credentials | Guarda claves localmente, sin devolverlas |
| POST | /api/radar/credentials/test/{provider} | Verifica acceso real al proveedor |

[Documentación interactiva](http://localhost:8000/docs). /api/deals y /api/arsenal conservan la funcionalidad anterior; su valoración heredada está separada del radar.

```powershell
.venv/Scripts/python.exe -m unittest discover -s tests -v
cd frontend
npm run build
```

Pruebas con SQLite temporal y proveedores simulados: errores, deduplicación, moneda, OAuth y ranking. No usan tus cuentas ni tu base real. requirements-lock.txt registra versiones verificadas en Windows/Python 3.12.

La integración real depende del acceso anónimo y HTML de cada fuente. Las pruebas simuladas no acreditan conexiones activas. Las utilidades antiguas de credenciales y login permanecen por compatibilidad, pero el radar no las utiliza ni las exige.

