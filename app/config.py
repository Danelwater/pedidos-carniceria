"""Configuración leída del entorno (.env)."""
import os
from pathlib import Path

from dotenv import load_dotenv

# Carga las variables del fichero .env situado en la raíz del proyecto.
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# Ruta del fichero SQLite. Vive en la raíz del proyecto.
DB_PATH = str(BASE_DIR / "carniceria.db")

# Credenciales / ajustes.
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
# Puerto del panel web. Evitamos el 5000 porque en macOS lo ocupa AirPlay.
ADMIN_PORT = int(os.getenv("ADMIN_PORT", "8000"))

# Clave para las sesiones de login del panel (cámbiala en producción).
SECRET_KEY = os.getenv("SECRET_KEY", "carniceria-secreto-dev-cambiar")

# Precio de la licencia (€). De momento el pago es simulado; luego irá por Stripe.
LICENCIA_PRECIO = float(os.getenv("LICENCIA_PRECIO", "15"))

# --- IA (asistente conversacional) ---
# Clave de Anthropic (https://console.anthropic.com/). Si está vacía, el bot
# funciona igualmente con los comandos clásicos (/pedir, /catalogo).
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")

# Modelo de Claude. claude-opus-4-8 es el más capaz; para abaratar y acelerar
# puedes poner claude-haiku-4-5 o claude-sonnet-4-6 en el .env.
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-4-8")

# ¿Está disponible la IA? (hay clave configurada)
def ai_habilitada():
    return bool(ANTHROPIC_API_KEY)
