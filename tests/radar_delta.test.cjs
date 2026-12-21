const test = require("node:test");
const assert = require("node:assert/strict");
const { createDeviceCache } = require("../hub/static/device-cache.js");

const key = "listings:local", url = "/api/listings?scope=local&sort=score";
const oldTag = 'W/"before"', newTag = 'W/"after"';
const before = [{ id: "a", price: 150 }, { id: "b" }, { id: "c" }];
const after = [{ id: "d" }, { id: "c" }, { id: "a", price: 120 }];
const delta = { base: oldTag, order: ["d", "c", "a"], upserts: [after[0], after[2]] };
const headers = { ETag: newTag, "X-Radar-Delta": "1" };
const partial = (patch = {}) => Response.json({ ...delta, ...patch }, { headers });
const complete = () => Response.json(after, { headers: { ETag: newTag } });

function setup(...steps) {
  const requests = [], stored = new Map();
  const store = {
    get: async (k) => stored.get(k),
    put: async (record) => stored.set(record.key, record),
    clear: async () => stored.clear(),
  };
  const cache = createDeviceCache({
    store,
    request: async (_, options) => {
      requests.push(options.headers);
      return steps.shift()();
    },
    onUnauthorized: () => store.clear(),
  });
  return { cache, requests };
}

test("combina altas, rebajas, avisos retirados y reordenamiento sin modificar la copia visible", async () => {
  const { cache, requests } = setup(() => partial(), () => new Response(null, { status: 304 }));
  await cache.save(key, before, oldTag);
  const seen = [];
  const result = await cache.load(key, url, { onCached: (rows) => seen.push(rows), onFresh: (rows) => seen.push(rows) });
  assert.deepEqual(requests[0], { "If-None-Match": oldTag, "X-Radar-Delta": "1" });
  assert.deepEqual(result.data, after);
  assert.deepEqual(seen, [before, after]);
  assert.deepEqual((await cache.get(key)).data, after);
  const current = await cache.load(key, url);
  assert.equal(requests[1]["If-None-Match"], newTag);
  assert.equal(current.notModified, true);
  assert.deepEqual(current.data, after);
});

test("primer acceso, edición local y recarga forzada piden el array completo", async () => {
  const { cache, requests } = setup(complete, complete, complete);
  await cache.load(key, url);
  await cache.load(key, url, { forceNetwork: true });
  await cache.save(key, before);
  await cache.load(key, url);
  assert.deepEqual(requests, [{}, {}, {}]);
});

test("una base distinta o un cambio incompleto hace un solo reintento sin cabeceras", async () => {
  const corrupt = [
    () => partial({ base: "otra-consulta" }),
    () => partial({ order: ["d", "d", "a"] }),
    () => partial({ order: ["d", "inexistente", "a"] }),
    () => partial({ order: ["c"] }),
    () => partial({ upserts: [after[0], after[0]] }),
    () => new Response("truncado", { headers }),
    () => Response.json(delta),
  ];
  for (const bad of corrupt) {
    const { cache, requests } = setup(bad, complete);
    await cache.save(key, before, oldTag);
    const seen = [];
    const result = await cache.load(key, url, { onFresh: (rows) => seen.push(rows) });
    assert.deepEqual(requests, [{ "If-None-Match": oldTag, "X-Radar-Delta": "1" }, {}]);
    assert.deepEqual(result.data, after);
    assert.deepEqual(seen, [after]);
  }
});

test("un reintento inválido o sin sesión nunca guarda un parche como listado", async () => {
  const { cache, requests } = setup(() => partial({ base: "ajena" }), () => partial());
  await cache.save(key, before, oldTag);
  await assert.rejects(cache.load(key, url), /lista de avisos inválida/);
  assert.equal(requests.length, 2);
  assert.deepEqual((await cache.get(key)).data, before);
  const second = setup(() => partial({ base: "" }), () => new Response(null, { status: 401 }));
  await second.cache.save(key, before, oldTag);
  await assert.rejects(second.cache.load(key, url), /401/);
  assert.equal(await second.cache.get(key), undefined);
});

test("una edición hecha durante la recuperación invalida la lectura completa", async () => {
  const begun = Promise.withResolvers(), done = Promise.withResolvers();
  const { cache } = setup(() => partial({ order: null }), () => { begun.resolve(); return done.promise; });
  await cache.save(key, before, oldTag);
  const reading = cache.load(key, url, { onFresh: () => assert.fail("resultado antiguo") });
  await begun.promise;
  await cache.save(key, [{ id: "local" }]);
  done.resolve(complete());
  assert.equal((await reading).superseded, true);
  assert.deepEqual((await cache.get(key)).data, [{ id: "local" }]);
});
