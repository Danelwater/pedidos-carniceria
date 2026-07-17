"""Envío de avisos a los clientes por Telegram.

El panel (Flask) corre en un proceso distinto del bot, así que en vez de
reutilizar la aplicación del bot llamamos directamente a la API HTTP de
Telegram (método sendMessage). Solo necesita el token; usa urllib de la
librería estándar, sin dependencias extra.
"""
import json
import logging
import urllib.error
import urllib.request

from . import config

log = logging.getLogger("carniceria.notify")

_API = "https://api.telegram.org/bot{token}/sendMessage"


def enviar_mensaje(chat_id, texto, parse_mode="Markdown"):
    """Envía `texto` al chat indicado. Devuelve True si Telegram lo aceptó.

    Nunca lanza excepción: si algo falla (sin token, sin chat_id, red caída,
    el cliente bloqueó el bot...) lo registra y devuelve False, para que un
    fallo de aviso no rompa la acción del carnicero en el panel.
    """
    if not config.TELEGRAM_BOT_TOKEN:
        log.warning("No hay TELEGRAM_BOT_TOKEN; no se puede avisar al cliente.")
        return False
    if not chat_id:
        log.info("Pedido sin chat_id; no se envía aviso.")
        return False
    # Los compradores de la web tienen un id tipo "user-3" (no es un chat de
    # Telegram): ven los avisos dentro de la app, no por el bot.
    if str(chat_id).startswith("user-"):
        return False

    url = _API.format(token=config.TELEGRAM_BOT_TOKEN)
    body = {"chat_id": str(chat_id), "text": texto}
    if parse_mode:
        body["parse_mode"] = parse_mode
    payload = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url, data=payload, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if data.get("ok"):
            return True
        log.warning("Telegram rechazó el aviso: %s", data)
        return False
    except (urllib.error.URLError, OSError, ValueError) as e:  # noqa: BLE001
        log.warning("No se pudo enviar el aviso al cliente: %s", e)
        return False


def aviso_pedido_listo(cliente, producto, cantidad_kg, tienda=None):
    """Texto del aviso de 'pedido listo'."""
    donde = f" en {tienda}" if tienda else " en la carnicería"
    return (
        f"Hola {cliente} 👋\n"
        f"Tu pedido ya está *listo para recoger*:\n"
        f"• {cantidad_kg:g} kg de {producto}\n\n"
        f"¡Te esperamos{donde}! 🥩"
    )
