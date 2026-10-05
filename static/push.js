// Suscripción a notificaciones push (PWA). Se usa desde el botón "Activar avisos".
(function () {
  function b64ToUint8(base64) {
    var pad = "=".repeat((4 - (base64.length % 4)) % 4);
    var b = (base64 + pad).replace(/-/g, "+").replace(/_/g, "/");
    var raw = atob(b), arr = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) arr[i] = raw.charCodeAt(i);
    return arr;
  }

  async function suscribir(interactivo) {
    if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
      if (interactivo) alert("Tu navegador no admite notificaciones.");
      return false;
    }
    var r = await fetch("/push/clave").then(function (x) { return x.json(); }).catch(function () { return {}; });
    if (!r.key) { if (interactivo) alert("Las notificaciones aún no están activadas en el servidor."); return false; }

    var perm = Notification.permission;
    if (perm === "default" && interactivo) perm = await Notification.requestPermission();
    if (perm !== "granted") { if (interactivo) alert("No has dado permiso para avisos."); return false; }

    var reg = await navigator.serviceWorker.ready;
    var sub = await reg.pushManager.getSubscription();
    if (!sub) {
      sub = await reg.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: b64ToUint8(r.key),
      });
    }
    await fetch("/push/suscribir", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(sub),
    });
    return true;
  }

  // Botón manual.
  window.activarAvisos = async function (btn) {
    var ok = await suscribir(true);
    if (ok && btn) { btn.textContent = "🔔 Avisos activados"; btn.disabled = true; }
  };

  // Si ya dio permiso antes, re-suscribe en silencio (por si cambió la suscripción).
  window.addEventListener("load", function () {
    if (window.Notification && Notification.permission === "granted") {
      suscribir(false).catch(function () {});
    }
  });
})();
