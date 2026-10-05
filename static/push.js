// Suscripción a notificaciones push (PWA). Se usa desde el botón "Activar avisos".
(function () {
  function b64ToUint8(base64) {
    var pad = "=".repeat((4 - (base64.length % 4)) % 4);
    var b = (base64 + pad).replace(/-/g, "+").replace(/_/g, "/");
    var raw = atob(b), arr = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) arr[i] = raw.charCodeAt(i);
    return arr;
  }

  function esIOS() {
    return /iphone|ipad|ipod/i.test(navigator.userAgent) ||
      (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  }
  function instalada() {
    return window.navigator.standalone === true ||
      (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches);
  }
  function soporta() {
    return ("serviceWorker" in navigator) && ("PushManager" in window) &&
      (typeof Notification !== "undefined");
  }

  async function suscribir(interactivo) {
    if (!window.isSecureContext) {
      if (interactivo) alert("Las notificaciones necesitan una conexión segura (https).");
      return false;
    }
    if (!soporta()) {
      if (interactivo) {
        if (esIOS() && !instalada()) {
          alert("En iPhone/iPad primero tienes que INSTALAR la app:\n\n1) Toca el botón Compartir (el cuadrado con la flecha).\n2) Elige «Añadir a pantalla de inicio».\n3) Abre la app desde ese icono.\n\nY entonces pulsa «Activar avisos».");
        } else {
          alert("Este navegador no admite notificaciones. Prueba con Chrome, o instala la app en la pantalla de inicio.");
        }
      }
      return false;
    }

    var r = await fetch("/push/clave").then(function (x) { return x.json(); }).catch(function () { return {}; });
    if (!r.key) { if (interactivo) alert("Las notificaciones aún no están activas en el servidor."); return false; }

    var perm = Notification.permission;
    if (perm === "default" && interactivo) {
      try { perm = await Notification.requestPermission(); } catch (e) { perm = Notification.permission; }
    }
    if (perm !== "granted") {
      if (interactivo) {
        if (perm === "denied") alert("Has bloqueado las notificaciones. Actívalas en los ajustes del navegador/app para esta web.");
        else alert("No se activaron los avisos.");
      }
      return false;
    }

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
    if (btn) { btn.dataset.prev = btn.textContent; btn.textContent = "Activando..."; }
    var ok = await suscribir(true);
    if (btn) {
      if (ok) { btn.textContent = "🔔 Avisos activados"; btn.disabled = true; }
      else { btn.textContent = btn.dataset.prev || "🔔 Activar avisos"; }
    }
  };

  // Si ya dio permiso antes, re-suscribe en silencio (por si cambió la suscripción).
  window.addEventListener("load", function () {
    if (typeof Notification !== "undefined" && Notification.permission === "granted") {
      suscribir(false).catch(function () {});
    }
  });
})();
