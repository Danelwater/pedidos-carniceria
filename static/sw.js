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

// --- Notificaciones push ---
self.addEventListener("push", (event) => {
  let d = {};
  try { d = event.data ? event.data.json() : {}; } catch (e) { d = {}; }
  const title = d.title || "Carnicerías";
  const options = {
    body: d.body || "",
    icon: "/static/icon-192-v2.png",
    badge: "/static/icon-192-v2.png",
    data: { url: d.url || "/" },
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = (event.notification.data && event.notification.data.url) || "/";
  event.waitUntil(
    clients.matchAll({ type: "window", includeUncontrolled: true }).then((wins) => {
      for (const w of wins) { if ("focus" in w) { w.navigate(url); return w.focus(); } }
      if (clients.openWindow) return clients.openWindow(url);
    })
  );
});
