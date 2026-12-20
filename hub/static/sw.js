// Guitar Hub PWA Service Worker — caché agresiva de shell + fotos en dispositivo (se limpia al cerrar sesión)
const CACHE = "guitar-hub-__APP_VERSION__";
const PHOTO_CACHE = "guitar-hub-photos-v1";
const MAX_CACHED_PHOTOS = 480;
const STATIC_ASSETS = [
  "/",
  "/manifest.webmanifest",
  "/static/styles.css",
  "/static/app.js",
  "/static/icon-192.png",
  "/static/icon-512.png",
];

function isPhotoRequest(pathname) {
  return (
    pathname === "/img" ||
    /^\/api\/setup\/[^/]+\/foto\/[^/]+$/.test(pathname) ||
    /^\/api\/trades\/\d+\/fotos\/[^/]+$/.test(pathname)
  );
}

async function trimPhotoCache(cache) {
  try {
    const keys = await cache.keys();
    if (keys.length <= MAX_CACHED_PHOTOS) return;
    const extra = keys.length - MAX_CACHED_PHOTOS;
    await Promise.all(keys.slice(0, extra).map((k) => cache.delete(k)));
  } catch {}
}

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE).then((c) => c.addAll(STATIC_ASSETS)).catch(() => {}).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((k) => k.startsWith("guitar-hub-") && k !== CACHE && k !== PHOTO_CACHE)
            .map((k) => caches.delete(k))
        )
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener("message", (event) => {
  const data = event.data;
  if (data === "SKIP_WAITING" || data?.type === "SKIP_WAITING") {
    self.skipWaiting();
    return;
  }
  if (data === "CLEAR_PRIVATE_CACHES" || data?.type === "CLEAR_PRIVATE_CACHES") {
    event.waitUntil(caches.delete(PHOTO_CACHE).catch(() => {}));
  }
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // 1) Fotos (Ofertas /img, Mi setup y Permutas): Cache-First en disco del celular/PC para velocidad instantánea.
  if (isPhotoRequest(url.pathname)) {
    event.respondWith(
      caches.open(PHOTO_CACHE).then(async (cache) => {
        const hit = await cache.match(req);
        if (hit) return hit;
        const res = await fetch(req);
        const ctype = (res.headers.get("content-type") || "").toLowerCase();
        if (res.ok && res.status === 200 && ctype.startsWith("image/")) {
          cache.put(req, res.clone()).then(() => trimPhotoCache(cache)).catch(() => {});
        }
        return res;
      })
    );
    return;
  }

  // 2) API JSON y healthz: los maneja el cliente con IndexedDB + ETag/304.
  if (url.pathname.startsWith("/api/") || url.pathname === "/healthz" || url.pathname.startsWith("/download/")) return;

  // 3) HTML / raíz: stale-while-revalidate para abrir al instante aunque Render esté despertando.
  if (req.mode === "navigate" || url.pathname === "/") {
    event.respondWith(
      caches.open(CACHE).then(async (cache) => {
        const cached = await cache.match("/");
        const net = fetch(req)
          .then((res) => {
            if (res.ok) cache.put("/", res.clone()).catch(() => {});
            return res;
          })
          .catch(() => null);
        return cached || (await net) || caches.match("/");
      })
    );
    return;
  }

  // 4) Assets estáticos (/static/*): Cache-First (cada deploy cambia __APP_VERSION__ y renueva el caché).
  if (url.pathname.startsWith("/static/") || url.pathname === "/manifest.webmanifest") {
    event.respondWith(
      caches.open(CACHE).then(async (cache) => {
        const hit = await cache.match(req);
        if (hit) return hit;
        const res = await fetch(req);
        if (res.ok) cache.put(req, res.clone()).catch(() => {});
        return res;
      })
    );
  }
});
