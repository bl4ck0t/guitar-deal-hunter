// Reglas del radar. Las consultas, la interfaz y el almacenamiento viven fuera de este módulo.
const realPrice = (l) => l.price >= 10000; // menos que eso es precio de relleno o abreviado (650 = 650 mil)
// Con un precio de relleno o abreviado no hay nada que juzgar: «650» no es un buen precio, falta confirmarlo.
const priceVerdict = (l) => (l.price > 0 && !realPrice(l) && ["ganga", "muy_buena", "buena", "precio_justo", "conversable", "cara"].includes(l.ai?.verdict) ? "" : l.ai?.verdict || "");
const lastDrop = (l) => {
  if (!realPrice(l) || l.source === "permuta") return 0;
  const h = (l.price_history || []).filter((x) => x.price >= 10000);
  const [a, b] = h.slice(-2);
  return b && b.price < a.price ? Math.round((1 - b.price / a.price) * 100) : 0;
};
const isGuitar = (l) => (l.kind_user || (l.ai?.verdict === "no_es_guitarra" ? "otro" : l.kind)) === "guitarra";
const isHardware = (l) => (l.kind_user || l.kind) === "hardware"; // Floyds y pastillas sueltos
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
// El nombre sin lo que el vendedor busca a cambio: «permuto por una de 8 cuerdas» no la vuelve de 8.
const nameOf = (l) => `${String(l.title || "").replace(/\b(permut|cambi|busco|por una)[^]*$/i, "")} ${l.ai?.model || ""} ${l.ai?.std_name || ""}`.toLowerCase();
function extendedRange(l) {
  // Lo contado manda: tu corrección, y si no, las cuerdas que contaron los agentes en las fotos y la ficha.
  const counted = (l.seen?.revisado && l.seen.cuerdas) || l.ai?.seen?.cuerdas;
  if (counted) return counted >= 7;
  // Sin conteo: el modelo en el título manda; "busco una de 7" en la descripción no convierte a una de 6 en una de 7.
  const t = nameOf(l);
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
  if (!p || l.ai.verdict === "conversable") return null; // aquí van solo las que ya están a su precio o menos
  const usual = usualLevel(l.price);
  return { level: p.niv, usual, edge: p.niv - usual + ((p.est ?? 8) - 8) * 0.3 - (p.riesgo || 0) * 0.15 };
}

// Upgradeables: buena base, te alcanza, y solo con otras pastillas (hub/mejoras.py leyó el aviso y sabe cuáles trae hoy) sube de liga.
// Las que llegan a nivel 6 o más. Arriba las que terminan con más nivel en su última etapa; si empatan, manda cuánto sube (GAIN) y cómo queda frente a lo que se consigue normalmente por el precio del aviso (MONEY). Lo que cuestan los upgrades no cuenta aquí: se ve al entrar;
// el puntaje final pesa la mitad y tu primer rol tiene ventaja (FIRST).
const UP = { base: 6.5, queda: 6, gana: 1, cal: 5 };
const SANE = 1.5; // mejoras que cuestan más que esto, frente al precio de la guitarra, llevan una advertencia en su ficha
const GAIN = 3, MONEY = 6, FIRST = 10;
const levelPoints = (n) => 45 * (n / 10) ** 1.5; // los mismos puntos que da el nivel en hub/scoring.py
function upgrade(l) {
  const m = l.ai?.mejora, p = m?.trae && reliable(l);
  if (!p || m.seguro < 2 || m.base < UP.base || m.queda < UP.queda || m.queda - p.niv < UP.gana || p.cal < UP.cal || (p.est ?? 8) < 6 || dealOf(l)?.falta) return null;
  const total = l.price + m.costo, gain = levelPoints(m.queda) - levelPoints(p.niv);
  const at = (queda) => Math.min(100, l.ai_score + levelPoints(queda) - levelPoints(p.niv)), score = at(m.queda);
  // De a poco: solo pastillas, más trastes nuevos y todo lo que le falte. Cada etapa incluye la anterior.
  const [frets, top] = m.etapas || [];
  const steps = [["Con pastillas", m, m.que], frets && ["Con pastillas y trastes nuevos", frets, "Trastes de acero inoxidable"], top && ["Su máximo potencial", top, m.extra]]
    .filter(Boolean).map(([name, s, what]) => ({ name, what, costo: s.costo, queda: s.queda, total: l.price + s.costo, score: at(s.queda) }));
  if (top && !m.extra) steps.pop(); // si no le falta nada más, esa etapa repite la anterior
  const sane = steps.filter((s, i) => !i || s.costo > steps[i - 1].costo).map((s) => ({ ...s, caro: s.costo > l.price * SANE })); // si no cuesta más, no le hacía falta
  return { ...m, steps: sane, tope: sane.at(-1).queda, niv: p.niv, total, score, edge: score / 2 + GAIN * gain + MONEY * (m.queda - usualLevel(l.price)) + (m.primero ? FIRST : 0) };
}

// A qué rol tuyo pertenece cada guitarra. Una sola lista por guitarra: mandan las cuerdas, después la forma y al final el puente.
const EIGHT = /\b([89]|ocho|nueve)[\s-]?(cuerdas|strings?)\b|\b(e-?8|c-?8|m80m|m8m|kx508\w*|rg[a-z]*8\d*[a-z]*(?=.*\b8\b)|rga8|rg8|rg2228\w*)\b/;
const VEE = /\bflying[\s-]?v\b|\brhoads\b|\bking v\b|\brr-?\d*\w?\b|\bv-?\d{2,4}\b|\bv\d\.\d\w*|\barrow\b|\balexi\b|\brazorback v\b|\bjrv\w*/;
const EXPLORER = /\bexplorer\b|\bdestroyer\b|\bdt[t]?-?\d{2,4}\w*|\brd\b|\bex-?\d{2,4}\b|\bsnakebyte\b/;
const POINTY = /\bwarrior\b|\bkelly\b|\bwarlock\b|\bmockingbird\b|\brazorback\b|\bxiphos\b|\bbeast\b|\bstealth\b|\bm-?(ii|2)\b/;
const LOCKING = /\bfloyd\b|\bedge\b|\blo-?pro\b|\bfr\b|\bofr\b|\bkahler\b/;
const SUPERSTRAT = /\b(ibanez|jackson|esp|ltd|charvel|kramer|schecter|solar|dean|fernandes|b\.?c\.? ?rich)\b/;
function role(l) {
  if (l.ai?.verdict === "sospechosa") return "";
  const name = `${l.brand || ""} ${nameOf(l)}`.toLowerCase();
  const counted = (l.seen?.revisado && l.seen.cuerdas) || l.ai?.seen?.cuerdas;
  if (extendedRange(l)) return (counted ? counted >= 8 : EIGHT.test(name)) ? "ocho" : "siete";
  if (VEE.test(name)) return "uve";
  if (EXPLORER.test(name)) return "explorer";
  const bridge = (l.seen?.revisado && l.seen.puente) || l.ai?.seen?.puente || "";
  if (POINTY.test(name) || (SUPERSTRAT.test(name) && (LOCKING.test(plain(l)) || /^tr[eé]molo|floyd/i.test(bridge)) && bridge !== "fijo")) return "thrasher";
  return bridge !== "trémolo" && /^Para tu rol.*dropeado/i.test(l.ai?.level?.sirve || "") ? "dropeo" : "";
}

// Ninguna lista pide puntaje mínimo: se muestran todas y las flojas quedan al final (ver rankedRows).
const FIT = 60;
const TABS = {
  para_mi: ["La más idónea para mí", "De mayor a menor puntaje. Cuenta la calidad, lo que buscas y cómo la consigues.", (l) => !["sospechosa", "no_es_guitarra"].includes(l.ai?.verdict)],
  gangas: ["Las gangas", "Cuestan al menos 10% menos de lo que valen. Primero las que más te sirven, de mayor a menor descuento; las de menos puntaje quedan al final.", (l) => discount(l) >= 0.10 - Number.EPSILON && discount(l) <= 0.50 && !BAD.includes(l.ai?.verdict)],
  mejorables: ["Las upgradeables", "Buena base, te alcanza la plata, y solo con cambiarle las pastillas sube al menos un nivel. Se revisa en cada aviso qué trae hoy: si ya son buenas, no aparece. Primero las que terminan con más nivel en su máximo potencial; si empatan, las que más suben por el precio del aviso. Las de menos puntaje quedan al final. El costo de los upgrades se ve al entrar a cada una.", (l) => Boolean(upgrade(l))],
  hardware: ["Hardware", "Floyds y pastillas sueltos, primero los más nuevos. No llevan puntaje.", (l) => isHardware(l)],
  siete: ["Las de 7", "Guitarras de 7 cuerdas, de mayor a menor puntaje.", (l) => role(l) === "siete"],
  thrasher: ["Las thrasher", "6 cuerdas con Floyd o Edge, o de forma puntuda, hechas para metal.", (l) => role(l) === "thrasher"],
  uve: ["Las Flying V", "Flying V, Rhoads, King V y parecidas.", (l) => role(l) === "uve"],
  ocho: ["Las de 8", "Guitarras de 8 cuerdas o más.", (l) => role(l) === "ocho"],
  dropeo: ["Drop con puente fijo", "6 cuerdas de puente fijo que te sirven para tocar dropeado.", (l) => role(l) === "dropeo"],
  explorer: ["Explorer, RD y Destroyer", "Las de forma Explorer, RD o Destroyer.", (l) => role(l) === "explorer"],
  calidad: ["Precio/calidad", "Traen más nivel de lo que se consigue normalmente por esa plata, sin pasarse de su precio justo. Primero la que más guitarra te da por peso; las de menos puntaje quedan al final.", (l) => (worth(l)?.edge ?? 0) >= WORTH_MIN],
  permuta: ["Aceptan permuta", "El vendedor acepta permuta. Primero las de Marketplace, donde el cambio se hace en persona; al final las de Mercado Libre, que pueden estar en otra región.", (l) => acceptsTrade(l) && l.ai?.verdict !== "sospechosa"],
  bajaron: ["↓ Bajaron", "Avisos cuyo precio bajó respecto a la última revisión. Primero las mayores rebajas.", (l) => lastDrop(l) > 0 && l.ai?.verdict !== "sospechosa"],
  nuevas: ["Nuevas", "Aparecieron en las últimas 24 horas.", isNew],
  descubrir: ["Por descubrir", "Modelos con indicios de calidad y posibles gangas. Falta confirmar identidad, estado o precio.", (l) => Boolean(l.scout)],
  revisar: ["Faltan datos", "Sin descripción o sin analizar todavía.", (l) => !l.ai || l.ai.verdict === "sin_datos"],
  todas: ["Todas", "Todo lo guardado que es guitarra eléctrica.", () => true],
};
// A la vista solo lo más importante; tus roles y el resto van en el selector de al lado.
const MAIN = ["para_mi", "gangas", "mejorables", "hardware"];
const GROUPS = { "Mis roles": ["siete", "thrasher", "uve", "ocho", "dropeo", "explorer"], "Otras listas": ["calidad", "permuta", "bajaron", "nuevas", "descubrir", "revisar", "todas"] };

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

// Las que no llegan a FIT van después de todas las demás, de mayor a menor puntaje.
function weakLast(a, b) {
  const weak = (l) => Number((l.ai_score ?? -1) < FIT);
  return weak(a) - weak(b) || (weak(a) && byScore(a, b));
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
    return rows.sort((a, b) => weakLast(a, b) || backed(a) - backed(b) || discount(b) - discount(a));
  }
  if (tab === "calidad" || tab === "mejorables") {
    const by = new Map(rows.map((l) => [l, (tab === "calidad" ? worth : upgrade)(l)]));
    const edge = new Map(rows.map((l) => [l, by.get(l).edge])), top = (l) => by.get(l).tope || 0; // upgradeables: arriba las que llegan más lejos
    return rows.sort((a, b) => weakLast(a, b) || top(b) - top(a) || edge.get(b) - edge.get(a) || byScore(a, b));
  }
  if (tab === "permuta") {
    const far = (l) => Number(l.source === "mercadolibre");
    return rows.sort((a, b) => far(a) - far(b) || byScore(a, b));
  }
  if (tab === "bajaron") return rows.sort((a, b) => lastDrop(b) - lastDrop(a) || byScore(a, b));
  return rows.sort(byScore);
}

export { TABS, MAIN, GROUPS, role, BAD, dealOf, matchesDeal, realPrice, priceVerdict, worth, upgrade, lastDrop, isNew, isGuitar, isHardware, applyClientFilters, dedupeRows, countHiddenDuplicates, rowsInTab, tabCount, rankedRows, sellerRegion };
