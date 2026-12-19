// Trabajo de captura en segundo plano (sigue aunque se cierre el popup).
const HUB = "http://127.0.0.1:8765";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function setStatus(s) {
  await chrome.storage.session.set({ status: { ...s, at: Date.now() } });
}

// Se ejecuta DENTRO de la pestaña: devuelve el HTML visible y los enlaces a avisos.
async function grabPage(scroll) {
  if (scroll) {
    for (let i = 0; i < 6; i++) {
      window.scrollBy(0, window.innerHeight * 1.5);
      await new Promise((r) => setTimeout(r, 900));
    }
    window.scrollTo(0, 0);
  }
  const url = location.href;
  const links = new Set();
  if (location.hostname.includes("mercadolibre")) {
    document.querySelectorAll(".poly-card a.poly-component__title, li.ui-search-layout__item h3 a").forEach((a) => links.add(a.href.split("#")[0]));
  } else {
    document.querySelectorAll('a[href*="/marketplace/item/"]').forEach((a) => {
      const m = a.href.match(/\/marketplace\/item\/(\d+)/);
      if (m) links.add(`https://www.facebook.com/marketplace/item/${m[1]}/`);
    });
  }
  let query = null;
  try {
    const u = new URL(url);
    query = u.searchParams.get("query") || (u.hostname.startsWith("listado.") ? decodeURIComponent(u.pathname.split("/").filter(Boolean).pop() || "").split("_")[0].replace(/-/g, " ") : null);
  } catch {}
  return { url, html: document.documentElement.outerHTML, links: [...links], query };
}

// Solo lee nombre, precio visible y enlace del producto para el módulo de importación.
async function grabImportItems(source) {
  const pageUrl = location.href;
  const clean = (s) => String(s || "").replace(/\s+/g, " ").trim();
  const allowed = (href) => {
    try {
      const u = new URL(href, location.href);
      if (u.protocol !== "https:") return null;
      const p = u.pathname;
      if (source === "sweetwater" && ["sweetwater.com", "www.sweetwater.com"].includes(u.hostname) && /^\/used\/.+/i.test(p) && !/^\/used\/gear\/electric-guitars\/?$/i.test(p)) return u.origin + p;
      if (source === "guitarcenter" && ["guitarcenter.com", "www.guitarcenter.com"].includes(u.hostname) && /^\/used\/.+\.gc$/i.test(p) && !/^\/used\/electric-guitars\.gc$/i.test(p)) return u.origin + p;
      if (source === "reverb" && ["reverb.com", "www.reverb.com"].includes(u.hostname) && /^\/(?:[a-z-]+\/)?item\/\d+[^/]*$/i.test(p)) return u.origin + p;
      if (source === "ebay" && /^(?:www\.)?ebay\.(?:com|co\.uk|de|jp|ca|com\.au)$/i.test(u.hostname) && /^\/itm\/\d+/i.test(p)) return u.origin + p;
      if (source === "digimart" && /^(?:www\.)?digimart\.net$/i.test(u.hostname) && /^\/cat\d+\/shop\d+\/ds\d+/i.test(p)) return u.origin + p;
      if (source === "thomann" && /^(?:www\.)?thomann(?:music)?\.(?:de|com|es|co\.uk|fr)$/i.test(u.hostname) && /\.htm$/i.test(p)) return u.origin + p;
      if (source === "ishibashi" && /^(?:www\.|store\.)?ishibashi(?:-music)?\.(?:jp|co\.jp)$/i.test(u.hostname) && p.length > 2) return u.origin + p;
      if (source === "andertons" && /^(?:www\.)?andertons\.co\.uk$/i.test(u.hostname) && p.length > 3 && !/^\/search/i.test(p)) return u.origin + p;
      if (source === "musicstore" && /^(?:www\.)?musicstore\.(?:com|de)$/i.test(u.hostname) && /\/art-/i.test(p)) return u.origin + p;
    } catch {}
    return null;
  };
  const parsePrice = (text) => {
    const patterns = [
      ["USD", /(?:US\s?\$|\$)\s?([0-9][0-9,]*(?:\.\d{1,2})?)/g, 50, 100000],
      ["EUR", /(?:€|EUR\s?)\s?([0-9][0-9.,]*)/g, 45, 95000],
      ["GBP", /(?:£|GBP\s?)\s?([0-9][0-9,]*(?:\.\d{1,2})?)/g, 40, 80000],
      ["JPY", /(?:¥|JPY\s?|￥)\s?([0-9][0-9,]*)/g, 7000, 15000000],
    ];
    for (const [currency, rx, lo, hi] of patterns) {
      const matches = [...String(text || "").matchAll(rx)];
      if (!matches.length) continue;
      const values = matches.map((m) => {
        let s = m[1];
        if (currency === "EUR" && /\.\d{3}/.test(s) && !s.includes(",")) s = s.replaceAll(".", "");
        else if (currency === "EUR" && s.includes(",") && s.includes(".")) s = s.replaceAll(".", "").replace(",", ".");
        else if (currency === "EUR" && /,\d{1,2}$/.test(s)) s = s.replace(",", ".");
        else s = s.replaceAll(",", "");
        return Number(s);
      }).filter((n) => Number.isFinite(n) && n >= lo && n <= hi);
      if (values.length) return { price: Math.min(...values), currency };
    }
    return null;
  };
  const shipping = (text) => {
    if (/free\s+(?:shipping|us\s+shipping|international\s+shipping)/i.test(text)) return 0;
    const m = String(text || "").match(/\+\s*(?:US\s?\$|\$|€|£|¥)\s?([0-9][0-9,]*(?:\.\d{1,2})?)\s*(?:shipping|ship)/i);
    return m ? Number(m[1].replaceAll(",", "")) : null;
  };
  const condition = (text) => {
    const m = String(text || "").match(/\b(Brand New|Mint|Excellent|Very Good|Good|Fair|Poor|Great|Demo|B-Stock)\b/i);
    return m ? m[1] : null;
  };
  const found = new Map();
  const links = [...document.querySelectorAll("a[href]")];
  for (const a of links) {
    const url = allowed(a.href);
    if (!url || found.has(url)) continue;
    let card = null, node = a;
    for (let depth = 0; node && depth < 9; depth++, node = node.parentElement) {
      const text = clean(node.innerText || node.textContent);
      if (text.length > 1200) break;
      if (parsePrice(text) != null) { card = node; break; }
    }
    if (!card) continue;
    const heading = card.querySelector("h1,h2,h3,h4,[class*=title],[data-testid*=title]");
    let title = clean(heading?.innerText || heading?.textContent || a.getAttribute("aria-label") || a.title || a.innerText || a.textContent);
    title = title.replace(/\s+(?:\$|€|£|¥)\s?[\d,.]+.*$/, "").replace(/\s+(?:Add to cart|Buy now|View details).*$/i, "").trim();
    if (title.length < 3 || title.length > 220) continue;
    const cardText = clean(card.innerText || card.textContent);
    const priceNode = card.querySelector('[class*=price]:not(del):not(s),[data-testid*=price]');
    const parsed = parsePrice(priceNode?.innerText || priceNode?.textContent) || parsePrice(cardText);
    if (!parsed) continue;
    const imgEl = card.querySelector("img");
    const photoUrl = imgEl?.currentSrc || imgEl?.src || imgEl?.getAttribute("data-src") || null;
    found.set(url, {
      title,
      price_usd: parsed.price,
      currency: parsed.currency,
      url,
      photo_url: photoUrl && photoUrl.startsWith("https://") ? photoUrl : null,
      condition: condition(cardText),
      us_shipping_usd: shipping(cardText),
    });
    if (found.size >= 250) break;
  }
  return { page_url: pageUrl, items: [...found.values()] };
}

async function post(pages, query) {
  const r = await fetch(`${HUB}/api/capture`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ pages, query }),
  });
  if (!r.ok) throw new Error(`El Hub respondió ${r.status}`);
  return r.json();
}

async function postImports(source, page) {
  const r = await fetch(`${HUB}/api/import/capture`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ source, page_url: page.page_url, items: page.items }),
  });
  if (!r.ok) {
    let msg = `El Hub respondió ${r.status}`;
    try { msg = (await r.json()).detail || msg; } catch {}
    throw new Error(msg);
  }
  return r.json();
}

async function capture({ tabId, details, maxDetails, scroll }) {
  const totals = { found: 0, new: 0, details: 0 };
  try {
    await setStatus({ running: true, msg: "Leyendo la página…" });
    const [{ result: page }] = await chrome.scripting.executeScript({ target: { tabId }, func: grabPage, args: [scroll] });
    const r = await post([{ url: page.url, html: page.html }], page.query);
    totals.found += r.found; totals.new += r.new;
    if (r.errors?.length) throw new Error(r.errors[0]);

    const isSearch = page.links.length > 1;
    if (details && isSearch) {
      const todo = page.links.slice(0, maxDetails);
      for (let i = 0; i < todo.length; i++) {
        await setStatus({ running: true, msg: `Detalle ${i + 1}/${todo.length}…`, ...totals });
        try {
          const res = await fetch(todo[i], { credentials: "include" });
          if (res.ok) {
            const html = await res.text();
            const d = await post([{ url: res.url || todo[i], html }], page.query);
            if (d.found) totals.details += 1;
          }
        } catch {}
        await sleep(1500 + Math.random() * 1000); // ritmo humano, sin saturar al sitio
      }
    }
    await setStatus({ running: false, ok: true, msg: `Listo: ${totals.found} avisos (${totals.new} nuevos)${details && isSearch ? `, ${totals.details} con detalle` : ""}.`, ...totals });
  } catch (e) {
    const msg = String(e.message || e).includes("Failed to fetch")
      ? "No se pudo contactar al Hub. ¿Está corriendo (python -m hub)?"
      : String(e.message || e);
    await setStatus({ running: false, ok: false, msg, ...totals });
  }
}

async function captureImport({ tabId, source }) {
  try {
    await setStatus({ running: true, msg: "Leyendo nombres y precios visibles…" });
    const [{ result: page }] = await chrome.scripting.executeScript({ target: { tabId }, func: grabImportItems, args: [source] });
    if (!page.items.length) throw new Error("No encontré tarjetas con nombre y precio visible. Revisa que la búsqueda haya cargado.");
    const result = await postImports(source, page);
    await setStatus({ running: false, ok: true, msg: `Listo: ${result.found} guitarras (${result.new} nuevas). Dólar usado: $${Math.round(result.rate_clp).toLocaleString("es-CL")} CLP.` });
  } catch (e) {
    const msg = String(e.message || e).includes("Failed to fetch")
      ? "No se pudo contactar al Hub. ¿Está corriendo Guitar Hub?"
      : String(e.message || e);
    await setStatus({ running: false, ok: false, msg });
  }
}

chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
  if (msg?.type === "capture") {
    capture(msg);
    reply({ started: true });
  }
  if (msg?.type === "capture-import") {
    captureImport(msg);
    reply({ started: true });
  }
  if (msg?.type === "ping") {
    fetch(`${HUB}/api/stats`).then((r) => r.json()).then((s) => reply({ ok: true, stats: s })).catch(() => reply({ ok: false }));
    return true;
  }
});
