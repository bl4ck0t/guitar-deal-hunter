# Guitar Hub — Guía de Despliegue Gratis (Render + Supabase + PWA)

Arquitectura híbrida y 100 % gratuita (sin tarjeta de crédito):
- **PC local (Windows)**: ejecuta el scraping de Facebook Marketplace, la extensión de Chrome para Mercado Libre y el análisis masivo con `agy` (Google IA). Luego sincroniza bidireccionalmente con la nube.
- **Producción en la nube (Render Free + Supabase Postgres Free)**: sirve la app protegida con login (usuario + contraseña + cookie firmada `HttpOnly`), guarda tu base de datos de forma durable en Supabase y permite usar IA desde el celular con tu clave gratuita de Google Gemini API (`GEMINI_API_KEY`).
- **App en tu celular (PWA instalable)**: se instala en pantalla de inicio en Android y iPhone, y se actualiza automáticamente cada vez que haces push a la rama `prod`.

---

## 1. Crear repositorio privado en GitHub (`bl4ck0t`)

1. Entra a [github.com/new](https://github.com/new) con tu cuenta **bl4ck0t**.
2. Nombre: `guitar-deal-hunter` · Visibilidad: **Private** · Sin README / sin `.gitignore` (ya están creados localmente).
3. En PowerShell dentro del proyecto:
   ```powershell
   git push -u origin main prod
   ```

---

## 2. Base de datos durable gratis en Supabase

1. Crea una cuenta / proyecto gratis en [supabase.com](https://supabase.com).
2. Ve a **Connect** (barra superior del proyecto) → pestaña **ORMs / Direct / Connection string**.
3. Copia el **Session pooler** URI (puerto `5432`, compatible con IPv4 de Render Free; ejemplo: `postgresql://postgres.<ref>:<TU_CLAVE>@aws-0-us-east-1.pooler.supabase.com:5432/postgres`).
   - *Nota*: Guitar Hub crea la tabla `hub_cloud_state` automáticamente al arrancar.

---

## 3. Clave gratuita de Gemini API (para usar IA desde el celular)

1. Entra a [aistudio.google.com/apikey](https://aistudio.google.com/apikey).
2. Pulsa **Create API key** (tier gratuito de Gemini 2.5 Flash / Flash Lite, suficiente para preguntar, redactar mensajes al vendedor y recalcular notas desde el teléfono).

---

## 4. Desplegar en Render Free (auto-deploy en `prod`)

1. Entra a [dashboard.render.com](https://dashboard.render.com) → **New +** → **Blueprint**.
2. Conecta tu repositorio privado `bl4ck0t/guitar-deal-hunter`.
3. Render leerá automáticamente [`render.yaml`](render.yaml) (Docker, plan **Free**, rama **`prod`**, `autoDeploy: true`).
4. Completa las 4 variables marcadas para ingreso manual:
   - `GUITAR_HUB_USERNAME`: tu usuario (ej. `matias`)
   - `GUITAR_HUB_PASSWORD`: tu contraseña privada *(opcionalmente puedes usar un hash seguro `scrypt$...` en `GUITAR_HUB_PASSWORD_HASH` generándolo con `python -c "from hub.auth import hash_password; print(hash_password('TU_CLAVE'))"`)*.
   - `DATABASE_URL`: el URI de Supabase Session Pooler del paso 2.
   - `GEMINI_API_KEY`: tu clave de Google AI Studio del paso 3.
   - *(Render genera automáticamente `GUITAR_HUB_SESSION_SECRET` y `GUITAR_HUB_SYNC_TOKEN`.)*
5. Pulsa **Apply**. En ~2 minutos tendrás tu URL HTTPS: `https://guitar-hub.onrender.com`.

*(Opcional: para evitar que Render Free duerma tras 15 min sin uso, puedes añadir un monitor gratuito cada 14 min en UptimeRobot apuntando a `https://TU-APP.onrender.com/healthz`.)*

---

## 5. Conectar tu PC con la Nube (Sync bidireccional)

1. En Render → tu servicio `guitar-hub` → **Environment** → copia el valor de `GUITAR_HUB_SYNC_TOKEN`.
2. Abre Guitar Hub en tu PC → pestaña **Ajustes** → sección **Sincronización Nube (App móvil)**:
   - **URL de producción**: `https://TU-APP.onrender.com`
   - **Sync Token**: pega `GUITAR_HUB_SYNC_TOKEN`
   - Marca **Sincronizar automáticamente al terminar cada búsqueda** y guarda.
3. Pulsa **☁ Sincronizar ahora**: subirá tus avisos locales, notas, favoritos, modelos memorizados y miniaturas WebP de Facebook para que las fotos carguen rápido en tu celular.
   - Cada vez que agregues notas, favoritos o cambies un precio desde el celular, tu PC los traerá primero (PULL) antes de subir novedades (PUSH).

---

## 6. Instalar como App en tu celular

- **Android (Chrome)**: abre `https://TU-APP.onrender.com`, inicia sesión → menú `⋮` → **Instalar aplicación** (o el botón **📲 Instalar app** dentro de Ajustes).
- **iPhone (Safari)**: abre `https://TU-APP.onrender.com`, inicia sesión → botón **Compartir** → **Añadir a pantalla de inicio**.

---

## 7. Flujo diario de desarrollo (`main` → `prod`)

Trabaja normalmente en tu PC en la rama `main`. Cuando quieras publicar una mejora a tu celular:

```powershell
.\scripts\deploy-prod.ps1 -Message "descripción de la mejora"
```

El script corre toda la batería de tests locales, sube `main`, promueve a `prod` y hace `git push`. GitHub Actions verifica tests + build Docker, Render despliega en ~1–2 min y tu celular recibe el banner **"Nueva versión de Guitar Hub lista · Actualizar"**.
