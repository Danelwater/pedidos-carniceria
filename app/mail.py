"""Envío de correo por SMTP (para recuperar contraseña).

Si no hay SMTP configurado (SMTP_USER/SMTP_PASS), no hace nada y devuelve False;
la app sigue funcionando (el carnicero puede recuperar con el código de licencia).
"""
import logging
import smtplib
import ssl
from email.message import EmailMessage

from . import config

log = logging.getLogger("mail")


def enviar_email(destino, asunto, texto):
    """Envía un correo de texto. Devuelve True si se envió, False si no."""
    if not config.email_habilitado():
        log.info("SMTP no configurado; no se envía correo.")
        return False
    msg = EmailMessage()
    msg["Subject"] = asunto
    msg["From"] = config.SMTP_FROM
    msg["To"] = destino
    msg.set_content(texto)
    try:
        ctx = ssl.create_default_context()
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=15) as s:
            s.starttls(context=ctx)
            s.login(config.SMTP_USER, config.SMTP_PASS)
            s.send_message(msg)
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("No se pudo enviar el correo: %s", e)
        return False
