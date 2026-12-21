// El visor es independiente de la procedencia de las fotos (oferta, setup o permuta).
const clamp = (n, max) => Math.max(-max, Math.min(max, n));
const distance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
const midpoint = (a, b) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });
const fit = () => ({ scale: 1, x: 0, y: 0 });

export function createLightbox(box) {
  const el = (id) => box.querySelector("#lb-" + id);
  const stage = el("stage"), photo = el("img"), zoom = el("zoom-btn"), closeButton = el("close");
  const active = new Map();
  let view = fit(), gesture, items = [], index = 0, onStep, previousFocus, oldOverflow;
  const isOpen = () => !box.classList.contains("hidden");
  const nativeScale = () => photo.naturalWidth / (photo.clientWidth || 1);

  function transform(scale, x, y) {
    const maxX = Math.max(0, (photo.clientWidth * scale - stage.clientWidth) / 2);
    const maxY = Math.max(0, (photo.clientHeight * scale - stage.clientHeight) / 2);
    view = { scale, x: clamp(x, maxX), y: clamp(y, maxY) };
    photo.style.transform = "translate(" + view.x + "px, " + view.y + "px) scale(" + scale + ")";
    stage.classList.toggle("is-zoomed", scale > 1);
    zoom.textContent = scale > 1 ? "Ajustar" : nativeScale() > 1.05 ? "1:1" : "2×";
    zoom.setAttribute("aria-pressed", String(scale > 1));
  }

  // Mantiene el detalle bajo los dedos, incluso al desplazar el centro de la pinza.
  function magnify(base, from, to, target) {
    const scale = Math.max(1, Math.min(Math.max(5, nativeScale()), target));
    const ratio = scale / base.scale;
    transform(scale, to.x - (from.x - base.x) * ratio, to.y - (from.y - base.y) * ratio);
  }

  function toggle(point = { x: 0, y: 0 }) {
    if (zoom.disabled) return;
    if (view.scale > 1) transform(1, 0, 0);
    else magnify(view, point, point, nativeScale() > 1.05 ? nativeScale() : 2);
  }

  function reset() {
    gesture = null;
    active.clear();
    transform(1, 0, 0);
  }

  function render() {
    const item = items[index];
    reset();
    el("count").textContent = items.length > 1 ? (index + 1) + " / " + items.length : "";
    el("caption").textContent = item.caption || "";
    el("orig-link").href = item.orig || item.src;
    for (const name of ["prev", "next"]) el(name).classList.toggle("hidden", items.length < 2);
    const res = el("res");
    res.textContent = "Cargando…";
    zoom.disabled = true;
    photo.style.opacity = "0";
    photo.alt = item.caption || "Foto de guitarra";
    photo.onload = () => {
      if (items[index] !== item) return;
      photo.style.opacity = "1";
      zoom.disabled = false;
      res.textContent = photo.naturalWidth + " × " + photo.naturalHeight;
      transform(1, 0, 0);
    };
    photo.onerror = () => { res.textContent = "Foto no disponible"; };
    photo.src = item.src;
  }

  function open(list, at = 0, change = null) {
    const valid = list.filter((item) => item?.src);
    if (!valid.length) return;
    if (!isOpen()) {
      previousFocus = document.activeElement;
      oldOverflow = document.body.style.overflow;
    }
    items = valid;
    index = Math.max(0, items.indexOf(list[at]));
    onStep = change;
    box.classList.remove("hidden");
    document.body.style.overflow = "hidden";
    render();
    closeButton.focus({ preventScroll: true });
  }

  function step(delta) {
    if (items.length < 2) return;
    index = (index + delta + items.length) % items.length;
    render();
    onStep?.(index);
  }

  function close() {
    if (!isOpen()) return;
    reset();
    box.classList.add("hidden");
    photo.onload = photo.onerror = null;
    photo.removeAttribute("src");
    items = [];
    onStep = null;
    document.body.style.overflow = oldOverflow;
    if (previousFocus?.isConnected) previousFocus.focus({ preventScroll: true });
  }

  const point = (e) => {
    const rect = stage.getBoundingClientRect();
    return { x: e.clientX - rect.left - rect.width / 2, y: e.clientY - rect.top - rect.height / 2 };
  };

  stage.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || active.size >= 2) return;
    if (stage.hasPointerCapture(e.pointerId) || e.isTrusted) stage.setPointerCapture(e.pointerId);
    const start = point(e);
    active.set(e.pointerId, start);
    if (active.size === 1) gesture = { start, base: view, image: e.target === photo };
    else {
      const [a, b] = active.values();
      gesture = { start: midpoint(a, b), base: view, span: Math.max(1, distance(a, b)), multi: true };
    }
  });
  stage.addEventListener("pointermove", (e) => {
    if (!active.has(e.pointerId)) return;
    const pos = point(e);
    active.set(e.pointerId, pos);
    const { base, start, span } = gesture;
    if (active.size === 2 && !zoom.disabled) {
      const [a, b] = active.values();
      magnify(base, start, midpoint(a, b), base.scale * distance(a, b) / span);
    } else if (base.scale > 1) {
      transform(base.scale, base.x + pos.x - start.x, base.y + pos.y - start.y);
    }
  });
  function finish(e) {
    if (!active.delete(e.pointerId)) return;
    if (active.size) {
      gesture = { start: active.values().next().value, base: view, multi: true };
      return;
    }
    const { start, multi, base, image } = gesture;
    gesture = null;
    if (multi || e.type !== "pointerup") return;
    const end = point(e);
    const dx = end.x - start.x, dy = end.y - start.y;
    if (base.scale === 1 && Math.abs(dx) > 48 && Math.abs(dx) > Math.abs(dy) * 1.4) {
      step(dx < 0 ? 1 : -1);
    } else if (distance(start, end) < 8) {
      if (image) toggle(end);
      else if (base.scale === 1) close();
    }
  }
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) stage.addEventListener(type, finish);
  // Activación por teclado o tecnología asistiva sin un gesto previo.
  photo.addEventListener("click", (e) => { if (e.detail === 0) toggle(); });
  closeButton.addEventListener("click", close);
  zoom.addEventListener("click", () => toggle());
  el("prev").addEventListener("click", () => step(-1));
  el("next").addEventListener("click", () => step(1));
  window.addEventListener("resize", () => { if (isOpen()) reset(); });

  box.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === "Tab") {
      const controls = [...box.querySelectorAll("button:not(:disabled):not(.hidden), a[href]")];
      const i = controls.indexOf(document.activeElement);
      controls[(i + (e.shiftKey ? -1 : 1) + controls.length) % controls.length].focus();
    } else if (e.key === "Escape") close();
    else if (e.key === "ArrowRight") step(1);
    else if (e.key === "ArrowLeft") step(-1);
    else if (e.key === "+" || e.key === "=") magnify(view, { x: 0, y: 0 }, { x: 0, y: 0 }, view.scale * 2);
    else if (e.key === "-" || e.key === "0") reset();
    else return;
    e.stopPropagation();
    e.preventDefault();
  });
  return { open, close, isOpen };
}
