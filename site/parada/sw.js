// Solo para que la web abra sin cobertura y pueda decirlo. Los tiempos nunca se guardan.
const CACHE = "parada-v1";

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.add("/parada/")).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys()
      .then((claves) => Promise.all(claves.filter((k) => k.startsWith("parada-") && k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

async function inicio(peticion) {
  const cache = await caches.open(CACHE);
  try {
    const r = await fetch(peticion, { signal: AbortSignal.timeout(4000) });
    if (r.ok) await cache.put("/parada/", r.clone());
    return r;
  } catch {
    return (await cache.match("/parada/")) ?? Response.error();
  }
}

async function estatico(peticion) {
  const cache = await caches.open(CACHE);
  const guardado = await cache.match(peticion);
  if (guardado) return guardado;
  const r = await fetch(peticion);
  if (r.ok) await cache.put(peticion, r.clone());
  return r;
}

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  if (e.request.mode === "navigate" && url.pathname === "/parada/") e.respondWith(inicio(e.request));
  else if (url.pathname.startsWith("/parada/_next/static/")) e.respondWith(estatico(e.request));
});
