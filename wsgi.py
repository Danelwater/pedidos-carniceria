"""Punto de entrada para el hosting (Render).

Un único servicio web sirve el panel (Flask) y, si RUN_BOT=1, arranca también
el bot de Telegram en un hilo aparte. Así todo cabe en un solo proceso gratis.

Arranque en el hosting:  gunicorn wsgi:app --workers 1 --bind 0.0.0.0:$PORT
"""
import threading

from app import config, db
from app.admin import app  # aplicación Flask (WSGI)

# Crea/prepara las tablas al arrancar.
db.init_db()

# Arranca el bot dentro de este mismo proceso (solo en el hosting).
if config.RUN_BOT:
    from app.bot import iniciar_en_hilo
    threading.Thread(target=iniciar_en_hilo, daemon=True).start()
