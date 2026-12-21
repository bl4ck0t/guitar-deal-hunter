// Ejecución sin navegador, red ni dependencia de la caché real del dispositivo.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const origin = "https://hub.invalid";
const revision = "test-45";
const base = "/static/" + revision + "/";
const shell = "guitar-hub-" + revision;
const photos = "guitar-hub-photos-v1";
const source = fs.readFileSync(path.join(__dirname, "../hub/static/sw.js"), "utf8")
  .replaceAll("__APP_VERSION__", revision);
const url = (value) => new URL(value.url || value, origin).href;
const image = (data = "photo") => new Response(data, { headers: { "Content-Type": "image/webp" } });

function worker() {
  const handlers = {};
  const state = { stores: new Map(), network: [], claimed: false, skipped: false };
  function makeStore() {
    const entries = new Map();
    return {
      entries,
      async match(key) { return entries.get(url(key))?.clone(); },
      async put(key, res) { entries.set(url(key), res); },
      async keys() { return [...entries.keys()]; },
      async delete(key) { return entries.delete(url(key)); },
      async addAll(reqs) {
        state.installRequests = reqs;
        for (const req of reqs) entries.set(req.url, new Response(new URL(req.url).pathname));
      },
    };
  }
  state.caches = {
    async open(name) {
      if (!state.stores.has(name)) state.stores.set(name, makeStore());
      return state.stores.get(name);
    },
    async keys() { return [...state.stores.keys()]; },
    async delete(name) { return state.stores.delete(name); },
  };
  state.reply = () => image();
  vm.runInNewContext(source, {
    URL, Request,
    caches: state.caches,
    async fetch(req) { state.network.push(req.url); return state.reply(req); },
    self: {
      location: { origin },
      addEventListener(type, callback) { handlers[type] = callback; },
      async skipWaiting() { state.skipped = true; },
      clients: { async claim() { state.claimed = true; } },
    },
  });
  state.emit = (type, fields = {}) => {
    const waiting = [];
    let response;
    handlers[type]({
      ...fields,
      waitUntil(value) { waiting.push(value); },
      respondWith(value) { response = value; },
    });
    return { response, done: Promise.all(waiting) };
  };
  state.get = (path, overrides = {}) => state.emit("fetch", {
    request: { url: url(path), method: "GET", mode: "cors", headers: new Headers(), ...overrides },
  });
  return state;
}

test("la instalación agrupa HTML, estilos, módulos relativos e iconos de la misma versión", async () => {
  const w = worker();
  await w.emit("install").done;
  assert.equal(w.skipped, false);
  await w.emit("message", { data: "SKIP_WAITING" }).done;
  assert.equal(w.skipped, true);
  const paths = new Set(w.installRequests.map((req) => new URL(req.url).pathname));
  for (const name of ["app.js", "styles.css", "lightbox.css", "index.html", "manifest.webmanifest",
    "device-cache.js", "lightbox.js", "ranking.js", "icon-192.png", "icon-512.png", "apple-touch-icon.png"]) {
    assert.ok(paths.has(base + name), name);
  }
  assert.ok(w.installRequests.every((req) => req.cache === "reload"));
  const home = await w.get("/?start=1", { mode: "navigate" }).response;
  assert.equal(await home.text(), base + "index.html");
  const dependency = new URL("./device-cache.js", url(base + "app.js"));
  assert.equal(await (await w.get(dependency).response).text(), base + "device-cache.js");
  assert.equal(w.network.length, 0);
});

test("un módulo ausente cancela la instalación sin sustituir la versión anterior", async () => {
  const w = worker();
  const cache = await w.caches.open(shell);
  cache.addAll = async () => { throw new Error("404"); };
  await assert.rejects(w.emit("install").done, /404/);
  assert.equal(w.skipped, false);
});

test("activar borra solo versiones anteriores del shell", async () => {
  const w = worker();
  for (const key of ["guitar-hub-old", shell, photos, "otra-app"]) await w.caches.open(key);
  await w.emit("activate").done;
  assert.equal(w.claimed, true);
  assert.deepEqual(await w.caches.keys(), [shell, photos, "otra-app"]);
});

test("una navegación ajena al inicio, las descargas y la API nunca reciben el HTML del inicio", async () => {
  const w = worker();
  await w.emit("install").done;
  for (const path of ["/api/settings", "/download/guitar-hub.apk", "/sw.js", "/healthz", "/no-existe",
    "/static/old/app.js", "/static/app.js", "https://other.invalid/img"]) {
    assert.equal(w.get(path, { mode: "navigate" }).response, undefined, path);
  }
  assert.equal(w.get("/").response, undefined);
  assert.equal(w.get("/img?u=x", { method: "POST" }).response, undefined);
  assert.equal(w.get("/img?u=x", { headers: new Headers({ range: "bytes=1-" }) }).response, undefined);
  assert.equal(w.network.length, 0);
});

test("sin Cache Storage, el inicio, los recursos y las fotos conservan la respuesta de red", async () => {
  const w = worker();
  w.caches.open = w.caches.keys = w.caches.delete = async () => { throw new Error("storage disabled"); };
  await w.emit("install").done;
  await w.emit("activate").done;
  await w.emit("message", { data: "CLEAR_PRIVATE_CACHES" }).done;
  assert.equal(w.claimed, true);
  for (const req of [w.get("/", { mode: "navigate" }), w.get(base + "app.js"), w.get("/img?u=abc")]) {
    assert.equal(await (await req.response).text(), "photo");
    await req.done;
  }
  assert.equal(w.network.length, 3);
});

test("si falla la lectura o la escritura se entrega la foto una sola vez", async () => {
  const w = worker();
  const cache = await w.caches.open(photos);
  cache.match = cache.put = async () => { throw new Error("quota"); };
  const req = w.get("/api/setup/a/foto/1.jpg");
  assert.equal(await (await req.response).text(), "photo");
  await req.done;
  assert.equal(w.network.length, 1);
});

test("espera a terminar la escritura, recorta a 480 fotos y reutiliza la copia", async () => {
  const w = worker();
  const cache = await w.caches.open(photos);
  for (let i = 0; i < 480; i++) cache.entries.set(url("/img?u=" + i), null);
  const write = cache.put;
  const gate = Promise.withResolvers();
  cache.put = async (...args) => { await gate.promise; return write(...args); };
  const key = "/api/trades/14/fotos/detail.jpg";
  const req = w.get(key);
  let finished = false;
  req.done.then(() => { finished = true; });
  assert.equal(await (await req.response).text(), "photo");
  assert.equal(finished, false);
  gate.resolve();
  await req.done;
  assert.equal(cache.entries.size, 480);
  assert.equal(cache.entries.has(url("/img?u=0")), false);
  assert.equal(await (await w.get(key).response).text(), "photo");
  assert.equal(w.network.length, 1);
});

test("una foto tardía no repuebla la caché recién limpiada", async () => {
  const w = worker();
  const cache = await w.caches.open(photos);
  const pending = Promise.withResolvers();
  const started = Promise.withResolvers();
  w.reply = () => { started.resolve(); return pending.promise; };
  const req = w.get("/img?u=123");
  await started.promise;
  await w.emit("message", { data: { type: "CLEAR_PRIVATE_CACHES" } }).done;
  pending.resolve(image());
  await req.done;
  assert.equal(w.stores.has(photos), false);
  assert.equal(cache.entries.size, 0);
});

test("errores, HTML inesperado y respuestas parciales no contaminan la caché", async () => {
  const w = worker();
  for (const code of [200, 206, 503]) {
    w.reply = () => new Response("oops", { status: code, headers: { "Content-Type": "text/html" } });
    for (const req of [w.get("/img?u=x"), w.get(base + "app.js"), w.get("/", { mode: "navigate" })]) {
      assert.equal((await req.response).status, code);
      await req.done;
    }
  }
  assert.equal(w.network.length, 9);
  assert.equal(w.stores.get(photos).entries.size, 0);
  assert.equal(w.stores.get(shell).entries.size, 0);
});
