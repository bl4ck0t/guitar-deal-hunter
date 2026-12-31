// Reglas del radar. Las consultas, la interfaz y el almacenamiento viven fuera de este módulo.
const realPrice = (l) => l.price >= 10000; // menos que eso es precio de relleno o abreviado (650 = 650 mil)
// Con un precio de relleno o abreviado no hay nada que juzgar: «650» no es un buen precio, falta confirmarlo.
const priceVerdict = (l) => (l.price > 0 && !realPrice(l) && ["ganga", "muy_buena", "buena", "precio_justo", "cara"].includes(l.ai?.verdict) ? "" : l.ai?.verdict || "");
const lastDrop = (l) => {
  if (!realPrice(l) || l.source === "permuta") return 0;
  const h = (l.price_history || []).filter((x) => x.price >= 10000);
  const [a, b] = h.slice(-2);
  return b && b.price < a.price ? Math.round((1 - b.price / a.price) * 100) : 0;
};
const isGuitar = (l) => (l.kind_user || (l.ai?.verdict === "no_es_guitarra" ? "otro" : l.kind)) === "guitarra";
const isNew = (l) => Date.now() - new Date(l.first_seen).getTime() < 24 * 3600 * 1000;

const plain = (l) => `${l.title} ${l.ai?.model || ""} ${l.description || ""}`.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");
const discount = (l) => (l.ai?.fair_price_clp && realPrice(l) ? 1 - l.price / l.ai.fair_price_clp : -9);
const BAD = ["sospechosa", "sin_datos", "no_es_guitarra"];

// El trato lo calcula el servidor (hub/deal.py): si acepta permuta, qué entregas tú, cuánta plata pones y cuánto pasa tu tope.
const dealOf = (l) => l?.trato || l?.ai?.trato || null;

function acceptsTrade(l) {
  const deal = dealOf(l);
  if (deal) return deal.acepta === true;
  const t = plain(l); // tiendas y avisos de afuera
  if (/\bno\s+trades?\b|\bnot\s+interested\s+in\s+trades?\b|\bcash\s+only\b/.test(t)) return false;
  return /\bopen\s+to\s+trades?\b|\baccept(?:s|ing)?\s+trades?\b|\btrades?\s+(?:welcome|considered)\b|\bwill\s+trade\b|\bfs\/ft\b|\bft\/fs\b/.test(t);
}

function matchesDeal(l, want, cash) {
  if (!want) return true;
  const deal = dealOf(l);
  const fits = deal?.ofrecida ? !deal.piden : realPrice(l) && (deal ? !deal.falta : !cash || l.price <= cash);
  return (want === "alcanza" || acceptsTrade(l)) && (want === "acepta" || fits);
}
function extendedRange(l) {
  // Lo contado manda: tu corrección, y si no, las cuerdas que contaron los agentes en las fotos y la ficha.
  const counted = (l.seen?.revisado && l.seen.cuerdas) || l.ai?.seen?.cuerdas;
  if (counted) return counted >= 7;
  // Sin conteo: el modelo en el título manda; "busco una de 7" en la descripción no convierte a una de 6 en una de 7.
  const t = `${l.title} ${l.ai?.model || ""}`.toLowerCase();
  const own = (l.description || "").toLowerCase().slice(0, 160);
  const rx = /\b([789]|siete|ocho|nueve)[\s-]?(cuerdas|strings?)\b/;
  return rx.test(t) || (rx.test(own) && !/(permut|cambi|busco|parte de pago)[^.\n]{0,60}([789]|siete|ocho)/.test(own))
    || /\brg[a-z]*\d*7\d{2,3}[a-z]*\b(?=.*\b7\b)|\b(km-?7|c-?7|te-?7|sl7|ht\s?7|e-?8|c-?8|universe|uv\d{2,3}|rgaix7u?|rg1527|rg7\d{3}|rgd7\d{3}|az24027|m80m)\b/.test(t);
}

// Precio/calidad: cuánto nivel trae frente a lo que se consigue normalmente por esa plata, sea del modelo que sea.
// «Lo normal» es la recta del nivel (0 a 10) según el precio, medida con 1.466 avisos de Chile el 30-dic-2026. Doblar el precio sube 1,25 el nivel.
const usualLevel = (price) => Math.max(1, Math.min(10, 1.8 * Math.log(price) - 18.8));
const WORTH_MIN = 1; // al menos un punto entero sobre lo normal
// ¿Se le puede creer al nivel y al precio de este aviso? Devuelve sus notas, o nada.
function reliable(l) {
  const ai = l.ai, p = { ...ai?.parts, ...ai?.level }, fair = ai?.fair_price_clp;
  if (!p.niv || !fair || !realPrice(l) || offered(l) || BAD.includes(ai.verdict) || ai.verdict === "cara") return null;
  if (/confirmar|desconocid/i.test(ai.model || "")) return null; // sin saber cuál es, su nivel es una suposición
  // Una copia o una versión dudosa hereda el nivel del modelo famoso; y a menos de la mitad de su valor, suele ser otra guitarra.
  return ai.price_basis?.otra_version || l.price < fair * 0.5 ? null : p;
}
function worth(l) {
  const p = reliable(l);
  if (!p) return null;
  const usual = usualLevel(l.price);
  return { level: p.niv, usual, edge: p.niv - usual + ((p.est ?? 8) - 8) * 0.3 - (p.riesgo || 0) * 0.15 };
}

// Upgradeables: buena base, te alcanza, y solo con otras pastillas (hub/mejoras.py leyó el aviso y sabe cuáles trae hoy) sube de liga.
// Solo las que llegan a nivel 7 o más. En el orden manda cuánto sube (GAIN) y cómo queda frente a lo que se consigue normalmente por el total (MONEY);
// el puntaje final pesa la mitad y tu primer rol tiene ventaja (FIRST).
const UP = { base: 7, queda: 7, gana: 1, cal: 7, score: 50 };
const GAIN = 3, MONEY = 6, FIRST = 10;
const levelPoints = (n) => 45 * (n / 10) ** 1.5; // los mismos puntos que da el nivel en hub/scoring.py
function upgrade(l) {
  const m = l.ai?.mejora, p = m?.trae && reliable(l);
  if (!p || m.seguro < 2 || m.base < UP.base || m.queda < UP.queda || m.queda - p.niv < UP.gana || p.cal < UP.cal || (p.est ?? 8) < 6 || dealOf(l)?.falta) return null;
  const total = l.price + m.costo, gain = levelPoints(m.queda) - levelPoints(p.niv), score = Math.min(100, l.ai_score + gain);
  return { ...m, niv: p.niv, total, score, edge: score / 2 + GAIN * gain + MONEY * (m.queda - usualLevel(total)) + (m.primero ? FIRST : 0) };
}

const TABS = {
  para_mi: ["★ Mejores para mí", "De mayor a menor puntaje. Cuenta la calidad, lo que buscas y cómo la consigues.", (l) => l.ai_score >= 60 && !BAD.includes(l.ai?.verdict)],
  calidad: ["Precio/calidad", "Te sirven (60 puntos o más) y traen más nivel de lo que se consigue normalmente por esa plata, sin pasarse de su precio justo. Primero la que más guitarra te da por peso.", (l) => l.ai_score >= 60 && (worth(l)?.edge ?? 0) >= WORTH_MIN],
  mejorables: ["Upgradeables", "Buena base, te alcanza la plata, y solo con cambiarle las pastillas llega a nivel 7 o más. Se revisa en cada aviso qué trae hoy: si ya son buenas, no aparece. Primero las que más suben por lo que pagas en total, con ventaja para lo que más buscas.", (l) => l.ai_score >= UP.score && Boolean(upgrade(l))],
  gangas: ["Bajo su valor", "Te sirven (60 puntos o más) y cuestan al menos 10% menos de lo que valen. Primero las comprobadas, de mayor a menor descuento.", (l) => l.ai_score >= 60 && discount(l) >= 0.10 - Number.EPSILON && discount(l) <= 0.50 && !BAD.includes(l.ai?.verdict)],
  descubrir: ["Por descubrir", "Modelos con indicios de calidad y posibles gangas. Falta confirmar identidad, estado o precio.", (l) => Boolean(l.scout)],
  bajaron: ["↓ Bajaron", "Avisos cuyo precio bajó respecto a la última revisión. Primero las mayores rebajas.", (l) => lastDrop(l) > 0 && l.ai?.verdict !== "sospechosa"],
  siete: ["7 y 8 cuerdas", "Guitarras de rango extendido.", (l) => extendedRange(l) && l.ai?.verdict !== "sospechosa"],
  permuta: ["Aceptan permuta", "El vendedor acepta permuta. Primero las de Marketplace, donde el cambio se hace en persona; al final las de Mercado Libre, que pueden estar en otra región.", (l) => acceptsTrade(l) && l.ai?.verdict !== "sospechosa"],
  nuevas: ["Nuevas", "Aparecieron en las últimas 24 horas.", isNew],
  revisar: ["Faltan datos", "Sin descripción o sin analizar todavía.", (l) => !l.ai || l.ai.verdict === "sin_datos"],
  todas: ["Todas", "Todo lo guardado que es guitarra eléctrica.", () => true],
};

// El número de la tarjeta es siempre el orden de la lista. Si empatan: la decisión final, la que pide menos plata y la más nueva.
const rank = (l) => l.ai?.decided_rank ?? 99;
const cash = (l) => dealOf(l)?.pone ?? (realPrice(l) ? l.price : 1e12);
const byScore = (a, b) => (b.ai_score ?? -1) - (a.ai_score ?? -1) || rank(a) - rank(b) || cash(a) - cash(b)
  || String(b.first_seen || "").localeCompare(String(a.first_seen || ""));

// Lo que te ofrecen en permuta siempre está en tu selección y en Permutas. Los demás filtros son estrictos.
const offered = (l) => l.source === "permuta";
const inTab = (k) => (l) => ((k === "para_mi" || k === "permuta") && offered(l)) || TABS[k][2](l);
// Los avisos guardan el país, pero el menú agrupa Europa y Australia/NZ (db._region_sql).
const EUROPE_CODES = new Set("DE NL FR ES IT PL SE FI AT BE DK IE PT CZ HU GR RO BG HR SK SI LT LV EE LU MT CY CH NO".split(" "));
const SHOP_REGIONS = {
  sweetwater: "US", guitarcenter: "US", digimart: "JP", ishibashi: "JP",
  andertons: "GB", thomann: "EU", musicstore: "EU",
};

function sellerRegion(l) {
  const code = String(l.attributes?.["País vendedor"] || l.attributes?.["Región"] || l.region || "").trim().toUpperCase();
  if (EUROPE_CODES.has(code)) return "EU";
  if (code === "NZ") return "AU";
  if (code === "UK") return "GB";
  if (["JP", "EU", "US", "GB", "CA", "AU"].includes(code)) return code;
  if (code) return "OTHER";
  if (SHOP_REGIONS[l.source]) return SHOP_REGIONS[l.source];
  const location = l.location || "";
  if (/EE\. UU\./i.test(location)) return "US";
  if (/Japón/i.test(location)) return "JP";
  if (/Reino Unido/i.test(location)) return "GB";
  if (/Canadá/i.test(location)) return "CA";
  if (/Australia|Nueva Zelanda/i.test(location)) return "AU";
  return "OTHER";
}

function applyClientFilters(rows, f, scope) {
  const norm = (s) => String(s || "").toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");
  const tokens = norm(f.q).split(/\s+/).filter(Boolean);
  const minP = f.min_price !== "" && f.min_price != null ? Number(f.min_price) : null;
  const maxP = f.max_price !== "" && f.max_price != null ? Number(f.max_price) : null;
  const prices = f.verdict ? f.verdict.split(",") : null; // uno o varios juicios de precio
  const out = [];
  for (const l of rows || []) {
    if (l.hidden && !f.hidden) continue;
    if (f.source) {
      if (f.source === "other_intl") {
        if (["reverb", "sweetwater", "guitarcenter", "thomann", "ebay", "facebook", "mercadolibre", "permuta"].includes(l.source)) continue;
      } else if (l.source !== f.source) continue;
    }
    if (scope === "international" && f.region && sellerRegion(l) !== f.region.toUpperCase()) continue;
    if (prices && !prices.includes(priceVerdict(l))) continue;
    if (minP != null && Number.isFinite(minP) && (l.price == null || l.price < minP)) continue;
    if (maxP != null && Number.isFinite(maxP) && (l.price == null || l.price > maxP)) continue;
    if (f.favorites && !l.favorite) continue;
    if (f.dropped && !(lastDrop(l) > 0 && l.ai?.verdict !== "sospechosa")) continue;
    if (f.stage) {
      if (f.stage === "any") { if (!l.stage) continue; }
      else if (l.stage !== f.stage) continue;
    }
    if (tokens.length) {
      const hay = norm(`${l.title || ""} ${l.description || ""} ${l.location || ""} ${l.notes || ""} ${l.brand || ""} ${l.ai?.brand || ""} ${l.ai?.model || ""} ${l.ai?.std_name || ""} ${l.ai?.display_title || ""}`);
      if (!tokens.every((t) => hay.includes(t))) continue;
    }
    out.push(l);
  }
  const sort = f.sort || "score";
  if (sort === "price_asc") {
    out.sort((a, b) => Number(realPrice(b)) - Number(realPrice(a)) || (a.price ?? 1e15) - (b.price ?? 1e15) || (b.ai_score ?? -1) - (a.ai_score ?? -1));
  } else if (sort === "price_desc") {
    out.sort((a, b) => (b.price ?? -1) - (a.price ?? -1) || (b.ai_score ?? -1) - (a.ai_score ?? -1));
  } else if (sort === "new") {
    out.sort((a, b) => String(b.first_seen || "").localeCompare(String(a.first_seen || "")));
  } else if (sort === "discount") {
    out.sort((a, b) => discount(b) - discount(a) || (b.ai_score ?? -1) - (a.ai_score ?? -1));
  } else {
    out.sort(byScore);
  }
  return out;
}

function pickBestTwin(group) {
  const rankRep = (l) => [
    l.favorite || l.stage || (l.note_thread?.length > 0) ? 0 : 1,
    l.source === "permuta" ? 0 : 1,
    l.ai?.verified ? 0 : 1,
    l.has_detail ? 0 : 1,
    realPrice(l) ? l.price : 1e12,
    -(l.ai_score ?? 0),
    -(l.photos?.length || 0),
  ];
  // Si hay una copia significativamente más barata (≥3%) y sin interacción del usuario, gana la más barata.
  const sorted = [...group].sort((a, b) => {
    const ua = Boolean(a.favorite || a.stage || a.note_thread?.length);
    const ub = Boolean(b.favorite || b.stage || b.note_thread?.length);
    if (ua !== ub) return ua ? -1 : 1;
    if (realPrice(a) && realPrice(b) && Math.abs(a.price - b.price) / Math.max(a.price, b.price) >= 0.03) {
      return a.price - b.price;
    }
    const ra = rankRep(a), rb = rankRep(b);
    for (let i = 0; i < ra.length; i++) if (ra[i] !== rb[i]) return ra[i] - rb[i];
    return 0;
  });
  return sorted[0];
}

function dedupeRows(rows) {
  const byGroup = new Map();
  for (const l of rows) {
    if (l.dup_group) {
      if (!byGroup.has(l.dup_group)) byGroup.set(l.dup_group, []);
      byGroup.get(l.dup_group).push(l);
    }
  }
  const winners = new Set();
  for (const grp of byGroup.values()) {
    winners.add(pickBestTwin(grp).id);
  }
  return rows.filter((l) => !l.dup_group || winners.has(l.id));
}

function countHiddenDuplicates(rows) {
  const seen = new Set();
  let extra = 0;
  for (const l of rows) {
    if (!l.dup_group) continue;
    if (seen.has(l.dup_group)) extra++;
    else seen.add(l.dup_group);
  }
  return extra;
}

function rowsInTab(base, tab, group) {
  const rows = base.filter(inTab(tab));
  return group ? dedupeRows(rows) : rows;
}

function tabCount(base, tab, group) {
  // Los contadores no necesitan ordenar ni elegir una portada por grupo.
  const matches = inTab(tab);
  const seen = new Set();
  let count = 0;
  for (const row of base) {
    if (!matches(row)) continue;
    if (group && row.dup_group) {
      if (seen.has(row.dup_group)) continue;
      seen.add(row.dup_group);
    }
    count++;
  }
  return count;
}

function rankedRows(base, tab, filters, group) {
  if (filters.discarded) return base; // los descartados se miran aparte
  const rows = rowsInTab(base, tab, group);
  if (filters.sort && filters.sort !== "score") return rows;
  if (tab === "descubrir" || tab === "revisar") {
    return rows.sort((a, b) => (b.scout?.priority || 0) - (a.scout?.priority || 0) || byScore(a, b));
  }
  if (tab === "gangas") {
    const backed = (l) => (["ganga", "muy_buena"].includes(l.ai?.verdict) ? 0 : 1);
    return rows.sort((a, b) => backed(a) - backed(b) || discount(b) - discount(a));
  }
  if (tab === "calidad" || tab === "mejorables") {
    const edge = new Map(rows.map((l) => [l, (tab === "calidad" ? worth : upgrade)(l).edge]));
    return rows.sort((a, b) => edge.get(b) - edge.get(a) || byScore(a, b));
  }
  if (tab === "permuta") {
    const far = (l) => Number(l.source === "mercadolibre");
    return rows.sort((a, b) => far(a) - far(b) || byScore(a, b));
  }
  if (tab === "bajaron") return rows.sort((a, b) => lastDrop(b) - lastDrop(a) || byScore(a, b));
  return rows.sort(byScore);
}

export { TABS, BAD, dealOf, matchesDeal, realPrice, priceVerdict, worth, upgrade, lastDrop, isNew, isGuitar, applyClientFilters, dedupeRows, countHiddenDuplicates, rowsInTab, tabCount, rankedRows, sellerRegion };
