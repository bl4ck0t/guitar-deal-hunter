// Los módulos, el HTML y el CSS se publican juntos bajo una sola revisión.
const VERSION = "__APP_VERSION__";
const CACHE = "guitar-hub-" + VERSION;
const UI_ROOT = "/static/" + VERSION + "/";
const INDEX = UI_ROOT + "index.html";
const PHOTO_CACHE = "guitar-hub-photos-v1";
const MAX_CACHED_PHOTOS = 480;
const STATIC_ASSETS = new Set([
  "index.html", "manifest.webmanifest", "styles.css", "lightbox.css",
  "app.js", "device-cache.js", "lightbox.js", "ranking.js",
  "icon-192.png", "icon-512.png", "apple-touch-icon.png",
].map((file) => UI_ROOT + file));
let photoGeneration = 0;

function isPhotoRequest(pathname) {
  return (
    pathname === "/img" ||
    /^\/api\/setup\/[^/]+\/foto\/[^/]+$/.test(pathname) ||
    /^\/api\/trades\/\d+\/fotos\/[^/]+$/.test(pathname)
  );
}

async function openCache(name) {
  try { return await caches.open(name); }
  catch { return null; }
}

async function install() {
  const cache = await openCache(CACHE);
  if (cache) {
    // addAll es atómico. Si falta un archivo, el navegador conserva la versión activa.
    await cache.addAll(Array.from(STATIC_ASSETS, (path) =>
      new Request(new URL(path, self.location.origin), { cache: "reload" })
    ));
  }
  // La primera instalación se activa sola. Las actualizaciones esperan la acción del usuario.
}

self.addEventListener("install", (event) => event.waitUntil(install()));

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    try {
      const old = (await caches.keys()).filter((k) =>
        k.startsWith("guitar-hub-") && k !== CACHE && k !== PHOTO_CACHE
      );
      await Promise.allSettled(old.map((k) => caches.delete(k)));
    } catch {}
    await self.clients.claim();
  })());
});

self.addEventListener("message", (event) => {
  const type = event.data?.type || event.data;
  if (type === "SKIP_WAITING") event.waitUntil(self.skipWaiting());
  if (type === "CLEAR_PRIVATE_CACHES") {
    photoGeneration++;
    event.waitUntil((async () => {
      try { await caches.delete(PHOTO_CACHE); } catch {}
    })());
  }
});

async function store(cache, req, response, photo) {
  try {
    await cache.put(req, response.clone());
    if (photo) {
      const keys = await cache.keys();
      const extra = keys.length - MAX_CACHED_PHOTOS;
      if (extra > 0) await Promise.all(keys.slice(0, extra).map((k) => cache.delete(k)));
    }
  } catch {
    // Una cuota agotada nunca impide devolver la respuesta de red.
  }
}

async function readThrough(req, key, photo) {
  const generation = photoGeneration;
  const cache = await openCache(photo ? PHOTO_CACHE : CACHE);
  if (cache) {
    try {
      const hit = await cache.match(key);
      if (hit && (!photo || generation === photoGeneration)) return { response: hit };
    } catch {}
  }
  const response = await fetch(req);
  // La raíz en vivo puede pertenecer a la siguiente versión. Solo install guarda el HTML.
  if (!cache || key === INDEX || response.status !== 200 || response.redirected) return { response };
  const type = (response.headers.get("content-type") || "").toLowerCase();
  if (photo && (generation !== photoGeneration || !type.startsWith("image/"))) return { response };
  if (!photo && type.startsWith("text/html")) return { response };
  return { response, saved: store(cache, req, response, photo) };
}

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET" || req.headers.has("range")) return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  const home = req.mode === "navigate" && url.pathname === "/";
  const photo = isPhotoRequest(url.pathname);
  if (!home && !photo && (!STATIC_ASSETS.has(url.pathname) || url.search)) return;

  // La respuesta puede verse de inmediato. El worker sigue vivo hasta terminar la escritura.
  const result = readThrough(req, home ? INDEX : req, photo);
  event.respondWith(result.then(({ response }) => response));
  event.waitUntil(result.then(({ saved }) => saved, () => {}));
});
