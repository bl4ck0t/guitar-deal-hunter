import { TABS, MAIN, GROUPS, BAD, dealOf, matchesDeal, realPrice, priceVerdict, worth, upgrade, lastDrop, isNew, isGuitar, isHardware, applyClientFilters, countHiddenDuplicates, tabCount, rankedRows } from "./ranking.js";
import { createDeviceCache } from "./device-cache.js";
import { createLightbox } from "./lightbox.js";

// Guitar Hub — interfaz (JS sin dependencias)
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const clp = (n) => (n == null ? "—" : new Intl.NumberFormat("es-CL", { style: "currency", currency: "CLP", maximumFractionDigits: 0 }).format(n));
const mil = (n) => (Math.abs(n) >= 1e6 ? `$${(Math.abs(n) / 1e6).toLocaleString("es-CL", { maximumFractionDigits: 1 })} M` : `$${Math.round(Math.abs(n) / 1000)} mil`);
const img = (u) => (u ? `/img?u=${encodeURIComponent(u)}` : "");

const VERDICT = {
  ganga: "Ganga", muy_buena: "Muy buen precio", buena: "Buen precio", precio_justo: "Precio justo",
  conversable: "Conversable", cara: "Precio alto", sospechosa: "Sospechosa", sin_datos: "Faltan datos", no_es_guitarra: "No es guitarra",
};
const STAGE = { interesa: "Me interesa", contactado: "Contactado", negociando: "Negociando", visita: "Visita agendada", comprada: "Comprada" };
const SRC = {
  facebook: ["fb", "Facebook"],
  mercadolibre: ["ml", "Mercado Libre"],
  permuta: ["pm", "Te la ofrecen en permuta"],
  reverb: ["rv", "Reverb"],
  sweetwater: ["sw", "Sweetwater"],
  guitarcenter: ["gc", "Guitar Center"],
  thomann: ["th", "Thomann"],
  ebay: ["eb", "eBay"],
  digimart: ["dg", "Digimart"],
  ishibashi: ["is", "Ishibashi"],
  andertons: ["an", "Andertons"],
  musicstore: ["ms", "Music Store"],
  international: ["in", "Internacional"],
};
const LOCAL_SOURCES = new Set(["facebook", "mercadolibre", "permuta"]);
const isInternational = (l) => !LOCAL_SOURCES.has(l?.source);
const isDealsView = (v = state.view) => v === "local" || v === "international";
const displayTitle = (l) => l?.ai?.display_title || l?.ai?.std_name || l?.display_title || l?.title || "";
const CUR_SYM = { USD: "US$", EUR: "€", GBP: "£", JPY: "¥", CAD: "CA$", AUD: "A$", CHF: "CHF " };
const fmtForeign = (amount, currency = "USD") => {
  if (amount == null || !Number.isFinite(Number(amount))) return "";
  const cur = String(currency || "USD").toUpperCase();
  const sym = CUR_SYM[cur] || `${cur} `;
  return `${sym}${Number(amount).toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
};

const defaultFilters = () => ({ q: "", source: "", region: "", brand: "", reach: "", verdict: "", min_price: "", max_price: "", sort: "score", favorites: false, hidden: false, discarded: false, dropped: false, stage: "" });
const GRID_BATCH = 48;

const state = {
  view: "local",
  market: "local",
  filtersByMarket: { local: defaultFilters(), international: defaultFilters() },
  filters: null,
  compare: new Map(), // id → título
  listings: [],
  baseListings: { local: null, international: null },
  detailCache: new Map(),
  noteDrafts: new Map(),
  rawRows: [],
  hardware: [], // Floyds y pastillas: llegan en la misma lista y se ven solo en su pestaña
  visibleRows: [],
  gridRows: [],
  gridShown: 0,
  onPodium: new Set(),
  dedupe: localStorage.dedupe !== "0",
  importRows: [],
  importSearches: [],
  importConfig: null,
  importRate: 950,
  importRatesToUsd: { USD: 1, EUR: 1.09, GBP: 1.27, JPY: 1 / 155, CAD: 0.72, AUD: 0.65, CHF: 1.13 },
  rankTabs: {
    local: localStorage.rankTab_local || localStorage.rankTab || "para_mi",
    international: localStorage.rankTab_international || "para_mi",
  },
  tab: localStorage.rankTab_local || localStorage.rankTab || "para_mi",
  current: null, // aviso abierto en el modal
  photoIdx: 0,
  jobRunning: false,
  lastJobFinished: null,
  loadSeq: 0,
  cloud: false,
  internationalEnabled: false,
  authRequired: false,
  authenticated: true,
  cloudConfigured: false,
  cloudLastSync: "",
  cloudDb: null,
  version: "",
  booted: false,
};
state.filters = state.filtersByMarket[state.market];

let deferredInstallPrompt = null;
let swWaiting = null;
let updateRequested = false;

// ------------------------------------------------------------------ caché local (IndexedDB + ETag/304 + fotos)
const _prewarmedPhotos = new Set();
let photoEpoch = 0;
const { load: apiCached, save: cacheSet, clear: cacheClear } = createDeviceCache({
  onUnauthorized: expireSession,
});

function expireSession(message) {
  state.authenticated = false;
  state.booted = false;
  localStorage.removeItem("ghAuthHint");
  clearAllDeviceCaches();
  showAuthGate(true, message || "Tu sesión expiró. Inicia sesión de nuevo.");
}

async function clearAllDeviceCaches() {
  state.loadSeq++;
  statsSeq++;
  detailSeq++;
  if (!state.authenticated) {
    lightbox.close();
    closeModal();
    closeSetupModal();
    clearTimeout(pollTimer);
    clearTimeout(tradeTimer);
    state.listings = [];
    state.visibleRows = [];
    state.tradeId = null;
    state.mobile = null;
    state.setup = [];
    state.compare.clear();
    state.noteDrafts.clear();
    pending.length = 0;
    $("#trade-input").value = "";
    showPending();
    state.money = null;
    $("#settings-form")?.reset();
    for (const id of ["grid", "podium", "stats", "setup-grid", "trade-chat", "trade-list", "trade-result", "modal-card", "setup-modal-card"]) {
      document.getElementById(id)?.replaceChildren();
    }
  }
  state.baseListings = { local: null, international: null };
  state.detailCache.clear();
  photoEpoch++;
  _prewarmedPhotos.clear();
  await cacheClear();
  try {
    if (navigator.serviceWorker?.controller) {
      navigator.serviceWorker.controller.postMessage({ type: "CLEAR_PRIVATE_CACHES" });
    }
    if ("caches" in window) {
      await caches.delete("guitar-hub-photos-v1").catch(() => {});
    }
  } catch {}
}

function prewarmTopPhotos(rows) {
  if (!Array.isArray(rows) || !rows.length || navigator.connection?.saveData || document.hidden) return;
  const epoch = photoEpoch;
  const urls = [];
  for (const l of rows.slice(0, 32)) {
    const u = l?.photos?.[0];
    if (!u) continue;
    const src = img(u);
    if (!src || _prewarmedPhotos.has(src)) continue;
    _prewarmedPhotos.add(src);
    urls.push(src);
    if (urls.length >= (state.cloud ? 8 : 24)) break;
  }
  if (!urls.length) return;
  const run = () => {
    let idx = 0;
    const worker = async () => {
      while (epoch === photoEpoch && state.authenticated && idx < urls.length) {
        const src = urls[idx++];
        try { await fetch(src, { credentials: "same-origin" }); } catch {}
      }
    };
    const concurrency = state.cloud ? 3 : 2; // el navegador abre 6 conexiones con el PC: deben quedar libres para lo que toques
    for (let i = 0; i < concurrency; i++) worker();
  };
  if (typeof requestIdleCallback === "function") requestIdleCallback(run, { timeout: 2500 });
  else setTimeout(run, 800);
}

function syncBaseListingPatch(updated, { removeIfHidden = false } = {}) {
  if (!updated?.id) return;
  if (state.current?.id === updated.id) detailSeq++;
  const scope = isInternational(updated) ? "international" : "local";
  if (scope === state.market) state.loadSeq++;
  const base = state.baseListings[scope];
  if (Array.isArray(base)) {
    const i = base.findIndex((x) => x.id === updated.id);
    if (removeIfHidden && updated.hidden) {
      if (i >= 0) base.splice(i, 1);
    } else if (i >= 0) {
      Object.assign(base[i], updated);
    } else if (removeIfHidden && !updated.hidden && !updated.attributes?.Vendido) {
      base.push(updated);
    }
    cacheSet(`listings:${scope}`, base, "");
  }
  const inCur = state.listings.find((x) => x.id === updated.id);
  if (inCur) Object.assign(inCur, updated);
  if (state.detailCache.has(updated.id)) {
    Object.assign(state.detailCache.get(updated.id), updated);
  }
}

function showAuthGate(show, errMsg = "") {
  const gate = $("#auth-gate");
  if (!gate) return;
  gate.classList.toggle("hidden", !show);
  document.body.classList.toggle("auth-locked", show);
  const errEl = $("#auth-error");
  if (errEl) {
    errEl.textContent = errMsg || "";
    errEl.classList.toggle("hidden", !errMsg);
  }
  if (show) {
    setTimeout(() => $("#auth-username")?.focus(), 40);
  }
}

function applyRuntimeMode(info) {
  if (!info) return;
  state.desktop = !!info.desktop;
  state.cloud = !!info.cloud;
  state.internationalEnabled = !!info.international_enabled;
  state.authRequired = !!info.auth_required;
  state.cloudConfigured = !!info.cloud_configured;
  state.cloudLastSync = info.cloud_last_sync || "";
  state.cloudDb = info.cloud_db || null;
  state.aiBridgeOnline = info.ai_bridge_online === true;
  paintMobile(state.mobile);
  state.version = info.version || "";
  state.mlLastCapture = info.ml_last_capture || state.mlLastCapture || null;

  document.body.classList.toggle("is-cloud", state.cloud);
  document.body.classList.toggle("intl-off", !state.internationalEnabled);

  // Desactivar pestañas y selector de Internacional cuando está apagado por bandera de entorno.
  $$('.tab[data-view="international"], .tab[data-view="imports"]').forEach((el) => el.classList.toggle("hidden", !state.internationalEnabled));
  $("#market-tabs")?.classList.toggle("hidden", !state.internationalEnabled);
  paintMarketButtons();
  const sub = $("#brand-sub");
  if (sub) {
    sub.textContent = state.cloud
      ? `Chile · Nube${state.version ? ` · ${state.version.slice(0, 7)}` : ""}`
      : state.internationalEnabled
        ? "Chile + Internacional"
        : "Chile";
  }

  // Botón de cerrar sesión cuando hay autenticación activa.
  $("#btn-logout")?.classList.toggle("hidden", !state.authRequired);

  // Adaptación de interfaz en modo Nube (celular / Render) vs Escritorio PC.
  const pcOnly = [
    "#btn-refresh", "#btn-sync-freshness", "#btn-cloud-sync", "#btn-cloud-sync-now",
    "#settings-cloud-fields", "#ext-panel", "#balance-panel", "#btn-rerank-all",
    "#btn-verify-top", "#btn-rank", ".source-helper",
  ];
  if (state.cloud) {
    pcOnly.forEach((sel) => $$(sel).forEach((el) => el.classList.add("hidden")));
    $$("[data-ai-login]").forEach((el) => el.classList.add("hidden"));
    const aiTitle = $("#ai-conn-title");
    const aiDesc = $("#ai-conn-desc");
    if (aiTitle) aiTitle.textContent = "IA en el celular";
    if (aiDesc) aiDesc.textContent = state.aiBridgeOnline
      ? "IA del PC disponible. Gemini puede atender otras tareas y servir de respaldo."
      : "Gemini en la nube. Para usar ChatGPT, habilita las consultas desde el iPhone en Ajustes del PC.";
    const db = state.cloudDb || {};
    const dbErr = db.last_error || "";
    const dbBroken = !db.enabled || !db.ok;
    const pill = $("#cloud-sync-pill");
    if (pill) {
      pill.classList.remove("hidden");
      pill.classList.toggle("err", dbBroken);
      if (!db.enabled) {
        pill.textContent = "⚠ BD temporal";
        pill.title = "Configura DATABASE_URL en Render para persistencia en Supabase Postgres.";
      } else if (!db.ok) {
        pill.textContent = "⚠ Error Supabase";
        pill.title = dbErr || "No se pudo conectar a Supabase Postgres.";
      } else {
        pill.textContent = state.cloudLastSync ? `☁ Sync PC: ${timeAgo(state.cloudLastSync)}` : "☁ Modo Nube";
        pill.title = db.last_saved_at ? `Respaldado en Supabase · ${timeAgo(db.last_saved_at)}` : "Supabase Postgres conectado";
      }
    }
    const dbAlert = $("#cloud-db-alert");
    if (dbAlert) {
      if (!db.enabled) {
        dbAlert.classList.remove("hidden");
        dbAlert.innerHTML = "<b>⚠ Base de datos en modo temporal:</b> falta configurar <code>DATABASE_URL</code> en Render. Si el servidor se reinicia, los avisos se borrarán hasta volver a sincronizar.";
      } else if (!db.ok) {
        dbAlert.classList.remove("hidden");
        dbAlert.innerHTML = `<b>⚠ Sin conexión a Supabase Postgres:</b> los datos no están persistiendo entre despliegues. Revisa la variable <code>DATABASE_URL</code> en Render.${dbErr ? `<br><code>${esc(dbErr)}</code>` : ""}`;
      } else {
        dbAlert.classList.add("hidden");
        dbAlert.innerHTML = "";
      }
    }
    const cStatus = $("#cloud-sync-status");
    if (cStatus) {
      const dbTxt = !db.enabled
        ? "almacenamiento temporal (configura DATABASE_URL)"
        : db.ok
          ? "Supabase Postgres conectado y persistente ✓"
          : `ERROR conectando a Supabase (${dbErr || "revisa DATABASE_URL en Render"})`;
      const syncTxt = state.cloudLastSync ? `Última sincronización desde tu PC: ${timeAgo(state.cloudLastSync)}.` : "Esperando primera sincronización desde tu PC.";
      cStatus.innerHTML = `<b>Modo Nube activo</b> (${esc(dbTxt)}) · versión <code>${esc(state.version || "prod")}</code>.<br>${esc(syncTxt)} En iPhone instala con el botón <b>Instalar en iPhone</b> o Safari → Compartir → <b>Añadir a pantalla de inicio</b>.`;
    }
  } else {
    $("#cloud-sync-pill")?.classList.add("hidden");
    $("#cloud-db-alert")?.classList.add("hidden");
    $("#btn-cloud-sync")?.classList.toggle("hidden", !state.cloudConfigured);
    const syncBtn = $("#btn-cloud-sync-now");
    if (syncBtn) syncBtn.disabled = !state.cloudConfigured || state.jobRunning;
    const cStatus = $("#cloud-sync-status");
    if (cStatus) {
      cStatus.innerHTML = state.cloudConfigured
        ? `Conectado a tu servidor nube.${state.cloudLastSync ? ` Última sincronización: <b>${esc(timeAgo(state.cloudLastSync))}</b>.` : " Pulsa «Sincronizar ahora» para enviar tus ofertas al celular."}`
        : "Sin configurar todavía. Ingresa tu URL de Render y Sync Token en el formulario y guarda para sincronizar tus avisos con tu celular.";
    }
  }
  updateProviderControls();
  updateAiBadges(state.money, state.balances);
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body && typeof opts.body !== "string" ? JSON.stringify(opts.body) : opts.body,
  });
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch {}
    if (res.status === 401 && !path.startsWith("/api/auth/")) {
      expireSession(msg);
    }
    throw new Error(msg);
  }
  return res.json();
}

function toast(msg, err = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (err ? " err" : "");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("hidden"), 4200);
}

function timeAgo(iso) {
  if (!iso) return "";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return "recién";
  if (s < 3600) return `hace ${Math.floor(s / 60)} min`;
  if (s < 86400) return `hace ${Math.floor(s / 3600)} h`;
  const d = Math.floor(s / 86400);
  return d === 1 ? "ayer" : `hace ${d} días`;
}

function scoreColor(s) {
  if (s == null) return "var(--muted)";
  if (s >= 85) return "var(--great)";
  if (s >= 70) return "var(--good)";
  if (s >= 55) return "var(--ok)";
  if (s >= 40) return "var(--fair)";
  return "var(--bad)";
}

function ring(score, lg = false) {
  if (score == null) return `<div class="ring none ${lg ? "lg" : ""}" title="Sin analizar"><b>—</b></div>`;
  return `<div class="ring ${lg ? "lg" : ""}" style="--p:${score};--c:${scoreColor(score)}" title="Puntaje IA"><b>${Math.round(score)}</b></div>`;
}

// Solo en su pestaña: por qué está ahí.
const lvl = (n) => (Math.round(n * 2) / 2).toLocaleString("es-CL");
const upTab = () => state.tab === "mejorables" && !state.filters.discarded;
// En la tarjeta van las etapas en corto y sin costo; en la ficha, lo que se le pone y cuánto cuesta cada una.
const UP_SHORT = { "Con pastillas": "Pastillas", "Con pastillas y trastes nuevos": "+ trastes nuevos", "Su máximo potencial": "Máximo" };
const upSteps = (l, u) => `<div class="up-steps"><span>Hoy trae ${esc(u.trae)}</span>
  ${u.steps.map((s) => `<div title="${esc(s.what)}"><span>${esc(UP_SHORT[s.name])}</span><b>${Math.round(s.score)}</b></div>`).join("")}</div>`;
// El nivel de la guitarra en todas las tarjetas. En «Precio/calidad» ya sale, comparado con lo normal.
function levelChip(l) {
  const niv = l.ai?.level?.niv ?? l.ai?.parts?.niv;
  if (!niv || (state.tab === "calidad" && !state.filters.discarded && worth(l))) return "";
  return `<span class="level-chip" title="Qué tan buena es la guitarra, de 0 a 10, sin mirar el precio ni si te sirve">Nivel ${lvl(niv)}</span>`;
}
function worthChip(l) {
  const u = upTab() ? upgrade(l) : null;
  if (u) return `<span class="reach in" title="Puntaje de hoy y en su máximo potencial. Nivel ${lvl(u.niv)} → ${lvl(u.tope)}">Potencial: ${Math.round(l.ai_score)} → ${Math.round(u.steps.at(-1).score)}</span>`;
  const w = state.tab === "calidad" && !state.filters.discarded ? worth(l) : null;
  return w ? `<span class="reach in" title="Nivel de la guitarra, de 0 a 10, frente al que se consigue normalmente por ${clp(l.price)}. El orden también cuenta su estado.">Nivel ${Math.round(w.level)} · lo normal es ${Math.round(w.usual)}</span>` : "";
}

// Sin confirmar: el aviso de Mercado Libre no ha vuelto a aparecer al recorrerlo.
function unseenChip(l) {
  const seen = l.sin_ver || (l.source === "mercadolibre" && l.last_seen ? l.last_seen.slice(0, 10) : "");
  const days = seen ? Math.floor((Date.now() - Date.parse(seen)) / 864e5) : 0;
  return days >= 7 && !l.attributes?.Vendido
    ? `<span class="price-abbr" title="Mercado Libre se revisa solo cuando lo recorres, y este aviso no aparece desde entonces. Ábrelo para saber si sigue a la venta.">Sin confirmar hace ${days} días</span>` : "";
}

function verdictChip(l) {
  const v = priceVerdict(l);
  const less = v === "conversable" ? l.price - l.ai.fair_price_clp : 0; // cuánto tendría que bajar para quedar en su precio justo
  return v ? `<span class="verdict v-${esc(v)}"${less > 0 ? ` title="Pide ${clp(less)} más de lo que vale. En una guitarra de este precio eso se conversa."` : ""}>${esc(VERDICT[v] || v)}${less > 0 ? ` · bájale ${mil(less)}` : ""}</span>` : "";
}

const sure = (ai) => ["alta", "media"].includes(ai?.price_basis?.certeza); // hay precios reales que respaldan el precio justo
// Cómo la conseguirías: qué entregas y cuánta plata pones. Verde = acepta permuta y te alcanza.
const swapCash = (n) => (n >= 5000 ? `+ ${mil(n)}` : "mano a mano");
function dealChip(l) {
  const deal = dealOf(l), cap = state.money?.budget_max_clp || 0;
  const chip = (cls, text, title = "") => `<span class="reach ${cls}"${title ? ` title="${esc(title)}"` : ""}>${esc(text)}</span>`;
  if (deal?.ofrecida) return deal.piden ? chip("mid", `⇄ Te piden tu ${deal.piden}`, `Hoy no la entregas.${deal.con ? ` Podrías ofrecerle tu ${deal.con} ${swapCash(deal.pone)}` : ""}${deal.falta ? `, que pasa tu tope por ${clp(deal.falta)}` : ""}`) : chip("in", "⇄ Te la ofrecen");
  const over = deal?.falta ? `Pasa tu tope de efectivo por ${clp(deal.falta)}` : "";
  if (deal?.acepta === false && !over && cap && realPrice(l)) return chip("in", "✓ En presupuesto", `Solo venta. Hasta ${clp(cap)} en efectivo`);
  if (deal?.acepta === false) return chip("out", "Solo venta", ["El vendedor no acepta permuta", over].filter(Boolean).join(". "));
  if (deal?.con) return chip(deal.falta ? (deal.acepta ? "mid" : "out") : deal.acepta ? "in" : "maybe", `⇄ ${deal.con} ${swapCash(deal.pone)}`,
    [deal.acepta ? "Acepta permuta" : "No dice si acepta permuta: pregúntale", over].filter(Boolean).join(". "));
  const mine = state.money?.entregas || [], cheap = realPrice(l) && mine.length && mine.every((x) => x.value > l.price); // todo lo tuyo vale más: no hay permuta que hacer
  if (deal?.acepta && !cheap) return chip("in", "⇄ Acepta permuta");
  if (!cap || !realPrice(l)) return "";
  return l.price <= cap ? chip("in", "✓ En presupuesto", `Hasta ${clp(cap)} en efectivo`) : chip("out", "Fuera de presupuesto");
}

const abbrPriceChip = (l, interactive = false) =>
  l.price > 0 && l.price < 10000
    ? (interactive
        ? `<button type="button" class="price-abbr" data-act="price-edit" title="El vendedor escribió el precio abreviado (ej. 650 = $650.000). Haz clic para corregirlo.">✎ Confirmar precio</button>`
        : `<span class="price-abbr" title="Precio abreviado por el vendedor (ej. 650 = $650.000). Ábrelo para corregirlo.">Confirmar precio</span>`)
    : "";

function delta(l) {
  const fair = l.ai?.fair_price_clp;
  if (!fair || !realPrice(l)) return "";
  const pct = Math.round(((l.price - fair) / fair) * 100);
  if (Math.abs(pct) < 2) return ""; // la etiqueta de precio ya lo dice
  const about = sure(l.ai) ? "" : "≈"; // su valor es una estimación: aún no hay ventas comprobadas
  return `<span class="delta ${pct < 0 ? "down" : "up"}" title="Frente a su valor${about ? " estimado: todavía no hay ventas comprobadas de este modelo" : ""}">${about}${pct > 0 ? "+" : ""}${pct}%</span>`;
}

// ------------------------------------------------------------------ vistas
const MARKET_META = {
  local: {
    title: "Ofertas locales",
    placeholder: "Pregunta, compara modelos o pide consejo…",
    chips: [
      "¿Cuáles son las 3 mejores compras hoy en Chile?",
      "¿Cuál podría revender con ganancia?",
      "La mejor para metal bajo $600.000",
      "¿Qué japonesas o coreanas valen la pena?",
    ],
    sources: [
      ["", "Todas"],
      ["facebook", "FB"],
      ["mercadolibre", "ML"],
      ["permuta", "Permutas"],
    ],
  },
  international: {
    title: "Ofertas internacionales",
    placeholder: "Pregunta por una importación o compara…",
    chips: [
      "¿Cuáles son las 3 mejores importaciones hoy?",
      "¿Qué japonesas o europeas valen la pena traer?",
      "¿Cuál tiene mejor costo puesta en Chile?",
      "Compara las mejores de 7 u 8 cuerdas afuera",
    ],
    sources: [
      ["", "Todas"],
      ["reverb", "Reverb"],
      ["sweetwater", "Sweetwater"],
      ["guitarcenter", "GC"],
      ["thomann", "Thomann"],
      ["ebay", "eBay"],
      ["other_intl", "Otras"],
    ],
  },
};

// Dependen de dónde corre la app, y eso se sabe recién cuando contesta el servidor: se pintan al cambiar de vista y también ahí.
function paintMarketButtons() {
  const abroad = state.market === "international";
  $("#btn-ml-top").classList.toggle("hidden", !state.desktop || abroad);
  $("#btn-goto-imports").classList.toggle("hidden", !state.internationalEnabled || !abroad);
  $("#btn-sync-freshness")?.classList.toggle("hidden", state.cloud);
  $("#catalog").classList.toggle("hidden", state.cloud || abroad);
}

function syncMarketChrome() {
  const m = state.market;
  const meta = MARKET_META[m];
  const f = state.filters;
  paintMobile(state.mobile);
  $("#deals-title").textContent = meta.title;
  $$("#market-tabs button").forEach((b) => {
    const on = b.dataset.market === m;
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", String(on));
  });
  paintMarketButtons();
  const syncBtn = $("#btn-sync-freshness");
  if (syncBtn) {
    syncBtn.textContent = m === "international" ? "↻ Actualizar precios" : "↻ Revisar vigentes";
    syncBtn.title = m === "international"
      ? "Consulta en vivo precio y disponibilidad de los avisos internacionales (0 cuota IA)"
      : "Revisa en rotación precios y retira vendidos/eliminados de Facebook (0 cuota IA)";
  }
  $("#ask-q").placeholder = meta.placeholder;
  $("#ask-chips").innerHTML = meta.chips.map((c) => `<button type="button">${esc(c)}</button>`).join("");
  $("#f-source").innerHTML = meta.sources
    .map(([val, label]) => `<button type="button" data-v="${esc(val)}" class="${f.source === val ? "on" : ""}">${esc(label)}</button>`)
    .join("");
  const regEl = $("#f-region");
  regEl.classList.toggle("hidden", m !== "international");
  regEl.value = f.region || "";
  $("#f-q").value = f.q || "";
  $("#f-q-clear")?.classList.toggle("hidden", !f.q);
  if ($("#f-reach")) $("#f-reach").value = f.reach || "";
  $("#f-min").value = f.min_price || "";
  $("#f-max").value = f.max_price || "";
  $("#f-sort").value = f.sort || "score";
  if ($("#f-dedupe")) $("#f-dedupe").checked = !!state.dedupe;
  $("#f-fav").checked = !!f.favorites;
  $("#f-hidden").checked = !!f.hidden;
  $("#f-discarded").checked = !!f.discarded;
  $("#f-dropped").checked = !!f.dropped;
  $("#f-stage").value = f.stage || "";
  updateCsvHref();
}

function updateCsvHref() {
  const m = state.market;
  const b = state.filters?.brand || "";
  const qs = new URLSearchParams({ scope: m });
  if (b) qs.set("brand", b);
  const el = $("#btn-csv");
  if (el) el.href = `/api/export.csv?${qs}`;
}

let qTimer;

function setQuickSearch(value) {
  clearTimeout(qTimer);
  const f = state.filters;
  f.q = value.trim();
  $("#f-q-clear")?.classList.toggle("hidden", !f.q);
  qTimer = setTimeout(() => {
    if (isDealsView() && state.filters === f) loadDeals();
  }, 250);
}

function setView(v) {
  clearTimeout(qTimer);
  if (v === "deals") v = state.market || "local";
  if (!state.internationalEnabled && (v === "international" || v === "imports")) v = "local";
  const prevMarket = state.market;
  state.view = v;
  const deals = isDealsView(v);
  if (deals) {
    state.market = v;
    state.filters = state.filtersByMarket[v];
    state.tab = state.rankTabs[v] || "para_mi";
    if (prevMarket !== v) {
      state.listings = [];
      state.visibleRows = [];
      $("#stats").innerHTML = "";
      $("#btn-rank").textContent = "Rankear pendientes";
      $("#btn-rank").disabled = $("#btn-verify-top").disabled = true;
      $("#dropped-label").textContent = "↓ Bajaron de precio";
      $("#discarded-label").textContent = "Descartados";
      $("#rank-tabs").innerHTML = "";
      $("#rank-hint").textContent = "";
      $("#empty").classList.add("hidden");
      updateRankingStatus("stats", "");
      updateRankingStatus("listings", "");
      $("#podium-wrap").classList.add("hidden");
      $("#podium").innerHTML = "";
      $("#grid").innerHTML = "";
      $("#ask-answer").classList.add("hidden");
      $("#ask-answer").innerHTML = "";
    }
  }
  $$(".tab").forEach((t) => t.classList.toggle("active", t.dataset.view === v));
  $$(".mobile-nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === (deals ? "local" : v)));
  $$(".view").forEach((s) => s.classList.toggle("hidden", s.id !== (deals ? "view-deals" : `view-${v}`)));
  window.scrollTo(0, 0);
  if (deals) { syncMarketChrome(); loadDeals({ revalidate: true }); }
  const load = { searches: loadSearches, settings: loadSettings, imports: loadImports, trades: loadTrades, setup: loadSetup }[v];
  if (load) announce(v, load());
}

// La pestaña que todavía espera sus datos lo dice, y si no llegan también: vacía parece que la app se pegó.
function announce(v, loading) {
  const heading = $(`#view-${v} .page-heading`);
  let note = $(".view-note", heading);
  if (!note) {
    note = document.createElement("div");
    note.className = "view-note";
    note.setAttribute("role", "status");
    heading.append(note);
  }
  const turn = note.turn = (note.turn || 0) + 1;
  const say = (text) => { if (note.turn === turn) note.textContent = text; };
  const slow = setTimeout(() => say("Cargando…"), 400);
  loading.then(() => say(""), () => say("No se pudo cargar. Abre otra vez esta pestaña para reintentar."))
    .finally(() => clearTimeout(slow));
}

// ------------------------------------------------------------------ pestañas del ranking
function tabHint(k) {
  if (k === "gangas") {
    return state.market === "international"
      ? "Puestas en Chile quedan al menos 10% bajo lo que normalmente cuesta importar ese modelo. Primero las que más te sirven, ordenadas por descuento; las de menos puntaje quedan al final."
      : "Están al menos 10% bajo el precio justo en Chile. Primero las que más te sirven, ordenadas por descuento; las de menos puntaje quedan al final.";
  }
  if (k === "revisar") {
    return state.market === "international"
      ? "Sin descripción o sin analizar todavía. Pulsa «Rankear pendientes» para evaluarlas."
      : "Primero las candidatas a investigar. Los avisos fuera de alcance quedan visibles sin gastar cuota en identificarlos.";
  }
  if (k === "todas") {
    return state.market === "international"
      ? "Todas las guitarras eléctricas internacionales guardadas (Reverb global, Japón, Europa, EE. UU. y más)."
      : "Todas las guitarras eléctricas locales guardadas en Chile.";
  }
  return TABS[k]?.[1] || "";
}

const listingBrand = (l) => String(l?.brand || "").trim();

const DEALS = { acepta: "⇄ Aceptan permuta", alcanza: "✓ Me alcanza", ideal: "⇄ Aceptan y me alcanza" };
const matchesReach = (l, want) => matchesDeal(l, want, state.money?.budget_max_clp);

function brandRows(rows = state.listings) {
  const b = state.filters.brand;
  const r = state.filters.reach;
  if (!b && !r) return rows;
  return rows.filter((l) => (!b || listingBrand(l) === b) && matchesReach(l, r));
}

// Juicio del precio: se pueden marcar varios. El número es cuántas hay en la pestaña, con los demás filtros puestos.
const PRICE_KEYS = ["ganga", "muy_buena", "buena", "precio_justo", "conversable", "cara", "sospechosa", "sin_datos"];
const pricesOn = () => new Set((state.filters.verdict || "").split(",").filter(Boolean));
function renderPriceChips() {
  const box = $("#price-chips"), on = pricesOn();
  box.classList.toggle("hidden", Boolean(state.filters.discarded) || hwTab());
  const rows = brandRows(applyClientFilters(state.rawRows, { ...state.filters, verdict: "", sort: "new" }, state.market));
  const chips = PRICE_KEYS.map((key) => {
    const n = tabCount(rows.filter((l) => priceVerdict(l) === key), state.tab, groupTwins());
    if (!n && !on.has(key) && ["sospechosa", "sin_datos"].includes(key)) return "";
    return `<button type="button" class="price-chip p-${key}${on.has(key) ? " on" : ""}" data-price="${key}" aria-pressed="${on.has(key)}" ${n || on.has(key) ? "" : "disabled"}>${esc(VERDICT[key])} <b>${n}</b></button>`;
  }).join("");
  box.innerHTML = chips + (on.size ? `<button type="button" class="price-clear" data-price="">✕ Todos los precios</button>` : "");
}

function togglePrice(key) {
  const on = pricesOn();
  if (!key) on.clear(); else if (!on.delete(key)) on.add(key);
  state.filters.verdict = PRICE_KEYS.filter((k) => on.has(k)).join(",");
  state.listings = applyClientFilters(state.rawRows, state.filters, state.market);
  renderDeals();
}

function renderBrandSelect() {
  const sel = $("#f-brand");
  const clearBtn = $("#f-brand-clear");
  if (!sel) return;
  const counts = new Map();
  for (const l of state.listings) {
    if (!matchesReach(l, state.filters.reach)) continue;
    const b = listingBrand(l);
    if (b) counts.set(b, (counts.get(b) || 0) + 1);
  }
  const brands = [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], "es"));
  const cur = state.filters.brand || "";
  const opts = [`<option value="">🎸 Todas las marcas${brands.length ? ` (${brands.length})` : ""}</option>`];
  if (cur && !counts.has(cur)) {
    opts.push(`<option value="${esc(cur)}">${esc(cur)} (0)</option>`);
  }
  for (const [name, n] of brands) {
    opts.push(`<option value="${esc(name)}">${esc(name)} (${n})</option>`);
  }
  sel.innerHTML = opts.join("");
  sel.value = cur;
  sel.classList.toggle("on", Boolean(cur));
  clearBtn?.classList.toggle("hidden", !cur);
  const askInput = $("#ask-q");
  if (askInput) {
    askInput.placeholder = cur
      ? `Pregunta por tus avisos de ${cur}…`
      : (MARKET_META[state.market]?.placeholder || askInput.placeholder);
  }
  updateCsvHref();
}

function renderActiveFilters() {
  const f = state.filters;
  const dedupeLabel = $("#dedupe-label");
  if (dedupeLabel) {
    const dups = countHiddenDuplicates(brandRows());
    dedupeLabel.textContent = dups ? `Agrupar repetidas (${dups})` : "Agrupar repetidas";
  }
  const moreCount = Number(Boolean(f.favorites)) + Number(Boolean(f.hidden)) + Number(Boolean(f.discarded))
    + Number(Boolean(f.dropped)) + Number(Boolean(f.stage));
  const summary = $("#filter-more-summary");
  if (summary) {
    summary.textContent = moreCount ? `Más filtros (${moreCount})` : "Más filtros";
    summary.classList.toggle("on", moreCount > 0);
  }
  const bar = $("#active-filters");
  if (!bar) return;
  const chips = [];
  if (f.brand) chips.push(["brand", `Marca: ${f.brand}`]);
  if (DEALS[f.reach]) chips.push(["reach", DEALS[f.reach]]);
  if (f.q) chips.push(["q", `Búsqueda: «${f.q}»`]);
  if (f.source) chips.push(["source", `Fuente: ${SRC[f.source]?.[1] || f.source}`]);
  if (f.region && state.market === "international") chips.push(["region", `Región: ${f.region}`]);
  if (f.min_price) chips.push(["min_price", `Desde ${clp(Number(f.min_price))}`]);
  if (f.max_price) chips.push(["max_price", `Hasta ${clp(Number(f.max_price))}`]);
  if (f.favorites) chips.push(["favorites", "★ Favoritos"]);
  if (f.dropped) chips.push(["dropped", "↓ Bajaron de precio"]);
  if (f.stage) chips.push(["stage", `Seguimiento: ${f.stage === "any" ? "Todos" : (STAGE[f.stage] || f.stage)}`]);
  if (f.hidden) chips.push(["hidden", "Ocultos"]);
  if (f.discarded) chips.push(["discarded", "Descartados"]);
  bar.classList.toggle("hidden", chips.length === 0);
  if (!chips.length) { bar.innerHTML = ""; return; }
  bar.innerHTML = chips.map(([k, label]) =>
    `<button type="button" class="af-chip" data-rm-filter="${esc(k)}" title="Quitar este filtro">${esc(label)} <span>✕</span></button>`
  ).join("") + `<button type="button" class="af-clear" data-clear-all-filters>Limpiar todo</button>`;
}

function groupTwins() {
  return state.dedupe && !state.filters.q;
}

const hwTab = () => state.tab === "hardware" && !state.filters.discarded;
const hardwareRows = () => {
  const f = state.filters;
  return applyClientFilters(state.hardware, { ...f, verdict: "", sort: f.sort === "score" ? "new" : f.sort }, state.market);
};

function visible() {
  if (hwTab()) return hardwareRows();
  return rankedRows(brandRows(), state.tab, state.filters, groupTwins());
}

function renderTabs() {
  if (!TABS[state.tab] || (state.tab === "descubrir" && state.market !== "local")) state.tab = "para_mi";
  const off = state.filters.discarded;
  const base = brandRows();
  const nav = $("#rank-tabs");
  if (!nav.childElementCount) {
    for (const key of MAIN) {
      const [label] = TABS[key];
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.tab = key;
      button.setAttribute("role", "tab");
      button.setAttribute("aria-controls", "grid");
      button.append(label, document.createElement("b"));
      nav.append(button);
    }
  }
  for (const button of nav.children) {
    const key = button.dataset.tab;
    const on = !off && key === state.tab;
    button.tabIndex = on || ((off || !MAIN.includes(state.tab)) && button === nav.firstElementChild) ? 0 : -1;
    button.classList.toggle("on", on);
    button.setAttribute("aria-selected", String(on));
    const count = off ? "" : String(key === "hardware" ? hardwareRows().length : tabCount(base, key, groupTwins()));
    if (button.lastElementChild.textContent !== count) button.lastElementChild.textContent = count;
  }
  if (!off) $("#grid").setAttribute("aria-label", TABS[state.tab][0]);
  const more = $("#rank-more"), other = !off && !MAIN.includes(state.tab);
  if (document.activeElement !== more || more.value !== (other ? state.tab : "")) {
    more.innerHTML = `<option value="">Mis roles y más</option>` + Object.entries(GROUPS).map(([name, keys]) => `<optgroup label="${name}">${keys
      .filter((k) => k !== "descubrir" || state.market === "local")
      .map((k) => `<option value="${k}">${esc(TABS[k][0])}${off ? "" : ` (${tabCount(base, k, groupTwins())})`}</option>`).join("")}</optgroup>`).join("");
    more.value = other ? state.tab : "";
  }
  more.classList.toggle("on", other);
  if (off) $("#grid").setAttribute("aria-label", "Descartados");
  const selected = $(".on", nav);
  if (selected) {
    const rect = selected.getBoundingClientRect();
    const bounds = nav.getBoundingClientRect();
    if (rect.left < bounds.left) nav.scrollLeft += rect.left - bounds.left;
    else if (rect.right > bounds.right) nav.scrollLeft += rect.right - bounds.right;
  }
  const brandPrefix = [state.filters.brand && `Solo ${state.filters.brand}`, state.market === "international" && "Internacional"].filter(Boolean).map((x) => `${x} · `).join("");
  $("#rank-hint").textContent = off
    ? `${brandPrefix}Viendo los descartados por el filtro de guitarras eléctricas.`
    : `${brandPrefix}${tabHint(state.tab)}`;
}

function renderScout() {
  const rows = rankedRows(brandRows(), "descubrir", {}, true);
  const show = state.market === "local" && !state.filters.discarded && rows.length && ["descubrir", "revisar"].includes(state.tab);
  $("#scout-bar").classList.toggle("hidden", !show);
  if (!show) return;
  const low = rows.filter((l) => l.scout.bargain).length;
  $("#scout-title").textContent = "Por descubrir · " + rows.length + (low ? " · " + low + " con precio bajo" : "");
  $("#scout-preview").textContent = rows.slice(0, 3).map((l) => displayTitle(l)).join("   ·   ");
  $("#scout-run").textContent = state.cloud ? "Investigar en PC" : "Investigar candidatas";
  $("#scout-run").title = "Revisa una tanda del radar local según tu presupuesto y las pistas disponibles. Puede usar cuota de IA.";
}

function identificationHTML(ai) {
  const r = ai?.identification;
  if (!r) return "";
  const label = r.matched ? "Modelo con ficha" : "Identidad por confirmar";
  const model = [r.marca, r.modelo].filter(Boolean).join(" ");
  const lines = [r.evidencia, r.duda, r.pregunta].filter(Boolean);
  return '<section class="scout-report"><b>' + esc(label + (model ? " · " + model : "")) + "</b>"
    + lines.map((text) => "<p>" + esc(text) + "</p>").join("")
    + "<small>" + esc(r.llm) + " · " + Number(r.photos || 0) + " fotos nítidas · certeza " + esc(r.certeza) + "</small></section>";
}

function renderDeals() { renderBrandSelect(); renderActiveFilters(); renderTabs(); renderPriceChips(); renderScout(); renderPodium(); renderGrid(); }

// ------------------------------------------------------------------ ofertas
function renderStatsData(s, scope = state.market) {
  if (!s || scope !== state.market) return;
  const lc = $("#count-local"), ic = $("#count-international");
  if (lc) lc.textContent = s.by_scope?.local ?? "";
  if (ic) ic.textContent = s.by_scope?.international ?? "";
  const parts = Object.entries(s.by_source || {}).filter(([, n]) => n > 0).sort((a, b) => b[1] - a[1])
    .map(([src, n]) => `${n} ${SRC[src]?.[1] || src}`);
  const num = (n) => Number(n || 0).toLocaleString("es-CL");
  $("#stats").innerHTML = `
    <button type="button" class="stat" data-stat-act="all" title="${esc(parts.join(" · "))}. Clic: ver todos, sin filtros"><b>${num(s.total)}</b> avisos vigentes</button>
    <button type="button" class="stat${state.filters.favorites ? " active" : ""}" data-stat-act="fav" title="Ver solo tus favoritos"><b>${num(s.favorites)}</b> favorito${s.favorites === 1 ? "" : "s"}</button>
    <span class="stat">${scope === "international" ? "Última captura" : "Última búsqueda"} <b>${s.last_run ? timeAgo(s.last_run) : "nunca"}</b></span>`;
  const btn = $("#btn-rank");
  btn.textContent = s.pending ? `✦ Rankear pendientes (${s.pending})` : "✦ Todo rankeado";
  btn.disabled = !s.pending || state.jobRunning;
  $("#dropped-label").textContent = `↓ Bajaron de precio (${s.dropped})`;
  $("#btn-verify-top").disabled = !s.ranked || state.jobRunning;
  $("#discarded-label").textContent = `Descartados (${s.discarded})`;
}

let statsSeq = 0;
let rankingQuery = "";
const rankingStatus = { listings: "", stats: "" };

function updateRankingStatus(part, message) {
  rankingStatus[part] = message;
  const el = $("#deals-freshness");
  if (!el) return;
  el.textContent = [rankingStatus.listings, rankingStatus.stats].filter(Boolean).join(" ");
  el.classList.toggle("hidden", !el.textContent);
}

async function loadStats(scope = state.market, { forceNetwork = false } = {}) {
  if (scope !== state.market) return;
  const seq = ++statsSeq;
  const isCurrent = () => seq === statsSeq && scope === state.market;
  const warning = "No se pudieron actualizar los totales.";
  try {
    const result = await apiCached(`stats:${scope}`, `/api/stats?scope=${encodeURIComponent(scope)}`, {
      forceNetwork, isCurrent,
      onCached: (s) => { if (isCurrent() && !$("#stats").innerHTML) renderStatsData(s, scope); },
    });
    if (!isCurrent() || result.superseded) return;
    if (!result.fromOfflineCache) renderStatsData(result.data, scope);
    updateRankingStatus("stats", result.fromOfflineCache ? warning : "");
  } catch {
    if (isCurrent()) updateRankingStatus("stats", warning);
  }
}

async function loadDeals({ revalidate = false, forceNetwork = false } = {}) {
  const scope = state.market;
  const f = state.filters;
  // Favoritos y seguimiento incluyen vendidos. La lista base de avisos vigentes no los contiene.
  const special = Boolean(f.hidden || f.discarded || f.favorites || f.stage);
  const qs = new URLSearchParams({ scope, sort: "score" });
  for (const key of ["hidden", "discarded", "favorites", "stage"]) {
    if (f[key]) qs.set(key, f[key]);
  }
  const query = qs.toString();
  const changed = query !== rankingQuery;
  rankingQuery = query;
  const paint = (rows) => {
    state.rawRows = rows.filter((l) => !isHardware(l));
    state.hardware = rows.filter(isHardware);
    state.listings = applyClientFilters(state.rawRows, state.filters, scope);
    renderDeals();
  };
  const base = state.baseListings[scope];
  if (!special && Array.isArray(base)) {
    paint(base);
    // Un filtro local puede aprovechar una actualización en curso de la misma lista.
    // Al salir de Ocultos o Favoritos sí hay que descartar la respuesta anterior.
    if (!revalidate && !forceNetwork && !changed) return;
  } else if (changed) {
    state.listings = [];
    state.visibleRows = [];
    $("#grid").innerHTML = "";
    $("#podium-wrap").classList.add("hidden");
    $("#empty").classList.add("hidden");
    renderActiveFilters();
    renderTabs();
  }
  const seq = ++state.loadSeq;
  const isCurrent = () => seq === state.loadSeq && scope === state.market;
  const stats = loadStats(scope, { forceNetwork });
  const slow = setTimeout(() => {
    if (isCurrent()) updateRankingStatus("listings", state.listings.length
      ? "Estos son los avisos guardados en este dispositivo. Buscando cambios…"
      : "Conectando con el servidor. Puede tardar cerca de un minuto si estaba en pausa.");
  }, 2000);
  const saved = "No se pudieron actualizar los avisos. Se muestran los datos guardados.";
  try {
    if (special) {
      const rows = await api(`/api/listings?${query}`);
      if (!isCurrent()) return;
      paint(rows);
      updateRankingStatus("listings", "");
    } else {
      const result = await apiCached(`listings:${scope}`, `/api/listings?${query}`, {
        forceNetwork, isCurrent,
        onCached: (rows) => {
          if (!isCurrent() || Array.isArray(state.baseListings[scope])) return;
          state.baseListings[scope] = rows;
          paint(rows);
        },
      });
      if (!isCurrent() || result.superseded) return;
      if (!result.fromOfflineCache && !(result.notModified && Array.isArray(base)) && result.data !== state.baseListings[scope]) {
        state.baseListings[scope] = result.data;
        paint(result.data);
        prewarmTopPhotos(state.listings);
      }
      updateRankingStatus("listings", result.fromOfflineCache ? saved : "");
    }
  } catch {
    if (!isCurrent()) return;
    const partial = special && !f.hidden && !f.discarded && Array.isArray(base);
    if (partial) paint(base);
    const message = partial ? "No se pudo consultar el historial. Solo se muestran avisos vigentes guardados."
      : !special && Array.isArray(state.baseListings[scope]) ? saved : "No se pudieron cargar los avisos. Vuelve a intentarlo.";
    updateRankingStatus("listings", message);
  } finally {
    clearTimeout(slow);
    await stats;
  }
}

function importLinks() {
  const query = ($("#import-custom-q").value || "").trim();
  const region = ($("#import-region")?.value || "").trim().toUpperCase();
  const min = Math.max(0, Number($("#import-min").value) || 0);
  const max = Math.max(min + 1, Number($("#import-max").value) || 3000);
  const brands = [["ibanez", "Ibanez"], ["charvel", "Charvel"], ["jackson", "Jackson"], ["esp", "ESP"], ["schecter", "Schecter"], ["fender", "Fender"], ["gibson", "Gibson"], ["solar", "Solar"], ["strandberg", "Strandberg"], ["kiesel", "Kiesel"], ["mayones", "Mayones"], ["caparison", "Caparison"], ["carvin", "Carvin"], ["fgn", "FGN"], ["music man", "Music Man"]];
  const brand = brands.find(([needle]) => query.toLowerCase().includes(needle))?.[1];
  const sw = new URL("https://www.sweetwater.com/used/gear/electric-guitars");
  if (brand) sw.searchParams.append("brands[0]", brand);
  const cleanQuery = query.toLowerCase().replace(/guitarras?\s+eléctricas?|electric guitars?/g, "").trim();
  if (cleanQuery && (!brand || cleanQuery !== brand.toLowerCase())) sw.searchParams.set("query", query);
  sw.searchParams.set("price_ranges[0]", `$${Math.floor(min)} to $${Math.max(min, Math.ceil(max) - 1)}`);
  const gc = new URL("https://www.guitarcenter.com/Used/Electric-Guitars.gc");
  gc.searchParams.set("facetChangeCategory", "Electric Guitars");
  gc.searchParams.set("range", `price:${Math.floor(min)}-${Math.ceil(max)}`);
  if (query) gc.searchParams.set("Ntt", query);
  const rv = new URL("https://reverb.com/marketplace");
  if (query) rv.searchParams.set("query", query);
  rv.searchParams.set("product_type", "electric-guitars");
  rv.searchParams.set("condition", "used");
  rv.searchParams.set("price_min", String(Math.floor(min)));
  rv.searchParams.set("price_max", String(Math.ceil(max)));
  rv.searchParams.set("currency", "USD");
  const rvRegMap = { US: "US_CON", JP: "JP", EU: "EUR_EU", GB: "GB", CA: "CA", AU: "AU" };
  if (rvRegMap[region]) rv.searchParams.set("item_region", rvRegMap[region]);
  const th = new URL("https://www.thomannmusic.com/search_dir.html");
  th.searchParams.set("sw", query || "electric guitar");
  const dg = new URL("https://www.digimart.net/search");
  dg.searchParams.set("category12Id", "101");
  if (query) dg.searchParams.set("keywordAnd", query);
  const ish = new URL("https://store.ishibashi.co.jp/ec/srDispProductListProductLink/doProductLink/1/1/A/0/10/0");
  if (query) ish.searchParams.set("keyword", query);
  const eb = new URL("https://www.ebay.com/sch/i.html");
  eb.searchParams.set("_nkw", query ? `${query} electric guitar` : "electric guitar");
  eb.searchParams.set("LH_ItemCondition", "3000");
  if (min > 0) eb.searchParams.set("_udlo", String(Math.floor(min)));
  if (max > 0) eb.searchParams.set("_udhi", String(Math.ceil(max)));
  const an = new URL("https://www.andertons.co.uk/search");
  an.searchParams.set("search", query || "electric guitar");

  $("#import-sweetwater").href = sw.href;
  $("#import-guitarcenter").href = gc.href;
  $("#import-reverb").href = rv.href;
  if ($("#import-thomann")) $("#import-thomann").href = th.href;
  if ($("#import-digimart")) $("#import-digimart").href = dg.href;
  if ($("#import-ishibashi")) $("#import-ishibashi").href = ish.href;
  if ($("#import-ebay")) $("#import-ebay").href = eb.href;
  if ($("#import-andertons")) $("#import-andertons").href = an.href;
}

function updateCalc() {
  const box = $("#calc-result");
  if (!box) return;
  const rawPrice = Math.max(0, Number($("#calc-usd").value) || 0);
  const rawShip = Math.max(0, Number($("#calc-us-ship").value) || 0);
  const currency = ($("#calc-currency")?.value || "USD").toUpperCase();
  const route = $("#calc-route")?.value || "courier";
  const fxToUsd = Number(state.importRatesToUsd?.[currency]) || 1;
  const priceUsd = rawPrice * fxToUsd;
  const shipUsd = rawShip * fxToUsd;
  const origin = $("#calc-origin").value;
  const s = state.importConfig || {};
  const rate = Number(state.importRate) || 950;
  const freight = route === "direct" ? shipUsd : Math.max(0, Number(s.import_freight_usd ?? 220));
  const usShip = route === "direct" ? 0 : shipUsd;
  const insPct = Math.max(0, Number(s.import_insurance_pct ?? 2));
  const courier = Math.max(0, Number(s.import_courier_fee_usd ?? 25));
  const broker = Math.max(0, Number(s.import_customs_broker_clp ?? 0));
  const other = Math.max(0, Number(s.import_other_clp ?? 0));
  const tlc = s.import_tlc_usa !== false;
  const fob = priceUsd + usShip;
  const ins = priceUsd * insPct / 100;
  const cif = fob + freight + ins;
  const noDuty = (origin === "usa" && tlc) || fob < 500;
  const duty = noDuty ? 0 : cif * 0.06;
  const used = noDuty ? 0 : cif * 0.03;
  const vat = (cif + duty + used) * 0.19;
  const reqBroker = fob >= 1000;
  const totalUsd = cif + duty + used + vat + courier;
  const totalClp = Math.round(totalUsd * rate + other + (reqBroker ? broker : 0));
  const effRate = priceUsd > 0 ? Math.round(totalClp / priceUsd) : Math.round(rate);
  const taxTag = origin === "usa" && tlc ? "TLC 0 %" : fob < 500 ? "Exento <US$500" : "Usado 6%+3%";
  const convNote = currency !== "USD" ? `≈ US$${Math.round(priceUsd).toLocaleString("en-US")} · ` : "";
  box.innerHTML = `
    <div class="calc-total">
      <strong>${clp(totalClp)}</strong>
      <span>${convNote}Dólar efectivo: ${clp(effRate)} / US$1 · ${taxTag}</span>
    </div>
    <div class="calc-mini">
      <span>${route === "direct" ? "Envío directo" : "Casilla"} · Flete US$${Math.round(freight)}</span>
      <span>CIF US$${Math.round(cif)}</span>
      <span>Arancel US$${Math.round(duty + used)}</span>
      <span>IVA 19% US$${Math.round(vat)}</span>
      <span>Courier US$${Math.round(courier)}</span>
      ${reqBroker ? `<span style="color:var(--fair)">⚠ ≥US$1k FOB (puede pedir Agente Aduanas)</span>` : ""}
    </div>`;
}

function renderImportStats() {
  const rows = state.importRows;
  const worth = rows.filter((r) => r.import_verdict === "vale_pena");
  const maxSave = rows.reduce((m, r) => (r.diff_clp && r.diff_clp > m ? r.diff_clp : m), 0);
  const pending = rows.filter((r) => r.score == null).length;
  const effRates = rows.map((r) => r.estimate?.effective_rate_clp).filter((n) => n > 0);
  const avgEff = effRates.length ? Math.round(effRates.reduce((a, b) => a + b, 0) / effRates.length) : null;
  $("#import-stats").innerHTML = `
    <div class="stat"><div class="v">${rows.length}</div><div class="l">Internacionales guardadas</div></div>
    <div class="stat hl"><div class="v">${worth.length}</div><div class="l">Más baratas que Chile (≥10%)</div></div>
    <div class="stat"><div class="v">${maxSave ? clp(maxSave) : "—"}</div><div class="l">Mayor ahorro estimado</div></div>
    <div class="stat"><div class="v">${clp(state.importRate)}</div><div class="l">Dólar observado${avgEff ? ` · ef. ~${clp(avgEff)}` : ""}</div></div>`;
  const rbtn = $("#import-rank");
  rbtn.textContent = pending ? `✦ Rankear pendientes (${pending})` : "✦ Todo rankeado";
  rbtn.disabled = !pending || state.jobRunning;
}

async function loadImports() {
  const [rows, config, searches] = await Promise.all([api("/api/imports"), api("/api/imports/config"), api("/api/searches")]);
  state.importRows = rows;
  state.importSearches = searches;
  state.importConfig = config.settings;
  state.importRate = config.rate_clp;
  if (config.rates_to_usd) state.importRatesToUsd = config.rates_to_usd;
  const dl = $("#import-q-options");
  dl.innerHTML = searches.map((s) => `<option value="${esc(s.query)}"></option>`).join("");
  if (!$("#import-custom-q").value) {
    const preferred = searches.find((s) => /rg5170b/i.test(s.query)) || searches.find((s) => /ibanez prestige/i.test(s.query)) || searches[0];
    if (preferred) $("#import-custom-q").value = preferred.query;
  }
  const s = config.settings;
  $("#import-freight").value = s.import_freight_usd;
  $("#import-us-shipping").value = s.import_us_shipping_usd;
  $("#import-insurance").value = s.import_insurance_pct;
  $("#import-courier").value = s.import_courier_fee_usd;
  $("#import-broker").value = s.import_customs_broker_clp;
  $("#import-other").value = s.import_other_clp;
  $("#import-tlc").checked = !!s.import_tlc_usa;
  $("#import-rate").textContent = `Dólar observado: ${clp(config.rate_clp)} por US$1${config.euro_clp ? ` · Euro: ${clp(config.euro_clp)}` : ""}`;
  importLinks();
  updateCalc();
  renderImportStats();
  renderImports();
}

const IMP_VERDICT = {
  vale_pena: "Ahorra vs Chile",
  similar: "Similar a Chile",
  mas_cara: "Más cara que Chile",
  solo_afuera: "No vista en Chile",
  sin_comparar: "Sin comparar aún",
};

function renderImports() {
  const rows = state.importRows;
  $("#import-list").innerHTML = rows.map((row) => {
    const e = row.estimate || {};
    const score = row.score == null ? "Pendiente" : `${Math.round(row.score)} · ${VERDICT[row.verdict] || ""}`;
    const detail = `FOB US$${e.fob_usd ?? "—"} · Flete US$${e.freight_usd ?? "—"} · Seguro US$${e.insurance_usd ?? "—"} · Arancel US$${Math.round((e.duty_usd || 0) + (e.used_surcharge_usd || 0))} · IVA US$${e.vat_usd ?? "—"} · Courier US$${e.courier_fee_usd ?? "—"} · Dólar ef. ${clp(e.effective_rate_clp)}`;
    const isUsa = row.origin === "usa";
    const cmpText = row.diff_clp != null
      ? `${row.diff_clp >= 0 ? `Ahorras ${clp(row.diff_clp)}` : `+${clp(-row.diff_clp)}`} (${row.diff_pct > 0 ? "+" : ""}${row.diff_pct}%)`
      : row.chile_count ? `${row.chile_count} vista${row.chile_count === 1 ? "" : "s"} en Chile` : "Sin avisos iguales en Chile";
    const shipNote = row.shipping_mode === "direct"
      ? `Envío directo US$${Math.round(e.freight_usd || 0)}`
      : e.us_shipping_usd ? `+ US$${e.us_shipping_usd} envío origen` : "Envío origen $0 / inc.";
    const origPriceLine = row.currency && row.currency !== "USD" && row.original_price
      ? `${fmtForeign(row.original_price, row.currency)} (~US$${Math.round(row.price_usd || 0).toLocaleString("en-US")})`
      : `US$ ${Number(row.price_usd || 0).toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
    return `<article class="imp-card" data-imp-id="${esc(row.id)}">
      <div class="imp-thumb">${row.photo ? `<img src="${img(row.photo)}" alt="" loading="lazy" onerror="this.remove()">` : "✦"}</div>
      <div class="imp-main">
        <a class="imp-title" href="${esc(row.url)}" target="_blank" rel="noopener" title="${esc(row.title)}">${esc(row.display_title || row.title)}</a>
        <div class="imp-meta">
          <span class="badge ${SRC[row.source]?.[0] || "in"}">${esc(SRC[row.source]?.[1] || row.source)}</span>
          ${row.seller_country_name ? `<span>🌍 ${esc(row.seller_country_name)}</span>` : ""}
          ${row.condition ? `<span>${esc(row.condition)}</span>` : ""}
          <span>Puntaje: <b>${esc(score)}</b></span>
        </div>
        ${row.headline ? `<span class="muted" style="font-size:12px">${esc(row.headline)}</span>` : ""}
      </div>
      <div class="imp-usd">
        <b>${esc(origPriceLine)}</b>
        <small>${esc(shipNote)}</small>
      </div>
      <div class="imp-landed" title="${esc(detail)}">
        <b>${clp(row.landed_clp)}</b>
        <small>${e.effective_rate_clp ? `ef. ${clp(e.effective_rate_clp)}/US$1` : ""}${e.overhead_pct != null ? ` (+${e.overhead_pct}%)` : ""}</small>
        ${e.requires_broker ? `<span class="imp-broker">⚠ ≥US$1k FOB (DIN)</span>` : ""}
      </div>
      <div class="imp-chile">
        <span class="imp-chip ${esc(row.import_verdict || "sin_comparar")}">${esc(IMP_VERDICT[row.import_verdict] || "Sin comparar")}</span>
        <span style="color:var(--text-2)">${esc(cmpText)}</span>
        ${row.chile_valor ? `<small class="muted">Ref. Chile: ${clp(row.chile_valor)}</small>` : ""}
      </div>
      <div class="imp-actions">
        <button class="btn sm imp-origin ${isUsa ? "usa" : ""}" data-imp-act="origin" data-origin="${isUsa ? "other" : "usa"}" title="Cambiar entre fabricación USA (TLC 0%) y otro país (6%+3%)">${isUsa ? "USA · TLC 0%" : "Otro · 9%"}</button>
        <button class="btn sm ghost" data-imp-act="open" title="Ver ficha y análisis">Ver</button>
        <button class="btn sm ghost danger" data-imp-act="del" title="Quitar">✕</button>
      </div>
    </article>`;
  }).join("");
  $("#import-empty").classList.toggle("hidden", Boolean(rows.length));
}

function fxChip(l) {
  if (!isInternational(l)) return "";
  const a = l.attributes || {};
  const usd = a["Precio USD"] ?? a["Precio USA USD"] ?? a["Importación"]?.price_usd;
  if (!usd) return "";
  const cur = a["Moneda origen"] || "USD";
  const orig = a["Precio origen"];
  const text = cur !== "USD" && orig
    ? `${fmtForeign(orig, cur)} · ~US$${Math.round(usd).toLocaleString("en-US")}`
    : fmtForeign(usd, "USD");
  const e = a["Importación"];
  const tip = e
    ? `Precio afuera: ${text} · Puesta en Chile: ${clp(l.price)} (+${e.overhead_pct ?? "?"}%, ${e.shipping_mode === "direct" ? "envío directo" : "vía casilla"})`
    : `Precio afuera: ${text}`;
  return `<span class="fx-chip" title="${esc(tip)}">${esc(text)}</span>`;
}

function renderPodium() {
  const f = state.filters;
  const filtered = f.q || f.source || f.region || f.min_price || f.max_price || f.favorites || f.hidden || f.discarded || f.dropped || f.stage;
  // Las tres primeras de la misma lista que sigue abajo, aunque la grilla se ordene por precio.
  const top = rankedRows(brandRows(), state.tab, { ...f, sort: "score" }, groupTwins())
    .filter((l) => l.ai && !BAD.includes(l.ai.verdict)).slice(0, 3);
  const show = !filtered && top.length > 0 && state.tab !== "revisar" && state.tab !== "descubrir";
  $("#podium-wrap").classList.toggle("hidden", !show);
  // La grilla sigue desde la cuarta: así ninguna sale dos veces.
  state.onPodium = new Set(show && (!f.sort || f.sort === "score") ? top.map((l) => l.id) : []);
  $("#podium-title").textContent = f.discarded ? "Descartados" : state.tab === "para_mi" ? "Las mejores para ti" : TABS[state.tab][0];
  $("#podium").innerHTML = top.map((l, i) => podHTML(l, `#${i + 1}`)).join("");
}

// Qué guitarra es lo cuenta la IA; para qué rol te sirve lo pone el programa, con la misma vara para todas. Si ya se analizó a fondo, su análisis lo explica.
const gist = (ai) => [ai.headline || ai.summary, ai.verified ? "" : ai.level?.sirve].filter(Boolean).join(" ");

const podHTML = (l, tag) => `
    <article class="pod" data-id="${esc(l.id)}">
      <span class="pod-rank">${esc(tag)}</span>
      <div class="pod-photo"><div class="noimg">🎸</div>${l.photos?.[0] ? framed(l.photos[0]) : ""}</div>
      <div class="pod-body">
        <div class="pod-head">${ring(l.ai_score)}${levelChip(l)}${dealChip(l)}${worthChip(l)}</div>
        <div class="pod-title" title="${esc(l.title)}">${esc(displayTitle(l))}</div>
        <div class="price-row"><span class="price">${clp(l.price)}</span>${fxChip(l)}${verdictChip(l)}${delta(l)}${unseenChip(l)}</div>
        ${upTab() && upgrade(l) ? upSteps(l, upgrade(l)) : ""}
        <div class="pod-why">${upTab() && upgrade(l) ? `<b>Ponle:</b> ${esc(upgrade(l).que)}` : DECISION[l.ai.decision] ? `<b>${esc(DECISION[l.ai.decision][0])}.</b> ${esc(l.ai.decision_why || "")}` : esc(gist(l.ai))}</div>
      </div>
    </article>`;

// Todas las fotos van en un marco del mismo tamaño: se ven enteras y el espacio que sobra se rellena con la misma foto difuminada.
const framed = (url, lazy = true) => {
  const attrs = `src="${img(url)}" alt="" ${lazy ? 'loading="lazy"' : ""} decoding="async"`;
  return `<div class="frame"><img class="frame-bg" aria-hidden="true" ${attrs} onerror="this.remove()"><img class="frame-img" ${attrs} onerror="this.parentNode.remove()"></div>`;
};

const DECISION = { ver: ["Vale la pena verla", "★ ", "yes"], preguntar: ["Pregunta antes", "", "maybe"], pasar: ["Mejor pasar", "", ""] };
// Cuánto se ha revisado este aviso. Lo que falta se hace solo, de la más importante a la menos.
function checkedChip(ai, score) {
  if (ai.verified) return `<span class="ver yes" title="Contrastada con datos investigados en internet y sus fotos">✓ Analizada a fondo</span>`;
  if (ai.mirada) return `<span class="ver" title="Modelo, estado y fotos revisados. Falta investigarla a fondo">✓ Fotos revisadas</span>`;
  return score >= 60 ? `<span class="ver" title="Nota preliminar, solo con el texto del aviso">Preliminar</span>` : "";
}
const llmName = (ai) => (ai.decided_by || ai.llm || "Guitar Hub").replace(/^./, (c) => c.toUpperCase());

function twinBadge(l) {
  const twins = l.twins || [];
  if (!twins.length) return "";
  const otherSrc = twins.find((t) => t.source !== l.source);
  const cheapest = twins[0];
  const cheaperDiff = realPrice(l) && cheapest?.price >= 10000 && cheapest.price < l.price ? l.price - cheapest.price : 0;
  const shortSrc = (s) => (s === "mercadolibre" ? "ML" : s === "facebook" ? "FB" : (SRC[s]?.[1] || s));
  if (cheaperDiff >= 10000) {
    return `<span class="badge twin cheaper" title="También publicada en ${esc(SRC[cheapest.source]?.[1] || cheapest.source)} por ${clp(cheapest.price)}">⇄ ${esc(shortSrc(cheapest.source))} −${clp(cheaperDiff)}</span>`;
  }
  if (otherSrc) {
    return `<span class="badge twin" title="También publicada en ${esc(SRC[otherSrc.source]?.[1] || otherSrc.source)} (${clp(otherSrc.price)})">⇄ También en ${esc(shortSrc(otherSrc.source))}</span>`;
  }
  return `<span class="badge twin" title="${twins.length} aviso${twins.length === 1 ? "" : "s"} repetido${twins.length === 1 ? "" : "s"} de esta misma guitarra">⇄ +${twins.length} repetido${twins.length === 1 ? "" : "s"}</span>`;
}

const hwKind = (l) => (/floyd|edge|kahler|tr[eé]molo|puente/i.test(l.title) && !/c[aá]psula|pastilla|pickup|humbucker/i.test(l.title) ? "Floyd" : "Pastillas");
function cardHTML(l) {
  const [cls, name] = SRC[l.source] || ["", l.source];
  const ai = l.ai;
  return `
  <article class="card ${l.hidden ? "is-hidden" : ""} ${state.compare.has(l.id) ? "is-cmp" : ""}" data-id="${esc(l.id)}">
    <div class="thumb">
      <div class="thumb-img">
        <div class="noimg">🎸</div>
        ${l.photos?.[0] ? framed(l.photos[0]) : ""}
      </div>
      <div class="badges">
        <span class="badge ${cls}">${name}</span>
        ${twinBadge(l)}
        ${isNew(l) ? `<span class="badge new">Nuevo</span>` : ""}
        ${lastDrop(l) ? `<span class="badge drop">↓ ${lastDrop(l)}%</span>` : ""}
        ${l.photos?.length > 1 ? `<span class="badge photos">📷 ${l.photos.length}</span>` : ""}
      </div>
      <div class="card-actions">
        <button class="icon-btn ${state.compare.has(l.id) ? "on" : ""}" data-act="cmp" title="Comparar">⇄</button>
        <button class="icon-btn ${l.favorite ? "on" : ""}" data-act="fav" title="Favorito">${l.favorite ? "★" : "☆"}</button>
        <button class="icon-btn" data-act="hide" title="${l.hidden ? "Recuperar" : "Descartar"}">${l.hidden ? "👁" : "✕"}</button>
      </div>
      ${l.favorite ? `<span class="fav-dot">★</span>` : ""}
      ${isHardware(l) ? "" : `<div class="score">${ring(l.ai_score)}</div>`}
    </div>
    <div class="card-body">
      ${l.stage ? `<span class="stage">${esc(STAGE[l.stage] || l.stage)}</span>` : ""}
      ${l.hidden ? `<span class="stage sold">Descartada${DISCARD[l.hidden_why] ? ` · ${DISCARD[l.hidden_why]}` : ""}</span>` : ""}
      ${l.attributes?.Vendido ? `<span class="stage sold">Vendida</span>` : ""}
      ${ai ? `<div class="chip-row">${levelChip(l)}${verdictChip(l)}${dealChip(l)}${worthChip(l)}${unseenChip(l)}</div>` : isHardware(l) ? `<div class="chip-row"><span class="level-chip">${hwKind(l)}</span></div>` : `<span class="pending">Pendiente de análisis</span>${dealChip(l)}`}
      ${l.scout ? '<div class="scout-badge">' + esc(l.scout.reason) + '</div>' : ""}
      <div class="card-title" title="${esc(l.title)}">${esc(displayTitle(l))}</div>
      <div class="price-row">
        <span class="price">${clp(l.price)}</span>${abbrPriceChip(l)}${fxChip(l)}${delta(l)}
      </div>
      <div class="card-meta-row">
        ${ai?.fair_price_clp ? (() => {
          const isLanded = isInternational(l) && ai.fair_basis === "landed";
          const tipParts = [];
          if (ai.fair_abroad_usd) tipParts.push(`Usada afuera ≈ US$${Math.round(ai.fair_abroad_usd).toLocaleString("en-US")}`);
          if (ai.fair_chile_clp) tipParts.push(`Ref. Chile ≈ ${clp(ai.fair_chile_clp)}`);
          if (ai.price_basis?.nueva_clp) tipParts.push(`Nueva tienda ≈ ${clp(ai.price_basis.nueva_clp)}`);
          const tip = tipParts.length ? ` title="${esc(tipParts.join(" · "))}"` : "";
          return `<span class="fair"${tip}>${isLanded ? "justo imp." : "justo"} ${clp(ai.fair_price_clp)}${sure(ai) ? "" : " · est."}</span>`;
        })() : ""}
        ${ai && DECISION[ai.decision] ? `<span class="ver ${DECISION[ai.decision][2]}" title="${esc(`${llmName(ai)}: ${ai.decision_why || ""}`)}">${DECISION[ai.decision][1]}${esc(DECISION[ai.decision][0])}</span>` : ai ? checkedChip(ai, l.ai_score || 0) : ""}
      </div>
      ${ai && upTab() && upgrade(l) ? upSteps(l, upgrade(l)) : ""}
      ${ai ? `<div class="card-sum">${upTab() && upgrade(l) ? `<b>Ponle:</b> ${esc(upgrade(l).que)}` : esc(gist(ai))}</div>` : ""}
      <div class="card-foot"><span>${isInternational(l) ? "🌍" : "📍"} ${esc(l.location || "Sin ubicación")}</span><span>${timeAgo(l.posted_at || l.first_seen)}</span></div>
    </div>
  </article>`;
}

let _gridObserver = null;
function ensureGridObserver() {
  if (_gridObserver || !("IntersectionObserver" in window)) return;
  const more = $("#grid-more");
  if (!more) return;
  _gridObserver = new IntersectionObserver((entries) => {
    if (entries.some((e) => e.isIntersecting) && state.gridShown < state.gridRows.length) {
      appendGridBatch();
    }
  }, { rootMargin: "420px" });
  _gridObserver.observe(more);
}

function appendGridBatch() {
  const grid = $("#grid");
  const rows = state.gridRows;
  if (!grid || state.gridShown >= rows.length) return;
  const slice = rows.slice(state.gridShown, state.gridShown + GRID_BATCH);
  grid.insertAdjacentHTML("beforeend", slice.map(cardHTML).join(""));
  state.gridShown += slice.length;
  updateGridMore();
}

function updateGridMore() {
  const more = $("#grid-more");
  if (!more) return;
  const total = state.gridRows.length;
  const left = total - state.gridShown;
  more.classList.toggle("hidden", left <= 0);
  if (left > 0) {
    $("#grid-more-info").textContent = `Mostrando ${state.gridShown} de ${total} avisos`;
    $("#btn-grid-more").textContent = `Cargar ${Math.min(GRID_BATCH, left)} más`;
  }
}

function renderGrid() {
  const grid = $("#grid");
  const rows = visible();
  state.gridShown = 0;
  state.visibleRows = rows; // el detalle se recorre completo, podio incluido
  state.gridRows = rows.filter((l) => !state.onPodium.has(l.id));
  grid.innerHTML = "";
  appendGridBatch();
  updateGridMore();
  ensureGridObserver();
  const empty = $("#empty");
  if (rows.length) return empty.classList.add("hidden");
  empty.classList.remove("hidden");
  const anyFilter = Object.entries(state.filters).some(([k, v]) => k !== "sort" && v);
  if (hwTab() && !anyFilter) {
    empty.innerHTML = `<div class="big">🔩</div><h3>Aún no hay Floyds ni pastillas</h3><p>Van a aparecer aquí a medida que salgan en las búsquedas.</p>`;
    return;
  }
  const brand = hwTab() ? "" : state.filters.brand;
  const brandTotal = brandRows().length;
  if (brand && state.listings.length) {
    empty.innerHTML = `<div class="big">🎸</div><h3>Nada de ${esc(brand)} en esta pestaña</h3>
      <p>${brandTotal ? `Hay ${brandTotal} aviso${brandTotal === 1 ? "" : "s"} de ${esc(brand)} en «Todas».` : `No hay avisos de ${esc(brand)} con estos filtros.`}</p>
      <p style="display:flex;gap:8px;justify-content:center;flex-wrap:wrap;margin-top:12px">
        ${brandTotal && state.tab !== "todas" ? `<button type="button" class="btn primary" data-goto-tab="todas">Ver todas las ${esc(brand)} (${brandTotal})</button>` : ""}
        <button type="button" class="btn ghost" data-clear-brand>Ver todas las marcas</button>
      </p>`;
    return;
  }
  if (state.filters.verdict) {
    empty.innerHTML = `<div class="big">🎸</div><h3>Ninguna con ese precio aquí</h3>
      <p>Prueba con otro precio o en la pestaña «Todas».</p>
      <p style="margin-top:12px"><button type="button" class="btn primary" data-price="">Ver todos los precios</button></p>`;
    return;
  }
  if (state.listings.length) {
    empty.innerHTML = `<div class="big">🎸</div><h3>Nada en esta pestaña por ahora</h3><p>Mira en «Todas»: hay ${state.listings.length} avisos en ${state.market === "international" ? "Internacional" : "Local"}.</p>`;
    return;
  }
  if (anyFilter) {
    empty.innerHTML = `<div class="big">🔎</div><h3>Nada con esos filtros</h3><p>Prueba quitando alguno.</p>`;
    return;
  }
  empty.innerHTML = state.market === "international"
    ? `<div class="big">🌎</div><h3>Aún no hay avisos internacionales</h3>
       <p>Ve a <b>Importación</b> para buscar en Reverb a nivel mundial (Japón, Europa, EE. UU.…),<br>
       pegar un enlace de cualquier tienda extranjera o capturar páginas con la extensión.</p>
       <p><button type="button" class="btn primary" data-goto="imports">＋ Buscar o importar guitarras</button></p>`
    : `<div class="big">🎸</div><h3>Aún no hay avisos locales</h3>
       <p>Pulsa <b>Buscar ahora</b> para revisar Facebook Marketplace. Mercado Libre se actualiza con su propio botón, porque pide tu sesión.</p>`;
}

const DISCARD = { no_interesa: "Ya no me interesa", vendido: "Se vendió", no_resulto: "No resultó el trato" };

async function toggleListing(id, field, why = null) {
  const l = [...state.listings, ...state.hardware].find((x) => x.id === id) || state.current;
  const updated = await api(`/api/listings/${encodeURIComponent(id)}`, { method: "PATCH", body: { [field]: !l[field], ...(why ? { hidden_why: why } : {}) } });
  Object.assign(l, updated);
  syncBaseListingPatch(updated, { removeIfHidden: field === "hidden" });
  if (state.current?.id === id) { state.current = { ...state.current, ...updated }; renderModal(); }
  if (field === "hidden" && updated.hidden && !state.filters.hidden) {
    state.listings = state.listings.filter((x) => x.id !== id);
    state.hardware = state.hardware.filter((x) => x.id !== id);
    toast("Descartada. La recuperas marcando «Ocultos» en los filtros.");
  }
  if (state.filters.favorites || state.filters.stage || state.filters.hidden) {
    return loadDeals({ forceNetwork: true });
  }
  renderDeals();
  loadStats(state.market, { forceNetwork: true });
}

async function setKind(l) {
  const value = !isGuitar(l);
  await api(`/api/listings/${encodeURIComponent(l.id)}`, { method: "PATCH", body: { is_guitar: value } });
  closeModal();
  toast(value ? "Recuperado: ahora aparece entre tus ofertas." : "Enviado a «Descartados».");
  loadDeals({ forceNetwork: true });
}

// ------------------------------------------------------------------ preguntar y comparar
async function ask(question, ids = null) {
  const box = $("#ask-answer");
  const brand = !ids ? (state.filters.brand || "") : "";
  const scopeLabel = brand
    ? `tus avisos de ${brand}`
    : state.market === "international" ? "tus avisos internacionales" : "tus avisos locales";
  box.classList.remove("hidden");
  box.innerHTML = `<span class="spinner"></span> La IA está revisando ${ids ? `${ids.length} avisos` : scopeLabel}…`;
  box.scrollIntoView({ block: "center", behavior: "smooth" });
  try {
    const r = await api("/api/ask", { method: "POST", body: { question, ids, scope: ids ? "" : state.market, brand } });
    box.innerHTML = `<button class="icon-btn ask-close" title="Cerrar">✕</button><p>${esc(r.answer)}</p>
      <div class="picks">${r.picks.map((p) => `<button class="pick" data-id="${esc(p.id)}">
        ${p.photo ? `<div class="pick-photo">${framed(p.photo)}</div>` : ""}
        <span><b>${esc(p.title)}</b><i>${clp(p.price)}</i>${esc(p.why)}</span></button>`).join("")}</div>`;
  } catch (e) { box.innerHTML = `<span class="err-text">${esc(e.message)}</span>`; }
}

function toggleCompare(id) {
  const l = state.listings.find((x) => x.id === id);
  if (state.compare.has(id)) state.compare.delete(id);
  else if (state.compare.size >= 5) return toast("Puedes comparar hasta 5 avisos", true);
  else state.compare.set(id, l?.title || id);
  renderCompare();
}

function renderCompare() {
  const n = state.compare.size;
  $("#compare-bar").classList.toggle("hidden", !n);
  $("#compare-count").textContent = n === 1 ? "1 aviso elegido: suma otro para comparar" : `${n} avisos elegidos`;
  $("#btn-compare").disabled = n < 2;
  $$("#grid .card").forEach((el) => {
    const on = state.compare.has(el.dataset.id);
    el.classList.toggle("is-cmp", on);
    el.querySelector('[data-act="cmp"]')?.classList.toggle("on", on);
  });
}

async function sellerMessage(btn) {
  const id = state.current.id, box = $("#seller-msg");
  btn.disabled = true;
  box.classList.remove("hidden");
  box.innerHTML = `<span class="spinner"></span> Redactando…`;
  try {
    const { text } = await api(`/api/listings/${encodeURIComponent(id)}/message`, { method: "POST", body: {} });
    if (state.current?.id !== id) return;
    box.innerHTML = `<h4>Mensaje para el vendedor</h4><textarea id="msg-text" rows="5">${esc(text)}</textarea>
      <div class="actions"><button class="btn primary" data-act="copy">Copiar y abrir aviso ↗</button></div>`;
  } catch (e) { box.innerHTML = `<span class="err-text">${esc(e.message)}</span>`; }
  btn.disabled = false;
}

async function setStage(stage) {
  const updated = await api(`/api/listings/${encodeURIComponent(state.current.id)}`, { method: "PATCH", body: { stage } });
  if (state.current?.id === updated.id) Object.assign(state.current, updated);
  syncBaseListingPatch(updated);
  if (state.filters.stage) return loadDeals({ forceNetwork: true });
  renderGrid();
  loadStats(state.market, { forceNetwork: true });
}

async function notifyDeals(since) {
  if (localStorage.notify !== "1" || !("Notification" in window) || Notification.permission !== "granted") return;
  const rows = await api("/api/listings?scope=local&sort=new&limit=200");
  const good = (l) => ["ganga", "muy_buena"].includes(l.ai?.verdict) || (dealOf(l)?.acepta && !dealOf(l).falta && !dealOf(l).piden);
  const fresh = rows.filter((l) => isGuitar(l) && l.first_seen >= since && (l.ai_score >= 80 || (l.ai_score >= 65 && good(l)))) // barata pero fuera de lo que buscas: no avisar
    .sort((a, b) => b.ai_score - a.ai_score);
  if (!fresh.length) return;
  const n = new Notification(fresh.length === 1 ? "🎸 Nueva oportunidad" : `🎸 ${fresh.length} nuevas oportunidades`,
    { body: fresh.slice(0, 3).map((l) => `${clp(l.price)} · ${l.title}`).join("\n") });
  n.onclick = () => { window.focus(); openListing(fresh[0].id); };
}

// ------------------------------------------------------------------ sesión de Google IA
function showClaudeError(msg) {
  $("#claude-alert").classList.toggle("hidden", !msg);
  if (!msg) return;
  $("#claude-alert-msg").textContent = /not signed|401|authenticate|login|inicia sesi/i.test(msg)
    ? "La sesión de Google en Antigravity CLI no está activa o venció. Inicia sesión y vuelve a intentar."
    : msg;
}

async function aiLogin() {
  try {
    await api("/api/ai/login", { method: "POST", body: {} });
    toast("Se abrió una terminal para iniciar sesión con tu cuenta de Google en `agy`.");
  } catch (e) { toast(e.message, true); }
}

function updateProviderControls() {
  const fields = $("#settings-form").elements;
  $$("[data-pc-preferences]").forEach((section) => section.classList.toggle("hidden", state.cloud));
  if (state.cloud) return;
  const mode = fields.llm_provider.value;
  const smart = mode === "smart";
  fields.prefer_claude_via_google.closest("label").classList.toggle("hidden", mode === "google");
  $("#provider-mode-hint").textContent = smart
    ? "Parte con ChatGPT y pasa a Gemini si falta cuota. Los avisos, sus fotos y tus preferencias se envían a esos servicios con las sesiones de este PC."
    : mode === "google" ? "Usa Gemini a través de Antigravity en este PC."
    : "Gemini filtra avisos y analiza fotos. Puedes incluir Claude en las decisiones finales con la cuota de tu plan Google.";
  $("#agent-plan").classList.toggle("hidden", !smart);
  fields.cloud_ai_bridge.disabled = !smart;
  if (!smart) fields.cloud_ai_bridge.checked = false;
  $("#bridge-hint").textContent = smart
    ? "Las consultas compatibles pasan por tu servidor y este PC antes de llegar a ChatGPT. La sesión se queda en el PC."
    : "Selecciona el modo Inteligente para habilitar esta opción.";
}

// Servidores anteriores devolvían la cuota de Gemini en el campo chatgpt.
function codexBalance(data) {
  return /chatgpt|codex/i.test(data?.chatgpt?.provider || "") ? data.chatgpt : null;
}

function quotaWindows(provider) {
  if (provider?.status !== "ok" || !Array.isArray(provider.windows)) return [];
  return provider.windows.filter((w) => Number.isFinite(w?.remaining_percent)
    && w.remaining_percent >= 0 && w.remaining_percent <= 100);
}

function updateAiBadges(settings, balances) {
  const smart = settings?.llm_provider === "smart" && settings.chatgpt_enabled === true;
  const cloud = state.cloud;
  const claude = settings?.llm_provider === "google_hybrid" && settings.prefer_claude_via_google;
  const label = cloud ? (state.aiBridgeOnline ? "IA del PC disponible" : "Gemini · Nube")
    : smart ? "Auto · ChatGPT + Gemini" : claude ? "Auto · Google + Claude" : "Gemini · Auto";
  $("#ask-model-label").textContent = label;
  $("#trade-model-label").textContent = label;
  const windows = quotaWindows(smart ? codexBalance(balances) : balances?.gemini);
  const remaining = windows.length && !cloud ? Math.min(...windows.map((w) => w.remaining_percent)) : null;
  const title = smart ? "ChatGPT" : "Gemini";
  $("#top-ai-label").textContent = cloud ? label : remaining == null ? title : `${title} ${remaining}%`;
  $("#top-ai-dot").className = "pulse-dot" + (remaining != null && remaining <= 15 ? " warn"
    : !smart && !cloud && balances?.status === "not_connected" ? " bad" : "");
}

// ------------------------------------------------------------------ detalle
let detailSeq = 0;
async function openListing(id, tab = null) {
  const seq = ++detailSeq;
  const same = state.current?.id === id;
  const inList = state.listings.find((x) => x.id === id)
    || (state.baseListings.local || []).find((x) => x.id === id)
    || (state.baseListings.international || []).find((x) => x.id === id);
  const cachedDetail = state.detailCache.get(id);
  const instant = cachedDetail && inList ? { ...cachedDetail, ...inList } : (cachedDetail || inList);
  if (!same) state.photoIdx = 0;
  state.modalTab = tab || (same && state.modalTab ? state.modalTab : "resumen");
  if (instant) {
    state.current = { ...instant, twins: inList?.twins || instant.twins || [], dup_group: inList?.dup_group || instant.dup_group || null };
    renderModal();
    $("#modal").classList.remove("hidden");
    document.body.style.overflow = "hidden";
  }
  // Trae ficha completa y datos frescos en segundo plano sin bloquear la apertura.
  try {
    const fresh = await api(`/api/listings/${encodeURIComponent(id)}`);
    if (seq !== detailSeq) return;
    state.detailCache.set(id, fresh);
    if (state.detailCache.size > 48) state.detailCache.delete(state.detailCache.keys().next().value);
    if (instant && (state.current?.id !== id || $("#modal").classList.contains("hidden"))) return;
    const merged = { ...fresh, twins: inList?.twins || fresh.twins || [], dup_group: inList?.dup_group || fresh.dup_group || null };
    state.current = merged;
    const typingNote = instant && ($("#notes")?.value || document.activeElement?.id === "notes"
      || $("#price-edit-form:not(.hidden)"));
    if (!typingNote && !lightbox.isOpen()) renderModal();
    if (!instant) {
      $("#modal").classList.remove("hidden");
      document.body.style.overflow = "hidden";
    }
  } catch (err) {
    if (!instant && seq === detailSeq) toast(err.message || "No se pudo abrir el aviso.", true);
  }
}

const partial = new Map(); // id → texto a medio escribir
const explaining = new Map(); // id → "cargando" o el mensaje de error

async function explain(id, retry = false) {
  const l = state.current;
  if (l?.id !== id || !l.ai || (l.ai.analysis && !l.ai.analysis_old) || l.ai.verdict === "no_es_guitarra" || (explaining.has(id) && !retry)) return;
  explaining.set(id, "cargando");
  paintAnalysis();
  // Mientras Claude escribe, se muestra lo que lleva.
  const live = setInterval(async () => {
    if (state.current?.id !== id) return;
    const r = await api(`/api/listings/${encodeURIComponent(id)}/explain`).catch(() => null);
    if (r?.text && explaining.get(id) === "cargando") { partial.set(id, r.text); paintAnalysis(); }
  }, 600);
  try {
    const fresh = await api(`/api/listings/${encodeURIComponent(id)}/explain?force=true`, { method: "POST", body: {} });
    explaining.delete(id);
    // Al verificar puede cambiar la nota, el precio justo y los datos: se repinta todo.
    const change = { id, source: l.source, ai: fresh.ai, ai_score: fresh.ai_score, ficha: fresh.ficha };
    if (state.current?.id === id) Object.assign(state.current, change);
    syncBaseListingPatch(change);
    if (state.current?.id === id && document.activeElement?.id !== "notes") renderModal();
  } catch (e) { explaining.set(id, e.message); }
  clearInterval(live);
  partial.delete(id);
  if (state.current?.id === id) paintAnalysis();
}

function analysisHTML(l) {
  const status = explaining.get(l.id);
  const text = status === "cargando" ? partial.get(l.id) : l.ai?.analysis;
  if (text) {
    const blocks = text.split(/\n\s*\n/).map((p) => {
      const m = p.match(/^(La guitarra|Para ti|El precio|Antes de comprar):\s*/);
      const title = m ? m[1] : "";
      const body = m ? p.slice(m[0].length).replace(/^./, (c) => c.toUpperCase()) : p;
      return `<div class="ana-card">${title ? `<h5>${esc(title)}</h5>` : ""}<p>${esc(body)}</p></div>`;
    }).join("");
    const said = Object.entries(l.ai?.confirmado || {}).flatMap(([k, v]) => (k === "cuerdas" ? `${v} cuerdas` : k === "puente" ? `puente ${v}` : k === "mastil" ? `mástil ${v}` : v));
    return (said.length ? `<p class="muted" style="margin:0 0 8px;font-size:12.5px">✓ Confirmado por ti: ${esc(said.join(" · "))}</p>` : "") + `<div class="ana-grid">${blocks}</div>` + (l.ai?.analysis_old && status !== "cargando" ? `<div class="ana-stale">
      <span class="muted">Texto anterior al último cambio.</span>
      <button class="btn sm ghost" data-act="explain">Actualizar (gasta cuota)</button>${status ? `<span class="err-text">${esc(status)}</span>` : ""}
    </div>` : "");
  }
  if (status === "cargando") return `<p class="muted" style="margin:6px 0"><span class="spinner"></span> ${l.ai?.releer ? (l.ai.verified ? "Reescribiendo el análisis con tu nota…" : "Evaluando de nuevo con tus datos: ficha, precio y fotos…") : l.ai?.verified ? "Redactando análisis…" : "Investigando modelo y revisando fotos…"}</p>`;
  if (status) return `<p class="err-text">${esc(status)}</p><button class="btn sm" data-act="explain">Reintentar</button>`;
  if (l.ai && l.ai.verdict !== "no_es_guitarra") return `<div class="ana-empty">
    <p class="muted" style="margin:0;font-size:12.5px">${l.ai.verified ? "El análisis escrito se hace cuando lo pides y queda guardado." : l.ai.mirada ? "Modelo y fotos ya revisados. Falta investigarla a fondo: pulsa si no quieres esperar su turno." : "Nota preliminar: pulsa para revisar fotos, investigar el modelo y redactar el análisis completo."}</p>
    <button class="btn sm" data-act="explain">✦ Analizar a fondo</button>
  </div>`;
  return "";
}

function paintAnalysis() {
  const box = $("#ai-analysis");
  if (box && state.current) box.innerHTML = analysisHTML(state.current);
}

function closeModal() {
  detailSeq++;
  $("#modal").classList.add("hidden");
  document.body.style.overflow = "";
  state.current = null;
}

// Cada forma de conseguirla: una cosa tuya más plata. La destacada es la que deja la menor diferencia.
function dealHTML(l) {
  const deal = dealOf(l), { budget_max_clp: cap = 0, entregas: mine = [] } = state.money || {};
  if (!deal) return "";
  const says = deal.ofrecida ? (deal.piden ? ["mid", `Te la ofrecen por tu ${deal.piden}, que hoy no entregas`] : ["in", "Te la ofrecen en permuta"])
    : deal.acepta ? ["in", "Acepta permuta"] : deal.acepta === false ? ["out", "Solo venta"] : deal.lejos ? ["out", "Mercado Libre: solo con plata, puede estar en otra región"] : ["maybe", "No dice si acepta permuta: pregúntale"];
  const way = (name, value, cash, best) => {
    const over = cap && cash > cap ? cash - cap : 0;
    return `<li class="${best ? "best" : ""}${over ? " over" : ""}"><span><b>${esc(name)}</b>${value ? `<small>${clp(value)}</small>` : ""}</span>
      <span><b>${value ? (cash >= 5000 ? `+ ${clp(cash)}` : "mano a mano") : clp(cash)}</b><small>${over ? `pasa tu tope por ${clp(over)}` : "te alcanza"}</small></span></li>`;
  };
  const known = (!deal.ofrecida || deal.piden) && realPrice(l); // si te piden algo que no entregas, esto es lo que podrías ofrecer
  // Si lo tuyo vale más que la guitarra, nadie te va a pagar la diferencia: esa opción no se muestra.
  const ways = known && deal.acepta !== false && !deal.lejos ? mine.filter((x) => x.value <= l.price)
    .map((x) => way(`Tu ${x.name}`, x.value, l.price - x.value, x.short === deal.con)) : [];
  if (known && (deal.acepta === false || deal.lejos || (cap && l.price <= cap))) ways.push(way("Solo con plata", 0, l.price, false));
  return `<section class="deal-box"><h4>Cómo la consigues</h4><span class="reach ${says[0]}">${esc(says[1])}</span>
    ${ways.length ? `<ul>${ways.join("")}</ul>` : ""}
    ${deal.ofrecida || realPrice(l) ? "" : "<p>El aviso no tiene un precio real: pregúntale cuánto pide.</p>"}
    ${deal.pide ? `<p>Según el aviso, recibe: «${esc(deal.pide)}»</p>` : ""}</section>`;
}

// Por qué tiene esa nota: cada parte y cuánto sumó.
// Es del modelo como sale de fábrica: si este aviso ya trae cambios, el comprador lo descuenta.
function upgradeHTML(l) {
  const u = upgrade(l);
  return u ? `<section class="deal-box"><h4>Upgrades de a poco</h4><span class="reach in">Hoy: ${Math.round(l.ai_score)} puntos</span>
    <ul>${u.steps.map((s) => `<li><span><b>${esc(s.name)}</b><small>${esc(s.what)}</small></span><span><b>${Math.round(s.score)} puntos</b><small>+ ${clp(s.costo)} · total ${clp(s.total)}</small>${s.caro ? "<small>⚠ Mucho gasto para esta guitarra</small>" : ""}</span></li>`).join("")}</ul>
    <p>Hoy trae ${esc(u.trae)}. <span class="muted">Pastillas usadas, cerca de $200.000 el juego. Cada etapa incluye la anterior. Es una estimación: confirma con el vendedor qué pastillas trae.</span></p></section>` : "";
}

function breakdownHTML(ai) {
  const b = ai?.breakdown;
  if (!b) return "";
  const n = (v) => String(Math.round(v));
  return `<details class="modal-acc"><summary><span>De dónde sale la nota</span><small class="muted">${Math.round(ai.score)} puntos</small></summary><div class="modal-acc-body"><div class="why">
    ${b.rows.map(([name, v, max]) => `<div class="why-row"><span>${esc(name)}</span><div class="why-bar"><i style="width:${(v / max) * 100}%"></i></div><b>${n(v)}<small>/${max}</small></b></div>`).join("")}
    ${b.extra.map(([name, v]) => `<div class="why-row extra ${v < 0 ? "neg" : "pos"}"><span>${esc(name)}</span><b>${v > 0 ? "+" : "−"}${n(Math.abs(v))}</b></div>`).join("")}
    ${b.cap != null ? `<div class="why-row extra neg"><span>${esc(b.cap_why || "Según tu perfil o falta de datos")}</span><b>máx. ${n(b.cap)}</b></div>` : ""}
  </div></div></details>`;
}

const seenText = (s) => s ? [s.cuerdas && `${s.cuerdas} cuerdas`, s.puente && `puente ${s.puente}`, s.mastil && `mástil ${s.mastil}`, s.pastillas, s.danos].filter(Boolean).join(" · ") : "";

// Si un agente se equivocó (por ejemplo en las cuerdas), lo corriges tú y eso pasa a ser definitivo.
function factsHTML(l) {
  const s = { ...(l.ai?.seen || {}), ...(l.seen?.revisado ? l.seen : {}) };
  const sel = (name, opts, now) => `<select data-fact="${name}"><option value="">${name === "cuerdas" ? "Cuerdas" : name === "puente" ? "Puente" : "Mástil"}…</option>${opts.map((o) => `<option ${String(now) === String(o) ? "selected" : ""}>${o}</option>`).join("")}</select>`;
  return `<details class="facts"><summary>¿Algún dato está mal? Corrígelo${l.seen?.por_ti ? " · ya corregido por ti" : ""}</summary>
    <div class="facts-row">${sel("cuerdas", [6, 7, 8, 9], s.cuerdas)}${sel("puente", ["fijo", "trémolo"], s.puente)}${sel("mastil", ["apernado", "pasante", "encolado"], s.mastil)}
    <button class="btn sm" data-act="facts" ${state.jobRunning ? "disabled" : ""}>Corregir y volver a evaluar (gasta poca cuota)</button></div></details>`;
}

// Qué aportó cada agente, para poder rastrear de dónde salió cada dato.
function teamHTML(l) {
  const ai = l.ai || {}, f = l.ficha || {}, rows = [];
  if (seenText(l.seen)) rows.push(["Observador", `Sin saber el modelo: ${esc(seenText(l.seen))}`]);
  if ("ok" in f) rows.push(["Investigador", f.ok ? `Especificaciones con ${f.src.length} fuente${f.src.length === 1 ? "" : "s"}` : "No halló fuentes confiables del modelo"]);
  if (f.precios?.length) rows.push(["Tasador", `Usadas afuera: ${f.precios.filter((p) => /^https:/.test(p.url)).map((p) =>
    `<a href="${esc(p.url)}" target="_blank" rel="noopener" title="${esc(p.version)}">US$${Number(p.usd)}${p.vendida ? " vendida" : ""}${p.anio ? ` (≈${Number(p.anio)})` : " (sin fecha)"}${p.misma ? "" : ", otra versión"}${p.anio && p.anio < new Date().getFullYear() - 2 ? ", viejo: no cuenta" : ""}</a>`).join(" · ")}`]);
  if (ai.mirada && !ai.verified) rows.push(["Vistazo", `${esc(seenText(ai.seen)) || "Revisó modelo y estado"} · ${Number(ai.mirada)} foto${ai.mirada === 1 ? "" : "s"}`]);
  if (ai.verified) rows.push(["Evaluador", esc(seenText(ai.seen)) || (ai.n_photos ? `Revisó ${Number(ai.n_photos)} fotos` : "Sin fotos nítidas")]);
  for (const r of ai.revisiones || []) rows.push([`Revisión: ${esc(r.agente)}`, `<i>${esc(r.pregunta)}</i><br>${esc(r.respuesta)}`]);
  return rows.length ? `<details class="team"><summary>Informe de cada agente (${rows.length})</summary><dl class="attrs">${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl></details>` : "";
}

const ROOM = { alta: ["Mucho margen para negociar", "pos"], media: ["Algo de margen para negociar", "mid"], baja: ["Poco margen para negociar", "warn"] };
const SELLS = { alta: "rápido", media: "normal", baja: "lento" };
const KEEPS = { A: "mucho", B: "normal", C: "poco" };

function buyPlanCompactHTML(l) {
  const bp = l.buy_plan;
  if (!bp) return "";
  const [palLabel, palCls] = ROOM[bp.palanca] || ROOM.baja;
  return `<div class="econ-strip" data-mtab="economista" role="button" tabindex="0" title="Abrir vista completa del Economista">
    <div class="econ-strip-top">
      <span class="econ-strip-tag">💼 Economista</span>
      <span class="study-regime ${palCls}">${esc(palLabel)}</span>
      <span class="econ-strip-more">Ver detalle →</span>
    </div>
    <div class="econ-strip-nums">
      <div><small>Parte ofreciendo</small><b class="pos">${clp(bp.abrir_en)}</b></div>
      <div><small>No pagues más de</small><b>${clp(bp.tope_max)}</b></div>
      <div><small>Si la revendes rápido</small><b>${clp(bp.reventa_rapida)}</b></div>
    </div>
  </div>`;
}

const CONTRAST = { coincide: "coincide", mas_cara: "piden de más", mas_barata: "se consigue más barata", parece_nueva: "no cuenta: es casi el precio de una nueva" };
function buyPlanHTML(l) {
  const bp = l.buy_plan;
  const b = l.ai?.price_basis || {};
  const host = (u) => { try { return new URL(u).hostname.replace("www.", ""); } catch { return ""; } };
  const canReprice = !state.cloud && Boolean(l.ai && l.ai.verdict !== "no_es_guitarra");
  if (!bp) {
    if (!canReprice) return `<p class="muted" style="font-size:13px">Sin referencia de mercado todavía para este aviso.</p>`;
    return `<div class="econ-card">
      <div class="econ-head">
        <div>
          <span class="eyebrow" style="margin:0">💼 ECONOMISTA · PLAN DE COMPRA</span>
          <p class="muted" style="margin:4px 0 0;font-size:12.5px">Sin referencia suficiente todavía. Pídele al Economista que investigue ventas usadas y precio nueva en tienda.</p>
        </div>
        <button type="button" class="btn sm primary" data-act="reprice" ${state.jobRunning ? "disabled" : ""}>💼 Tasar con Economista</button>
      </div>
    </div>`;
  }
  const [palLabel, palCls] = ROOM[bp.palanca] || ROOM.baja;
  const ask = l.price || 0;
  const openDisc = ask > 0 && bp.abrir_en < ask ? `−${Math.round(((ask - bp.abrir_en) / ask) * 100)}%` : "";

  const facts = [
    ["Tipo", esc(bp.segmento)],
    Array.isArray(bp.banda_chile) && bp.banda_chile.length === 2 ? ["Se piden en Chile", `${clp(bp.banda_chile[0])}–${clp(bp.banda_chile[1])}`] : null,
    bp.nueva_clp ? [b.nueva_de === "reemplazo" ? "Nueva (modelo equivalente)" : b.nueva_de === "antiguo" ? "Nueva (precio antiguo)" : b.nueva_de === "estimada" ? "Nueva (estimada)" : "Nueva en tienda", `${clp(bp.nueva_clp)}${bp.nueva_url && host(bp.nueva_url) ? ` · <a href="${esc(bp.nueva_url)}" target="_blank" rel="noopener">${esc(host(bp.nueva_url))}</a>` : ""}${bp.tope_nueva ? ` <span class="basis-cap">tope</span>` : ""}`] : null,
    b.usada_estimada ? [`Usada debería valer`, `${clp(b.usada_estimada)} (−${Math.round((1 - b.ratio_usado) * 100)}%)`] : null,
    b.usada_hallada ? ["Usadas encontradas", `${clp(b.usada_hallada)}${CONTRAST[b.contraste] ? ` · ${CONTRAST[b.contraste]}` : ""}`] : null,
    b.usd?.length ? ["Usada afuera", `US$${[...new Set(b.usd.map((x) => Math.round(x)))].join("–")}${b.avisos ? ` + ${b.avisos} Chile` : ""}`] : (b.avisos ? ["Avisos en Chile", `${b.avisos}, cerca de ${clp(b.mediana)}`] : null),
    ["Se vende", `<span class="study-pill liq-${esc(bp.liquidez)}">${esc(SELLS[bp.liquidez] || bp.liquidez)}</span>${bp.dias_publicada != null ? ` · ${bp.dias_publicada === 1 ? "1 día publicada" : `${bp.dias_publicada} días publicada`}` : ""}`],
    ["Mantiene su valor", esc(KEEPS[bp.retencion] || bp.retencion)],
    ["Seguridad del dato", esc(bp.certeza)],
  ].filter(Boolean);

  return `<div class="econ-card">
    <div class="econ-head">
      <div class="econ-title-wrap">
        <span class="eyebrow" style="margin:0">💼 PLAN DE COMPRA</span>
        <span class="study-regime ${palCls}" title="${esc(bp.palanca_razon || "")}">${esc(palLabel)}</span>
      </div>
      ${canReprice ? `<button type="button" class="btn sm ghost" data-act="reprice" ${state.jobRunning ? "disabled" : ""} title="Busca ventas usadas recientes y precio nueva en tienda (Chile/global) para recalibrar esta guitarra">↻ Re-tasar (IA)</button>` : ""}
    </div>
    <div class="econ-kpis">
      <div class="econ-kpi primary">
        <small>Parte ofreciendo</small>
        <b>${clp(bp.abrir_en)}</b>
        <span>${openDisc ? `${openDisc} de lo que piden` : "lo que piden"}</span>
      </div>
      <div class="econ-kpi">
        <small>No pagues más de</small>
        <b>${clp(bp.tope_max)}</b>
        <span>${bp.tope_nueva ? "según el precio de una nueva" : "su valor justo"}</span>
      </div>
      <div class="econ-kpi">
        <small>Si la revendes rápido</small>
        <b>${clp(bp.reventa_rapida)}</b>
        <span>en efectivo</span>
      </div>
    </div>
    <p class="econ-verdict">${esc(bp.veredicto)}</p>
    <div class="econ-facts">${facts.map(([k, v]) => `<div><small>${k}</small><span>${v}</span></div>`).join("")}</div>
  </div>`;
}

// Lo que se sabe del modelo, de dónde salió y con qué se calculó el precio.
function fichaHTML(l) {
  const f = l.ficha;
  const host = (u) => { try { return new URL(u).hostname.replace("www.", ""); } catch { return ""; } };
  const look = seenText({ ...(l.ai?.seen || l.seen), ...(l.seen?.revisado ? l.seen : {}) });
  const seen = look ? `<p class="seen"><b>En las fotos de este aviso:</b> ${esc(look)}</p>` : "";
  if (!f) return `<div class="ficha">${seen}<p class="muted">Aún no se investiga este modelo.</p></div>`;
  if (!f.ok) return `<div class="ficha">${seen}<p class="warn">No encontré fuentes confiables de este modelo: confirma las especificaciones con el vendedor.</p></div>`;
  const rows = [["Cuerdas", f.cuerdas], ["Escala", f.escala], ["Multiescala", f.multiescala == null ? null : f.multiescala ? "Sí" : "No"], ["Puente", f.puente],
    ["Mástil", f.mastil], ["Pastillas de fábrica", f.pastillas], ["Origen", f.origen], ["Años", f.anios]].filter(([, v]) => v != null && v !== "");
  const links = (f.src || []).filter((u) => u.startsWith("https://") && host(u)).map((u) => `<a href="${esc(u)}" target="_blank" rel="noopener">${esc(host(u))}</a>`);
  return `<div class="ficha">${seen}
    <dl class="attrs">${rows.map(([k, v]) => `<dt>${k}</dt><dd>${esc(Array.isArray(v) ? v.join(", ") : v)}</dd>`).join("")}</dl>
    ${f.ojo ? `<p class="warn">Ojo: ${esc(f.ojo)}</p>` : ""}
    ${links.length ? `<p class="muted" style="margin:6px 0 0;font-size:12px">Fuentes de especificaciones: ${links.join(" · ")}</p>` : ""}</div>`;
}

function valueBar(price, fair, intl = false) {
  if (!(price >= 10000) || !fair) return "";
  const min = fair * 0.5, max = fair * 1.5;
  const pos = Math.max(0, Math.min(100, ((price - min) / (max - min)) * 100));
  return `<div class="value-bar">
    <div class="track"><div class="mark" style="left:calc(${pos}% - 1px)"></div></div>
    <div class="labels"><span>${clp(min)}</span><span>${intl ? "justo imp." : "justo"} ${clp(fair)}</span><span>${clp(max)}</span></div>
  </div>`;
}

function list(title, items, cls = "") {
  if (!items?.length) return "";
  return `<div class="${cls}"><h4>${title}</h4><ul class="${cls}">${items.map((i) => `<li>${esc(i)}</li>`).join("")}</ul></div>`;
}

function importBreakdownHTML(l) {
  const imp = l.attributes?.["Importación"];
  if (!imp || typeof imp !== "object") return "";
  const a = l.attributes || {};
  const isUsa = (a["Origen importación"] || imp.origin) === "usa";
  const cur = a["Moneda origen"] || "USD";
  const orig = a["Precio origen"];
  const priceLabel = cur !== "USD" && orig
    ? `${fmtForeign(orig, cur)} (~US$${Math.round(imp.price_usd || 0)})`
    : `US$${Math.round(imp.price_usd || 0)}`;
  const duty = Math.round((imp.duty_usd || 0) + (imp.used_surcharge_usd || 0));
  return `<div class="imp-detail-box">
    <div class="imp-detail-head">
      <h4>🌎 Desglose de importación (${imp.shipping_mode === "direct" ? "envío directo a Chile" : "vía casilla / courier"})</h4>
      <button type="button" class="btn sm imp-origin ${isUsa ? "usa" : ""}" data-act="imp-origin" data-origin="${isUsa ? "other" : "usa"}">${isUsa ? "Origen USA · TLC 0%" : "Otro origen · 6%+3%"}</button>
    </div>
    <div class="imp-detail-grid">
      <div><small>Precio afuera</small><b>${esc(priceLabel)}</b></div>
      <div><small>${imp.shipping_mode === "direct" ? "Envío directo" : "Flete + envío"}</small><b>US$${Math.round((imp.freight_usd || 0) + (imp.us_shipping_usd || 0))}</b></div>
      <div><small>Arancel (${isUsa ? "TLC" : "6%+3%"})</small><b>US$${duty}</b></div>
      <div><small>IVA 19%</small><b>US$${Math.round(imp.vat_usd || 0)}</b></div>
      <div><small>Courier / seguro</small><b>US$${Math.round((imp.courier_fee_usd || 0) + (imp.insurance_usd || 0))}</b></div>
      <div><small>Dólar efectivo</small><b>${clp(imp.effective_rate_clp)} (+${imp.overhead_pct ?? 0}%)</b></div>
    </div>
    <p class="muted" style="margin:0;font-size:12px">${esc(imp.tax_label || "")}${imp.requires_broker ? " · ⚠ FOB ≥ US$1.000 puede requerir Agente de Aduanas (DIN)." : ""}</p>
    ${(l.ai?.fair_abroad_usd || l.ai?.fair_chile_clp) ? `<p class="muted" style="margin:4px 0 0;font-size:12px">Referencia del modelo: ${[
      l.ai.fair_abroad_usd ? `usada afuera ≈ US$${Math.round(l.ai.fair_abroad_usd).toLocaleString("en-US")}` : "",
      l.ai.fair_price_clp && l.ai.fair_basis === "landed" ? `importada a Chile ≈ ${clp(l.ai.fair_price_clp)}` : "",
      l.ai.fair_chile_clp ? `usada en Chile ≈ ${clp(l.ai.fair_chile_clp)}` : "",
    ].filter(Boolean).join(" · ")}</p>` : ""}
  </div>`;
}

function notesForumHTML(l) {
  const thread = Array.isArray(l.note_thread) ? l.note_thread : [];
  const lastIsUser = thread.length > 0 && thread[thread.length - 1].role === "user";
  const countLabel = thread.length ? `<span class="muted" style="font-size:12px">${thread.length} ${thread.length === 1 ? "mensaje" : "mensajes"}</span>` : "";
  const posts = thread.map((e) => {
    const isAi = e.role === "assistant";
    let deltaPill = "";
    if (isAi) {
      if (e.score_before != null && e.score_after != null && e.score_before !== e.score_after) {
        const cls = e.score_after > e.score_before ? "pos" : "neg";
        deltaPill = `<span class="note-delta ${cls}">${e.score_before} → ${e.score_after}</span>`;
      } else if (e.delta_nota) {
        const cls = e.delta_nota > 0 ? "pos" : "neg";
        deltaPill = `<span class="note-delta ${cls}">${e.delta_nota > 0 ? "+" : ""}${e.delta_nota} pts</span>`;
      } else {
        deltaPill = `<span class="note-delta">Sin cambio</span>`;
      }
    }
    let propPill = "";
    if (isAi && e.propagated_count) {
      propPill = `<span class="note-delta prop">+${e.propagated_count} ${e.propagated_count === 1 ? "copia" : "copias"}</span>`;
    }
    return `<div class="note-post ${isAi ? "is-ai" : "is-user"}${e.auto_from ? " is-auto" : ""}" data-note-id="${esc(e.id || "")}">
      <div class="note-meta">
        <span class="note-author ${isAi ? "ai" : ""}">${isAi ? `↳ ✦ ${esc(e.llm || "Guitar Hub")}` : "Tú"}</span>
        ${deltaPill}${propPill}
        ${e.at ? `<span class="note-time">${timeAgo(e.at)}</span>` : ""}
        ${e.id ? `<button type="button" class="note-del" data-act="note-del" data-note-id="${esc(e.id)}" title="${e.auto_from ? "Quitar ajuste automático" : isAi ? "Quitar respuesta" : "Eliminar nota"}">✕</button>` : ""}
      </div>
      <div class="note-body">${esc(e.text)}</div>
    </div>`;
  }).join("");
  return `<div class="block notes">
    <div class="notes-head"><h4>Mis notas</h4>${countLabel}</div>
    ${thread.length ? `<div class="note-forum">${posts}</div>` : `<p class="note-empty">Sin notas todavía. Agrega datos del vendedor, detalles reales o tu opinión: quedará como hilo con la respuesta breve de Guitar Hub.</p>`}
    <textarea id="notes" rows="2" aria-label="Nueva nota" placeholder="Escribe una nota (ej. no acepta permuta, bajó a 2M, trastes gastados)…">${esc(state.noteDrafts.get(l.id))}</textarea>
    <div class="note-row">
      <button type="button" class="btn sm primary" data-act="rescore">✦ ${lastIsUser ? "Comentar o recalcular notas" : "Comentar y recalcular"}</button>
      <button type="button" class="btn sm ghost" data-act="note-only" title="Guarda la nota en el hilo sin gastar cuota IA">Solo anotar</button>
      <span class="muted">Ctrl+Enter para enviar · respuesta breve de Guitar Hub.</span>
    </div>
  </div>`;
}

function twinsHTML(l) {
  const twins = l.twins || [];
  if (!twins.length) return "";
  const rows = twins.map((t) => {
    const [cls, srcName] = SRC[t.source] || ["in", t.source];
    const diff = realPrice(l) && t.price >= 10000 ? t.price - l.price : 0;
    const diffTag = diff <= -10000
      ? `<span class="twin-diff down">${clp(-diff)} más barata</span>`
      : diff >= 10000
        ? `<span class="twin-diff up">+${clp(diff)}</span>`
        : `<span class="twin-diff">Mismo precio</span>`;
    return `<button type="button" class="twin-row" data-act="open-twin" data-twin-id="${esc(t.id)}">
      <span class="badge ${cls}">${esc(srcName)}</span>
      <span class="twin-title">${esc(t.title)}</span>
      <b>${clp(t.price)}</b>
      ${diffTag}
    </button>`;
  }).join("");
  return `<div class="twins-box"><h4>⇄ También publicada en / avisos gemelos (${twins.length})</h4><div class="twins-list">${rows}</div></div>`;
}

function renderModal() {
  const l = state.current;
  if (!l) return;
  const ai = l.ai;
  const photos = l.photos || [];
  if (state.photoIdx >= photos.length) state.photoIdx = 0;
  const [cls, name] = SRC[l.source] || ["in", l.source];
  const hiddenKeys = new Set(["Importación", "Precio USA USD", "Envío USA USD", "Tienda", "Origen importación", "País vendedor"]);
  const attrs = Object.entries(l.attributes || {}).filter(([k, v]) => !hiddenKeys.has(k) && v != null && typeof v !== "object");
  const hist = (l.price_history || []).filter((h) => h.price);
  const intl = isInternational(l);

  const navList = state.visibleRows.length ? state.visibleRows : visible();
  const navIdx = navList.findIndex((x) => x.id === l.id);
  const canonBrand = l.brand || ai?.brand || "";
  const sameModelCount = ai?.std_name
    ? state.listings.filter((x) => x.ai?.std_name && x.ai.std_name.toLowerCase() === ai.std_name.toLowerCase()).length
    : 0;

  // Si llegan datos nuevos con un menú abierto, sigue abierto.
  const menus = (root) => [...root.querySelectorAll(".action-more")];
  const card = $("#modal-card"), open = card.dataset.lid === l.id ? menus(card).findIndex((m) => m.open) : -1;
  card.dataset.lid = l.id;
  $("#modal-card").innerHTML = `
    <div class="modal-top-bar">
      ${navIdx >= 0 && navList.length > 1 ? `
        <div class="modal-nav" title="Navegar avisos (teclas K / J)">
          <button type="button" class="btn sm ghost" data-mnav="-1" ${navIdx <= 0 ? "disabled" : ""}>‹ Anterior</button>
          <span class="modal-pos">${navIdx + 1} / ${navList.length}</span>
          <button type="button" class="btn sm ghost" data-mnav="1" ${navIdx >= navList.length - 1 ? "disabled" : ""}>Siguiente ›</button>
        </div>` : ""}
      <button class="icon-btn modal-close" data-close title="Cerrar (Esc)">✕</button>
    </div>
    <div class="gallery">
      <div class="gallery-main${photos.length ? " zoomable" : ""}"${photos.length ? ' data-zoom title="Clic para ampliar la foto"' : ""}>
        ${photos.length ? framed(photos[state.photoIdx], false) : `<div class="noimg" style="font-size:80px;opacity:.2">🎸</div>`}
        ${photos.length ? `<button type="button" class="gal-zoom-btn" data-zoom title="Ampliar la foto">⤢ Ampliar</button>` : ""}
        ${photos.length > 1 ? `<button class="gal-nav prev" data-gal="-1">‹</button><button class="gal-nav next" data-gal="1">›</button>
          <span class="gal-count">${state.photoIdx + 1} / ${photos.length}</span>` : ""}
      </div>
      ${photos.length > 1 ? `<div class="thumbs">${photos.map((p, i) => `<img src="${img(p)}" data-idx="${i}" class="${i === state.photoIdx ? "on" : ""}" loading="lazy">`).join("")}</div>` : ""}
    </div>
    <div class="detail">
      <div>
        <div class="meta-line" style="margin-bottom:8px">
          <span class="badge ${cls}" style="background:var(--surface-2)">${name}</span>
          ${l.location ? `<span>${intl ? "🌍" : "📍"} ${esc(l.location)}</span>` : ""}
          ${l.posted_at ? `<span>Publicado ${timeAgo(l.posted_at)}</span>` : ""}
          <span>Visto por primera vez ${timeAgo(l.first_seen)}</span>
          ${l.seller ? `<span>👤 ${esc(l.seller)}${l.ai?.evitado ? " · prefieres evitarlo" : ""}</span>` : ""}
        </div>
        <h1>${esc(displayTitle(l))}</h1>
        ${displayTitle(l) !== l.title ? `<p class="orig-title" title="Título publicado por el vendedor">Aviso original: ${esc(l.title)}</p>` : ""}
      </div>

      <div class="price-block">
        ${ring(l.ai_score, true)}
        <div style="flex:1;min-width:0">
          <div class="price-row"><span class="price">${clp(l.price)}</span>${abbrPriceChip(l, true)}${fxChip(l)}${delta(l)} ${ai ? verdictChip(l) : ""} ${dealChip(l)}${unseenChip(l)}</div>
          ${valueBar(l.price, ai?.fair_price_clp, intl && ai?.fair_basis === "landed")}
          ${hist.length > 1 ? (() => {
            const prev = hist[hist.length - 2].price, nowP = hist[hist.length - 1].price;
            const diff = prev - nowP;
            const pct = prev > 0 ? Math.round((diff / prev) * 100) : 0;
            return diff > 0
              ? `<div class="price-drop-note">↓ Bajó ${clp(diff)} (−${pct}%) desde ${clp(prev)}</div>`
              : diff < 0
                ? `<div class="price-drop-note up">↑ Subió ${clp(-diff)} desde ${clp(prev)}</div>`
                : "";
          })() : ""}
        </div>
      </div>

      <form id="price-edit-form" class="price-edit-box hidden">
        <input id="price-edit-input" type="text" inputmode="numeric" value="${l.price || ""}" placeholder="Nuevo precio CLP (ej. 1000000 o 1m)" autocomplete="off">
        <button class="btn primary sm" type="submit">Guardar precio</button>
        <button class="btn ghost sm" type="button" data-act="price-cancel">Cancelar</button>
      </form>

      ${importBreakdownHTML(l)}

      <div class="actions modal-actions">
        ${l.source === "permuta" ? `<button class="btn primary" data-act="trade">Ver la permuta ⇄</button>` : `<a class="btn primary" href="${esc(l.url)}" target="_blank" rel="noopener">Abrir aviso ↗</a>`}
        <button class="btn" data-act="fav" title="${l.favorite ? "Quitar de favoritos" : "Guardar en favoritos"}">${l.favorite ? "★ Favorito" : "☆ Favorito"}</button>
        ${l.hidden ? `<button class="btn" data-act="hide">↩ Recuperar</button>` : `<details class="action-more discard">
          <summary class="btn" title="Sacarla de tus ofertas">✕ Descartar</summary>
          <div class="action-menu">${Object.entries(DISCARD).map(([k, v]) => `<button type="button" data-act="discard" data-why="${k}">${v}</button>`).join("")}</div>
        </details>`}
        ${!state.cloud && ai && ai.verdict !== "no_es_guitarra" ? `<button class="btn" data-act="reprice" ${state.jobRunning ? "disabled" : ""} title="Ejecuta el Economista + Tasador para buscar ventas usadas y precio nueva en tienda">💼 Economista</button>` : ""}
        <button class="btn" data-act="msg" title="Redactar mensaje de negociación para el vendedor">💬 Escribir</button>
        <select id="stage" title="Estado de seguimiento"><option value="">Seguimiento…</option>${Object.entries(STAGE).map(([k, v]) => `<option value="${k}" ${l.stage === k ? "selected" : ""}>${v}</option>`).join("")}</select>
        <details class="action-more">
          <summary class="btn ghost" title="Más acciones">⋯</summary>
          <div class="action-menu">
            ${!state.cloud && ["facebook", "mercadolibre", "reverb"].includes(l.source) ? `<button type="button" data-act="recheck" ${l.source !== "mercadolibre" && state.jobRunning ? "disabled" : ""}>↻ Actualizar precio desde el aviso</button>` : ""}
            <button type="button" data-act="price-edit">✎ Corregir precio manual</button>
            <button type="button" data-act="verify" ${state.jobRunning || !ai ? "disabled" : ""}>✦ ${ai?.verified ? "Volver a verificar fotos y modelo" : "Investigar y verificar"}</button>
            <button type="button" class="danger-item" data-act="kind">${isGuitar(l) ? "No es guitarra eléctrica" : "Sí es guitarra eléctrica"}</button>
          </div>
        </details>
      </div>

      ${l.hidden ? `<div class="flags"><h4>La descartaste${DISCARD[l.hidden_why] ? `: ${DISCARD[l.hidden_why].toLowerCase()}` : ""}</h4></div>` : ""}
      ${l.attributes?.Vendido ? `<div class="flags"><h4>Este aviso figura como vendido</h4></div>` : ""}
      ${twinsHTML(l)}
      <div id="seller-msg" class="seller-msg hidden"></div>

      ${(() => {
        const activeTab = state.modalTab || "resumen";
        const notesN = Array.isArray(l.note_thread) ? l.note_thread.length : 0;
        const hasFullAna = Boolean(ai?.analysis);
        const tabBar = `<div class="modal-tabs" role="tablist">
          <button type="button" role="tab" class="${activeTab === "resumen" ? "on" : ""}" data-mtab="resumen">Resumen</button>
          <button type="button" role="tab" class="${activeTab === "economista" ? "on" : ""}" data-mtab="economista">💼 Economista</button>
          <button type="button" role="tab" class="${activeTab === "ficha" ? "on" : ""}" data-mtab="ficha">📋 Ficha y análisis</button>
          <button type="button" role="tab" class="${activeTab === "notas" ? "on" : ""}" data-mtab="notas">💬 Notas${notesN ? ` <b>${notesN}</b>` : ""}</button>
        </div>`;

        const identRow = [canonBrand, ai?.model, ai?.origin].some(Boolean) || sameModelCount > 1 ? `<div class="ident compact">
          ${canonBrand ? `<button type="button" class="ident-btn" data-act="filter-brand" data-brand="${esc(canonBrand)}" title="Filtrar ranking por ${esc(canonBrand)}">${esc(canonBrand)} ↗</button>` : ""}
          ${ai?.model ? `<span>${esc(ai.model)}</span>` : ""}
          ${ai?.origin ? `<span>${esc(ai.origin)}</span>` : ""}
          ${sameModelCount > 1 ? `<button type="button" class="ident-btn accent" data-act="filter-model" data-model="${esc(ai.std_name)}">⇄ ${sameModelCount} iguales</button>` : ""}
        </div>` : "";

        let tabBody = "";
        if (activeTab === "resumen") {
          const decisionBox = ai && DECISION[ai.decision]
            ? `<div class="decision d-${ai.decision}"><b>${esc(llmName(ai))}: ${DECISION[ai.decision][0]}</b><span>${esc(ai.decision_why)}</span></div>`
            : ai && gist(ai)
              ? `<p class="ai-summary" style="margin:0">${esc(gist(ai))}</p>`
              : `<p class="muted" style="margin:0;font-size:13px">Este aviso aún no fue analizado. Pulsa <b>Rankear pendientes</b>.</p>`;
          tabBody = `<div class="mtab-pane">
            ${identRow}
            ${identificationHTML(ai)}
            ${decisionBox}
            ${dealHTML(l)}
            ${buyPlanCompactHTML(l)}
            ${ai ? `<div class="lists">${list("A favor", (ai.pros || []).slice(0, 4), "pros")}${list("En contra", (ai.cons || []).slice(0, 4), "cons")}</div>` : ""}
            ${ai?.red_flags?.length ? list("⚠ Alertas", ai.red_flags, "flags") : ""}
            ${breakdownHTML(ai)}
            ${upgradeHTML(l)}
            ${ai && ai.verdict !== "no_es_guitarra" ? `<div class="resumen-foot">
              ${hasFullAna
                ? `<button type="button" class="btn sm ghost" data-mtab="ficha">📖 Leer análisis completo y ficha →</button>`
                : `<button type="button" class="btn sm ghost" data-act="explain-open">✦ Generar análisis a fondo</button>`}
              ${l.description ? `<button type="button" class="btn sm ghost" data-mtab="ficha">Ver descripción</button>` : ""}
            </div>` : ""}
          </div>`;
        } else if (activeTab === "economista") {
          tabBody = `<div class="mtab-pane">
            ${buyPlanHTML(l)}
            ${ai?.negotiation ? `<div class="nego"><b>💬 Táctica sugerida:</b> ${esc(ai.negotiation)}</div>` : ""}
            ${list("Preguntas clave para negociar", ai?.questions_for_seller, "block")}
            ${hist.length > 1 ? `<div class="block"><h4>Historial de precio</h4><div class="hist">${hist.map((h) => `<span>${clp(h.price)} <span class="muted">(${new Date(h.at).toLocaleDateString("es-CL")})</span></span>`).join(" → ")}</div></div>` : ""}
          </div>`;
        } else if (activeTab === "ficha") {
          tabBody = `<div class="mtab-pane">
            <div id="ai-analysis" class="ai-analysis">${analysisHTML(l)}</div>
            <div class="ficha-panel"><h4>Especificaciones del modelo${l.ficha?.nombre ? ` · ${esc(l.ficha.nombre)}` : ""}</h4>${fichaHTML(l)}${factsHTML(l)}</div>
            ${l.description ? `<div class="block"><h4>Descripción del vendedor</h4><pre class="desc">${esc(l.description)}</pre></div>` : ""}
            ${attrs.length ? `<details class="modal-acc"><summary><span>Características del aviso</span><small class="muted">${attrs.length} datos</small></summary><div class="modal-acc-body"><dl class="attrs">${attrs.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl></div></details>` : ""}
            ${teamHTML(l)}
          </div>`;
        } else {
          tabBody = `<div class="mtab-pane">
            ${notesForumHTML(l)}
            ${hist.length > 1 ? `<div class="block"><h4>Historial de precio</h4><div class="hist">${hist.map((h) => `<span>${clp(h.price)} <span class="muted">(${new Date(h.at).toLocaleDateString("es-CL")})</span></span>`).join(" → ")}</div></div>` : ""}
          </div>`;
        }
        return tabBar + tabBody;
      })()}
    </div>`;
  if (open >= 0 && menus(card)[open]) menus(card)[open].open = true;
}

function stepModalListing(delta) {
  if (!state.current) return;
  const list = state.visibleRows.length ? state.visibleRows : visible();
  const idx = list.findIndex((x) => x.id === state.current.id);
  const next = list[idx + delta];
  if (next) openListing(next.id);
}

function clearAllFilters(reload = true) {
  const f = state.filters;
  const needsServer = reload && Boolean(
    f.q || f.source || f.region || f.verdict || f.min_price || f.max_price
    || f.favorites || f.hidden || f.discarded || f.dropped || f.stage
  );
  const keepSort = f.sort;
  Object.assign(f, defaultFilters(), { sort: keepSort });
  syncMarketChrome();
  renderActiveFilters();
  if (needsServer) loadDeals(); else renderDeals();
}

// Al navegar por una galería, conservar la ficha, el foco y los borradores de notas o edición.
function paintGallery(root, picture, index, count) {
  const main = $(".gallery-main", root);
  if (!main) return;
  $(".frame", main)?.remove();
  main.insertAdjacentHTML("afterbegin", picture);
  const label = $(".gal-count", main);
  if (label) label.textContent = (index + 1) + " / " + count;
  $$(".thumbs img", root).forEach((thumb, i) => thumb.classList.toggle("on", i === index));
}

function setPhoto(i) {
  const n = state.current?.photos?.length || 0;
  if (!n) return;
  state.photoIdx = (i + n) % n;
  paintGallery($("#modal-card"), framed(state.current.photos[state.photoIdx], false), state.photoIdx, n);
}

const lightbox = createLightbox($("#lightbox"));
const openLightbox = lightbox.open;

// ------------------------------------------------------------------ tareas
let pollTimer = null;
state.jobViewIdx = -1; // -1 = tarea actual; >=0 = índice en history
state.lastJobData = null;

function toggleActivityDrawer(forceOpen = null) {
  const bar = $("#jobbar");
  const btn = $("#btn-activity");
  if (!bar) return;
  const open = forceOpen === null ? bar.classList.contains("hidden") : !!forceOpen;
  bar.classList.toggle("hidden", !open);
  btn?.classList.toggle("is-open", open);
  btn?.setAttribute("aria-expanded", String(open));
  if (open) {
    renderJobDrawer(state.lastJobData);
    const logEl = $("#job-log");
    if (logEl) logEl.scrollTop = logEl.scrollHeight;
  }
}

function renderJobDrawer(data) {
  const bar = $("#jobbar");
  const cur = data?.current || null;
  const hist = Array.isArray(data?.history) ? [...data.history].reverse() : [];
  // Evita duplicar la tarea actual si ya terminó y coincide con hist[0]
  const past = hist.filter((h) => !cur || h.started !== cur.started || h.label !== cur.label).slice(0, 5);
  const shown = state.jobViewIdx >= 0 && past[state.jobViewIdx] ? past[state.jobViewIdx] : cur;
  const isCurrent = shown === cur;
  const isRunning = isCurrent && cur?.status === "running";

  const pr = isRunning && cur.progress?.total ? cur.progress : null;
  const pct = pr ? Math.max(2, Math.min(100, Math.round((pr.done / pr.total) * 100))) : null;
  bar.classList.toggle("has-progress", !!pr);
  bar.classList.toggle("idle", !shown);
  bar.classList.toggle("done", !!shown && ["done", "cancelled"].includes(shown.status));
  bar.classList.toggle("error", !!shown && shown.status === "error");
  $(".jobbar-progress div").style.width = pct != null ? `${pct}%` : "0%";
  $("#job-cancel")?.classList.toggle("hidden", !isRunning);

  const pctEl = $("#job-pct");
  if (pctEl) {
    pctEl.classList.toggle("hidden", !pr);
    if (pr) pctEl.textContent = `${pct}% · ${pr.done}/${pr.total}`;
  }
  const elEl = $("#job-elapsed");
  if (elEl) {
    const startTs = shown?.started ? new Date(shown.started).getTime() : null;
    const endTs = shown?.finished ? new Date(shown.finished).getTime() : Date.now();
    const secs = startTs ? Math.max(0, Math.floor((endTs - startTs) / 1000)) : null;
    elEl.classList.toggle("hidden", secs == null);
    if (secs != null) elEl.textContent = `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
  }

  // Botón discreto en la barra superior
  const pill = $("#btn-activity");
  const dot = $("#act-dot");
  const spin = $("#act-spin");
  const txt = $("#act-text");
  if (pill && txt) {
    const runningNow = cur?.status === "running";
    pill.classList.toggle("running", runningNow);
    pill.classList.toggle("done", !runningNow && cur?.status === "done");
    pill.classList.toggle("error", !runningNow && cur?.status === "error");
    dot?.classList.toggle("hidden", runningNow);
    spin?.classList.toggle("hidden", !runningNow);
    if (runningNow) {
      const pCur = cur.progress?.total ? Math.max(2, Math.min(100, Math.round((cur.progress.done / cur.progress.total) * 100))) : null;
      const secsNow = cur.started ? Math.max(0, Math.floor((Date.now() - new Date(cur.started).getTime()) / 1000)) : 0;
      const mmss = `${Math.floor(secsNow / 60)}:${String(secsNow % 60).padStart(2, "0")}`;
      txt.textContent = pCur != null ? `${pCur}% · ${mmss}` : `En curso · ${mmss}`;
      pill.title = `${cur.label} (${mmss}) — clic para ver registro detallado`;
    } else if (cur?.status === "error") {
      txt.textContent = "Error · Registro";
      pill.title = `${cur.label}: error — clic para ver detalles`;
    } else if (cur?.status === "done") {
      txt.textContent = "Registro";
      pill.title = `Última tarea: ${cur.label} ✓ — clic para ver registro`;
    } else {
      txt.textContent = "Registro";
      pill.title = "Ver registro detallado de actividad y tareas";
    }
  }

  if (shown) {
    $("#job-label").textContent = shown.status === "running"
      ? shown.label
      : shown.status === "done"
        ? `${shown.label} ✓`
        : shown.status === "cancelled"
          ? `${shown.label}: detenido`
          : `${shown.label}: error`;
    const entries = Array.isArray(shown.log) ? shown.log : [];
    const last = entries[entries.length - 1];
    const step = pr?.label ? `${pr.label} · ` : "";
    $("#job-msg").textContent = step + (last ? last.msg.trim() : "Iniciando…");
    const logEl = $("#job-log");
    const atBottom = logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight < 36;
    logEl.innerHTML = entries.length
      ? entries.map((x) => {
          const lvl = x.lvl || (/^error|origen:/i.test(x.msg) ? "error" : /^⚠|detenido/i.test(x.msg) ? "warn" : /^✓|listo/i.test(x.msg) ? "ok" : "info");
          return `<div class="log-line lvl-${esc(lvl)}"><span class="log-t">${esc(x.t || "")}</span><span class="log-m">${esc(x.msg || "")}</span></div>`;
        }).join("")
      : `<div class="muted" style="font-size:12px">Sin líneas registradas todavía.</div>`;
    if (atBottom) logEl.scrollTop = logEl.scrollHeight;
  } else {
    $("#job-label").textContent = "Actividad";
    $("#job-msg").textContent = "Aquí verás el detalle paso a paso de búsquedas, tasaciones y estudios de mercado.";
    $("#job-log").innerHTML = `<div class="muted" style="font-size:12px">No hay tareas ejecutadas en esta sesión.</div>`;
  }

  const histBox = $("#job-history");
  if (histBox) {
    if (cur && past.length) {
      histBox.classList.remove("hidden");
      histBox.innerHTML = [
        `<button type="button" class="job-hist-btn ${state.jobViewIdx === -1 ? "on" : ""} ${cur.status === "error" ? "err" : ""}" data-jhist="-1">Actual: ${esc(cur.label.slice(0, 26))}</button>`,
        ...past.map((h, i) => `<button type="button" class="job-hist-btn ${state.jobViewIdx === i ? "on" : ""} ${h.status === "error" ? "err" : ""}" data-jhist="${i}">${h.status === "error" ? "✖ " : h.status === "done" ? "✓ " : ""}${esc((h.label || "Tarea").slice(0, 24))}</button>`),
      ].join("");
    } else {
      histBox.classList.add("hidden");
    }
  }
}

function paintMobile(info) {
  const panel = $("#mobile-radar");
  panel.classList.toggle("hidden", !state.cloud || state.market !== "local");
  if (!state.cloud) return;
  const job = info?.job;
  const { status, kind, result } = job || {};
  const waiting = status === "queued" || status === "reserved";
  const busy = waiting || status === "running";
  const title = { refresh: "Buscar nuevas", recheck: "Revisar vigentes", identify: "Investigar" }[kind] || "";
  const detail = kind === "identify" ? (result?.reviewed || 0) + " revisadas"
    : kind === "recheck" ? (result?.fb_checked || 0) + " revisadas" : (result?.new || 0) + " nuevas";
  const pc = info?.online ? "PC disponible" : "Abre la versión actualizada en tu PC y activa la búsqueda móvil en Ajustes.";
  const texts = {
    queued: title + " en cola hasta 12 h. " + pc, reserved: "El PC está tomando la solicitud…",
    running: title + " en curso en el PC…", done: title + " · " + detail + " · lista sincronizada.",
    error: "La tarea no se completó. Revisa la actividad en el PC.",
    expired: "La solicitud venció. Revisa la conexión del PC y vuelve a intentarlo.",
    blocked: "Facebook bloqueó la búsqueda. Revisa la sesión en tu PC.",
    partial: "Actualización parcial · " + detail + ". Revisa la actividad en el PC.",
  };
  $("#pc-status").textContent = texts[status] || pc;
  $$("[data-mobile]").forEach((b) => {
    if (b.dataset.mobile === "cancel") b.classList.toggle("hidden", !waiting);
    else b.disabled = busy;
  });
  $("#scout-run").disabled = busy || state.jobRunning;
}

async function mobileRequest(kind) {
  try {
    state.mobile = await api("/api/mobile/request", { method: "POST", body: { kind } });
    paintMobile(state.mobile);
    if (kind === "identify") toast("Revisión solicitada al PC.");
  } catch (e) { toast(e.message, true); }
}

async function pollJob() {
  clearTimeout(pollTimer);
  if (!state.authenticated) return;
  let data;
  try { data = await api("/api/job"); } catch { if (state.authenticated) pollTimer = setTimeout(pollJob, 4000); return; }
  if (!state.authenticated) return;
  if (state.cloud && data.mobile) {
    const job = data.mobile.job;
    const finished = job && ["done", "partial", "blocked"].includes(job.status)
      && (!state.mobile || state.mobile.job?.id !== job.id || state.mobile.job?.status !== job.status);
    const hadState = Boolean(state.mobile);
    state.mobile = data.mobile;
    paintMobile(state.mobile);
    if (state.aiBridgeOnline !== !!data.ai_bridge_online) {
      state.aiBridgeOnline = !!data.ai_bridge_online;
      updateAiBadges(state.money, state.balances);
    }
    if (hadState && finished && isDealsView()) loadDeals({ revalidate: true });
  }
  state.lastJobData = data;
  const job = data.current;
  const wasRunning = state.jobRunning;
  state.jobRunning = job?.status === "running";
  if (state.jobRunning && !wasRunning) state.jobViewIdx = -1;
  $("#btn-refresh").disabled = state.jobRunning;
  if (!state.cloud) $("#scout-run").disabled = state.jobRunning;
  const syncBtn = $("#btn-sync-freshness");
  if (syncBtn) syncBtn.disabled = state.jobRunning;
  renderJobDrawer(data);
  const r0 = job?.result || {};
  const claudeJob = job && (["rank", "verify"].includes(job.kind) || r0.claude_error || r0.ranked);
  if (claudeJob && !state.jobRunning) showClaudeError(r0.claude_error || r0.error || "");
  if (wasRunning !== state.jobRunning && state.setupModalId && !state.setupModalEdit) {
    renderSetupModal();
  }
  if (state.jobRunning) {
    // Refresco progresivo mientras trabaja sin hacer saltar el scroll si el usuario está navegando abajo o con un modal abierto.
    if (isDealsView() && Date.now() - (pollJob._lastReload || 0) > 4000) {
      pollJob._lastReload = Date.now();
      const modalOpen = !$("#modal")?.classList.contains("hidden");
      if (!modalOpen && window.scrollY < 450) loadDeals({ revalidate: true });
      else loadStats(state.market, { forceNetwork: true }).catch(() => {});
    }
    if (state.view === "imports" && Date.now() - (pollJob._lastImportReload || 0) > 3000) {
      pollJob._lastImportReload = Date.now();
      api("/api/imports").then((rows) => { state.importRows = rows; renderImportStats(); renderImports(); });
    }
    pollTimer = setTimeout(pollJob, 1500);
  } else {
    if (wasRunning) {
      if (isDealsView()) loadDeals({ revalidate: true });
      if (state.view === "searches") loadSearches();
      if (state.view === "setup") loadSetup();
      if (state.view === "imports") loadImports();
      if (job?.kind === "setup") api("/api/settings").then((s) => { state.money = s; cacheSet("settings", s); });
      if (job?.kind === "sync") api("/api/app").then(applyRuntimeMode).catch(() => {});
      if (job?.kind === "market_study" && state.view === "settings") loadMarketStudy().catch(() => {});
      if (state.current && !$("#modal").contains(document.activeElement?.closest("textarea"))) openListing(state.current.id);
      if (job?.kind === "refresh") notifyDeals(job.started);
      const r = job?.result || {};
      if (job?.status === "error") toast(r.error || "La tarea falló", true);
      else if (r.claude_error) toast(`${r.found ?? 0} avisos encontrados (${r.new ?? 0} nuevos), pero la IA no pudo analizarlos.`, true);
      else if (job?.kind === "identify") toast((r.reviewed || 0) + " revisadas · " + (r.identified || 0) + " identificadas · " + (r.priced || 0) + " tasadas");
      else if (job?.kind === "sync") toast(`☁ Sincronizado con la nube (${r.pushed_listings ?? 0} avisos, ${r.pushed_photos ?? 0} fotos).`);
      else if (job?.kind === "market_study") toast(`📊 Estudio de mercado actualizado (${r.updated_segments ?? 0} segmentos calibrados) y precios recalculados ✓`);
      else if (job?.kind === "reprice") toast(r.fair_price_clp ? `💼 Economista: precio justo actualizado a ${clp(r.fair_price_clp)} ✓` : "💼 Economista terminó la re-tasación ✓");
      else if (job?.kind === "refresh") toast(`Listo: ${r.found ?? 0} avisos (${r.new ?? 0} nuevos), ${r.ranked ?? 0} analizados.`);
      else if (job?.kind === "recheck") toast(`Revisión lista: ${(r.fb_checked ?? 0) + (r.reverb_checked ?? 0)} revisados · ${(r.fb_sold ?? 0) + (r.reverb_sold ?? 0)} vendidos · ${(r.fb_price_changed ?? 0) + (r.reverb_price_changed ?? 0)} cambiaron de precio.`);
      else if (job?.kind === "setup" && r.fotos != null) toast(`Fotos listas: ${r.fotos} de ${r.de ?? r.fotos} encontradas ✓`);
      else if (job?.kind === "setup" && r.tasadas != null) toast(`Tasación lista: ${r.tasadas} de ${r.de ?? r.tasadas} guitarras tasadas ✓`);
      else if (job?.kind === "setup" && r.roles != null) toast(`Recomendaciones actualizadas (${r.roles} rol${r.roles === 1 ? "" : "es"}) ✓`);
      else if (job?.kind === "import_discover") toast(`Internacional: ${r.found ?? 0} avisos verificados (${r.new ?? 0} nuevos).`);
      else if (job?.status === "cancelled") toast("Detenido. Lo avanzado quedó guardado.");
      else if (r.message) toast(r.message);
      else if (job?.kind === "rank") toast(`Se analizaron ${r.ranked ?? 0} avisos.`);
      else toast("Análisis listo.");
    }
    pollTimer = setTimeout(pollJob, 10000);
  }
}

// Catálogo completo: el pesado puede tomar días y sigue solo cuando vuelve la cuota.
const num = (n) => Number(n || 0).toLocaleString("es-CL");
// La barra: cuántas de gama media para arriba ya tienen fotos y análisis escrito.
function paintDeep(s) {
  const heavy = s.modo && s.modo !== "light", show = Boolean(heavy && s.estado !== "listo");
  $("#deep-progress").classList.toggle("hidden", !show);
  if (state.cloud) $("#deep-panel").classList.toggle("hidden", !show); // en el celular el panel solo trae esta barra
  if (!show) return;
  const goal = s.meta ?? s.total, deep = goal ? (100 * s.a_fondo) / goal : 0; // la meta son las de gama media para arriba
  const shown = deep.toLocaleString("es-CL", { maximumFractionDigits: deep < 10 ? 1 : 0 });
  $("#deep-title").textContent = `Análisis a fondo: ${num(s.a_fondo)} de ${num(goal)} (${shown}%)`;
  const back = s.vuelve * 1000 > Date.now() ? new Date(s.vuelve * 1000).toLocaleString("es-CL", { weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false }) : "";
  $("#deep-state").textContent = s.estado === "detenido" ? "Detenido" : back ? `${/cuota/i.test(s.motivo) ? "Sin cuota por ahora" : "Descansando"} · sigue ${back}` : state.cloud ? "Avanza cuando la app del PC está abierta" : s.espera ? `Espera que termine: ${s.espera}` : s.estado === "andando" ? "En curso" : "Sigue en un momento";
  const bar = $("#deep-bar");
  bar.setAttribute("aria-valuenow", Math.round(deep));
  bar.children[0].style.width = `${deep}%`;
  $("#deep-detail").textContent = `Importantes: ${num(s.importantes_listas)} de ${num(s.importantes_total)} · Con puntaje nuevo: ${num(s.puntuadas)} de ${num(s.total)}${s.ultima_hora ? ` · En la última hora: ${num(s.ultima_hora)} a fondo` : ""}`;
}
const refreshDeep = () => api("/api/catalog").then(paintDeep).catch(() => {}); // sin conexión se queda lo último

async function loadCatalog() {
  const s = await api("/api/catalog");
  paintDeep(s);
  const live = ["andando", "pausa"].includes(s.estado);
  const back = s.vuelve ? ` Sigue solo el ${new Date(s.vuelve * 1000).toLocaleString("es-CL", { weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false })}.` : "";
  $("#catalog-status").textContent = !s.modo ? "Vuelve a analizar todas las guitarras."
    : `${s.nombre}: ${{ andando: "en marcha", pausa: "en pausa", detenido: "detenido", listo: "terminado" }[s.estado]}. ${s.modo === "light" ? `${num(s.puntuadas)} de ${num(s.total)} con puntaje.` : `${num(s.a_fondo)} de ${num(s.meta ?? s.total)} a fondo.`} ${s.motivo || ""}${back}${s.atento && s.estado !== "detenido" ? " Ahora solo analiza a fondo las nuevas." : ""}`;
  $("#catalog-more").classList.toggle("hidden", $("#deep-progress").classList.contains("hidden"));
  $("#catalog [data-catalog=parar]").classList.toggle("hidden", !live && !(s.atento && s.estado === "listo"));
  const heavy = live && s.modo !== "light";
  $("#catalog [data-catalog=corrido]").classList.toggle("hidden", !heavy || Boolean(s.corrido));
  $("#catalog [data-catalog=pausado]").classList.toggle("hidden", !heavy || !s.corrido);
}
const CATALOG_ASK = {
  light: "Vuelve a puntuar todas las guitarras con los modelos de siempre. ¿Partir?",
  opus: "Analiza con Opus 5.6: primero las importantes completas, después de a poco el resto desde gama media (nivel 4, como una Ibanez RG320). Usa mucha cuota de tu plan de Claude y puede tomar varios días; sigue solo cuando se renueva. ¿Partir?",
  astra: "Analiza con Astra: primero las importantes completas, después de a poco el resto desde gama media (nivel 4, como una Ibanez RG320). Usa mucha cuota de tu plan de ChatGPT y puede tomar varios días; sigue solo cuando se renueva. ¿Partir?",
};

async function startJob(path, body = {}) {
  try {
    await api(path, { method: "POST", body });
    state.jobRunning = true;
    state.jobViewIdx = -1;
    pollJob();
  } catch (e) { toast(e.message, true); }
}

// ------------------------------------------------------------------ Mercado Libre (ventana propia en la app; pestaña fuera de ella)
const ML_DEFAULT_URL = "https://listado.mercadolibre.cl/instrumentos/guitarras/electricas/usado/";

async function openMl(url) {
  let target = url || ML_DEFAULT_URL;
  if (state.desktop) {
    try {
      await api("/api/ml/open", { method: "POST", body: { url: target } });
      toast("Recorre Mercado Libre en la ventana que se abrió: cada página se guarda y se puntúa sola.");
    } catch (e) { toast(e.message, true); }
    return;
  }
  if (target === "__stale__") {
    try {
      const next = await api("/api/ml/next-stale");
      target = next?.url || ML_DEFAULT_URL;
      if (next?.remaining) toast(`Abriendo el aviso más antiguo de ML en Chrome (${next.remaining} por revisar).`);
    } catch {
      target = ML_DEFAULT_URL;
    }
  }
  window.open(target, "_blank", "noopener");
}

// ------------------------------------------------------------------ búsquedas
async function loadSearches() {
  const [rows, settings] = await Promise.all([api("/api/searches"), api("/api/settings")]);
  const ml = (q) => `https://listado.mercadolibre.cl/instrumentos/guitarras/electricas/usado/${encodeURIComponent(q.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/[^a-z0-9]+/g, "-"))}`;
  const fb = (s) => `https://www.facebook.com/marketplace/${settings.fb_city || "santiago"}/search/?query=${encodeURIComponent(s.query)}`;
  $("#search-list").innerHTML = rows.map((s) => {
    const res = s.last_result?.by_source || {};
    const resLines = !s.enabled ? "" : Object.entries(res).map(([src, r]) =>
      r.error ? `<span class="err">${SRC[src]?.[1] || src}: ${esc(r.error)}</span>` : `<span>${SRC[src]?.[1] || src}: ${r.found} avisos, ${r.new} nuevos</span>`).join("");
    return `<div class="srow ${s.enabled ? "" : "off"}" data-id="${s.id}">
      <div>
        <h4>${esc(s.query)}</h4>
        <div class="sub">
          ${s.sources.map((x) => `<span class="badge ${SRC[x]?.[0]}" style="background:var(--surface-2)">${SRC[x]?.[1]}</span>`).join("")}
          <span>${!s.enabled ? "en pausa" : s.last_run ? `última: ${timeAgo(s.last_run)}` : "nunca ejecutada"}</span>
        </div>
      </div>
      <div class="btns">
        ${!state.cloud ? `<button class="btn sm" data-sact="run" ${state.jobRunning ? "disabled" : ""}>↻ Ejecutar</button>` : ""}
        <details class="action-more">
          <summary class="btn sm ghost" title="Más acciones" aria-label="Más acciones para ${esc(s.query)}">⋯</summary>
          <div class="action-menu">
            <a href="${ml(s.query)}" target="_blank" rel="noopener" title="El Hub guarda los avisos que veas">Abrir en Mercado Libre ↗</a>
            <a href="${fb(s)}" target="_blank" rel="noopener">Abrir en Facebook ↗</a>
            <button type="button" data-sact="toggle">${s.enabled ? "Pausar" : "Activar"}</button>
            <button type="button" data-sact="edit">Editar</button>
            <button type="button" class="danger-item" data-sact="del">Eliminar</button>
          </div>
        </details>
      </div>
      ${resLines ? `<div class="res">${resLines}</div>` : ""}
    </div>`;
  }).join("") || `<div class="empty"><h3>Sin búsquedas</h3><p>Crea una a la derecha.</p></div>`;
  state.searches = rows;
}

function fillSearchForm(s) {
  const f = $("#search-form");
  f.id.value = s?.id || "";
  f.query.value = s?.query || "";
  f.src_facebook.checked = !s || s.sources.includes("facebook");
  f.src_mercadolibre.checked = !s || s.sources.includes("mercadolibre");
  $("#search-form-title").textContent = s ? "Editar búsqueda" : "Nueva búsqueda";
}

// ------------------------------------------------------------------ ajustes
function applySettingsForm(s) {
  if (!s) return;
  const f = $("#settings-form");
  if (f) {
    for (const [k, v] of Object.entries(s)) {
      const el = f.elements[k];
      if (!el) continue;
      if (el.type === "checkbox") el.checked = !!v; else el.value = v;
    }
    if (s.llm_provider === "smart" && s.chatgpt_enabled !== true) f.elements.llm_provider.value = "google_hybrid";
    f.elements.mobile_refresh_enabled.checked = s.mobile_refresh_enabled === true;
    f.elements.cloud_ai_bridge.checked = s.cloud_ai_bridge === true;
    updateProviderControls();
    const t = f.elements.trade_max_clp;
    if (t) {
      t.readOnly = !!s.trade_auto;
      t.title = s.trade_auto ? "Se calcula solo: tu efectivo máximo más lo que vale la mejor de tus cosas para permutar (se marcan en Mi setup)" : "";
    }
  }
  state.money = s;
  updateAiBadges(s, state.balances);
}

async function loadSettings() {
  const form = $("#settings-form");
  const save = form.querySelector('[type="submit"]');
  const status = $("#settings-saved");
  save.disabled = true;
  status.textContent = "Cargando ajustes…";
  try {
    // Solo la respuesta completa permite guardar. La copia local omite datos de sincronización.
    const result = await apiCached("settings", "/api/settings", {
      forceNetwork: true, onCached: applySettingsForm, onFresh: applySettingsForm,
    });
    if (result.superseded) return;
    if (result.fromOfflineCache) {
      status.textContent = "Ajustes guardados en este equipo. Vuelve a conectarte para editar.";
      return;
    }
    save.disabled = false;
    status.textContent = "";
  } catch {
    status.textContent = "No se pudieron cargar los ajustes. Vuelve a intentarlo.";
    return;
  }
  refreshAiStatus().catch(() => {});
  refreshDeep();
  if (!state.cloud) {
    loadProviderBalances().catch(() => {});
    loadDeepStatus().catch(() => {});
  }
  loadMarketStudy().catch(() => {});
  loadModelLibrary().catch(() => {});
  loadRuntime().catch(() => {});
}

const REGIME_LABEL = {
  comprador: ["Mercado de comprador", "pos"],
  equilibrado: ["Mercado equilibrado", "mid"],
  vendedor: ["Mercado de vendedor", "warn"],
};

const STUDY_HEAD = `<thead><tr><th>Tipo</th><th title="Cuánto vale usada respecto a una nueva">Usada vs. nueva</th><th>Se piden en Chile</th><th title="Qué tan rápido se vende y cuánto se suele regatear">Se vende / regateo</th><th>Mantiene su valor</th><th>Avisos</th></tr></thead>`;

function renderStudyRows(segs) {
  return segs.map((s) => {
    const pct = Math.round((s.used_ratio || 0.7) * 100);
    const cap = Math.round((s.max_ratio || 0.78) * 100);
    const lo = s.local_n >= 3 && s.local_p25 ? s.local_p25 : s.used_clp_band?.[0];
    const hi = s.local_n >= 3 && s.local_p75 ? s.local_p75 : s.used_clp_band?.[1];
    const band = lo && hi ? `${clp(lo)}–${clp(hi)}` : "—";
    const liq = s.liquidity || "media";
    const grade = s.retention_grade || "B";
    const spread = s.bid_ask_discount ? `-${Math.round(s.bid_ask_discount * 100)}%` : "—";
    return `<tr title="${esc(s.note || "")}">
      <td><b>${esc(s.label)}</b>${s.ai_updated ? ' <span class="study-ai-dot" title="Con precios de tiendas buscados por la IA">✦</span>' : ""}${s.note ? `<div class="study-note-sub">${esc(s.note)}</div>` : ""}</td>
      <td>${pct}% <span class="muted">(máx ${cap}%)</span></td>
      <td>${esc(band)}</td>
      <td><span class="study-pill liq-${esc(liq)}">${esc(SELLS[liq])}</span> <span class="muted">${esc(spread)}</span></td>
      <td><span class="study-grade g-${esc(grade)}">${esc(KEEPS[grade])}</span></td>
      <td>${s.local_n || 0}</td>
    </tr>`;
  }).join("");
}

async function openMarketStudyModal() {
  if (!state.marketStudy) {
    try { state.marketStudy = await api("/api/market-study"); } catch { return; }
  }
  const data = state.marketStudy;
  if (!data) return;
  const diag = data.diagnosis || {};
  const k = diag.kpis || {};
  const [regLabel, regCls] = REGIME_LABEL[diag.market_regime] || REGIME_LABEL.equilibrado;
  const segs = Object.values(data.segments || {})
    .filter((s) => (s.local_n || 0) > 0 || s.ai_updated)
    .sort((a, b) => (b.local_n || 0) - (a.local_n || 0) || a.label.localeCompare(b.label));
  const host = (u) => { try { return new URL(u).hostname.replace("www.", ""); } catch { return ""; } };
  const srcs = (data.sources || []).filter((u) => u.startsWith("https://") && host(u))
    .map((u) => `<a href="${esc(u)}" target="_blank" rel="noopener">${esc(host(u))}</a>`).join(" · ");
  const findings = (diag.key_findings || []).map((x) => `<li>${esc(x)}</li>`).join("");
  const playbook = (diag.negotiation_playbook || []).map((x) => `<li>${esc(x)}</li>`).join("");
  const subParts = [
    data.ai_at ? `Con precios de tiendas, ${ago(data.ai_at)}` : "Calculado con los avisos guardados. «Actualizar con IA» agrega los precios de guitarras nuevas en tiendas.",
    data.dollar_clp ? `Dólar a ${clp(data.dollar_clp)}` : "",
  ].filter(Boolean);
  const execText = diag.executive_summary || data.summary || "";
  const showRegimeReason = diag.regime_reason && !execText.includes(diag.regime_reason);
  const card = $("#modal-card");
  card.innerHTML = `<div class="modal-body single-col study-report-modal">
    <button class="icon-btn modal-close" data-close title="Cerrar (Esc)" aria-label="Cerrar">✕</button>
    <div class="study-report-head">
      <div>
        <span class="eyebrow">✦ ESTUDIO DE MERCADO · CHILE</span>
        <h2>Cómo está el mercado de guitarras usadas</h2>
        <p class="muted" style="margin:4px 0 0;font-size:13px">${esc(subParts.join(" · "))}</p>
      </div>
      <span class="study-regime ${regCls}">${esc(regLabel)}</span>
    </div>
    <div class="study-kpis">
      <div class="study-kpi"><small>Avisos analizados</small><b>${k.total_listings ?? 0}</b></div>
      <div class="study-kpi"><small>Tipos de guitarra</small><b>${k.active_segments ?? segs.length}</b></div>
      <div class="study-kpi"><small>Más de 45 días publicados</small><b>${k.stale_pct ?? 0}%</b></div>
      <div class="study-kpi"><small>Bajaron de precio</small><b>${k.drop_pct ?? 0}%</b></div>
      <div class="study-kpi"><small>Cuánto varían los precios</small><b>${k.avg_iqr_pct ?? 0}%</b></div>
    </div>
    <div class="study-report-box">
      <h4>En resumen</h4>
      <p>${esc(execText)}</p>
      ${showRegimeReason ? `<p class="muted" style="margin:6px 0 0;font-size:13px">${esc(diag.regime_reason)}</p>` : ""}
    </div>
    <div class="study-report-cols">
      ${findings ? `<div class="study-report-box"><h4>Lo más importante</h4><ul class="study-bullets">${findings}</ul></div>` : ""}
      ${playbook ? `<div class="study-report-box"><h4>Cómo negociar</h4><ul class="study-bullets">${playbook}</ul></div>` : ""}
    </div>
    <h4 style="margin:16px 0 8px">Precios por tipo de guitarra (${segs.length})</h4>
    <div class="study-table-wrap">
      <table class="study-table">
        ${STUDY_HEAD}
        <tbody>${renderStudyRows(segs)}</tbody>
      </table>
    </div>
    ${srcs ? `<p class="muted" style="margin:12px 0 0;font-size:12px">Fuentes de tiendas y mercado consultadas: ${srcs}</p>` : ""}
  </div>`;
  $("#modal").classList.remove("hidden");
  document.body.style.overflow = "hidden";
}

async function loadMarketStudy() {
  const sum = $("#market-study-summary");
  const diagBox = $("#market-study-diag");
  const box = $("#market-study-table");
  const meta = $("#market-study-meta");
  const btn = $("#btn-market-study");
  if (!sum || !box) return;
  if (btn) btn.classList.toggle("hidden", !!state.cloud);
  try {
    const data = await api("/api/market-study");
    state.marketStudy = data;
    const diag = data.diagnosis || {};
    const k = diag.kpis || {};
    const [regLabel, regCls] = REGIME_LABEL[diag.market_regime] || REGIME_LABEL.equilibrado;
    const segs = Object.values(data.segments || {})
      .filter((s) => (s.local_n || 0) > 0 || s.ai_updated)
      .sort((a, b) => (b.local_n || 0) - (a.local_n || 0) || a.label.localeCompare(b.label));
    const aiTag = data.ai_at
      ? `Con precios de tiendas, ${ago(data.ai_at)} · `
      : "Calculado con los avisos guardados · ";
    if (meta) meta.textContent = `${aiTag}${segs.length} tipos de guitarra en Chile.`;
    if (diagBox) {
      const topFindings = (diag.key_findings || []).slice(0, 2).map((x) => `<li>${esc(x)}</li>`).join("");
      diagBox.innerHTML = `<div class="study-diag-strip">
        <span class="study-regime ${regCls}">${esc(regLabel)}</span>
        <span class="study-mini-kpi"><b>${k.total_listings ?? 0}</b> avisos</span>
        <span class="study-mini-kpi"><b>${k.stale_pct ?? 0}%</b> lleva más de 45 días</span>
        <span class="study-mini-kpi"><b>${k.drop_pct ?? 0}%</b> bajó de precio</span>
      </div>${topFindings ? `<ul class="study-bullets compact">${topFindings}</ul>` : ""}`;
    }
    sum.textContent = diag.executive_summary || data.summary || "";
    if (!segs.length) {
      box.innerHTML = `<p class="muted" style="font-size:12.5px;margin:4px 0 0">Aún no hay suficientes avisos con precio para comparar.</p>`;
      return;
    }
    const top = segs.slice(0, 8);
    box.innerHTML = `<table class="study-table">
      ${STUDY_HEAD}
      <tbody>${renderStudyRows(top)}</tbody>
    </table>`;
  } catch {
    sum.textContent = "No se pudo cargar el estudio de mercado.";
  }
}

async function loadModelLibrary() {
  const sum = $("#models-summary");
  const list = $("#models-prefs");
  if (!sum || !list) return;
  try {
    const data = await api("/api/models");
    const st = data.stats || {};
    sum.innerHTML = `<b>${st.total_models || 0}</b> modelos memorizados · <b>${st.with_prefs || 0}</b> preferencias guardadas · <b>${st.total_hits || 0}</b> evaluaciones ahorradas con caché (0 cuota IA).`;
    const prefs = data.prefs || [];
    if (!prefs.length) {
      list.innerHTML = `<p class="muted" style="margin:6px 0 0;font-size:12.5px">Todavía no has guardado preferencias de modelo (aparecen aquí cuando comentas sobre el diseño o modelo en las notas de una guitarra).</p>`;
      return;
    }
    list.innerHTML = prefs.map((m) => {
      const tag = m.user_discard ? "Descartado" : `${m.user_nota > 0 ? "+" : ""}${Math.round(m.user_nota)} pts`;
      const cls = m.user_discard || m.user_nota < 0 ? "neg" : "pos";
      return `<div class="note-post" style="display:flex;align-items:center;gap:10px;margin-top:8px">
        <div style="flex:1;min-width:0">
          <div class="note-meta" style="margin-bottom:2px"><span class="note-author">${esc(m.std_name || m.key)}</span><span class="note-delta ${cls}">${esc(tag)}</span></div>
          ${m.user_reason ? `<div class="note-body" style="font-size:12.5px;color:var(--text-2)">«${esc(m.user_reason)}»</div>` : ""}
        </div>
        <button type="button" class="btn sm ghost danger" data-model-clear="${esc(m.key)}" title="Quitar preferencia y restaurar avisos">Quitar</button>
      </div>`;
    }).join("");
  } catch {
    sum.textContent = "No se pudo leer la biblioteca de modelos.";
  }
}

const AGENT_NAMES = {
  gate: "Portero (qué es guitarra)", quick: "Puntaje rápido", vara: "Nivel de cada modelo", tasar: "Tasación de cada modelo", mejoras: "Luthier (upgrades)", potencial: "Analista de potencial", glance: "Vistazo a las fotos", cover: "Portadas", observe: "Observador", research: "Investigador web", price: "Precios web", economist: "Economista", verify: "Evaluador con fotos",
  count: "Contador de cuerdas", look: "Dudas de fotos", identify: "Identificador", final: "Decisión final", explain: "Análisis escrito",
  ask: "Tus preguntas", reco: "Mi setup", observer: "Fotos de tu setup", seller_msg: "Mensajes al vendedor", parse: "Permutas", ping: "Prueba de conexión",
};
const tokensText = (n) => (n >= 1e6 ? (n / 1e6).toLocaleString("es-CL", { maximumFractionDigits: 1 }) + " M" : Math.round(n / 1000).toLocaleString("es-CL") + " mil");
async function loadDeepStatus() {
  const panel = $("#deep-panel"), box = $("#deep-status");
  if (state.cloud || !panel) return;
  const d = await api("/api/analysis-status");
  const num = (n) => Number(n || 0).toLocaleString("es-CL"), c = d.coverage;
  const step = (name, what, q) => {
    const pct = q.per_day ? Math.min(100, Math.round((q.used / q.per_day) * 100)) : 0;
    const today = q.paused || !q.per_day ? `en pausa${q.used ? ` · ${q.used} hoy` : ""}` : `${q.used} de ${q.per_day} hoy`;
    return `<div class="deep-step"><div class="balance-window-head"><span title="${esc(what)}">${name}</span><b>${today}${q.pending ? ` · ${num(q.pending)} en espera` : " · al día"}</b></div>
      <div class="balance-track" role="progressbar" aria-label="${name}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}"><div class="balance-fill" style="width:${pct}%"></div></div></div>`;
  };
  const next = d.next.map((x) => `<li><button type="button" class="linklike" data-deep-id="${esc(x.id)}">${esc(x.title)}</button> <span class="muted">${esc(x.why)}</span></li>`).join("");
  const use = d.use.slice(0, 6).map((u) => `<tr><td>${esc(AGENT_NAMES[u.task] || u.task)}</td><td>${u.calls_today} hoy · ${u.calls}</td><td>${tokensText(u.tokens_in + u.tokens_out)}</td></tr>`).join("");
  box.innerHTML = `
    <p class="muted deep-why">${num(c.total)} avisos vigentes: ${num(c.ranked)} con nota, ${num(c.read)} con su descripción completa, ${num(c.looked)} con fotos revisadas y ${num(c.deep)} investigados a fondo.${c.unread_ml ? ` ${num(c.unread_ml)} de Mercado Libre se completan al abrirlos en su ventana.` : ""}</p>
    ${step("1. Fotos, modelo y estado", "Cuesta poco: descarta lo que no vale la pena investigar", d.looks)}
    ${step("2. A fondo, con internet", "Precios reales, ficha del modelo y todas sus fotos", d)}
    ${!state.money?.autopilot ? `<p class="deep-why err-text">El piloto automático está apagado: nada de esto avanza solo.</p>` : d.why ? `<p class="muted deep-why">${esc(d.why)}</p>` : ""}
    ${next ? `<p class="deep-title">Siguientes</p><ol class="deep-next">${next}</ol>` : `<p class="deep-title">No queda ninguna importante sin revisar.</p>`}
    ${use ? `<details><summary>Uso de la IA en 7 días</summary><table class="deep-use"><thead><tr><th>Agente</th><th>Consultas</th><th>Tokens</th></tr></thead><tbody>${use}</tbody></table></details>` : ""}`;
  panel.classList.remove("hidden");
}

let balancesSeq = 0;
async function loadProviderBalances(refresh = false) {
  if (state.cloud) return;
  const seq = ++balancesSeq;
  const box = $("#provider-balances");
  const button = $("#btn-refresh-balances");
  if (refresh && button) button.disabled = true;
  if (box && !state.balances) box.innerHTML = '<div class="balance-empty">Consultando cuotas…</div>';
  try {
    const data = await api("/api/provider-balances" + (refresh ? "?refresh=true" : ""));
    if (seq !== balancesSeq || state.cloud || !state.authenticated) return;
    state.balances = data;
    updateAiBadges(state.money, data);
    if (!box) return;
    const codex = codexBalance(data) || { provider: "ChatGPT · Codex", status: "unavailable" };
    const providers = [codex, data.gemini, data.claude_google, ...(data.legacy || [])].filter(Boolean);
    box.innerHTML = providers.map((provider) => {
      const windows = quotaWindows(provider).map((window) => {
        const remaining = window.remaining_percent;
        const used = 100 - remaining;
        const reset = window.resets_at ? new Date(window.resets_at) : null;
        const resetText = reset && !Number.isNaN(reset.getTime())
          ? "Se renueva " + reset.toLocaleString("es-CL", { dateStyle: "short", timeStyle: "short" })
          : "Renovación no informada";
        const tip = `${window.label} · ${remaining}% disponible · ${used}% usado. ${resetText}.`;
        const low = remaining <= 12 ? " low" : "";
        return `<div class="balance-window" title="${esc(tip)}" tabindex="0">
          <div class="balance-window-head"><span>${esc(window.label)}</span><b>${remaining}% disponible</b></div>
          <div class="balance-track" role="progressbar" aria-label="${esc(provider.provider)} · ${esc(window.label)}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${remaining}" aria-valuetext="${esc(tip)}"><div class="balance-fill${low}" style="width:${remaining}%"></div></div>
          <div class="balance-reset">${esc(resetText)}</div>
        </div>`;
      }).join("");
      const plan = provider.plan ? `<span class="balance-plan">${esc(provider.plan)}</span>` : "";
      const stateText = windows || `<div class="balance-empty">${esc(provider.message || "Cuota no disponible.")}</div>`;
      const stamp = provider.updated_at || (provider === codex ? null : data.updated_at);
      const lastRead = windows && stamp && Number.isFinite(Date.parse(stamp))
        ? `<div class="balance-updated">Última lectura · ${new Date(stamp).toLocaleString("es-CL", { dateStyle: "short", timeStyle: "short" })}</div>`
        : "";
      return `<article class="balance-provider"><header><b>${esc(provider.provider)}</b>${plan}</header>${stateText}${lastRead}</article>`;
    }).join("");
  } catch (error) {
    if (seq !== balancesSeq) return;
    state.balances = null;
    updateAiBadges(state.money, null);
    if (box) box.innerHTML = '<div class="balance-empty">No se pudieron consultar las cuotas.</div>';
    if (refresh) throw error;
  } finally {
    if (seq === balancesSeq && button) button.disabled = false;
  }
}

async function refreshAiStatus() {
  const box = $("#ai-status");
  if (!box) return;
  box.className = "claude-status";
  box.textContent = state.cloud ? "Comprobando Gemini…" : "Comprobando sesión de Google…";
  const r = await api("/api/ai/status");
  box.className = "claude-status " + (r.connected ? "ok" : "err");
  box.textContent = (r.connected ? "✓ " : "✕ ") + r.message;
}

// ------------------------------------------------------------------ ventana de Windows
/** En la app de Windows el encabezado hace de barra de título: mover lo resuelve el CSS (app-region), los botones van por aquí. */
function bindWindow() {
  if (!window.ghFrame) return;
  const box = $("#win-controls"), max = $("[data-win=maximize]", box);
  const paint = () => {
    const full = innerWidth >= screen.availWidth - 2 && innerHeight >= screen.availHeight - 2;
    document.documentElement.classList.toggle("win-full", full);
    max.dataset.win = full ? "restore" : "maximize";
    max.title = full ? "Restaurar" : "Maximizar";
    max.setAttribute("aria-label", max.title);
  };
  addEventListener("resize", paint);
  paint();
  box.addEventListener("click", (e) => {
    const action = e.target.closest("button")?.dataset.win;
    const send = () => window.pywebview.api.window_action(action);
    if (!action || action === "close" && e.detail > 1) return; // el segundo clic sobre el ✕ de una foto o una ficha no debe cerrar la app
    if (window.pywebview?.api?.window_action) send();
    else addEventListener("pywebviewready", send, { once: true });
  });
}

// ------------------------------------------------------------------ eventos
function bind() {
  bindWindow();
  $$(".tab").forEach((t) => t.addEventListener("click", () => setView(t.dataset.view)));
  $$(".mobile-nav-btn").forEach((b) => b.addEventListener("click", () => setView(b.dataset.view)));
  $("#btn-cloud-sync")?.addEventListener("click", () => startJob("/api/sync/now"));
  $("#btn-cloud-sync-now")?.addEventListener("click", () => startJob("/api/sync/now"));
  $("#btn-pwa-install")?.addEventListener("click", async () => {
    if (!deferredInstallPrompt) return;
    deferredInstallPrompt.prompt();
    try { await deferredInstallPrompt.userChoice; } catch {}
    deferredInstallPrompt = null;
    $("#btn-pwa-install")?.classList.add("hidden");
    refreshAppDownloadUI();
  });
  $("#app-dl-pwa")?.addEventListener("click", async () => {
    if (!deferredInstallPrompt) return;
    deferredInstallPrompt.prompt();
    try { await deferredInstallPrompt.userChoice; } catch {}
    deferredInstallPrompt = null;
    refreshAppDownloadUI();
  });
  $("#app-dl-close")?.addEventListener("click", () => {
    localStorage.apkBannerDismissedUntil = String(Date.now() + 7 * 86400 * 1000);
    $("#app-download-banner")?.classList.add("hidden");
  });
  $("#btn-sw-reload")?.addEventListener("click", () => {
    updateRequested = true;
    if (swWaiting) swWaiting.postMessage({ type: "SKIP_WAITING" });
    else location.reload();
  });
  $("#market-tabs").addEventListener("click", (e) => {
    const b = e.target.closest("[data-market]");
    if (b) setView(b.dataset.market);
  });
  $("#btn-ml").addEventListener("click", () => openMl());
  $("#btn-ml-top").addEventListener("click", () => openMl());
  setInterval(() => { if (state.authenticated && !document.hidden && !$("#view-settings").classList.contains("hidden")) refreshDeep(); }, 20000);
  $("#catalog").addEventListener("toggle", (e) => { if (e.target.open) loadCatalog().catch((x) => toast(x.message, true)); });
  $("#catalog").addEventListener("click", async (e) => {
    if (e.target.closest("#catalog-more")) {
      $("#catalog").open = false;
      $(".tab[data-view=settings]").click();
      $("#deep-panel").scrollIntoView({ block: "center" });
      return;
    }
    const mode = e.target.closest("[data-catalog]")?.dataset.catalog;
    if (!mode || (CATALOG_ASK[mode] && !confirm(CATALOG_ASK[mode]))) return;
    if (mode === "corrido" || mode === "pausado") {
      try {
        await api("/api/catalog", { method: "POST", body: { modo: mode } });
        await loadCatalog();
        toast(mode === "corrido" ? "Listo: sigue de corrido, sin esperar una hora entre tandas." : "Listo: descansa una hora entre tandas.");
      } catch (x) { toast(x.message, true); }
      return;
    }
    $("#catalog").open = false;
    await startJob("/api/catalog", { modo: mode });
  });
  $("#search-list").addEventListener("click", (e) => {
    const link = e.target.closest('a[href^="https://listado.mercadolibre.cl/"]');
    if (!link || !state.desktop) return;
    e.preventDefault();
    openMl(link.href);
  });
  $("#btn-ml-stale")?.addEventListener("click", () => openMl("__stale__"));
  $("#import-custom-q").addEventListener("input", importLinks);
  for (const id of ["#import-min", "#import-max", "#import-region"]) {
    $(id)?.addEventListener("input", importLinks);
    $(id)?.addEventListener("change", importLinks);
  }
  for (const id of ["#calc-usd", "#calc-us-ship", "#calc-origin", "#calc-currency", "#calc-route"]) {
    $(id)?.addEventListener("input", updateCalc);
    $(id)?.addEventListener("change", updateCalc);
  }
  $("#import-discover").addEventListener("click", async () => {
    const query = ($("#import-custom-q").value || "").trim();
    const region = ($("#import-region")?.value || "").trim();
    if (query.length < 2) return toast("Escribe qué modelo buscar en Reverb.", true);
    const btn = $("#import-discover");
    btn.disabled = true;
    const oldText = btn.textContent;
    btn.textContent = "Buscando en Reverb…";
    try {
      const r = await api("/api/imports/discover", { method: "POST", body: {
        query,
        min_usd: Number($("#import-min").value) || 0,
        max_usd: Number($("#import-max").value) || 3500,
        region,
      } });
      toast(r.found ? `Reverb: ${r.found} guitarras usadas (${r.new} nuevas).` : `No encontré avisos usados de «${query}» en ese rango.`, !r.found);
      await loadImports();
    } catch (err) { toast(err.message, true); }
    finally { btn.disabled = false; btn.textContent = oldText; }
  });
  $("#import-manual-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    const shipVal = f.us_shipping_usd.value.trim();
    const shipNum = shipVal === "" ? null : Number(shipVal);
    const isDirect = f.shipping_mode?.value === "direct";
    const body = {
      title: f.title.value.trim(),
      url: f.url.value.trim(),
      price_usd: Number(f.price_usd.value),
      currency: f.currency?.value || "USD",
      seller_country: f.seller_country?.value || null,
      us_shipping_usd: isDirect ? null : shipNum,
      direct_shipping_usd: isDirect ? shipNum : null,
      condition: f.condition.value.trim() || null,
      origin: f.origin.value || null,
    };
    try {
      const r = await api("/api/imports/manual", { method: "POST", body });
      f.reset();
      toast(r.created ? "Guitarra internacional agregada." : "Aviso internacional actualizado.");
      loadImports();
    } catch (err) { toast(err.message, true); }
  });
  $("#import-list").addEventListener("click", async (e) => {
    const card = e.target.closest("[data-imp-id]");
    const btn = e.target.closest("[data-imp-act]");
    if (!card || !btn) return;
    const id = card.dataset.impId, act = btn.dataset.impAct;
    if (act === "open") return openListing(id);
    if (act === "origin") {
      try {
        await api(`/api/imports/${encodeURIComponent(id)}/origin`, { method: "PATCH", body: { origin: btn.dataset.origin } });
        toast("Origen actualizado y costo recalculado sin gastar cuota.");
        loadImports();
      } catch (err) { toast(err.message, true); }
    }
    if (act === "del" && confirm("¿Quitar esta guitarra importada?")) {
      try {
        await api(`/api/imports/${encodeURIComponent(id)}`, { method: "DELETE" });
        loadImports();
      } catch (err) { toast(err.message, true); }
    }
  });
  $("#import-save").addEventListener("click", async () => {
    const button = $("#import-save");
    button.disabled = true;
    try {
      const result = await api("/api/imports/config", { method: "POST", body: {
        import_freight_usd: Number($("#import-freight").value),
        import_us_shipping_usd: Number($("#import-us-shipping").value),
        import_insurance_pct: Number($("#import-insurance").value),
        import_courier_fee_usd: Number($("#import-courier").value),
        import_customs_broker_clp: Number($("#import-broker").value),
        import_other_clp: Number($("#import-other").value),
        import_tlc_usa: $("#import-tlc").checked,
      } });
      state.importConfig = result.settings;
      state.importRate = result.rate_clp;
      $("#import-rate").textContent = `Dólar observado: ${clp(result.rate_clp)} por US$1`;
      state.importRows = await api("/api/imports");
      updateCalc();
      renderImportStats();
      renderImports();
      toast(`Estimaciones actualizadas para ${result.updated} guitarras (sin gastar cuota IA).`);
    } catch (e) { toast(e.message, true); }
    finally { button.disabled = false; }
  });
  $("#import-recheck")?.addEventListener("click", () => startJob("/api/imports/recheck"));
  $("#btn-sync-freshness")?.addEventListener("click", () => startJob("/api/sync-freshness", { scope: state.market, limit: 40 }));
  $("#import-rank").addEventListener("click", async () => {
    const button = $("#import-rank");
    button.disabled = true;
    try {
      const result = await api("/api/imports/rank", { method: "POST", body: {} });
      if (result.ranked === 0) { toast("No hay guitarras importadas pendientes de ranking."); return; }
      state.jobRunning = true;
      state.jobViewIdx = -1;
      pollJob();
    } catch (e) { toast(e.message, true); }
    finally { button.disabled = false; }
  });
  document.addEventListener("click", (e) => {
    const go = e.target.closest("[data-goto]");
    if (go) { e.preventDefault(); setView(go.dataset.goto); }
    const fm = $(".filter-more");
    if (fm?.open && !fm.contains(e.target)) fm.open = false;
    $$(".action-more[open]").forEach((am) => { if (!am.contains(e.target)) am.open = false; });
    const jb = $("#jobbar");
    const ab = $("#btn-activity");
    if (jb && !jb.classList.contains("hidden") && !jb.contains(e.target) && !ab?.contains(e.target)) {
      toggleActivityDrawer(false);
    }
  });

  $("#scout-run").addEventListener("click", () => state.cloud ? mobileRequest("identify") : startJob("/api/scout"));
  $$("[data-mobile]").forEach((button) => button.addEventListener("click", () => mobileRequest(button.dataset.mobile)));
  $("#reload-radar").addEventListener("click", async (e) => {
    const button = e.currentTarget;
    button.disabled = true;
    button.textContent = "Actualizando…";
    try { await loadDeals({ revalidate: true }); }
    finally { button.disabled = false; button.textContent = "Actualizar lista"; }
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden || !state.authenticated || !state.booted || !state.cloud) return;
    loadRuntime().catch(() => {});
    if (isDealsView()) loadDeals({ revalidate: true });
  });
  $("#btn-refresh").addEventListener("click", () => startJob("/api/refresh"));
  $("#btn-rank").addEventListener("click", () => startJob("/api/rank", { scope: state.market }));
  $("#btn-activity")?.addEventListener("click", () => toggleActivityDrawer());
  $("#job-close")?.addEventListener("click", () => toggleActivityDrawer(false));
  $("#job-copy")?.addEventListener("click", async () => {
    const cur = state.lastJobData?.current;
    const hist = Array.isArray(state.lastJobData?.history) ? [...state.lastJobData.history].reverse() : [];
    const past = hist.filter((h) => !cur || h.started !== cur.started || h.label !== cur.label).slice(0, 5);
    const shown = state.jobViewIdx >= 0 && past[state.jobViewIdx] ? past[state.jobViewIdx] : cur;
    const txt = (shown?.log || []).map((x) => `${x.t}  ${x.msg}`).join("\n");
    if (!txt) { toast("No hay registro para copiar."); return; }
    try { await navigator.clipboard.writeText(txt); toast("Registro copiado ✓"); } catch { toast("No se pudo copiar al portapapeles.", true); }
  });
  $("#job-history")?.addEventListener("click", (e) => {
    const b = e.target.closest("[data-jhist]");
    if (!b) return;
    state.jobViewIdx = Number(b.dataset.jhist);
    renderJobDrawer(state.lastJobData);
  });

  // filtros
  $("#f-q").addEventListener("input", (e) => setQuickSearch(e.target.value));
  $("#f-q-clear")?.addEventListener("click", () => {
    clearTimeout(qTimer);
    $("#f-q").value = "";
    $("#f-q-clear").classList.add("hidden");
    state.filters.q = "";
    loadDeals();
  });
  $("#f-dedupe")?.addEventListener("change", (e) => {
    state.dedupe = e.target.checked;
    localStorage.dedupe = state.dedupe ? "1" : "0";
    renderDeals();
  });
  $("#f-source").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-v]");
    if (!b) return;
    $$("#f-source button").forEach((x) => x.classList.toggle("on", x === b));
    state.filters.source = b.dataset.v;
    loadDeals();
  });
  $("#f-region").addEventListener("change", (e) => { state.filters.region = e.target.value; loadDeals(); });
  for (const [id, key] of [["#f-sort", "sort"], ["#f-min", "min_price"], ["#f-max", "max_price"]])
    $(id).addEventListener("change", (e) => { state.filters[key] = e.target.value; loadDeals(); });
  $("#rank-tabs").addEventListener("keydown", (e) => {
    if (!["ArrowRight", "ArrowLeft", "Home", "End"].includes(e.key)) return;
    const tabs = [...e.currentTarget.children].filter((b) => !b.hidden);
    const index = tabs.indexOf(e.target);
    if (index < 0) return;
    e.preventDefault();
    const step = e.key === "ArrowRight" ? 1 : -1;
    const next = e.key === "Home" ? tabs[0] : e.key === "End" ? tabs.at(-1) : tabs[(index + step + tabs.length) % tabs.length];
    next.focus({ preventScroll: true });
    next.click();
  });
  const openTab = (key) => {
    state.tab = state.rankTabs[state.market] = key;
    localStorage[`rankTab_${state.market}`] = key;
    if (state.filters.discarded) { state.filters.discarded = $("#f-discarded").checked = false; loadDeals(); } else renderDeals();
  };
  $("#rank-tabs").addEventListener("click", (e) => {
    const b = e.target.closest("[data-tab]");
    if (b) openTab(b.dataset.tab);
  });
  $("#rank-more").addEventListener("change", (e) => openTab(e.target.value || "para_mi"));
  $("#f-brand")?.addEventListener("change", (e) => {
    state.filters.brand = e.target.value;
    renderDeals();
  });
  $("#f-brand-clear")?.addEventListener("click", () => {
    state.filters.brand = "";
    renderDeals();
  });
  $("#f-reach")?.addEventListener("change", (e) => {
    state.filters.reach = e.target.value;
    renderDeals();
  });
  $("#btn-grid-more")?.addEventListener("click", () => appendGridBatch());
  $("#active-filters")?.addEventListener("click", (e) => {
    if (e.target.closest("[data-clear-all-filters]")) return clearAllFilters(true);
    const btn = e.target.closest("[data-rm-filter]");
    if (!btn) return;
    const k = btn.dataset.rmFilter;
    const clientOnly = k === "brand" || k === "reach";
    state.filters[k] = typeof state.filters[k] === "boolean" ? false : "";
    syncMarketChrome();
    if (clientOnly) renderDeals(); else loadDeals();
  });
  $("#stats")?.addEventListener("click", (e) => {
    const card = e.target.closest("[data-stat-act]");
    if (!card) return;
    const act = card.dataset.statAct;
    if (act === "all") {
      state.tab = state.rankTabs[state.market] = "todas";
      localStorage[`rankTab_${state.market}`] = "todas";
      clearAllFilters(true);
    } else if (act === "fav") {
      state.filters.favorites = !state.filters.favorites;
      $("#f-fav").checked = state.filters.favorites;
      loadDeals();
    }
  });
  // El panel de filtros nunca se sale de la ventana, esté donde esté el botón.
  $(".filter-more").addEventListener("toggle", (e) => {
    const box = $(".filter-extra", e.target);
    box.style.left = "0px";
    const over = box.getBoundingClientRect().right - document.documentElement.clientWidth + 12;
    if (over > 0) box.style.left = `${-over}px`;
  });
  const scrollTopBtn = $("#btn-scroll-top");
  if (scrollTopBtn) {
    let scrollTick = false, lastY = 0;
    window.addEventListener("scroll", () => {
      if (scrollTick) return;
      scrollTick = true;
      requestAnimationFrame(() => {
        const y = window.scrollY;
        if (y < 700 || y > lastY + 4) scrollTopBtn.classList.add("hidden");
        else if (y < lastY - 4) scrollTopBtn.classList.remove("hidden");
        lastY = y;
        scrollTick = false;
      });
    }, { passive: true });
    scrollTopBtn.addEventListener("click", () => window.scrollTo({ top: 0, behavior: "smooth" }));
  }
  $("#price-chips").addEventListener("click", (e) => {
    const chip = e.target.closest("[data-price]");
    if (!chip) return;
    togglePrice(chip.dataset.price);
    $(`#price-chips [data-price="${chip.dataset.price}"]`)?.focus({ preventScroll: true }); // la fila se vuelve a pintar
  });
  $("#empty")?.addEventListener("click", (e) => {
    if (e.target.closest("[data-price]")) return togglePrice("");
    if (e.target.closest("[data-clear-brand]")) {
      state.filters.brand = "";
      renderDeals();
      return;
    }
    const tabBtn = e.target.closest("[data-goto-tab]");
    if (tabBtn) {
      state.tab = state.rankTabs[state.market] = tabBtn.dataset.gotoTab;
      localStorage[`rankTab_${state.market}`] = state.tab;
      renderDeals();
    }
  });
  $("#f-fav").addEventListener("change", (e) => { state.filters.favorites = e.target.checked; loadDeals(); });
  $("#f-dropped").addEventListener("change", (e) => { state.filters.dropped = e.target.checked; loadDeals(); });
  $("#f-stage").addEventListener("change", (e) => { state.filters.stage = e.target.value; loadDeals(); });
  $("#btn-verify-top").addEventListener("click", () => startJob("/api/verify-top", { limit: 5, scope: state.market }));
  $("#job-cancel").addEventListener("click", () => api("/api/job/cancel", { method: "POST", body: {} }).then(pollJob));
  $("#ask-form").addEventListener("submit", (e) => { e.preventDefault(); const q = $("#ask-q").value.trim(); if (q.length > 2) ask(q); });
  $("#ask-chips").addEventListener("mousedown", (e) => e.preventDefault()); // no pierde el foco: las ideas se ven solo mientras preguntas
  $("#ask-chips").addEventListener("click", (e) => { if (e.target.tagName === "BUTTON") { $("#ask-q").value = e.target.textContent; ask(e.target.textContent); } });
  $("#ask-answer").addEventListener("click", (e) => {
    if (e.target.closest(".ask-close")) return $("#ask-answer").classList.add("hidden");
    const p = e.target.closest("[data-id]");
    if (p) openListing(p.dataset.id);
  });
  $("#btn-compare").addEventListener("click", () => {
    const ids = [...state.compare.keys()];
    state.compare.clear(); renderCompare();
    ask("Compara estos avisos entre sí: diferencias clave, cuál me conviene más y por qué. Ordena todos en picks, del mejor al peor.", ids);
  });
  $("#btn-compare-clear").addEventListener("click", () => { state.compare.clear(); renderCompare(); });
  $("#btn-notify").addEventListener("click", async () => {
    if (!("Notification" in window)) return toast("Este navegador no admite avisos", true);
    const ok = (await Notification.requestPermission()) === "granted";
    localStorage.notify = ok ? "1" : "";
    toast(ok ? "Listo: te avisaré cuando aparezca una ganga (con el Hub abierto)." : "El navegador bloqueó los avisos para esta página.", !ok);
  });
  $("#f-discarded").addEventListener("change", (e) => { state.filters.discarded = e.target.checked; loadDeals(); });
  $$("[data-ai-login]").forEach((b) => b.addEventListener("click", aiLogin));
  $("[data-ai-retry]").addEventListener("click", () => startJob("/api/rank", { scope: state.market }));
  $("#f-hidden").addEventListener("change", (e) => { state.filters.hidden = e.target.checked; loadDeals(); });

  // tarjetas
  for (const sel of ["#grid", "#podium"]) {
    $(sel).addEventListener("click", (e) => {
      const card = e.target.closest("[data-id]");
      if (!card) return;
      const act = e.target.closest("[data-act]")?.dataset.act;
      if (act === "cmp") return toggleCompare(card.dataset.id);
      if (act === "fav") return toggleListing(card.dataset.id, "favorite");
      if (act === "hide") return toggleListing(card.dataset.id, "hidden");
      openListing(card.dataset.id);
    });
  }

  // Los borradores solo viven en esta sesión y corresponden a un único aviso.
  $("#modal").addEventListener("input", (e) => {
    if (e.target.id !== "notes" || !state.current) return;
    if (e.target.value) state.noteDrafts.set(state.current.id, e.target.value);
    else state.noteDrafts.delete(state.current.id);
  });
  function discardSentDraft(id, text) {
    if (state.noteDrafts.get(id)?.trim() === text) state.noteDrafts.delete(id);
  }

  $("#modal").addEventListener("click", async (e) => {
    if (e.target.closest("[data-close]")) return closeModal();
    const mnav = e.target.closest("[data-mnav]");
    if (mnav) return stepModalListing(Number(mnav.dataset.mnav));
    const mtab = e.target.closest("[data-mtab]");
    if (mtab && state.current) {
      state.modalTab = mtab.dataset.mtab;
      renderModal();
      return;
    }
    const g = e.target.closest("[data-gal]");
    if (g) return setPhoto(state.photoIdx + Number(g.dataset.gal));
    const t = e.target.closest("[data-idx]");
    if (t) return setPhoto(Number(t.dataset.idx));
    if (e.target.closest("[data-zoom]") && state.current?.photos?.length) {
      const l = state.current;
      const items = l.photos.map((p, i) => ({
        src: img(p),
        orig: img(p),
        caption: `${displayTitle(l)} · Foto ${i + 1}`,
      }));
      return openLightbox(items, state.photoIdx, (i) => setPhoto(i));
    }
    const btn = e.target.closest("[data-act]");
    const act = btn?.dataset.act;
    if (!act || !state.current) return;
    btn.closest(".action-more")?.removeAttribute("open");
    if (act === "msg") sellerMessage(btn);
    if (act === "rescore") {
      const id = state.current.id;
      const old = state.current.ai_score;
      const input = $("#notes");
      const text = (input?.value || "").trim();
      const hasUserNotes = (state.current.note_thread || []).some((n) => n.role === "user");
      if (!text && !hasUserNotes) {
        toast("Escribe una nota antes de recalcular.", true);
        input?.focus();
        return;
      }
      const prevLabel = btn.textContent;
      btn.disabled = true; btn.textContent = "La IA está respondiendo…";
      try {
        const l = text
          ? await api(`/api/listings/${encodeURIComponent(id)}/notes`, { method: "POST", body: { text, rescore: true } })
          : await api(`/api/listings/${encodeURIComponent(id)}/rescore`, { method: "POST", body: {} });
        discardSentDraft(id, text);
        const scoreMsg = old != null && l.ai_score != null && Math.round(old) !== Math.round(l.ai_score)
          ? `Puntaje: ${Math.round(old)} → ${Math.round(l.ai_score)}`
          : `Nota aplicada · puntaje ${l.ai_score == null ? "—" : Math.round(l.ai_score)}`;
        const propN = (l.propagated || []).length;
        toast(propN ? `${scoreMsg} · aplicado a ${propN} ${propN === 1 ? "copia más" : "copias más"} del modelo` : scoreMsg);
        syncBaseListingPatch(l);
        if (state.current?.id === id) {
          explaining.delete(id);
          state.current = l;
          renderModal();
          $(".note-forum .note-post:last-child")?.scrollIntoView({ block: "nearest", behavior: "smooth" });
          if (l.ai?.releer) explain(id, true); // el análisis se rehace con lo que acabas de contar
        }
        loadDeals({ forceNetwork: true });
      } catch (err) {
        toast(err.message, true);
        if (state.current?.id === id) {
          // Si la nota alcanzó a guardarse antes del error de IA, refresca el hilo para que no se pierda.
          try {
            const refreshed = await api("/api/listings/" + encodeURIComponent(id));
            if (state.current?.id === id) {
              const last = (refreshed.note_thread || []).filter((n) => n.role === "user").at(-1);
              if (text && last?.text === text && !state.current.note_thread?.some((n) => n.id === last.id)) {
                discardSentDraft(id, text);
              }
              state.current = refreshed;
              renderModal();
            }
          } catch {}
        }
        btn.disabled = false; btn.textContent = prevLabel;
      }
      return;
    }
    if (act === "note-only") {
      const id = state.current.id;
      const input = $("#notes");
      const text = (input?.value || "").trim();
      if (!text) { toast("Escribe una nota primero.", true); input?.focus(); return; }
      btn.disabled = true;
      try {
        const l = await api(`/api/listings/${encodeURIComponent(id)}/notes`, { method: "POST", body: { text, rescore: false } });
        discardSentDraft(id, text);
        syncBaseListingPatch(l);
        if (state.current?.id === id) { state.current = l; renderModal(); }
        toast("Nota guardada en el foro (sin cuota IA).");
      } catch (err) {
        toast(err.message, true);
        btn.disabled = false;
      }
      return;
    }
    if (act === "note-del") {
      const id = state.current.id;
      const noteId = btn.dataset.noteId;
      if (!noteId) return;
      try {
        const l = await api(`/api/listings/${encodeURIComponent(id)}/notes/${encodeURIComponent(noteId)}`, { method: "DELETE" });
        syncBaseListingPatch(l);
        if (state.current?.id === id) { state.current = l; renderModal(); }
        renderDeals(); loadStats(state.market, { forceNetwork: true });
        toast("Mensaje eliminado del hilo.");
      } catch (err) { toast(err.message, true); }
      return;
    }
    if (act === "explain") explain(state.current.id, true);
    if (act === "price-edit") {
      const box = $("#price-edit-form");
      box?.classList.remove("hidden");
      const inp = $("#price-edit-input");
      inp?.focus(); inp?.select();
      return;
    }
    if (act === "price-cancel") {
      $("#price-edit-form")?.classList.add("hidden");
      return;
    }
    if (act === "recheck") {
      if (state.current.source === "mercadolibre") {
        window.open(state.current.url, "_blank", "noopener");
        toast("Abriendo en Chrome: envíalo con la extensión del Hub o actualiza el precio con «✎ Precio».");
        return;
      }
      startJob(`/api/listings/${encodeURIComponent(state.current.id)}/recheck`);
    }
    if (act === "copy") {
      const url = state.current.url;
      navigator.clipboard.writeText($("#msg-text").value).then(() => toast("Copiado: pégalo en el chat del aviso."), () => toast("No pude copiar: selecciona el texto a mano.", true));
      window.open(url, "_blank", "noopener");
      if (!state.current.stage) setStage("interesa");
    }
    if (act === "fav") toggleListing(state.current.id, "favorite");
    if (act === "hide" || act === "discard") {
      const id = state.current.id;
      closeModal();
      return toggleListing(id, "hidden", e.target.closest("[data-why]")?.dataset.why).catch((err) => toast(err.message, true));
    }
    if (act === "kind") setKind(state.current);
    if (act === "trade") {
      state.tradeId = Number(state.current.external_id);
      closeModal();
      setView("trades");
      return;
    }
    if (act === "facts") {
      const body = {};
      for (const el of $$("[data-fact]")) if (el.value) body[el.dataset.fact] = el.dataset.fact === "cuerdas" ? Number(el.value) : el.value;
      if (!Object.keys(body).length) return toast("Elige qué dato corregir", true);
      return startJob(`/api/listings/${encodeURIComponent(state.current.id)}/facts`, body);
    }
    if (act === "imp-origin") {
      try {
        await api(`/api/imports/${encodeURIComponent(state.current.id)}/origin`, { method: "PATCH", body: { origin: btn.dataset.origin } });
        toast("Origen actualizado y costo recalculado sin gastar cuota.");
        await openListing(state.current.id);
        if (isDealsView()) loadDeals({ forceNetwork: true });
        if (state.view === "imports") loadImports();
      } catch (err) { toast(err.message, true); }
      return;
    }
    if (act === "open-twin") {
      const tid = btn.dataset.twinId;
      if (tid) openListing(tid);
      return;
    }
    if (act === "verify") {
      btn.closest(".action-more")?.removeAttribute("open");
      startJob(`/api/listings/${encodeURIComponent(state.current.id)}/analyze`);
    }
    if (act === "reprice") {
      btn.closest(".action-more")?.removeAttribute("open");
      state.modalTab = "economista";
      startJob(`/api/listings/${encodeURIComponent(state.current.id)}/reprice`);
      renderModal();
      return;
    }
    if (act === "explain-open") {
      state.modalTab = "ficha";
      renderModal();
      explain(state.current.id, true);
      return;
    }
    if (act === "filter-brand") {
      const b = btn.dataset.brand || "";
      if (!b) return;
      closeModal();
      if (!isDealsView()) setView(state.market || "local");
      state.filters.brand = b;
      renderDeals();
      toast(`Mostrando solo ${b}`);
      return;
    }
    if (act === "filter-model") {
      const modelQ = btn.dataset.model || "";
      if (!modelQ) return;
      closeModal();
      if (!isDealsView()) setView(state.market || "local");
      state.tab = state.rankTabs[state.market] = "todas";
      localStorage[`rankTab_${state.market}`] = "todas";
      state.filters.q = modelQ;
      $("#f-q").value = modelQ;
      loadDeals();
      toast(`Comparando avisos de «${modelQ}»`);
      return;
    }
  });
  $("#modal").addEventListener("submit", async (e) => {
    if (e.target.id !== "price-edit-form" || !state.current) return;
    e.preventDefault();
    const raw = ($("#price-edit-input")?.value || "").trim().toLowerCase().replace(/\s+/g, "");
    let n = NaN;
    const mMatch = raw.match(/^(\d+(?:[.,]\d+)?)m$/);
    const kMatch = raw.match(/^(\d+(?:[.,]\d+)?)k$/);
    if (mMatch) n = Math.round(Number(mMatch[1].replace(",", ".")) * 1_000_000);
    else if (kMatch) n = Math.round(Number(kMatch[1].replace(",", ".")) * 1_000);
    else n = Number(raw.replace(/[^\d]/g, ""));
    if (!Number.isFinite(n) || n < 1000 || n > 500_000_000) return toast("Ingresa un precio válido en CLP (ej. 1000000 o 1m).", true);
    try {
      const old = state.current.price;
      const updated = await api(`/api/listings/${encodeURIComponent(state.current.id)}`, { method: "PATCH", body: { price: Math.round(n) } });
      syncBaseListingPatch(updated);
      if (state.current?.id === updated.id) { state.current = updated; renderModal(); }
      if (isDealsView()) loadDeals({ forceNetwork: true });
      if (state.view === "imports") loadImports();
      toast(old && old !== updated.price ? `Precio actualizado: ${clp(old)} → ${clp(updated.price)}` : `Precio guardado: ${clp(updated.price)}`);
    } catch (err) { toast(err.message, true); }
  });
  $("#modal").addEventListener("change", async (e) => {
    if (e.target.id === "stage" && state.current) return setStage(e.target.value);
  });
  $("#modal").addEventListener("keydown", (e) => {
    if (e.target.id === "notes" && (e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      $("#modal [data-act='rescore']")?.click();
    }
  });
  document.addEventListener("keydown", (e) => {
    if (lightbox.isOpen()) return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      if (!isDealsView()) setView(state.market || "local");
      $("#ask-q").focus();
      return;
    }
    if (e.key === "/" && $("#modal").classList.contains("hidden") && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) {
      e.preventDefault();
      if (!isDealsView()) setView(state.market || "local");
      $("#f-q").focus();
      return;
    }
    if ($("#setup-modal") && !$("#setup-modal").classList.contains("hidden")) {
      if (e.key === "Escape") return closeSetupModal();
      if (["INPUT", "TEXTAREA", "SELECT"].includes(e.target.tagName)) return;
      if (e.key === "ArrowRight") setSetupPhotoIdx(state.setupPhotoIdx + 1);
      if (e.key === "ArrowLeft") setSetupPhotoIdx(state.setupPhotoIdx - 1);
      return;
    }
    if ($("#jobbar") && !$("#jobbar").classList.contains("hidden") && e.key === "Escape") {
      return toggleActivityDrawer(false);
    }
    if ($("#modal").classList.contains("hidden")) return;
    if (e.key === "Escape") return closeModal();
    if (["INPUT", "TEXTAREA", "SELECT"].includes(e.target.tagName)) return;
    if ((e.altKey && e.key === "ArrowRight") || e.key.toLowerCase() === "j") return stepModalListing(1);
    if ((e.altKey && e.key === "ArrowLeft") || e.key.toLowerCase() === "k") return stepModalListing(-1);
    if (e.key === "ArrowRight") setPhoto(state.photoIdx + 1);
    if (e.key === "ArrowLeft") setPhoto(state.photoIdx - 1);
  });

  // búsquedas
  $("#search-list").addEventListener("click", async (e) => {
    const row = e.target.closest(".srow");
    const act = e.target.closest("[data-sact]")?.dataset.sact;
    if (!row || !act) return;
    const s = state.searches.find((x) => x.id === Number(row.dataset.id));
    e.target.closest(".action-more")?.removeAttribute("open");
    if (act === "run") startJob("/api/refresh", { search_ids: [s.id] });
    if (act === "edit") { fillSearchForm(s); $("#search-form").query.focus(); }
    if (act === "toggle") { await api(`/api/searches/${s.id}`, { method: "PUT", body: { ...s, enabled: !s.enabled } }); loadSearches(); }
    if (act === "del" && confirm(`¿Eliminar la búsqueda «${s.query}»? Los avisos ya encontrados se conservan.`)) {
      await api(`/api/searches/${s.id}`, { method: "DELETE" }); loadSearches();
    }
  });
  $("#search-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    const sources = ["facebook", "mercadolibre"].filter((x) => f[`src_${x}`].checked);
    if (!sources.length) return toast("Elige al menos una fuente", true);
    const body = { query: f.query.value, sources, enabled: true };
    try {
      if (f.id.value) await api(`/api/searches/${f.id.value}`, { method: "PUT", body });
      else await api("/api/searches", { method: "POST", body });
      fillSearchForm(null); loadSearches(); toast("Búsqueda guardada");
    } catch (err) { toast(err.message, true); }
  });
  $("#search-cancel").addEventListener("click", () => fillSearchForm(null));

  // ajustes
  $("#settings-form").elements.llm_provider.addEventListener("change", updateProviderControls);
  $("#settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target, body = {};
    const save = f.querySelector('[type="submit"]');
    if (save.disabled) return;
    for (const el of f.elements) {
      if (!el.name || (state.cloud && el.closest("[data-pc-preferences]"))) continue;
      body[el.name] = el.type === "checkbox" ? el.checked : el.type === "number" ? Number(el.value) : el.value;
    }
    if (!state.cloud) {
      body.chatgpt_enabled = body.llm_provider === "smart";
      body.cloud_ai_bridge = body.chatgpt_enabled && body.cloud_ai_bridge;
    }
    const before = state.money || {};
    save.disabled = true;
    try {
      state.money = await api("/api/settings", { method: "PUT", body });
    } catch (err) {
      $("#settings-saved").textContent = "No se guardaron los ajustes.";
      toast(err.message, true);
      return;
    } finally {
      save.disabled = false;
    }
    cacheSet("settings", state.money);
    updateAiBadges(state.money, state.balances);
    if (!state.cloud) loadProviderBalances(true).catch(() => {});
    api("/api/app").then(applyRuntimeMode).catch(() => {});
    $("#settings-saved").textContent = "Guardado ✓";
    setTimeout(() => ($("#settings-saved").textContent = ""), 2500);
    if (!state.cloud && (before.buyer_profile || "").trim() !== body.buyer_profile.trim()
      && confirm("Cambiaste tu perfil. ¿Vuelvo a puntuar todos los avisos con IA? Usa cuota de tus planes. Si dices que no, el perfil nuevo se aplica solo a los avisos que lleguen."))
      startJob("/api/rank", { all: true });
  });
  $("#btn-ai-check").addEventListener("click", async () => {
    const box = $("#ai-status");
    box.className = "claude-status"; box.textContent = state.cloud ? "Probando Gemini…" : "Probando Google Antigravity CLI…";
    try {
      const r = await api("/api/ai/check");
      box.className = "claude-status " + (r.ok ? "ok" : "err");
      box.textContent = (r.ok ? "✓ " : "✕ ") + r.message + (r.model ? ` (${r.model})` : "");
      loadProviderBalances(true).catch(() => {});
    } catch (e) {
      box.className = "claude-status err";
      box.textContent = "✕ " + e.message;
    }
  });
  $("#models-prefs")?.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-model-clear]");
    if (!btn) return;
    btn.disabled = true;
    try {
      const r = await api(`/api/models/${encodeURIComponent(btn.dataset.modelClear)}/preference`, { method: "DELETE" });
      toast(`Preferencia eliminada${r.restored ? ` · ${r.restored} aviso${r.restored === 1 ? "" : "s"} restaurado${r.restored === 1 ? "" : "s"}` : ""}.`);
      loadModelLibrary();
    } catch (err) {
      toast(err.message, true);
      btn.disabled = false;
    }
  });
  $("#deep-status").addEventListener("click", (e) => { const id = e.target.closest("[data-deep-id]")?.dataset.deepId; if (id) openListing(id).catch((err) => toast(err.message, true)); });
  $("#btn-refresh-balances").addEventListener("click", () => loadProviderBalances(true).catch((e) => toast(e.message, true)));
  $("#btn-market-study")?.addEventListener("click", () => startJob("/api/market-study/run"));
  $("#btn-market-report")?.addEventListener("click", () => openMarketStudyModal());
  $("#btn-rerank-all").addEventListener("click", () => {
    if (confirm("Vuelve a puntuar todos los avisos desde cero. Gasta mucha cuota y casi nunca hace falta: lo nuevo y lo que cambia ya se analiza solo. ¿Seguir igual?"))
      startJob("/api/rank", { all: true });
  });
}

function bindAuth() {
  $("#auth-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    const btn = $("#auth-submit");
    const err = $("#auth-error");
    err?.classList.add("hidden");
    btn.disabled = true;
    btn.textContent = "Entrando…";
    try {
      await api("/api/auth/login", {
        method: "POST",
        body: {
          username: f.username.value.trim(),
          password: f.password.value,
          remember: !!f.remember?.checked,
        },
      });
      f.password.value = "";
      state.authenticated = true;
      localStorage.ghAuthHint = "1";
      showAuthGate(false);
      await startApp();
    } catch (ex) {
      if (err) {
        err.textContent = ex.message || "Credenciales incorrectas.";
        err.classList.remove("hidden");
      }
      $("#auth-password")?.focus();
    } finally {
      btn.disabled = false;
      btn.textContent = "Entrar";
    }
  });
  $("#btn-logout")?.addEventListener("click", async () => {
    state.authenticated = false;
    state.booted = false;
    localStorage.removeItem("ghAuthHint");
    clearTimeout(pollTimer);
    await clearAllDeviceCaches();
    showAuthGate(true);
    try { await api("/api/auth/logout", { method: "POST", body: {} }); } catch {}
    toast("Sesión cerrada y caché local borrada.");
  });
  $("#btn-clear-cache")?.addEventListener("click", async () => {
    await clearAllDeviceCaches();
    toast("Caché local borrada. Recargando datos frescos…");
    if (isDealsView()) loadDeals({ forceNetwork: true });
    else if (state.view === "setup") loadSetup();
    else if (state.view === "trades") loadTrades();
    else if (state.view === "settings") loadSettings();
  });
}

const isNativeAndroid = () => /GuitarHubAndroid/i.test(navigator.userAgent || "");
const isStandaloneApp = () => isNativeAndroid() || window.matchMedia?.("(display-mode: standalone)").matches || window.navigator.standalone === true;
const isAndroidBrowser = () => /Android/i.test(navigator.userAgent || "") && !isNativeAndroid();
const isIOSDevice = () => /iPhone|iPad|iPod/i.test(navigator.userAgent || "") || (navigator.platform === "MacIntel" && (navigator.maxTouchPoints || 0) > 1);
const isIOSBrowser = () => isIOSDevice() && !isStandaloneApp();

function refreshAppDownloadUI() {
  const banner = $("#app-download-banner");
  const dlTitle = $("#app-dl-title");
  const dlIos = $("#app-dl-ios");
  const dlLink = $("#app-dl-link");
  const dlPwa = $("#app-dl-pwa");
  const dlSub = $("#app-dl-sub");
  const settingsIos = $("#btn-ios-install");
  const settingsApk = $("#btn-apk-download");
  const apk = state.apkInfo;
  const hasApk = Boolean(apk && apk.available);
  const sizeMb = hasApk && apk.size_bytes ? `${(apk.size_bytes / (1024 * 1024)).toFixed(1).replace(".", ",")} MB` : "";
  const verTag = hasApk ? [apk.version ? `v${apk.version}` : "", sizeMb].filter(Boolean).join(" · ") : "";

  if (settingsIos) {
    settingsIos.classList.toggle("hidden", !(state.cloud && isIOSBrowser()));
  }
  if (settingsApk) {
    settingsApk.classList.toggle("hidden", !hasApk || isNativeAndroid() || isIOSDevice());
    if (hasApk) settingsApk.textContent = verTag ? `⬇ Descargar App Android (${verTag})` : "⬇ Descargar App Android (.apk)";
  }
  if (!banner) return;
  const dismissedUntil = Number(localStorage.apkBannerDismissedUntil || 0);
  const dismissed = dismissedUntil > Date.now();
  const canShowIos = state.cloud && isIOSBrowser();
  const canShowApk = state.cloud && !canShowIos && hasApk && isAndroidBrowser() && !isStandaloneApp();
  const canShowPwa = state.cloud && !canShowIos && !canShowApk && Boolean(deferredInstallPrompt) && !isStandaloneApp();
  banner.classList.toggle("hidden", dismissed || (!canShowIos && !canShowApk && !canShowPwa));
  dlIos?.classList.toggle("hidden", !canShowIos);
  dlLink?.classList.toggle("hidden", !canShowApk);
  dlPwa?.classList.toggle("hidden", !canShowPwa);
  if (dlTitle) {
    dlTitle.textContent = canShowIos ? "Guitar Hub para iPhone" : "Guitar Hub para Android";
  }
  if (dlSub) {
    dlSub.textContent = canShowIos
      ? "Descarga el perfil en Safari → Permitir → Ajustes → Perfil descargado → Instalar (pantalla completa sin barra)"
      : canShowApk
        ? `${verTag ? `${verTag} · ` : ""}App nativa real (.apk) · se actualiza sola con prod`
        : "Instala en 1 toque en pantalla completa, sin barra del navegador";
  }
}

function registerServiceWorker() {
  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    deferredInstallPrompt = e;
    if (!isNativeAndroid()) $("#btn-pwa-install")?.classList.remove("hidden");
    refreshAppDownloadUI();
  });
  if (!("serviceWorker" in navigator)) return;
  // El Service Worker solo corresponde en HTTPS (PWA nube). En escritorio local/WebView2 se desregistra para evitar bloqueos y caché vieja.
  if (location.protocol !== "https:") {
    navigator.serviceWorker.getRegistrations().then((regs) => regs.forEach((r) => r.unregister().catch(() => {}))).catch(() => {});
    if ("caches" in window) {
      caches.keys().then((keys) => keys.filter((k) => k.startsWith("guitar-hub-")).forEach((k) => caches.delete(k))).catch(() => {});
    }
    return;
  }
  const hadController = Boolean(navigator.serviceWorker.controller);
  navigator.serviceWorker.register("/sw.js", { updateViaCache: "none" }).then((reg) => {
    const showUpdate = (w) => {
      swWaiting = w;
      $("#update-banner")?.classList.remove("hidden");
    };
    if (reg.waiting) showUpdate(reg.waiting);
    reg.addEventListener("updatefound", () => {
      const installing = reg.installing;
      if (!installing) return;
      installing.addEventListener("statechange", () => {
        if (installing.state === "installed" && navigator.serviceWorker.controller) {
          showUpdate(installing);
        }
      });
    });
    // Comprobar actualizaciones al volver a abrir la app en el celular.
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") reg.update().catch(() => {});
    });
  }).catch(() => {});
  let reloaded = false;
  navigator.serviceWorker.addEventListener("controllerchange", () => {
    // Una actualización aceptada en otra pestaña no debe interrumpir un borrador.
    if (!hadController || reloaded) return;
    if (!updateRequested) {
      swWaiting = null;
      $("#update-banner")?.classList.remove("hidden");
      return;
    }
    reloaded = true;
    location.reload();
  });
}

let desktopPollStarted = false;
function watchDesktopCaptures() {
  if (!state.desktop || desktopPollStarted) return;
  desktopPollStarted = true;
  let reading = false;
  setInterval(async () => {
    if (reading || document.hidden || !state.desktop || !state.authenticated) return;
    reading = true;
    try {
      const cur = await api("/api/app");
      if (cur.ml_last_capture && cur.ml_last_capture !== state.mlLastCapture) {
        state.mlLastCapture = cur.ml_last_capture;
        if (isDealsView()) loadDeals({ forceNetwork: true });
        if (state.current && !$("#modal").contains(document.activeElement?.closest("textarea,input"))) {
          openListing(state.current.id);
        }
      }
    } catch {} finally { reading = false; }
  }, 5000);
}

async function loadRuntime() {
  const result = await apiCached("app_info", "/api/app", {
    onCached: (info) => applyRuntimeMode({ ...info, ai_bridge_online: false }),
  });
  // Una copia antigua no acredita que el PC siga disponible. Un 304 sí la revalida.
  if (!result.superseded && !result.fromOfflineCache) {
    applyRuntimeMode(result.data);
    watchDesktopCaptures();
  }
  return result;
}

async function startApp() {
  if (state.booted) {
    setView(state.view || "local");
    pollJob();
    return;
  }
  state.booted = true;
  loadRuntime().then((result) => {
    if (!result.superseded && !state.cloud && state.authenticated) loadProviderBalances().catch(() => {});
  }).catch(() => {});
  api("/api/app/apk/info").then((apk) => { state.apkInfo = apk; refreshAppDownloadUI(); }).catch(() => {});
  const paintSettings = (s) => {
    state.money = s;
    updateAiBadges(s, state.balances);
    if (isDealsView() && state.listings.length) renderDeals();
  };
  apiCached("settings", "/api/settings", { onCached: paintSettings, onFresh: paintSettings }).catch(() => {});
  syncMarketChrome();
  loadDeals({ revalidate: true }).catch(() => {});
  pollJob();
}

bind();
bindTrades();
bindSetup();
bindAuth();
registerServiceWorker();

// El servidor gratuito se duerme y puede tardar un minuto en contestar. Si este teléfono ya entró antes, se muestra
// de inmediato lo guardado en él y la sesión se valida en paralelo: si venció, se borra todo y se pide la clave.
const resumed = location.protocol === "https:" && localStorage.ghAuthHint === "1";
if (resumed) {
  state.authRequired = state.authenticated = true;
  state.cloud = localStorage.ghCloud === "1";
  startApp();
}

// Una sola lectura inicial de cada recurso.
api("/api/auth/me").then((me) => {
  state.authRequired = !!me.auth_required;
  state.authenticated = !!me.authenticated;
  state.cloud = !!me.cloud;
  state.version = me.version || "";
  localStorage.ghCloud = me.cloud ? "1" : "";
  if (me.auth_required && !me.authenticated) {
    state.booted = false;
    localStorage.removeItem("ghAuthHint");
    clearAllDeviceCaches();
    state.listings = [];
    $("#grid").innerHTML = "";
    $("#podium").innerHTML = "";
    showAuthGate(true);
    return;
  }
  if (me.authenticated) localStorage.ghAuthHint = "1";
  if (!resumed) startApp();
}).catch(() => {
  if (resumed) return;
  if (location.protocol === "https:" && localStorage.ghAuthHint !== "1") {
    state.authenticated = false;
    showAuthGate(true, "Sin conexión. Vuelve a intentarlo cuando tengas red.");
    return;
  }
  startApp();
});

window.addEventListener("online", () => {
  if (!state.booted || !state.authenticated) return;
  if (isDealsView()) loadDeals({ revalidate: true });
  else if (state.view === "settings" && $("#settings-form [type=submit]").disabled) loadSettings();
  loadRuntime().catch(() => {});
});


// ------------------------------------------------------------------ permutas
const tradeCash = (n) => (n == null ? "—" : Math.abs(n) < 5000 ? "mano a mano" : n > 0 ? `te dan ${clp(n)}` : `pones ${clp(-n)}`);
const VEREDICTO = { aceptar: ["Acepta", "good"], aceptar_si: ["Acepta con una condición", "ok"], contraofertar: ["Contraoferta", "ok"], rechazar: ["No te conviene", "bad"] };
const money = (n) => (n == null ? "—" : `${n < 0 ? "−" : ""}${clp(Math.abs(n))}`);
let tradeTimer = null;
let tradeListSeq = 0;

async function loadTrades(open) {
  const seq = ++tradeListSeq;
  const paintList = (list) => {
    state.tradeId = open ?? state.tradeId ?? list[0]?.id ?? null;
    $("#trade-list").innerHTML = list.map((t) => `<button class="trade-item ${t.id === state.tradeId ? "on" : ""}" data-trade="${t.id}">
      <b>${esc(t.title || "Nueva permuta")}</b><span>${timeAgo(t.at)}${t.status === "trabajando" ? " · evaluando…" : ""}</span></button>`).join("")
      || `<p class="muted" style="font-size:13px">Todavía no evalúas ninguna.</p>`;
  };
  let openedFromCache = null;
  await apiCached("trades", "/api/trades", {
    isCurrent: () => seq === tradeListSeq,
    onCached: (list) => {
      paintList(list);
      if (state.tradeId) { openedFromCache = state.tradeId; openTrade(state.tradeId); }
    },
    onFresh: (list) => {
      paintList(list);
      if (!state.tradeId) renderTrade(null);
      else if (state.tradeId !== openedFromCache) openTrade(state.tradeId);
    },
  });
}

async function openTrade(id) {
  clearTimeout(tradeTimer);
  state.tradeId = id;
  const paint = (t) => {
    renderTrade(t);
  };
  try {
    const res = await apiCached(`trade:${id}`, `/api/trades/${id}`, {
      isCurrent: () => state.tradeId === id,
      onCached: paint,
      onFresh: paint,
    });
    if (res.superseded || state.tradeId !== id) return;
    const t = res.data;
    if (t?.status === "trabajando") tradeTimer = setTimeout(() => state.view === "trades" && state.tradeId === id && openTrade(id), 1500);
    else if ($("#trade-list .on span")?.textContent.includes("evaluando")) loadTrades(id);
  } catch {
    if (state.tradeId !== id) return;
    state.tradeId = null;
    return renderTrade(null);
  }
}

function tradeCard(c, label, tid) {
  if (!c) return "";
  const own = (c.fotos_tuyas || []).map((f) => `/api/trades/${tid}/fotos/${encodeURIComponent(f)}`);
  const coverSrc = own[0] || (c.foto ? img(c.foto) : "");
  const f = c.ficha || {}, b = c.respaldo || {};
  const specs = [f.cuerdas && `${f.cuerdas} cuerdas`, f.escala && `escala ${f.escala}`, f.mastil && `mástil ${f.mastil}`, f.puente, f.pastillas, f.origen].filter(Boolean);
  const sure = { alta: "Certeza alta", media: "Certeza media" }[c.certeza] || "Certeza baja: valor sin comprobar bien";
  const allPics = own.length ? own : (coverSrc ? [coverSrc] : []);
  const lbJson = esc(JSON.stringify(allPics));
  const cap = esc(f.nombre || `${c.marca} ${c.modelo}`);
  return `<article class="tcard">
    <div class="tcard-photo${coverSrc ? " zoomable" : ""}"${coverSrc ? ` data-lb-list="${lbJson}" data-lb-idx="0" data-lb-cap="${cap}" title="Clic para ampliar la foto"` : ""}><div class="noimg">🎸</div>${own[0] ? `<div class="frame"><img class="frame-bg" aria-hidden="true" src="${own[0]}" alt=""><img class="frame-img" src="${own[0]}" alt=""></div>` : c.foto ? framed(c.foto) : ""}</div>
    ${own.length > 1 ? `<div class="tcard-thumbs">${own.map((u, idx) => `<a href="${u}" data-lb-list="${lbJson}" data-lb-idx="${idx}" data-lb-cap="${cap}" title="Ver foto ${idx + 1} en grande"><img src="${u}" alt="" loading="lazy"></a>`).join("")}</div>` : ""}
    <div class="tcard-body">
      <span class="tcard-label">${label}</span>
      <h3>${esc(f.nombre || `${c.marca} ${c.modelo}`)}</h3>
      ${c.error ? `<p class="err-text">${esc(c.error)}</p>` : ""}
      <div class="tcard-value"><span class="price">${money(c.valor_ejemplar)}</span><span class="muted">este ejemplar (estado ${esc(c.estado)}/10)</span></div>
      <p class="muted tcard-basis">${esc(sure)}${b.avisos ? ` · ${b.avisos} avisos en Chile` : ""}${b.usd?.length ? ` · afuera US$${[...new Set(b.usd)].join("–")}` : ""}${c.avisos_chile != null ? ` · ${c.avisos_chile} publicadas ahora` : ""}</p>
      ${specs.length ? `<p class="tcard-specs">${esc(specs.join(" · "))}</p>` : `<p class="muted">Sin especificaciones confirmadas.</p>`}
      ${c.detalles ? `<p class="tcard-specs muted">${esc(c.detalles)}</p>` : ""}
    </div></article>`;
}

function renderTrade(t) {
  $("#trade-new").classList.toggle("on", !t);
  const pic = (f) => `/api/trades/${t.id}/fotos/${encodeURIComponent(f)}`;
  const chat = (t?.messages || []).map((m) => `<div class="msg ${m.role === "usuario" ? "me" : "hub"}">${m.text === "(fotos)" ? "" : esc(m.text)}${m.fotos?.length
    ? (() => {
        const urls = m.fotos.map((f) => pic(f));
        const lbJson = esc(JSON.stringify(urls));
        return `<div class="msg-photos">${urls.map((u, idx) => `<a href="${u}" data-lb-list="${lbJson}" data-lb-idx="${idx}" data-lb-cap="Foto de permuta"><img src="${u}" alt="" loading="lazy"></a>`).join("")}</div>`;
      })() : ""}</div>`).join("")
    + (t?.status === "trabajando" ? `<div class="msg hub working"><span class="spinner"></span> ${esc(t.log?.at(-1) || "Pensando…")}</div>` : "")
    + (t?.status === "error" ? `<div class="msg hub err-text">${esc(t.error || "Algo falló.")}</div>` : "");
  $("#trade-chat").innerHTML = chat || `<div class="msg hub">Cuéntame la permuta como se la contarías a un amigo: qué guitarra entregas, cuál te ofrecen, cómo están y si hay plata de por medio.
Ejemplo: «Me ofrecen una Aristides 080S por mi J.Custom, impecable, y yo no pongo plata».
Puedes adjuntar fotos de las dos (📷, pegarlas o arrastrarlas): las reviso para ver estado, daños y si es original.</div>`;
  $("#trade-chat").scrollTop = $("#trade-chat").scrollHeight;
  const r = t?.result, c = t?.cards, cu = c?.cuentas || {};
  $("#trade-result").innerHTML = !r || !c ? "" : `
    <div class="tcards">${tradeCard(c.mia, "Entregas", t.id)}<div class="tarrow"><span>⇄</span><small>${cu.dinero_ofrecido ? `${cu.dinero_ofrecido > 0 ? "te pagan" : "pones"} ${clp(Math.abs(cu.dinero_ofrecido))}` : "sin plata"}</small></div>${tradeCard(c.otra, "Recibes", t.id)}</div>
    <div class="tverdict v-${(VEREDICTO[r.veredicto] || [])[1] || "ok"}">
      <div class="tverdict-head"><b>${esc((VEREDICTO[r.veredicto] || [r.veredicto])[0])}</b><span>${esc(r.titular)}</span>${r.llm ? `<small class="muted">Evaluado por ${esc(r.llm)}</small>` : ""}</div>
      <div class="tnums">
        <div><small>Lo parejo según su valor</small><b>${tradeCash(cu.diferencia_pareja)}</b></div>
        <div><small>Propón</small><b>${tradeCash(r.dinero_justo)}</b></div>
        <div><small>Acepta hasta</small><b>${tradeCash(r.minimo)}</b></div>
        ${cu.balance != null ? `<div><small>Así como te la ofrecen</small><b class="${cu.balance >= 0 ? "pos" : "neg"}">${cu.balance >= 0 ? "ganas" : "pierdes"} ${clp(Math.abs(cu.balance))}</b></div>` : ""}
      </div>
      <div class="lists">${list("Por qué", r.razones, "pros")}${list("Riesgos", r.riesgos, "cons")}</div>
      ${list("Antes de cerrar, pregunta o revisa", r.preguntas, "block")}
      ${r.mensaje ? `<div class="block"><h4>Mensaje sugerido</h4><pre class="desc">${esc(r.mensaje)}</pre><button class="btn sm" data-copy-trade>Copiar mensaje</button></div>` : ""}
      ${t.parsed?.faltan?.length ? `<p class="muted" style="font-size:13px">Para afinar: ${esc(t.parsed.faltan.join(" · "))}</p>` : ""}
    </div>`;
  const busy = t?.status === "trabajando";
  $("#trade-input").disabled = busy;
  $("#trade-send").disabled = busy;
  $("#trade-input").placeholder = t ? "Agrega contexto o corrige: «la suya tiene un golpe», «me ofrecen 300 lucas más»…" : "Ej: me ofrecen una Aristides 080S por mi J.Custom, sin plata de por medio";
}

// Fotos por enviar: se achican en el navegador (lado mayor 1600 px) para que viajen rápido y gasten menos cuota.
const pending = [];
function shrink(file) {
  return new Promise((ok, fail) => {
    const img = new Image();
    img.onload = () => {
      const k = Math.min(1, 1600 / Math.max(img.width, img.height));
      const c = document.createElement("canvas");
      c.width = Math.round(img.width * k); c.height = Math.round(img.height * k);
      c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
      URL.revokeObjectURL(img.src);
      ok(c.toDataURL("image/jpeg", 0.85));
    };
    img.onerror = () => fail(new Error(`No pude abrir ${file.name}`));
    img.src = URL.createObjectURL(file);
  });
}
async function addPhotos(files) {
  for (const f of [...files].filter((f) => f.type.startsWith("image/"))) {
    if (pending.length >= 8) { toast("Máximo 8 fotos por mensaje", true); break; }
    try { pending.push(await shrink(f)); } catch (e) { toast(e.message, true); }
  }
  showPending();
}
function showPending() {
  $("#trade-pending").innerHTML = pending.map((u, i) => `<span class="pend"><img src="${u}" alt=""><button type="button" data-unpend="${i}" title="Quitar">✕</button></span>`).join("");
}

function bindTrades() {
  $("#trade-files").addEventListener("change", (e) => { addPhotos(e.target.files); e.target.value = ""; });
  $("#trade-pending").addEventListener("click", (e) => { const b = e.target.closest("[data-unpend]"); if (b) { pending.splice(Number(b.dataset.unpend), 1); showPending(); } });
  $("#trade-input").addEventListener("paste", (e) => { const fs = [...(e.clipboardData?.files || [])]; if (fs.length) { e.preventDefault(); addPhotos(fs); } });
  const main = $(".trade-main");
  main.addEventListener("dragover", (e) => { if (e.dataTransfer?.types.includes("Files")) { e.preventDefault(); main.classList.add("drop"); } });
  main.addEventListener("dragleave", () => main.classList.remove("drop"));
  main.addEventListener("drop", (e) => { if (!e.dataTransfer?.files.length) return; e.preventDefault(); main.classList.remove("drop"); addPhotos(e.dataTransfer.files); });
  $("#trade-new").addEventListener("click", () => { tradeListSeq++; clearTimeout(tradeTimer); state.tradeId = null; pending.length = 0; showPending(); renderTrade(null); $$(".trade-item").forEach((b) => b.classList.remove("on")); $("#trade-input").focus(); });
  $("#trade-list").addEventListener("click", (e) => { const b = e.target.closest("[data-trade]"); if (b) loadTrades(Number(b.dataset.trade)); });
  const handleTradePhotoClick = (e) => {
    const lb = e.target.closest("[data-lb-list]");
    if (!lb) return false;
    e.preventDefault();
    try {
      const urls = JSON.parse(lb.dataset.lbList || "[]");
      const cap = lb.dataset.lbCap || "Foto de permuta";
      openLightbox(urls.map((u, i) => ({ src: u, orig: u, caption: urls.length > 1 ? `${cap} · ${i + 1}` : cap })), Number(lb.dataset.lbIdx || 0));
    } catch {}
    return true;
  };
  $("#trade-chat").addEventListener("click", (e) => { handleTradePhotoClick(e); });
  $("#trade-result").addEventListener("click", (e) => {
    if (handleTradePhotoClick(e)) return;
    if (!e.target.closest("[data-copy-trade]")) return;
    navigator.clipboard.writeText($("#trade-result pre.desc").textContent).then(() => toast("Mensaje copiado"));
  });
  $("#trade-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = $("#trade-input").value.trim();
    if (!text && !pending.length) return;
    try {
      const t = await api(state.tradeId ? `/api/trades/${state.tradeId}/messages` : "/api/trades", { method: "POST", body: { text, images: pending } });
      $("#trade-input").value = "";
      pending.length = 0; showPending();
      await loadTrades(t.id);
    } catch (err) { toast(err.message, true); }
  });
  $("#trade-input").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("#trade-form").requestSubmit(); } });
}


// ------------------------------------------------------------------ mi setup
const pesos = (n) => (n ? clp(n) : "—");
state.setupModalId = null;
state.setupModalEdit = false;
state.setupPhotoIdx = 0;
state.setupPickerOpen = false;
state.setupPickerQuery = "";
state.setupPickerRows = [];
state.setupPickerLoading = false;

const isGear = (g) => g?.tipo === "equipo"; // pedaleras, amplificadores…: sirven para permutar, pero no cubren roles ni se investigan
function setupGallery(g) {
  const items = [];
  const ownNames = Array.isArray(g.fotos_propias) && g.fotos_propias.length
    ? g.fotos_propias
    : (g.foto_propia ? [String(g.foto_propia).split("?")[0]] : []);
  const autoLocal = g.foto_auto?.local || "";
  const ownItems = ownNames.map((fn) => {
    const isAutoLocal = autoLocal && fn === autoLocal;
    return {
      kind: "own",
      name: fn,
      src: `/api/setup/${encodeURIComponent(g.id)}/foto/${encodeURIComponent(fn)}`,
      tag: isAutoLocal ? (g.foto_auto?.fuente || "Referencia IA") : "Tu foto",
      title: isAutoLocal ? (g.foto_auto?.de || g.foto_auto?.por_que || "Foto encontrada por IA") : "Foto subida por ti",
    };
  });
  const refItems = [];
  if (g.foto_auto?.url && !(autoLocal && ownNames.includes(autoLocal))) {
    refItems.push({
      kind: "auto",
      name: "auto",
      url: g.foto_auto.url,
      src: img(g.foto_auto.url),
      tag: g.foto_auto.tuya ? "Tu aviso" : (g.foto_auto.fuente || "Referencia"),
      title: g.foto_auto.de || "Foto de referencia",
    });
  } else if (g.foto && !ownItems.length) {
    refItems.push({
      kind: "auto",
      name: "auto",
      url: g.foto,
      src: img(g.foto),
      tag: "Referencia",
      title: g.nombre || `${g.marca} ${g.modelo}`,
    });
  }
  if (g.cover_mode === "auto" && refItems.length) {
    items.push(...refItems, ...ownItems);
  } else {
    items.push(...ownItems, ...refItems);
  }
  return items;
}

function setupFramed(src, lazy = true) {
  const attrs = `src="${esc(src)}" alt="" ${lazy ? 'loading="lazy"' : ""} decoding="async"`;
  return `<div class="frame"><img class="frame-bg" aria-hidden="true" ${attrs} onerror="this.remove()"><img class="frame-img" ${attrs} onerror="this.parentNode.remove()"></div>`;
}

function setupSpecsList(g) {
  const out = [];
  const add = (label, val) => {
    const clean = String(val ?? "").trim();
    if (clean) out.push([label, clean]);
  };
  add("Año", g.anio);
  add("Acabado", g.acabado);
  add("Origen", g.origen);
  if (g.cuerdas) add("Cuerdas", `${g.cuerdas} cuerdas`);
  add("Puente", g.puente);
  add("Pastillas", g.pastillas);
  add("Estuche", g.estuche);
  add("Serie", g.serial);
  return out;
}

function setupGuitarRoles(gid) {
  return (state.roles || []).filter((r) => (r.guitarras || []).includes(gid));
}

function paintSetupView(d) {
  if (!d) return;
  state.setup = d.guitars || [];
  state.roles = d.roles || [];
  const offers = d.entregas || [];
  $("#setup-sum").innerHTML = `
    <div><small>Tu setup vale</small><b>${pesos(d.total)}</b>${d.sin_tasar ? `<span class="muted">${d.sin_tasar} sin tasar</span>` : ""}</div>
    <div class="wide"><small>Entregas una de estas</small>${offers.length ? offers.map((x) => `<span>${esc(x.short)} <b class="sum-item">${clp(x.value)}</b></span>`).join("") : `<b>—</b><span class="muted">Marca «Sí, la permuto» en alguna ficha</span>`}</div>
    <div><small>Llegas hasta</small><b>${pesos(d.alcance_permuta || d.presupuesto)}</b><span class="muted">${pesos(d.presupuesto)} en plata${offers.length ? ` + tu ${esc(offers[0].short)}` : ""}</span></div>`;
  const cnt = $("#setup-count");
  const gears = state.setup.filter(isGear).length, guitarsN = state.setup.length - gears;
  if (cnt) cnt.textContent = `${guitarsN} ${guitarsN === 1 ? "guitarra" : "guitarras"}${gears ? ` y ${gears} equipo${gears === 1 ? "" : "s"}` : ""} · clic en cualquiera para ver o editar`;
  $("#setup-value-all").disabled = !d.sin_tasar || state.jobRunning;
  $("#setup-photos-all").disabled = state.jobRunning || !state.setup.some((g) => !setupGallery(g).length);
  paintBudget(d);
  $("#setup-grid").innerHTML = state.setup.map(setupCard).join("") || `<div class="empty"><h3>Sin guitarras todavía</h3><p>Agrega tu primera guitarra abajo para empezar tu colección.</p></div>`;
  $("#setup-roles").innerHTML = state.roles.map((r, i) => roleHTML(r, i, state.roles.length, state.setup)).join("") || `<p class="muted">Todavía no tienes roles. Agrega el primero abajo.</p>`;
  $("#roles-reco-all").disabled = state.jobRunning || !state.roles.some((r) => !r.recomendaciones || r.recomendaciones.desactualizada);
  if (state.setupModalId) {
    if (state.setup.some((x) => x.id === state.setupModalId)) {
      if (!state.setupModalEdit) renderSetupModal();
    } else {
      closeSetupModal();
    }
  }
}

const moneyText = (v) => { const n = Number(String(v ?? "").replace(/\D/g, "")); return n ? `$${n.toLocaleString("es-CL", { useGrouping: "always" })}` : ""; };
const moneyNum = (v) => Number(String(v ?? "").replace(/\D/g, "")) || 0;

function paintBudget(d) {
  const f = $("#budget-form");
  if (!f.dataset.dirty) f.monto.value = moneyText(d.presupuesto);
  const sales = d.ventas || [];
  $("#setup-sales").innerHTML = sales.length ? `<h4>Lo que vendiste</h4>${sales.map((v) => `<div class="sale-row">
      <span><b>${esc(v.nombre)}</b><small class="muted">${esc(new Date(v.at).toLocaleDateString("es-CL"))}${v.recibido ? ` · recibiste ${esc(v.recibido.nombre)}${v.recibido.valor ? ` por ${clp(v.recibido.valor)}` : ""}` : ""}${v.monto && !v.sumado ? " · no se sumó al presupuesto" : ""}</small></span>
      <b class="sale-cash">${v.monto ? `+ ${clp(v.monto)}` : "sin plata"}</b>
      <button type="button" class="btn sm ghost" data-undo-sale="${esc(v.id)}">Deshacer</button>
    </div>`).join("")}` : "";
}

/** Tu presupuesto cambió: la pantalla de ofertas y Ajustes parten del monto nuevo. */
async function refreshMoney() {
  state.money = await api("/api/settings");
  cacheSet("settings", state.money);
}

function sellForm(g) {
  const hint = g.precio_venta ? `La tenías publicada en ${clp(g.precio_venta)}.` : g.valor_efectivo ? `Vale unos ${clp(g.valor_efectivo)}.` : "";
  return `<form id="setup-sell-form" class="form setup-edit-form">
      <h3 style="margin:0">¿Cómo la vendiste?</h3>
      <label>¿Cuánta plata recibiste?<input name="monto" data-money inputmode="numeric" autocomplete="off" placeholder="$0" maxlength="13"></label>
      ${hint ? `<p class="muted" style="margin:0;font-size:13px">${hint}</p>` : ""}
      <label class="chk"><input type="checkbox" name="sumar" checked> Sumar esa plata a mi presupuesto (hoy ${clp(moneyNum(state.money?.budget_max_clp))})</label>
      <label class="chk"><input type="checkbox" name="parte" id="sell-parte"> Recibí un instrumento en parte de pago</label>
      <fieldset id="sell-got" class="setup-form-grid" hidden disabled>
        <label>Qué es<select name="tipo"><option value="guitarra">Guitarra</option><option value="equipo">Otro equipo (pedalera, amplificador…)</option></select></label>
        <label>Marca *<input name="marca" required maxlength="60" placeholder="ej. ESP"></label>
        <label>Modelo *<input name="modelo" required maxlength="80" placeholder="ej. LTD MH-417"></label>
        <label>¿En cuánto se la tomaste? (opc.)<input name="valor" data-money inputmode="numeric" autocomplete="off" placeholder="$0" maxlength="13"></label>
        <label>Estado (1–10)<input name="estado" type="number" min="1" max="10" value="8"></label>
        <label>¿La entregarías en otra permuta?<select name="permuta"><option value="no">No</option><option value="si">Sí</option><option value="muy_buena">Solo por una oferta muy buena</option></select></label>
      </fieldset>
      <div class="actions">
        <button class="btn primary" type="submit">Marcar como vendida</button>
        <button class="btn ghost" type="button" data-smact="cancel-edit">Cancelar</button>
      </div>
    </form>`;
}

async function loadSetup(data) {
  if (data) {
    cacheSet("setup", data, "");
    paintSetupView(data);
    return;
  }
  await apiCached("setup", "/api/setup", {
    onCached: paintSetupView,
    onFresh: paintSetupView,
  });
}

const LEVEL_CLS = { Entrada: "l1", Intermedio: "l2", Alto: "l3", Tope: "l4" };
function roleHTML(r, i, n, gs) {
  const rec = r.recomendaciones;
  const free = gs.filter((g) => !isGear(g) && !(r.guitarras || []).includes(g.id));
  const editing = state.roleEdit === r.id;
  return `<section class="role" data-rid="${esc(r.id)}">
    <header class="role-head">
      <span class="role-n">${i + 1}</span>
      ${editing ? `<form class="role-form" data-rform>
          <input name="nombre" value="${esc(r.nombre)}" maxlength="80" required>
          <textarea name="descripcion" rows="2" maxlength="600" placeholder="Qué tiene que tener: escala, puente, mástil, pastillas…">${esc(r.descripcion || "")}</textarea>
          <div><button class="btn sm primary">Guardar</button> <button type="button" class="btn sm ghost" data-ract="cancel">Cancelar</button></div></form>`
        : `<div class="role-title"><h3>${esc(r.nombre)}</h3>${r.descripcion ? `<p class="muted">${esc(r.descripcion)}</p>` : ""}</div>`}
      <div class="role-tools">
        <button class="btn sm ghost" data-ract="up" ${i === 0 ? "disabled" : ""} title="Subir prioridad">↑</button>
        <button class="btn sm ghost" data-ract="down" ${i === n - 1 ? "disabled" : ""} title="Bajar prioridad">↓</button>
        <button class="btn sm ghost" data-ract="edit" title="Editar">✎</button>
        <button class="btn sm ghost" data-ract="del" title="Borrar rol">🗑</button>
      </div>
    </header>
    <div class="role-have">
      <h4>Lo que tienes</h4>
      <div class="role-chips">${r.tienes.map((g) => {
        const pic = g.foto_propia ? `/api/setup/${encodeURIComponent(g.id)}/foto/${encodeURIComponent(g.foto_propia)}` : (g.foto ? img(g.foto) : "");
        return `<span class="gchip gchip-click" data-open-setup="${esc(g.id)}">${pic ? `<img src="${esc(pic)}" alt="">` : "🎸"}<b>${esc(g.nombre)}</b>${g.valor ? `<small>${clp(g.valor)}</small>` : ""}<button type="button" data-ract="unassign" data-gid="${esc(g.id)}" title="Quitar de este rol">✕</button></span>`;
      }).join("")
        || `<span class="muted">Nada todavía: este rol está por cubrir.</span>`}
        ${free.length ? `<select data-ract="assign"><option value="">＋ Asignar una guitarra tuya…</option>${free.map((g) => `<option value="${esc(g.id)}">${esc(g.marca)} ${esc(g.modelo)}</option>`).join("")}</select>` : ""}
      </div>
    </div>
    <div class="role-recs">
      <div class="role-recs-head"><h4>Recomendaciones por nivel</h4>
        <button class="btn sm" data-ract="reco" ${state.jobRunning ? "disabled" : ""}>${rec ? `↻ Actualizar${rec.desactualizada ? " (cambiaste el rol)" : ""}` : "✦ Recomendar"}</button>
        ${rec ? `<span class="muted" style="font-size:12px">${timeAgo(rec.at)}</span>` : ""}</div>
      ${rec ? `<div class="levels">${rec.niveles.map((lv) => `<div class="level ${LEVEL_CLS[lv.nivel] || ""}"><h5>${esc(lv.nivel)}</h5>${lv.modelos.map((m) => `
          <div class="reco">
            <b>${esc(m.marca)} ${esc(m.modelo)}</b>
            <span class="reco-price">${m.valor ? `${clp(m.valor)} <small title="Calculado con precios reales que el Hub ya investigó">usada · dato del Hub${m.certeza ? `, certeza ${esc(m.certeza)}` : ""}</small>` : m.usado_clp ? `~${clp(m.usado_clp)} <small>usada · estimado</small>` : ""}</span>
            <p>${esc(m.por_que)}</p>
            ${m.publicadas?.length ? `<div class="reco-ads">${m.publicadas.map((a) => `<button class="reco-ad" data-open="${esc(a.id)}">● Publicada: ${clp(a.price)}${a.score != null ? ` · ${Math.round(a.score)} pts` : ""}</button>`).join("")}</div>`
              : `<a class="reco-search" href="https://www.facebook.com/marketplace/${esc(state.money?.fb_city || "santiago")}/search/?query=${encodeURIComponent(m.buscar || `${m.marca} ${m.modelo}`)}" target="_blank" rel="noopener">Buscar en Marketplace ↗</a>`}
          </div>`).join("")}</div>`).join("")}</div>
        ${rec.nota ? `<p class="muted role-note">💡 ${esc(rec.nota)}</p>` : ""}` : `<p class="muted" style="font-size:13px">Pulsa «Recomendar» para ver opciones por nivel según tu perfil y tus guitarras. El Hub ajusta los precios con datos reales.</p>`}
    </div>
  </section>`;
}

async function saveRoles(list) {
  try { state.roleEdit = null; loadSetup(await api("/api/setup/roles", { method: "PUT", body: { roles: list } })); }
  catch (e) { toast(e.message, true); loadSetup(); }
}
const roleList = () => state.roles.map(({ id, nombre, descripcion, guitarras }) => ({ id, nombre, descripcion, guitarras: [...(guitarras || [])] }));

function setupCard(g) {
  const gallery = setupGallery(g);
  const cover = gallery[0];
  const val = g.valor_efectivo || g.valor_ejemplar || g.valor_manual || 0;
  const tp = g.venta_sugerida?.tu_precio;
  const userSpecs = setupSpecsList(g).map(([, v]) => v);
  const specsLine = (userSpecs.length ? userSpecs : (g.specs || [])).slice(0, 4).join(" · ");
  const roles = setupGuitarRoles(g.id);
  const title = `${g.marca} ${g.modelo}`;
  const subTitle = g.nombre && g.nombre.toLowerCase() !== title.toLowerCase() ? g.nombre : "";
  return `<article class="card scard" data-gid="${esc(g.id)}">
    <div class="thumb">
      <div class="thumb-img">
        <div class="noimg">${isGear(g) ? "🎛" : "🎸"}</div>
        ${cover ? setupFramed(cover.src) : ""}
      </div>
      <div class="badges">
        ${g.venta ? `<span class="badge new">$ A la venta</span>` : ""}
        ${g.permuta === "si" || g.permuta === true ? `<span class="badge fb">⇄ La entregas</span>` : g.permuta === "muy_buena" ? `<span class="badge">⇄ Oferta muy buena</span>` : ""}
        ${gallery.length > 1 ? `<span class="badge photos">📷 ${gallery.length}</span>` : ""}
      </div>
      <div class="card-actions">
        <button type="button" class="icon-btn" data-sact="edit" title="Editar ficha">✎</button>
        <button type="button" class="icon-btn" data-sact="picker" title="Buscar o subir foto">📷</button>
      </div>
      <span class="photo-tag">${cover ? esc(cover.tag) : "Sin foto · clic para elegir"}</span>
      <span class="scard-cond" title="Estado de conservación">${g.estado}/10</span>
    </div>
    <div class="card-body scard-body">
      <div class="scard-title-row">
        <div class="card-title">${esc(title)}</div>
        ${subTitle ? `<span class="scard-sub">${esc(subTitle)}</span>` : ""}
      </div>
      <div class="price-row">
        ${val
          ? `<span class="price">${clp(val)}</span><span class="scard-val-tag">${g.valor_ejemplar ? "valor Hub" : "valor tuyo"}</span>`
          : `<span class="pending">Sin tasar todavía</span>`}
        ${g.venta && g.precio_venta ? `<span class="reach in">Pub. ${clp(g.precio_venta)}${tp ? ` (${tp.diff > 0 ? "+" : ""}${tp.diff}%)` : ""}</span>` : ""}
      </div>
      ${specsLine ? `<div class="scard-specs">${esc(specsLine)}</div>` : ""}
      ${g.notas ? `<div class="scard-notes">${esc(g.notas)}</div>` : `<div class="scard-notes muted">Sin notas todavía. Haz clic para agregar detalles, upgrades o historia.</div>`}
      <div class="card-foot scard-foot">
        <span class="scard-roles">${roles.length ? roles.map((r) => `★ ${esc(r.nombre)}`).join(" · ") : "Abrir ficha completa →"}</span>
        <button type="button" class="btn sm ghost" data-sact="sell" title="Ya la vendí">$ Vendida</button>
        ${isGear(g) ? "" : `<button type="button" class="btn sm ghost" data-sact="value" ${state.jobRunning ? "disabled" : ""} title="Tasar con datos del mercado">${g.valor_ejemplar ? "↻ Tasar" : "✦ Tasar"}</button>`}
      </div>
    </div>
  </article>`;
}

function openSetupModal(gid, { edit = false, picker = false } = {}) {
  const g = state.setup.find((x) => x.id === gid);
  if (!g) return;
  state.setupModalId = gid;
  state.setupModalEdit = edit; // true = editar la ficha, "sell" = marcarla como vendida
  state.setupPhotoIdx = 0;
  state.setupPickerOpen = !!picker;
  state.setupPickerQuery = `${g.marca} ${g.modelo}${g.acabado ? ` ${g.acabado}` : ""}`;
  state.setupPickerRows = [];
  state.setupPickerLoading = false;
  renderSetupModal();
  $("#setup-modal").classList.remove("hidden");
  document.body.style.overflow = "hidden";
  if (picker) loadSetupPhotoCandidates(gid, state.setupPickerQuery);
}

function closeSetupModal() {
  $("#setup-modal")?.classList.add("hidden");
  if ($("#modal")?.classList.contains("hidden")) document.body.style.overflow = "";
  state.setupModalId = null;
  state.setupModalEdit = false;
  state.setupPickerOpen = false;
}

function setSetupPhotoIdx(i) {
  const g = state.setup.find((x) => x.id === state.setupModalId);
  const gal = g ? setupGallery(g) : [];
  if (!gal.length) return;
  state.setupPhotoIdx = (i + gal.length) % gal.length;
  const active = gal[state.setupPhotoIdx];
  const root = $("#setup-modal-card");
  paintGallery(root, setupFramed(active.src, false), state.setupPhotoIdx, gal.length);
  const tag = $(".photo-tag", root);
  if (tag) tag.textContent = active.tag + " · " + active.title;
  $('[data-smact="make-cover"]', root)?.classList.toggle("hidden", state.setupPhotoIdx === 0);
}

async function loadSetupPhotoCandidates(gid, q = "") {
  state.setupPickerOpen = true;
  state.setupPickerLoading = true;
  if (q) state.setupPickerQuery = q;
  renderSetupModal();
  try {
    const res = await api(`/api/setup/${encodeURIComponent(gid)}/photo-candidates?q=${encodeURIComponent(q || "")}`);
    if (state.setupModalId !== gid) return;
    state.setupPickerQuery = res.query || q;
    state.setupPickerRows = res.candidates || [];
  } catch (err) {
    toast(err.message || "No pude buscar fotos", true);
    state.setupPickerRows = [];
  } finally {
    if (state.setupModalId === gid) {
      state.setupPickerLoading = false;
      renderSetupModal();
    }
  }
}

function renderSetupModal() {
  const g = state.setup.find((x) => x.id === state.setupModalId);
  if (!g) return;
  const gal = setupGallery(g);
  if (state.setupPhotoIdx >= gal.length) state.setupPhotoIdx = 0;
  const active = gal[state.setupPhotoIdx] || null;
  const val = g.valor_efectivo || g.valor_ejemplar || g.valor_manual || 0;
  const v = g.venta_sugerida || {};
  const tp = v.tu_precio;
  const b = g.respaldo || {};
  const sureLabel = { alta: "Certeza alta", media: "Certeza media" }[g.certeza] || (g.valor_ejemplar ? "Certeza baja" : "Valor manual");
  const userSpecs = setupSpecsList(g);
  const hubSpecs = (g.specs || []).filter((s) => {
    if (!s) return false;
    const low = s.toLowerCase().trim();
    if (userSpecs.some(([, uv]) => low.includes(uv.toLowerCase()) || uv.toLowerCase().includes(low))) return false;
    if (g.cuerdas && /^\d+\s*cuerdas$/i.test(low)) return false;
    if (g.pastillas && (/^(?:hh|hsh|hss|sss|hs|ss|h)\b|pastillas|humbucker|single|dimarzio|emg|fishman|seymour|duncan|pasivas|activas|cer[aá]micas/i.test(low))) return false;
    if (g.puente && (/floyd|\bedge\b|tr[eé]molo|tremolo|puente|tune-o-matic|hardtail|fixed|evertune|gotoh|kahler|wilkinson/i.test(low))) return false;
    if (g.origen && low === String(g.origen).toLowerCase().trim()) return false;
    return true;
  });
  const permLabel = g.permuta === "si" || g.permuta === true ? "⇄ La entregas en permuta" : g.permuta === "muy_buena" ? "Solo por una oferta muy buena" : "No la permutas";

  const pickerHTML = state.setupPickerOpen ? `
    <div class="setup-picker">
      <form id="setup-picker-form" class="setup-picker-bar">
        <input id="setup-picker-q" type="search" value="${esc(state.setupPickerQuery)}" placeholder="Ej: Ibanez GRG220DX, Gibson Les Paul Studio 1994…">
        <button class="btn sm primary" type="submit" ${state.setupPickerLoading ? "disabled" : ""}>Buscar</button>
        <button class="btn sm ghost" type="button" data-smact="picker-close">Cerrar</button>
      </form>
      ${state.setupPickerLoading
        ? `<p class="muted" style="margin:10px 0;font-size:12.5px"><span class="spinner"></span> Buscando fotos exactas en Web/Wiki, Reverb y tus avisos…</p>`
        : state.setupPickerRows.length
          ? `<div class="setup-picker-grid">${state.setupPickerRows.map((c, idx) => {
              const thumbSrc = c.preview_token ? `/api/setup/photo-preview/${encodeURIComponent(c.preview_token)}` : img(c.url);
              return `<button type="button" class="spick-item" data-spick="${idx}" title="${esc(c.title)}">
                <div class="spick-img-wrap"><img src="${esc(thumbSrc)}" alt="" loading="lazy" onerror="this.closest('.spick-item').remove()"></div>
                <div class="spick-meta"><span class="spick-src">${esc(c.source)}</span><span class="spick-title">${esc(c.title)}</span></div>
              </button>`;
            }).join("")}</div>`
          : `<p class="muted" style="margin:8px 0 0;font-size:12.5px">Sin coincidencias exactas para «${esc(state.setupPickerQuery)}». Pulsa <b>✦ Buscar foto con IA</b>, prueba acortando el modelo, o copia una imagen de Google y pégala con <b>Ctrl+V</b>.</p>`}
    </div>` : "";

  const viewBodyHTML = `
    <div class="setup-val-box">
      <div class="setup-val-head">
        <div>
          <span class="eyebrow" style="margin:0">VALORACIÓN DE MERCADO</span>
          <div class="price-row" style="margin-top:4px">
            <span class="price">${val ? clp(val) : "Sin tasar"}</span>
            ${val ? `<span class="reach ${g.valor_ejemplar ? "in" : "mid"}">${esc(sureLabel)}</span>` : ""}
            ${g.valor_permuta ? `<span class="reach mid">En permuta: ${clp(g.valor_permuta)}</span>` : ""}
          </div>
        </div>
        ${isGear(g) ? "" : `<button type="button" class="btn sm primary" data-smact="value" ${state.jobRunning ? "disabled" : ""}>${g.valor_ejemplar ? "↻ Re-tasar" : "✦ Tasar ahora"}</button>`}
      </div>
      ${val ? `
        <p class="muted" style="margin:6px 0 0;font-size:12.5px">
          ${g.valor_ejemplar
            ? `Estado ${g.estado}/10${b.usd?.length ? ` · afuera US$${[...new Set(b.usd)].join("–")}` : ""}${g.avisos_chile ? ` · ${g.avisos_chile} publicadas en Chile` : ""}${g.tasada_at ? ` · tasada ${timeAgo(g.tasada_at)}` : ""}`
            : isGear(g) ? "Es el valor que se usa en las permutas. Lo cambias en «Editar ficha»." : `Usando tu valor manual estimado (estado ${g.estado}/10).`}
        </p>`
      : `<p class="muted" style="margin:8px 0 0;font-size:13px">${isGear(g) ? "Ponle un valor en «Editar ficha» para usarlo en las permutas: los tasadores solo saben de guitarras." : g.tasada_at ? "No se encontraron suficientes avisos comparables para calcular un precio automático. Puedes reintentar o ingresar tu valor estimado manual en «Editar ficha»." : "Pulsa «Tasar ahora» para investigar especificaciones y precio exacto del modelo; mientras tanto el Economista usa la referencia real de su segmento en Chile."}</p>`}
      ${!isGear(g) && (val || (Array.isArray(v.estrategias) && v.estrategias.length)) ? `
        <div class="strat-panel">
          <div class="strat-head">
            <span class="eyebrow" style="margin:0">💼 ESTRATEGIA DE PUBLICACIÓN · ECONOMISTA${v.estimada_segmento ? " (PRELIMINAR POR SEGMENTO)" : ""}</span>
            ${v.perfil_comercial ? `<span class="strat-meta">${esc(v.perfil_comercial.segmento)} · se vende <b>${esc(SELLS[v.perfil_comercial.liquidez] || v.perfil_comercial.liquidez)}</b> · se regatea cerca de <b>${v.perfil_comercial.spread_pct}%</b></span>` : ""}
          </div>
          ${v.diagnostico_aviso ? `<div class="strat-diag tone-${esc(v.diagnostico_aviso.tono || "mid")}">
            <b>Tu aviso actual (${clp(g.precio_venta)} · ${v.diagnostico_aviso.diff > 0 ? "+" : ""}${v.diagnostico_aviso.diff}%):</b> ${esc(v.diagnostico_aviso.nota)}
          </div>` : tp ? `<div class="strat-diag tone-${Math.abs(tp.diff) <= 12 ? "pos" : "neg"}">
            <b>Tu aviso actual (${clp(g.precio_venta)} · ${tp.diff > 0 ? "+" : ""}${tp.diff}%):</b> ${esc(tp.nota)}
          </div>` : ""}
          ${Array.isArray(v.estrategias) && v.estrategias.length ? `
          <div class="strat-grid">
            ${v.estrategias.map((st) => {
              const isMatch = v.diagnostico_aviso?.estrategia === st.id;
              const isApplied = st.modo === "permuta"
                ? (g.valor_permuta && Math.abs(g.valor_permuta - st.publicar) < 5000)
                : (g.venta && g.precio_venta && Math.abs(g.precio_venta - st.publicar) < 5000);
              const cierreTxt = st.cierre_min && st.cierre_max && st.cierre_min !== st.cierre_max
                ? `${clp(st.cierre_min)}–${clp(st.cierre_max)}`
                : clp(st.cierre_max || st.publicar);
              return `<div class="strat-card ${isMatch || isApplied ? "is-active" : ""}">
                <div class="strat-top">
                  <span class="strat-name">${esc(st.icono || "")} ${esc(st.nombre)}</span>
                  <span class="strat-time">${esc(st.tiempo || "")}</span>
                </div>
                <div class="strat-price">${clp(st.publicar)}</div>
                <div class="strat-close">${st.modo === "permuta" ? "Base efectivo" : "Cierre estimado"}: <b>${esc(cierreTxt)}</b>${st.tope_tienda ? ` · <span class="basis-cap">tope tienda</span>` : ""}</div>
                <p class="strat-tip">${esc(st.tactica || "")}</p>
                <button type="button" class="btn sm ${isApplied ? "primary" : "ghost"}" data-smact="apply-strategy" data-price="${st.publicar}" data-mode="${esc(st.modo || "venta")}" data-sname="${esc(st.nombre)}">${isApplied ? "✓ Precio aplicado" : st.modo === "permuta" ? "Fijar valor permuta" : "Publicar a este precio"}</button>
              </div>`;
            }).join("")}
          </div>` : `
          <div class="tnums snums" style="margin-top:10px">
            <div><small>Publícala en</small><b>${clp(v.publicar)}</b></div>
            <div><small>Valor justo</small><b>${clp(v.justo)}</b></div>
            <div><small>Venta rápida</small><b>${clp(v.rapida)}</b></div>
          </div>`}
        </div>` : ""}
    </div>

    ${(userSpecs.length || hubSpecs.length) ? `
    <div class="block">
      <h4>Ficha técnica</h4>
      <div class="ident">
        ${userSpecs.map(([k, v]) => `<span><b>${esc(k)}</b>${esc(v)}</span>`).join("")}
        ${hubSpecs.map((s) => `<span>${esc(s)}</span>`).join("")}
      </div>
    </div>` : ""}

    ${isGear(g) ? "" : `<div class="block">
      <h4>Roles que cubre en tu setup</h4>
      <div class="setup-role-toggles">
        ${state.roles.length
          ? state.roles.map((r) => {
              const has = (r.guitarras || []).includes(g.id);
              return `<button type="button" class="btn sm ${has ? "primary" : "ghost"}" data-smact="toggle-role" data-rid="${esc(r.id)}">${has ? "✓ " : "＋ "}${esc(r.nombre)}</button>`;
            }).join("")
          : `<span class="muted" style="font-size:13px">Aún no has creado roles abajo en Mi setup.</span>`}
      </div>
    </div>`}

    <div class="block">
      <h4>Mis notas y detalles</h4>
      ${g.notas
        ? `<div class="desc">${esc(g.notas)}</div>`
        : `<p class="muted" style="margin:0;font-size:13px">Sin notas todavía. Pulsa «Editar ficha» para registrar año, upgrades, historia, detalles estéticos o condiciones de venta/permuta.</p>`}
    </div>`;

  const editBodyHTML = `
    <form id="setup-edit-form" class="form setup-edit-form">
      <div class="setup-form-grid">
        <label>Marca *<input name="marca" required maxlength="60" value="${esc(g.marca)}"></label>
        <label>Modelo *<input name="modelo" required maxlength="80" value="${esc(g.modelo)}"></label>
        <label>Qué es
          <select name="tipo"><option value="guitarra">Guitarra</option><option value="equipo" ${isGear(g) ? "selected" : ""}>Otro equipo (pedalera, amplificador…)</option></select>
        </label>
        <label>Año<input name="anio" maxlength="12" placeholder="ej. 2015" value="${esc(g.anio || "")}"></label>
        <label>Acabado / color<input name="acabado" maxlength="60" placeholder="ej. Black Onyx, Ebony" value="${esc(g.acabado || "")}"></label>
        <label>Origen<input name="origen" maxlength="40" placeholder="ej. Japón, USA, China" value="${esc(g.origen || "")}"></label>
        <label ${isGear(g) ? "hidden" : ""}>Cuerdas<input name="cuerdas" type="number" min="4" max="12" placeholder="6, 7, 8…" value="${g.cuerdas || ""}"></label>
        <label ${isGear(g) ? "hidden" : ""}>Puente<input name="puente" maxlength="80" placeholder="ej. Edge Zero, Tune-o-matic" value="${esc(g.puente || "")}"></label>
        <label ${isGear(g) ? "hidden" : ""}>Pastillas / upgrades<input name="pastillas" maxlength="120" placeholder="ej. DiMarzio Air Norton / Tone Zone" value="${esc(g.pastillas || "")}"></label>
        <label>Estuche / extras<input name="estuche" maxlength="80" placeholder="ej. Hardcase original J.Custom" value="${esc(g.estuche || "")}"></label>
        <label>Nº de serie<input name="serial" maxlength="60" placeholder="ej. F15xxxxx" value="${esc(g.serial || "")}"></label>
        <label>Estado (1–10)<input name="estado" type="number" min="1" max="10" value="${g.estado}"></label>
        <label>Permuta
          <select name="permuta">
            ${[["no", "No la permuto"], ["si", "Sí, la permuto"], ["muy_buena", "Solo por una oferta muy buena"]].map(([k, t]) =>
              `<option value="${k}" ${(g.permuta === true ? "si" : g.permuta || "no") === k ? "selected" : ""}>${t}</option>`).join("")}
          </select>
        </label>
        <label>Valor estimado manual (CLP, opc.)<input name="valor_manual" type="number" step="10000" min="0" placeholder="si no hay tasación" value="${g.valor_manual || ""}"></label>
        <label>Valor en permuta (CLP, opc.)<input name="valor_permuta" type="number" step="10000" min="0" placeholder="ej. 1600000" value="${g.valor_permuta || ""}"></label>
      </div>
      <div class="setup-sale-row">
        <label class="chk"><input type="checkbox" name="venta" id="se-venta" ${g.venta ? "checked" : ""}> Publicada a la venta</label>
        <label id="se-precio-wrap" ${g.venta ? "" : "hidden"}>Precio publicado (CLP)<input name="precio_venta" type="number" step="10000" min="0" placeholder="ej. 1450000" value="${g.precio_venta || ""}"></label>
      </div>
      <label>Notas completas (los agentes de IA las leen para evaluar permutas y ofertas)
        <textarea name="notas" rows="5" maxlength="1500" placeholder="Historia, upgrades, detalles, qué permutas aceptarías…">${esc(g.notas || "")}</textarea>
      </label>
      <div class="actions" style="justify-content:space-between;margin-top:4px">
        <div class="actions">
          <button class="btn primary" type="submit">Guardar cambios</button>
          <button class="btn ghost" type="button" data-smact="cancel-edit">Cancelar</button>
        </div>
        <button class="btn ghost danger" type="button" data-smact="delete">🗑 Eliminar de mi setup</button>
      </div>
    </form>`;

  $("#setup-modal-card").innerHTML = `
    <button class="icon-btn modal-close" data-sclose title="Cerrar (Esc)">✕</button>
    <div class="gallery setup-gallery">
      <div class="gallery-main${active ? " zoomable" : ""}"${active ? ' data-szoom title="Clic para ampliar la foto"' : ""}>
        ${active ? setupFramed(active.src, false) : `<div class="noimg" style="font-size:80px;opacity:.22">${isGear(g) ? "🎛" : "🎸"}</div>`}
        ${active ? `<button type="button" class="gal-zoom-btn" data-szoom title="Ampliar la foto">⤢ Ampliar</button>` : ""}
        ${gal.length > 1 ? `<button type="button" class="gal-nav prev" data-sgal="-1">‹</button><button type="button" class="gal-nav next" data-sgal="1">›</button>
          <span class="gal-count">${state.setupPhotoIdx + 1} / ${gal.length}</span>` : ""}
        ${active ? `<span class="photo-tag">${esc(active.tag)} · ${esc(active.title)}</span>` : ""}
      </div>
      ${gal.length > 1 ? `<div class="thumbs">${gal.map((p, i) => `<img src="${esc(p.src)}" data-sidx="${i}" class="${i === state.setupPhotoIdx ? "on" : ""}" loading="lazy">`).join("")}</div>` : ""}
      <div class="setup-photo-tools">
        <button type="button" class="btn sm primary" data-smact="ai-photo" ${state.jobRunning ? "disabled" : ""} title="El agente con visión busca en Web/Wiki, Reverb y tus avisos y elige la foto completa exacta de este modelo">✦ Buscar foto con IA</button>
        <label class="btn sm" title="También puedes pegar cualquier imagen con Ctrl+V">📷 Subir fotos<input id="setup-modal-upload" type="file" accept="image/*" multiple hidden></label>
        <button type="button" class="btn sm ${state.setupPickerOpen ? "primary" : "ghost"}" data-smact="picker-toggle">🔍 Elegir manual</button>
        ${active ? `<button type="button" class="btn sm ghost ${state.setupPhotoIdx === 0 ? "hidden" : ""}" data-smact="make-cover">★ Usar de portada</button>` : ""}
        ${active ? `<button type="button" class="btn sm ghost danger" data-smact="del-photo" title="Quitar esta foto">Quitar foto</button>` : ""}
      </div>
      ${pickerHTML}
    </div>
    <div class="detail">
      <div>
        <div class="meta-line" style="margin-bottom:8px">
          <span class="badge" style="background:var(--surface-2)">Estado ${g.estado}/10</span>
          ${g.anio ? `<span>${esc(g.anio)}</span>` : ""}
          ${g.origen ? `<span>📍 ${esc(g.origen)}</span>` : ""}
          <span>${esc(permLabel)}</span>
          ${g.venta && g.precio_venta ? `<span class="reach in">$ Publicada en ${clp(g.precio_venta)}</span>` : ""}
        </div>
        <h1>${esc(g.marca)} ${esc(g.modelo)}</h1>
        ${g.nombre && g.nombre.toLowerCase() !== `${g.marca} ${g.modelo}`.toLowerCase() ? `<p class="orig-title">Ficha detectada: ${esc(g.nombre)}</p>` : ""}
      </div>
      <div class="actions">
        <button type="button" class="btn ${state.setupModalEdit ? "ghost" : "primary"}" data-smact="toggle-edit">${state.setupModalEdit ? "← Ver ficha" : "✎ Editar ficha"}</button>
        <button type="button" class="btn" data-smact="ai-photo" ${state.jobRunning ? "disabled" : ""}>✦ Foto con IA</button>
        <button type="button" class="btn ghost" data-smact="picker-toggle">🔍 Elegir manual</button>
        ${!state.setupModalEdit ? `<button type="button" class="btn" data-smact="sell">$ Vendida</button><button type="button" class="btn ghost danger" data-smact="delete">Eliminar</button>` : ""}
      </div>
      ${state.setupModalEdit === "sell" ? sellForm(g) : state.setupModalEdit ? editBodyHTML : viewBodyHTML}
    </div>`;
}

async function uploadSetupFiles(gid, files) {
  const imgs = [...files].filter((f) => f.type.startsWith("image/")).slice(0, 6);
  if (!imgs.length) return;
  let lastData = null;
  for (let i = 0; i < imgs.length; i++) {
    try {
      const b64 = await shrink(imgs[i]);
      lastData = await api(`/api/setup/${encodeURIComponent(gid)}/foto`, { method: "POST", body: { image: b64, make_cover: i === 0 } });
    } catch (err) {
      toast(err.message, true);
    }
  }
  if (lastData) {
    state.setupPhotoIdx = 0;
    await loadSetup(lastData);
    renderSetupModal();
    toast(imgs.length === 1 ? "Foto guardada ✓" : `${imgs.length} fotos guardadas ✓`);
  }
}

async function saveSetup(list) {
  try {
    const res = await api("/api/setup", { method: "PUT", body: { guitars: list } });
    loadSetup(res);
    api("/api/settings").then((s) => { state.money = s; });
    return res;
  } catch (e) {
    toast(e.message, true);
    loadSetup();
    return null;
  }
}

function bindSetup() {
  const grid = $("#setup-grid");
  grid.addEventListener("click", (e) => {
    const card = e.target.closest("[data-gid]");
    if (!card) return;
    const gid = card.dataset.gid;
    const act = e.target.closest("[data-sact]")?.dataset.sact;
    if (act === "edit") return openSetupModal(gid, { edit: true });
    if (act === "sell") return openSetupModal(gid, { edit: "sell" });
    if (act === "picker") return openSetupModal(gid, { picker: true });
    if (act === "value") return startJob("/api/setup/tasar", { ids: [gid] });
    openSetupModal(gid);
  });

  const sm = $("#setup-modal");
  sm.addEventListener("click", async (e) => {
    if (e.target.closest("[data-sclose]")) return closeSetupModal();
    const gNav = e.target.closest("[data-sgal]");
    if (gNav) return setSetupPhotoIdx(state.setupPhotoIdx + Number(gNav.dataset.sgal));
    const tIdx = e.target.closest("[data-sidx]");
    if (tIdx) return setSetupPhotoIdx(Number(tIdx.dataset.sidx));
    if (e.target.closest("[data-szoom]") && state.setupModalId) {
      const gCur = state.setup.find((x) => x.id === state.setupModalId);
      const gal = gCur ? setupGallery(gCur) : [];
      if (gal.length) {
        return openLightbox(
          gal.map((p) => ({ src: p.src, orig: p.src, caption: `${gCur.marca} ${gCur.modelo} · ${p.tag}` })),
          state.setupPhotoIdx,
          (i) => setSetupPhotoIdx(i)
        );
      }
    }

    const pick = e.target.closest("[data-spick]");
    if (pick && state.setupModalId) {
      const cand = state.setupPickerRows[Number(pick.dataset.spick)];
      if (!cand) return;
      try {
        const res = await api(`/api/setup/${encodeURIComponent(state.setupModalId)}/foto-cover`, {
          method: "PUT",
          body: {
            url: cand.preview_token ? null : cand.url,
            preview_token: cand.preview_token || null,
            source: cand.source,
            title: cand.title,
            mine: !!cand.mine,
          },
        });
        state.setupPhotoIdx = 0;
        state.setupPickerOpen = false;
        await loadSetup(res);
        renderSetupModal();
        toast("Foto guardada ✓");
      } catch (err) { toast(err.message, true); }
      return;
    }

    const btn = e.target.closest("[data-smact]");
    const act = btn?.dataset.smact;
    const gid = state.setupModalId;
    if (!act || !gid) return;
    const g = state.setup.find((x) => x.id === gid);
    if (!g) return;

    if (act === "toggle-edit") {
      state.setupModalEdit = !state.setupModalEdit;
      renderSetupModal();
      return;
    }
    if (act === "sell") {
      state.setupModalEdit = "sell";
      renderSetupModal();
      $("#setup-sell-form").monto.focus();
      return;
    }
    if (act === "cancel-edit") {
      state.setupModalEdit = false;
      renderSetupModal();
      return;
    }
    if (act === "picker-toggle") {
      if (state.setupPickerOpen) {
        state.setupPickerOpen = false;
        renderSetupModal();
      } else {
        loadSetupPhotoCandidates(gid, state.setupPickerQuery || `${g.marca} ${g.modelo}`);
      }
      return;
    }
    if (act === "picker-close") {
      state.setupPickerOpen = false;
      renderSetupModal();
      return;
    }
    if (act === "apply-strategy") {
      const price = Number(btn.dataset.price || 0);
      const mode = btn.dataset.mode || "venta";
      const sname = btn.dataset.sname || "estrategia";
      if (!price) return;
      try {
        const body = mode === "permuta" ? { valor_permuta: price } : { venta: true, precio_venta: price };
        const res = await api(`/api/setup/${encodeURIComponent(gid)}`, { method: "PATCH", body });
        await loadSetup(res);
        renderSetupModal();
        toast(mode === "permuta" ? `Valor en permuta fijado en ${clp(price)} ✓` : `Publicación fijada en ${clp(price)} (${sname}) ✓`);
      } catch (err) { toast(err.message, true); }
      return;
    }
    if (act === "value") {
      startJob("/api/setup/tasar", { ids: [gid] });
      return;
    }
    if (act === "ai-photo") {
      startJob("/api/setup/fotos", { ids: [gid] });
      toast("El agente de fotos está buscando y revisando opciones con visión…");
      return;
    }
    if (act === "make-cover") {
      const gal = setupGallery(g);
      const cur = gal[state.setupPhotoIdx];
      if (!cur) return;
      try {
        const body = cur.kind === "own"
          ? { own_name: cur.name }
          : { url: cur.url, source: cur.tag, title: cur.title };
        const res = await api(`/api/setup/${encodeURIComponent(gid)}/foto-cover`, { method: "PUT", body });
        state.setupPhotoIdx = 0;
        await loadSetup(res);
        renderSetupModal();
        toast("Portada actualizada ✓");
      } catch (err) { toast(err.message, true); }
      return;
    }
    if (act === "del-photo") {
      const gal = setupGallery(g);
      const cur = gal[state.setupPhotoIdx];
      if (!cur || !confirm("¿Quitar esta foto?")) return;
      try {
        const res = await api(`/api/setup/${encodeURIComponent(gid)}/foto/${encodeURIComponent(cur.name)}`, { method: "DELETE" });
        state.setupPhotoIdx = 0;
        await loadSetup(res);
        renderSetupModal();
        toast("Foto quitada.");
      } catch (err) { toast(err.message, true); }
      return;
    }
    if (act === "toggle-role") {
      const rid = btn.dataset.rid;
      const list = roleList();
      const role = list.find((x) => x.id === rid);
      if (!role) return;
      if (role.guitarras.includes(gid)) role.guitarras = role.guitarras.filter((x) => x !== gid);
      else role.guitarras.push(gid);
      await saveRoles(list);
      renderSetupModal();
      return;
    }
    if (act === "delete") {
      if (!confirm(`¿Eliminar ${g.marca} ${g.modelo} de tu setup?`)) return;
      try {
        const res = await api(`/api/setup/${encodeURIComponent(gid)}`, { method: "DELETE" });
        closeSetupModal();
        await loadSetup(res);
        api("/api/settings").then((s) => { state.money = s; });
        toast("Eliminada de tu setup.");
      } catch (err) { toast(err.message, true); }
    }
  });

  sm.addEventListener("change", (e) => {
    if (e.target.id === "setup-modal-upload" && e.target.files?.length && state.setupModalId) {
      uploadSetupFiles(state.setupModalId, e.target.files);
      e.target.value = "";
      return;
    }
    if (e.target.id === "sell-parte") $("#sell-got").hidden = $("#sell-got").disabled = !e.target.checked;
    if (e.target.id === "se-venta") {
      const wrap = $("#se-precio-wrap");
      if (wrap) wrap.hidden = !e.target.checked;
    }
  });

  sm.addEventListener("submit", async (e) => {
    if (e.target.id === "setup-picker-form" && state.setupModalId) {
      e.preventDefault();
      loadSetupPhotoCandidates(state.setupModalId, ($("#setup-picker-q")?.value || "").trim());
      return;
    }
    if (e.target.id === "setup-sell-form" && state.setupModalId) {
      e.preventDefault();
      const f = e.target, send = f.querySelector("[type=submit]");
      send.disabled = true;
      try {
        const res = await api(`/api/setup/${encodeURIComponent(state.setupModalId)}/vender`, { method: "POST", body: {
          monto: moneyNum(f.monto.value),
          sumar: f.sumar.checked,
          recibido: f.parte.checked ? { tipo: f.tipo.value, marca: f.marca.value.trim(), modelo: f.modelo.value.trim(),
            valor_manual: moneyNum(f.valor.value), estado: Number(f.estado.value) || 8, permuta: f.permuta.value } : null,
        } });
        closeSetupModal();
        await loadSetup(res);
        toast(`Vendida ✓ Tu presupuesto: ${clp(res.presupuesto)}`);
        refreshMoney().catch(() => {});
      } catch (err) { toast(err.message, true); send.disabled = false; }
      return;
    }
    if (e.target.id === "setup-edit-form" && state.setupModalId) {
      e.preventDefault();
      const f = e.target;
      const patch = {
        tipo: f.tipo.value,
        marca: f.marca.value.trim(),
        modelo: f.modelo.value.trim(),
        anio: f.anio.value.trim(),
        acabado: f.acabado.value.trim(),
        origen: f.origen.value.trim(),
        cuerdas: f.cuerdas.value ? Number(f.cuerdas.value) : null,
        puente: f.puente.value.trim(),
        pastillas: f.pastillas.value.trim(),
        estuche: f.estuche.value.trim(),
        serial: f.serial.value.trim(),
        estado: Number(f.estado.value) || 8,
        permuta: f.permuta.value,
        valor_manual: Number(f.valor_manual.value) || 0,
        valor_permuta: Number(f.valor_permuta.value) || 0,
        venta: !!f.venta.checked,
        precio_venta: f.venta.checked ? (Number(f.precio_venta.value) || 0) : 0,
        notas: f.notas.value.trim(),
      };
      try {
        const res = await api(`/api/setup/${encodeURIComponent(state.setupModalId)}`, { method: "PATCH", body: patch });
        state.setupModalEdit = false;
        await loadSetup(res);
        api("/api/settings").then((s) => { state.money = s; });
        renderSetupModal();
        toast("Ficha guardada ✓");
      } catch (err) { toast(err.message, true); }
    }
  });

  // Pegar fotos directamente con Ctrl+V cuando la ficha de una guitarra de Mi setup está abierta.
  document.addEventListener("paste", (e) => {
    if (!state.setupModalId || $("#setup-modal")?.classList.contains("hidden")) return;
    const files = [...(e.clipboardData?.files || [])].filter((f) => f.type.startsWith("image/"));
    if (files.length) {
      e.preventDefault();
      uploadSetupFiles(state.setupModalId, files);
    }
  });

  document.addEventListener("input", (e) => {
    if (e.target.matches?.("[data-money]")) e.target.value = moneyText(e.target.value);
  });
  const budget = $("#budget-form");
  budget.addEventListener("input", () => { budget.dataset.dirty = "1"; });
  budget.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      state.money = await api("/api/settings", { method: "PUT", body: { budget_max_clp: moneyNum(budget.monto.value) } });
      delete budget.dataset.dirty;
      cacheSet("settings", state.money);
      await loadSetup(await api("/api/setup"));
      toast("Presupuesto guardado ✓");
    } catch (err) { toast(err.message, true); }
  });
  $("#setup-sales").addEventListener("click", async (e) => {
    const sid = e.target.closest("[data-undo-sale]")?.dataset.undoSale;
    if (!sid || !confirm("¿Deshacer esta venta? La guitarra vuelve a tu setup, sale lo que recibiste por ella y se descuenta la plata que se sumó.")) return;
    try {
      await loadSetup(await api(`/api/setup/ventas/${encodeURIComponent(sid)}/deshacer`, { method: "POST" }));
      toast("Venta deshecha.");
      refreshMoney().catch(() => {});
    } catch (err) { toast(err.message, true); }
  });

  $("#setup-value-all").addEventListener("click", () => startJob("/api/setup/tasar", {}));
  $("#setup-photos-all").addEventListener("click", () => startJob("/api/setup/fotos", {}));
  const roles = $("#setup-roles");
  roles.addEventListener("click", (e) => {
    const open = e.target.closest("[data-open]");
    if (open) return openListing(open.dataset.open);
    const b = e.target.closest("button[data-ract]"), rid = e.target.closest("[data-rid]")?.dataset.rid;
    if (b && rid) {
      const list = roleList(), i = list.findIndex((r) => r.id === rid), act = b.dataset.ract;
      if (act === "up" || act === "down") { const j = act === "up" ? i - 1 : i + 1; [list[i], list[j]] = [list[j], list[i]]; return saveRoles(list); }
      if (act === "edit") { state.roleEdit = rid; return loadSetup(); }
      if (act === "cancel") { state.roleEdit = null; return loadSetup(); }
      if (act === "del" && confirm(`¿Borrar el rol «${list[i].nombre}»? Tus guitarras no se borran.`)) return saveRoles(list.filter((r) => r.id !== rid));
      if (act === "unassign") { list[i].guitarras = list[i].guitarras.filter((g) => g !== b.dataset.gid); return saveRoles(list); }
      if (act === "reco") return startJob("/api/setup/recomendar", { ids: [rid] });
      return;
    }
    const gchip = e.target.closest("[data-open-setup]");
    if (gchip) openSetupModal(gchip.dataset.openSetup);
  });
  roles.addEventListener("change", (e) => {
    const s = e.target.closest("select[data-ract=assign]"), rid = e.target.closest("[data-rid]")?.dataset.rid;
    if (!s?.value || !rid) return;
    const list = roleList(); list.find((r) => r.id === rid).guitarras.push(s.value); saveRoles(list);
  });
  roles.addEventListener("submit", (e) => {
    const f = e.target.closest("[data-rform]"), rid = e.target.closest("[data-rid]")?.dataset.rid;
    if (!f) return;
    e.preventDefault();
    const list = roleList(), r = list.find((x) => x.id === rid);
    r.nombre = f.nombre.value.trim(); r.descripcion = f.descripcion.value.trim();
    saveRoles(list);
  });
  $("#roles-reco-all").addEventListener("click", () => startJob("/api/setup/recomendar", {}));
  $("#role-add").addEventListener("submit", (e) => {
    e.preventDefault();
    const f = e.target;
    saveRoles([...roleList(), { nombre: f.nombre.value.trim(), descripcion: f.descripcion.value.trim(), guitarras: [] }]);
    f.reset();
  });
  $("#setup-add").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    const prevIds = new Set(state.setup.map((x) => x.id));
    const res = await saveSetup([...state.setup, {
      tipo: f.tipo.value,
      marca: f.marca.value.trim(),
      modelo: f.modelo.value.trim(),
      anio: (f.anio?.value || "").trim(),
      estado: Number(f.estado.value) || 8,
      permuta: f.tipo.value === "equipo" ? "si" : "no",
      venta: false,
      precio_venta: 0,
      notas: "",
    }]);
    f.reset();
    const added = (res?.guitars || []).find((x) => !prevIds.has(x.id));
    if (added) openSetupModal(added.id, { edit: isGear(added) }); // a un equipo le falta el valor, que lo pones tú
  });
}
