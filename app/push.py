"""Envío de notificaciones push del navegador (Web Push / PWA).

Usa claves VAPID (config.VAPID_*). Si la librería pywebpush no está instalada o
faltan las claves, las funciones no hacen nada (la app sigue funcionando igual).
"""
import json
import logging

from . import config, db

log = logging.getLogger("push")

try:
    from pywebpush import WebPushException, webpush
    _DISPONIBLE = True
except Exception:  # noqa: BLE001
    _DISPONIBLE = False


def disponible():
    return _DISPONIBLE and config.push_habilitado()


def _enviar_una(sub, payload):
    """Envía a UNA suscripción. Devuelve True si fue bien. Si el navegador ya no
    existe (404/410), borra la suscripción de la base de datos."""
    try:
        webpush(
            subscription_info={
                "endpoint": sub["endpoint"],
                "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]},
            },
            data=payload,
            vapid_private_key=config.VAPID_PRIVATE_KEY,
            vapid_claims={"sub": config.VAPID_SUBJECT},
            timeout=10,
        )
        return True
    except WebPushException as e:  # noqa: BLE001
        code = getattr(getattr(e, "response", None), "status_code", None)
        if code in (404, 410):
            db.borrar_push_sub(sub["endpoint"])
        else:
            log.warning("Push falló: %s", e)
        return False
    except Exception as e:  # noqa: BLE001
        log.warning("Push error: %s", e)
        return False


def _payload(titulo, cuerpo, url):
    return json.dumps({"title": titulo, "body": cuerpo, "url": url or "/"})


def notificar_web_id(web_id, titulo, cuerpo, url="/c/pedidos"):
    """Notifica a todos los dispositivos de un comprador."""
    if not disponible():
        return 0
    payload = _payload(titulo, cuerpo, url)
    return sum(1 for s in db.get_push_subs(web_id) if _enviar_una(s, payload))


def notificar_varios(web_ids, titulo, cuerpo, url="/"):
    """Notifica a una lista de compradores (p. ej. seguidores u ofertas)."""
    if not disponible():
        return 0
    payload = _payload(titulo, cuerpo, url)
    subs = db.get_push_subs_de_varios(web_ids)
    return sum(1 for s in subs if _enviar_una(s, payload))
