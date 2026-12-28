// The app shell works offline; API calls and sockets always go to the network and are never stored.
// Online, a launch uses the server's files. If the server is slow or gone, the last complete shell opens instead.
// The shell is stored as one set, so a page never mixes files from two versions.
const CACHE = "desk-shell-v5", WAIT = 2500;
const SHELL = ["/", "/setup", "/tokens.css", "/app.css", "/gestures.js", "/shell.js", "/sidebar.js", "/profiles.js", "/views.js", "/workbench.js", "/ext.js", "/manifest.webmanifest", "/favicon.ico",
  "/icon-192.png", "/icon-512.png", "/icon-maskable-192.png", "/icon-maskable-512.png", "/apple-touch-icon.png"];
const PAGES = ["/", "/setup"];
const fromCache = new Set();  // clients whose page came from the cache: their files must too

// Fetch every file, then store them together, or store nothing. Resolves true when the app itself changed.
async function refresh() {
  const got = await Promise.all(SHELL.map(async p => {
    const r = await fetch(p, { cache: "no-cache" });
    if (!r.ok || r.redirected) throw new Error(`${p}: ${r.status}`);
    return [p, r, await r.clone().text()];
  }));
  const c = await caches.open(CACHE);
  let changed = false;
  for (const [p, , text] of got) {
    const old = await c.match(p);
    if (old && await old.text() !== text) changed = true;
  }
  await Promise.all(got.map(([p, r]) => c.put(p, r)));
  return changed;
}
let running = null;
const refreshOnce = () => running || (running = refresh().finally(() => { running = null; }));

self.addEventListener("install", e => { self.skipWaiting(); e.waitUntil(refresh()); });
self.addEventListener("activate", e => e.waitUntil((async () => {
  for (const k of await caches.keys()) if (k.startsWith("desk-shell-") && k !== CACHE) await caches.delete(k);
  await clients.claim();
})()));

const cached = path => caches.open(CACHE).then(c => c.match(path));

async function page(e, path) {
  const net = fetch(e.request);
  net.catch(() => {});
  const late = new Promise((_, no) => setTimeout(() => no(new Error("slow")), WAIT));
  try {
    const r = await Promise.race([net, late]);
    if (r.status < 500) return r;  // a proxy's 502 means desk is down
    throw new Error(String(r.status));
  } catch (err) {
    const hit = await cached(path);
    if (!hit) return net;
    fromCache.add(e.resultingClientId);
    return hit;
  }
}

self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if (e.request.method !== "GET" || u.origin !== location.origin || !SHELL.includes(u.pathname)) return;
  const path = u.pathname;  // "/?text=…" from the share sheet is the same page
  if (PAGES.includes(path) && e.request.mode === "navigate") {
    const res = page(e, path);
    e.respondWith(res);
    e.waitUntil(res.then(() => refreshOnce()).then(async changed => {
      const c = changed && fromCache.has(e.resultingClientId) && await clients.get(e.resultingClientId);
      if (c) c.postMessage("shell-updated");
    }).catch(() => {}));
    return;
  }
  e.respondWith((async () => {
    if (fromCache.has(e.clientId)) { const hit = await cached(path); if (hit) return hit; }
    try { const r = await fetch(e.request); if (r.status < 500) return r; throw new Error(String(r.status)); }
    catch (err) { return (await cached(path)) || Response.error(); }
  })());
});
