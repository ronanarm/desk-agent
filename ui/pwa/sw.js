// App-shell cache only: API calls and sockets always go to the network.
const SHELL = "desk-shell-v1";
self.addEventListener("install", e => { e.waitUntil(caches.open(SHELL).then(c => c.add("/"))); self.skipWaiting(); });
self.addEventListener("activate", e => e.waitUntil(clients.claim()));
self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if (e.request.method !== "GET" || u.origin !== location.origin || u.pathname !== "/") return;
  e.respondWith(fetch(e.request).then(r => { caches.open(SHELL).then(c => c.put("/", r.clone())); return r; })
    .catch(() => caches.match("/")));
});
