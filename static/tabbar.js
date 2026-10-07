// Barra inferior con pastilla que sigue el dedo y navega al soltar (estilo Instagram).
(function () {
  var bar = document.querySelector(".tabbar");
  if (!bar) return;
  var ind = bar.querySelector(".tab-ind");
  var tabs = [].slice.call(bar.querySelectorAll(".tab"));
  if (!ind || !tabs.length) return;

  function placeIndex(i) {
    ind.style.left = tabs[i].offsetLeft + "px";
    ind.style.width = tabs[i].offsetWidth + "px";
  }
  function localX(e) {
    var r = bar.getBoundingClientRect();
    return (e.clientX != null ? e.clientX : 0) - r.left;
  }
  function nearest(x) {
    var best = 0, bestd = Infinity;
    for (var i = 0; i < tabs.length; i++) {
      var c = tabs[i].offsetLeft + tabs[i].offsetWidth / 2;
      var d = Math.abs(c - x);
      if (d < bestd) { bestd = d; best = i; }
    }
    return best;
  }

  var active = 0;
  for (var i = 0; i < tabs.length; i++) if (tabs[i].classList.contains("activa")) active = i;
  // Posiciona la pastilla bajo la pestaña activa (tras pintar, por si las fuentes mueven algo).
  requestAnimationFrame(function () { placeIndex(active); });
  window.addEventListener("resize", function () { if (!dragging) placeIndex(active); });

  var dragging = false, destino = active;

  function follow(x) {
    var w = tabs[destino].offsetWidth;
    var left = Math.max(0, Math.min(x - w / 2, bar.clientWidth - w));
    ind.style.width = w + "px";
    ind.style.left = left + "px";
  }

  bar.addEventListener("pointerdown", function (e) {
    dragging = true;
    bar.classList.add("dragging");
    try { bar.setPointerCapture(e.pointerId); } catch (_) {}
    destino = nearest(localX(e));
    follow(localX(e));
    e.preventDefault();
  });
  bar.addEventListener("pointermove", function (e) {
    if (!dragging) return;
    destino = nearest(localX(e));
    follow(localX(e));
  });
  function soltar() {
    if (!dragging) return;
    dragging = false;
    bar.classList.remove("dragging");
    placeIndex(destino);
    var href = tabs[destino].getAttribute("href");
    if (href) window.location.href = href;
  }
  bar.addEventListener("pointerup", soltar);
  bar.addEventListener("pointercancel", function () {
    dragging = false; bar.classList.remove("dragging"); placeIndex(active);
  });
})();
