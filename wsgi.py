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


def _programador_recurrentes():
    """Genera los pedidos recurrentes que toquen, una vez por hora. La función es
    idempotente por día, así que repetir no crea pedidos de más."""
    import time
    while True:
        try:
            creados = db.generar_pedidos_recurrentes()
            if creados:
                from app import notify
                for pid, chat_id, tid, prod, kg in creados:
                    if chat_id and not str(chat_id).startswith("user-"):
                        notify.enviar_mensaje(
                            chat_id,
                            "🔁 Tu pedido recurrente de %g kg de %s está en marcha." % (kg, prod),
                        )
        except Exception:  # noqa: BLE001
            pass
        time.sleep(3600)


threading.Thread(target=_programador_recurrentes, daemon=True).start()
