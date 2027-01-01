// Pruebas sin dependencias, sin datos de usuario y sin red.
const test = require("node:test");
const assert = require("node:assert/strict");
const { createDeviceCache } = require("../hub/static/device-cache.js");
const { TABS, priceVerdict, applyClientFilters, matchesDeal, rankedRows, rowsInTab, tabCount, sellerRegion, upgrade, role, MAIN, GROUPS } = require("../hub/static/ranking.js");

function fixture(request, onUnauthorized) {
  const entries = new Map();
  const store = {
    get: async (key) => entries.get(key),
    put: async (record) => entries.set(record.key, record),
    clear: async () => entries.clear(),
  };
  return createDeviceCache({ store, request, onUnauthorized });
}

test("una revalidación 304 conserva el resultado y no repinta dos veces", async () => {
  let calls = 0;
  const seen = [];
  const cache = fixture(async (_, options) => {
    assert.equal(options.cache, "no-store");
    assert.equal(options.headers["If-None-Match"], calls ? 'W/"a"' : undefined);
    if (calls++) return new Response(null, { status: 304 });
    return Response.json([1], { headers: { ETag: 'W/"a"' } });
  });
  const render = { onCached: (x) => seen.push(x), onFresh: (x) => seen.push(x) };
  await cache.load("local", "/list", render);
  assert.equal((await cache.load("local", "/list", render)).notModified, true);
  assert.deepEqual(seen, [[1], [1]]);
});

test("un precio abreviado no se juzga como bueno ni como caro", () => {
  const ad = (price, verdict = "buena") => ({ id: String(price), price, kind: "guitarra", ai: { verdict } });
  assert.equal(priceVerdict(ad(650)), "");
  assert.equal(priceVerdict(ad(650000)), "buena");
  assert.equal(priceVerdict(ad(650, "sospechosa")), "sospechosa");
  assert.deepEqual(applyClientFilters([ad(650), ad(650000)], { verdict: "buena" }).map((l) => l.price), [650000]);
});

test("sin red, el refresco forzado usa los datos guardados solo si existen", async () => {
  const cache = fixture(async () => { throw new Error("sin red"); });
  await cache.save("stats", { total: 1 }, "v1");
  const seen = [];
  const res = await cache.load("stats", "/stats", { forceNetwork: true, onCached: (x) => seen.push(x) });
  assert.equal(res.fromOfflineCache, true);
  assert.deepEqual(seen, [{ total: 1 }]);
  await assert.rejects(cache.load("otro", "/stats"), /sin red/);
});

test("separar el token de la copia local no modifica el formulario servido por la API", async () => {
  const settings = { budget: 500, cloud_sync_token: "ejemplo" };
  const cache = fixture(async () => Response.json(settings));
  const result = await cache.load("settings", "/settings");
  assert.deepEqual(result.data, settings);
  assert.deepEqual((await cache.get("settings")).data, { budget: 500 });
  await cache.save("settings", settings);
  assert.deepEqual((await cache.get("settings")).data, { budget: 500 });
  assert.equal(settings.cloud_sync_token, "ejemplo");
});

test("una respuesta 401 invalida la sesión incluso si había datos guardados", async () => {
  const cache = fixture(async () => Response.json({ detail: "expiró" }, { status: 401 }), () => cache.clear());
  await cache.save("setup", [1]);
  await assert.rejects(cache.load("setup", "/setup"), /expiró/);
  assert.equal(await cache.get("setup"), undefined);
});

for (const action of ["guardar", "borrar", "volver a consultar"]) {
  test("una respuesta tardía no puede sobrescribir datos después de " + action, async () => {
    const request = Promise.withResolvers(), started = Promise.withResolvers();
    const cache = fixture(async (url) => {
      if (url === "/actual") return Response.json("actual");
      started.resolve();
      return request.promise;
    });
    const first = cache.load("lista", "/vieja", { onFresh: () => assert.fail("respuesta obsoleta") });
    await started.promise;
    if (action === "guardar") await cache.save("lista", "actual");
    if (action === "borrar") await cache.clear();
    if (action === "volver a consultar") await cache.load("lista", "/actual");
    request.resolve(Response.json("vieja"));
    assert.equal((await first).superseded, true);
    assert.equal((await cache.get("lista"))?.data, action === "borrar" ? undefined : "actual");
  });
}

const listing = { id: "rg", ai_score: 80, title: "Ibanez RG", source: "facebook", price: 900000,
  ai: { fair_price_clp: 1000000, verdict: "buena", decision: "ver", decided_rank: 1 } };
const trade = { ...listing, id: "p", title: "Aristides 080S", source: "permuta", price: 980000,
  ai_score: 94, ai: { fair_price_clp: 1000000, verdict: "buena" } };
const ids = (rows) => rows.map((x) => x.id);

test("el orden es siempre el del puntaje; lo que te ofrecen no se salta Gangas, Nuevas ni las rebajas", () => {
  const rows = [listing, trade];
  assert.deepEqual(ids(rankedRows(rows, "para_mi", {}, true)), ["p", "rg"]);
  assert.deepEqual(ids(rankedRows([{ ...trade, ai_score: 60 }, listing], "para_mi", {}, true)), ["rg", "p"]);
  assert.deepEqual(ids(rankedRows(rows, "para_mi", { sort: "price_asc" }, true)), ["rg", "p"]);
  assert.deepEqual(ids(rowsInTab(rows, "permuta", true)), ["p"]);
  assert.deepEqual(ids(rowsInTab(rows, "gangas", true)), ["rg"]); // incluye exactamente 10%
  assert.deepEqual(rowsInTab(rows, "bajaron", true), []);
  assert.deepEqual(rowsInTab(rows, "nuevas", true), []);
});

test("precio/calidad premia el nivel frente a lo normal a ese precio, sin copias, caras ni dudosas", () => {
  const row = (id, price, niv, ai = {}, extra = {}) => ({ ...listing, id, price, ...extra, ai: { verdict: "buena", fair_price_clp: price * 1.1, level: { niv }, parts: { est: 8, niv: 1 }, ...ai } });
  const rows = [
    row("normal", 1000000, 6), row("buena", 1000000, 8), row("mejor", 600000, 8), row("top", 2600000, 10),
    row("copia", 300000, 10, { price_basis: { otra_version: true } }), row("cara", 600000, 8, { verdict: "cara" }), row("conversable", 400000, 8, { verdict: "conversable", fair_price_clp: 350000 }), row("sin identificar", 400000, 8, { model: "RG (modelo por confirmar)" }),
    row("sospechosamente barata", 600000, 8, { fair_price_clp: 1500000 }), row("no te sirve", 600000, 8, {}, { ai_score: 45 }),
    row("maltratada", 1000000, 8, { parts: { est: 4 } }), row("abreviada", 650, 8), { ...trade, ai: { ...trade.ai, level: { niv: 10 } } }, listing,
  ];
  assert.deepEqual(ids(rankedRows(rows, "calidad", {}, true)), ["mejor", "top", "buena", "no te sirve"]); // sin puntaje mínimo: la floja queda al final
  assert.equal(tabCount(rows, "calidad", true), 4);
});

test("las listas no piden puntaje mínimo y las flojas quedan al final", () => {
  const row = (id, ai_score, price, verdict = "ganga") => ({ ...listing, id, ai_score, price, ai: { verdict, fair_price_clp: 1000000 } });
  const rows = [row("floja", 20, 510000), row("buena", 80, 800000), row("media", 55, 600000), row("sirve", 62, 700000), row("sin datos", 25, 1000000, "sin_datos"), row("estafa", 90, 600000, "sospechosa")];
  assert.deepEqual(ids(rankedRows(rows, "gangas", {}, true)), ["sirve", "buena", "media", "floja"]);
  assert.deepEqual(ids(rankedRows(rows, "para_mi", {}, true)), ["buena", "sirve", "media", "sin datos", "floja"]);
});

test("upgradeables pide buena base, que mejore de verdad, que calce y que alcance; el costo de los upgrades no mueve el orden", () => {
  const row = (id, price, mejora = {}, ai = {}, extra = {}) => ({ ...listing, id, price, ai_score: 65, ...extra,
    ai: { verdict: "buena", fair_price_clp: price * 1.1, level: { niv: 6, cal: 9 }, parts: { est: 8 }, mejora: { base: 7.5, queda: 7.5, costo: 300000, seguro: 3, que: "Pastillas", trae: "de fábrica", ...mejora }, ...ai } });
  const rows = [row("normal", 900000), row("barata", 500000), row("sin leer", 500000, { trae: undefined }), row("salto", 500000, { queda: 8 }), row("sin base", 500000, { base: 6 }), row("no mejora", 500000, { queda: 6.5 }), row("suposición", 500000, { seguro: 1 }),
    row("no calza", 500000, {}, { level: { niv: 6, cal: 4 } }), row("no alcanza", 500000, {}, { trato: { acepta: false, falta: 200000 } }), row("cara", 500000, {}, { verdict: "cara" }),
    row("maltratada", 500000, {}, { parts: { est: 4 } }), row("sin estudiar", 500000, {}, { mejora: undefined }), listing];
  assert.deepEqual(ids(rankedRows(rows, "mejorables", {}, true)), ["salto", "barata", "normal"]);
  assert.equal(tabCount(rows, "mejorables", true), 3);
  const staged = row("etapas", 500000, { etapas: [{ queda: 8, costo: 500000 }, { queda: 8.5, costo: 600000 }], extra: "Clavijas" });
  assert.deepEqual(upgrade(staged).steps.map((s) => [s.name, s.total, Math.round(s.score)]), [["Con pastillas", 800000, 73], ["Con pastillas y trastes nuevos", 1000000, 76], ["Su máximo potencial", 1100000, 79]]);
  staged.ai.mejora.etapas[0].costo = 300000; // ya trae buenos trastes
  assert.deepEqual(upgrade(staged).steps.map((s) => s.name), ["Con pastillas", "Su máximo potencial"]);
  staged.ai.mejora.etapas[0].costo = 500000;
  staged.ai.mejora.etapas[1].costo = 900000; // cuesta casi el doble que la guitarra
  assert.deepEqual(upgrade(staged).steps.map((s) => s.caro), [false, false, true]); // no se esconde: la ficha avisa
  const pricey = row("cara de mejorar", 500000, { costo: 900000 });
  assert.equal(upgrade(pricey).edge, upgrade(row("barata", 500000)).edge);
  const far = row("llega lejos", 900000, { etapas: [{ queda: 8, costo: 500000 }, { queda: 9, costo: 600000 }], extra: "Clavijas" });
  assert.deepEqual(ids(rankedRows([row("barata", 500000), far], "mejorables", {}, true)), ["llega lejos", "barata"]); // arriba la que termina con más nivel
  staged.ai.mejora.extra = "";
  assert.equal(upgrade(staged).steps.length, 2);
});

test("en permutas van primero las de Marketplace", () => {
  const row = (id, source, ai_score) => ({ ...listing, id, source, ai_score, ai: { ...listing.ai, trato: { acepta: true } } });
  assert.deepEqual(ids(rankedRows([row("ml", "mercadolibre", 90), row("fb", "facebook", 60), row("fb2", "facebook", 70)], "permuta", {}, true)), ["fb2", "fb", "ml"]);
});

test("a igual puntaje va primero la decisión final, luego la que pide menos plata", () => {
  const row = (id, pone, extra = {}) => ({ ...listing, id, ai: { ...listing.ai, decision: undefined, decided_rank: undefined, trato: { acepta: true, con: "Gibson", pone }, ...extra } });
  const rows = [row("cara", 700000), row("barata", 100000), row("elegida", 750000, { decided_rank: 2 }), { ...row("baja", 0), ai_score: 79 }];
  assert.deepEqual(ids(rankedRows(rows, "todas", {}, true)), ["elegida", "barata", "cara", "baja"]);
});

test("el filtro de permuta mira si acepta y si alcanza con tu tope de efectivo", () => {
  const row = (id, trato, extra = {}) => ({ ...listing, id, trato, ...extra });
  const rows = [
    row("ok", { acepta: true, con: "Gibson", pone: 500000, falta: 0 }),
    row("lejos", { acepta: true, con: "Gibson", pone: 900000, falta: 100000 }),
    row("calla", { acepta: null, con: "Gibson", pone: 300000, falta: 0 }),
    row("venta", { acepta: false, con: null, pone: 900000, falta: 100000 }),
    row("ofrecida", { acepta: true, ofrecida: true }, { source: "permuta", price: null }),
    row("piden", { acepta: true, ofrecida: true, piden: "J.Custom" }, { source: "permuta" }),
  ];
  const only = (want) => rows.filter((l) => matchesDeal(l, want, 800000)).map((l) => l.id);
  assert.equal(only("").length, rows.length);
  assert.deepEqual(only("acepta"), ["ok", "lejos", "ofrecida", "piden"]);
  assert.deepEqual(only("alcanza"), ["ok", "calla", "ofrecida"]);
  assert.deepEqual(only("ideal"), ["ok", "ofrecida"]);
  assert.equal(matchesDeal({ title: "Fender", description: "Open to trades", source: "reverb", price: 900000 }, "acepta", 800000), true); // aviso de afuera
  assert.equal(matchesDeal({ price: 700000 }, "alcanza", 800000), true); // sin trato calculado manda el precio
  assert.equal(matchesDeal({ price: 900000 }, "alcanza", 800000), false);
});

test("el filtro de precio deja uno o varios juicios, sin cambiar el orden", () => {
  const row = (id, verdict, ai_score) => ({ ...listing, id, ai_score, ai: { ...listing.ai, verdict } });
  const rows = [row("g", "ganga", 60), row("j", "precio_justo", 90), row("c", "cara", 70), { ...listing, id: "sin", ai: null, ai_score: null }];
  assert.deepEqual(ids(applyClientFilters(rows, { verdict: "ganga" }, "local")), ["g"]);
  assert.deepEqual(ids(applyClientFilters(rows, { verdict: "ganga,cara" }, "local")), ["c", "g"]);
  assert.equal(applyClientFilters(rows, { verdict: "" }, "local").length, 4);
});

test("una favorita más cara no esconde una ganga duplicada", () => {
  const rows = [{ ...listing, id: "fav", price: 995000, favorite: true, dup_group: "a" }, { ...listing, dup_group: "a" }];
  for (const tab in TABS) {
    for (const grouped of [true, false]) {
      assert.equal(tabCount(rows, tab, grouped), rankedRows(rows, tab, {}, grouped).length);
    }
  }
  assert.deepEqual(ids(rowsInTab(rows, "todas", true)), ["fav"]);
  assert.deepEqual(ids(rowsInTab(rows, "gangas", true)), ["rg"]);
  assert.deepEqual(ids(rankedRows(rows, "gangas", {}, true)), ["rg"]);
});

test("el conteo revisado manda sobre texto ambiguo y deseos de permuta", () => {
  const rows = [
    { ...listing, description: "Permuto por una de 7 cuerdas" },
    { ...listing, title: "Guitarra 7 cuerdas", seen: { revisado: true, cuerdas: 6 } },
    { ...trade, seen: { revisado: true, cuerdas: 8 } },
  ];
  assert.deepEqual(ids(rowsInTab(rows, "ocho", true)), ["p"]);
  assert.deepEqual(ids(rowsInTab(rows, "siete", true)), []);
  const of = (title, ai = {}) => role({ title, ai });
  assert.equal(of("Schecter C-7 7 cuerdas"), "siete");
  assert.equal(of("Cort KX508MS 8 cuerdas"), "ocho");
  assert.equal(of("Ibanez RG", { seen: { cuerdas: 8 } }), "ocho");
  assert.equal(of("Jackson Rhoads RR3 Floyd Rose"), "uve");
  assert.equal(of("Solar V1.6"), "uve");
  assert.equal(of("Vendo o permuto baritono, permuto por una de 8 cuerdas"), "");
  assert.equal(of("Gibson Explorer"), "explorer");
  assert.equal(of("Ibanez RG550 puente Edge"), "thrasher");
  assert.equal(of("ESP M-II"), "thrasher");
  assert.equal(of("Fender Stratocaster", { seen: { puente: "trémolo" } }), "");
  assert.equal(of("ESP LTD EC-1000", { seen: { puente: "fijo" }, level: { sirve: "Para tu rol «6 cuerdas para tocar dropeado»." } }), "dropeo");
  assert.deepEqual([...MAIN, ...Object.values(GROUPS).flat()].sort(), Object.keys(TABS).sort()); // ninguna lista queda sin cómo abrirla
});

test("la búsqueda tolera tildes y el orden por precio deja montos ficticios al final", () => {
  const rows = [listing, { ...listing, id: "f", price: 1, location: "Viña del Mar" }, { ...trade, price: null }];
  assert.deepEqual(ids(applyClientFilters(rows, { q: "vina RG" }, "local")), ["f"]);
  assert.deepEqual(ids(applyClientFilters(rows, { sort: "price_asc" }, "local")), ["rg", "f", "p"]);
  assert.deepEqual(ids(applyClientFilters(rows, { min_price: 50000 }, "local")), ["rg"]);
});

test("el filtro regional agrupa países del mismo modo que la consulta", () => {
  const german = { ...listing, attributes: { "País vendedor": "de" } };
  assert.equal(sellerRegion(german), "EU");
  assert.equal(sellerRegion({ region: "NZ" }), "AU");
  assert.equal(sellerRegion({ region: "UK" }), "GB");
  assert.deepEqual(ids(applyClientFilters([german, trade], { region: "EU" }, "international")), ["rg"]);
});
