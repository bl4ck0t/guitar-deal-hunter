// Lecturas con revalidación. La interfaz conserva la última copia si falla la red.
// Sin IndexedDB (o sin espacio) la app sigue funcionando directamente con la API.
export function createDeviceStore() {
  let opening;
  function open() {
    if (opening) return opening;
    opening = new Promise((resolve) => {
      try {
        const req = indexedDB.open("guitar-hub-cache-v1", 1);
        req.onupgradeneeded = () => {
          const db = req.result;
          if (!db.objectStoreNames.contains("kv")) db.createObjectStore("kv", { keyPath: "key" });
        };
        req.onsuccess = () => {
          const db = req.result;
          db.onversionchange = () => { db.close(); opening = null; };
          resolve(db);
        };
        req.onerror = req.onblocked = () => resolve(null);
      } catch { resolve(null); }
    });
    return opening;
  }

  async function transact(mode, operation) {
    const db = await open();
    if (!db) return null;
    return new Promise((resolve) => {
      try {
        const tx = db.transaction("kv", mode);
        tx.onabort = tx.onerror = () => resolve(null);
        const req = operation(tx.objectStore("kv"));
        tx.oncomplete = () => resolve(req.result ?? null);
      } catch { resolve(null); }
    });
  }

  return {
    get: (key) => transact("readonly", (store) => store.get(key)),
    put: (record) => transact("readwrite", (store) => store.put(record)),
    clear: () => transact("readwrite", (store) => store.clear()),
  };
}

export function createDeviceCache({ store = createDeviceStore(), request = fetch, onUnauthorized } = {}) {
  // Las ediciones, las nuevas consultas y el borrado invalidan las respuestas en vuelo.
  const pending = new Map();
  const superseded = { superseded: true };

  // El token sirve para sincronizar desde el PC. El radar sin conexión nunca lo necesita.
  function forStorage(key, data) {
    if (key !== "settings" || !data || !Object.hasOwn(data, "cloud_sync_token")) return data;
    const { cloud_sync_token, ...values } = data;
    return values;
  }

  function save(key, data, etag = "") {
    pending.delete(key);
    return store.put({ key, data: forStorage(key, data), etag, savedAt: Date.now() });
  }

  function clear() {
    pending.clear();
    return store.clear();
  }

  async function load(key, path, { onCached, onFresh, forceNetwork = false, isCurrent = () => true } = {}) {
    const ticket = Symbol(key);
    pending.set(key, ticket);
    const current = () => pending.get(key) === ticket && isCurrent();
    try {
      let saved = await store.get(key);
      if (!current()) return superseded;
      const hasData = saved?.data !== undefined;
      if (hasData) {
        const safe = forStorage(key, saved.data);
        if (safe !== saved.data) {
          saved = { ...saved, data: safe };
          void store.put(saved); // Migrar también la copia de versiones anteriores.
        }
      }
      if (hasData && !forceNetwork) onCached?.(saved.data, saved);
      if (!current()) return superseded;
      const headers = {};
      if (hasData && saved.etag && !forceNetwork) headers["If-None-Match"] = saved.etag;
      let res;
      try {
        res = await request(path, { headers, credentials: "same-origin", cache: "no-store" });
      } catch (error) {
        if (!current()) return superseded;
        if (!hasData) throw error;
        if (forceNetwork) onCached?.(saved.data, saved);
        return { data: saved.data, fromOfflineCache: true, savedAt: saved.savedAt };
      }
      if (!current()) return superseded;
      if (res.status === 304 && hasData) {
        if (forceNetwork) onCached?.(saved.data, saved);
        return { data: saved.data, notModified: true };
      }
      if (!res.ok) {
        let message = res.statusText || "Error " + res.status;
        try { message = (await res.json()).detail || message; } catch {}
        if (!current()) return superseded;
        if (res.status === 401) onUnauthorized?.(message);
        throw new Error(message);
      }
      const data = await res.json();
      if (!current()) return superseded;
      void store.put({ key, data: forStorage(key, data), etag: res.headers.get("ETag") || "", savedAt: Date.now() });
      onFresh?.(data);
      return { data, notModified: false };
    } finally {
      if (pending.get(key) === ticket) pending.delete(key);
    }
  }
  return { load, save, clear, get: store.get };
}
