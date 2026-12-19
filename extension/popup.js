const $ = (s) => document.querySelector(s);

function describe(url) {
  try {
    const u = new URL(url);
    if (["sweetwater.com", "www.sweetwater.com"].includes(u.hostname) && /^\/used\/gear\/electric-guitars/i.test(u.pathname)) return ["import", "Resultados de <b>Sweetwater Used (US)</b>", "sweetwater"];
    if (["guitarcenter.com", "www.guitarcenter.com"].includes(u.hostname) && /^\/used\//i.test(u.pathname)) return ["import", "Resultados de <b>Guitar Center Used (US)</b>", "guitarcenter"];
    if (["reverb.com", "www.reverb.com"].includes(u.hostname) && /^\/(marketplace|c\/electric-guitars)/i.test(u.pathname)) return ["import", "Resultados de <b>Reverb (Mundial)</b>", "reverb"];
    if (/^(?:www\.)?thomann(?:music)?\.(?:de|com|es|co\.uk|fr)$/i.test(u.hostname)) return ["import", "Resultados de <b>Thomann (Europa)</b>", "thomann"];
    if (/^(?:www\.)?ebay\.(?:com|co\.uk|de|jp|ca|com\.au)$/i.test(u.hostname)) return ["import", "Resultados de <b>eBay (Global)</b>", "ebay"];
    if (/^(?:www\.)?digimart\.net$/i.test(u.hostname)) return ["import", "Resultados de <b>Digimart (Japón)</b>", "digimart"];
    if (/^(?:www\.|store\.)?ishibashi(?:-music)?\.(?:jp|co\.jp)$/i.test(u.hostname)) return ["import", "Resultados de <b>Ishibashi (Japón)</b>", "ishibashi"];
    if (/^(?:www\.)?andertons\.co\.uk$/i.test(u.hostname)) return ["import", "Resultados de <b>Andertons (Reino Unido)</b>", "andertons"];
    if (/^(?:www\.)?musicstore\.(?:com|de)$/i.test(u.hostname)) return ["import", "Resultados de <b>Music Store (Europa)</b>", "musicstore"];
    if (u.hostname.includes("mercadolibre")) {
      if (u.hostname.startsWith("listado.")) return ["search", "Resultados de <b>Mercado Libre</b>"];
      if (/MLC-?\d{6,}/.test(url)) return ["item", "Aviso de <b>Mercado Libre</b>"];
    }
    if (u.hostname.endsWith("facebook.com") && u.pathname.startsWith("/marketplace")) {
      if (u.pathname.includes("/item/")) return ["item", "Aviso de <b>Facebook Marketplace</b>"];
      return ["search", "Resultados de <b>Facebook Marketplace</b>"];
    }
  } catch {}
  return [null, "Abre una búsqueda o un aviso compatible con Guitar Hub."];
}

function showStatus(s) {
  const el = $("#status");
  if (!s) return;
  el.textContent = s.msg || "";
  el.className = s.running ? "" : s.ok ? "ok" : "err";
  $("#go").disabled = !!s.running;
}

(async () => {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const [kind, text, source] = describe(tab?.url || "");
  $("#kind").innerHTML = text;
  $("#opts").style.display = kind === "search" ? "" : "none";
  $("#go").textContent = kind === "import" ? "Importar nombres y precios" : "Enviar al Hub";
  $("#go").disabled = !kind;

  chrome.runtime.sendMessage({ type: "ping" }, (r) => {
    $("#hub").className = "dot " + (r?.ok ? "ok" : "bad");
    $("#hub").title = r?.ok ? `Hub conectado · ${r.stats.total} avisos` : "El Hub no responde (ejecuta python -m hub)";
  });

  const { status } = await chrome.storage.session.get("status");
  if (status && Date.now() - status.at < 60000) showStatus(status);
  chrome.storage.session.onChanged.addListener((ch) => ch.status && showStatus(ch.status.newValue));

  $("#go").addEventListener("click", () => {
    $("#go").disabled = true;
    if (kind === "import") {
      chrome.runtime.sendMessage({ type: "capture-import", tabId: tab.id, source });
      return;
    }
    chrome.runtime.sendMessage({
      type: "capture", tabId: tab.id,
      details: kind === "search" && $("#details").checked,
      maxDetails: Math.max(1, Math.min(60, Number($("#max").value) || 20)),
      scroll: kind === "search" && $("#scroll").checked,
    });
  });
})();
