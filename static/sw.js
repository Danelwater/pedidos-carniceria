// Service worker mínimo y seguro.
// La app necesita conexión (es online), así que NO cacheamos páginas: dejamos
// que el navegador vaya siempre a la red. Solo mantenemos el SW para que la app
// se pueda instalar. Además borramos cachés antiguas que pudieran quedar.
const VERSION = "carniceria-v3";

self.addEventListener("install", () => self.skipWaiting());

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys()
      .then((ks) => Promise.all(ks.map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

// Handler vacío: el navegador gestiona las peticiones con normalidad (red).
self.addEventListener("fetch", () => {});
