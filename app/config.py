"""Configuración leída del entorno (.env)."""
import os
from pathlib import Path

from dotenv import load_dotenv

# Carga las variables del fichero .env situado en la raíz del proyecto.
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# Ruta del fichero SQLite. Vive en la raíz del proyecto.
DB_PATH = str(BASE_DIR / "carniceria.db")

def _env(nombre, defecto=""):
    """Lee una variable de entorno quitando espacios y saltos de línea sobrantes
    (evita errores si al pegar en el hosting se cuela un '\\n' o un espacio)."""
    return os.getenv(nombre, defecto).strip()


def _token(nombre):
    """El token de Telegram no lleva espacios: nos quedamos solo con el primer
    trozo, así ignoramos saltos de línea o basura pegada sin querer al final."""
    partes = os.getenv(nombre, "").split()
    return partes[0] if partes else ""


# Credenciales / ajustes.
TELEGRAM_BOT_TOKEN = _token("TELEGRAM_BOT_TOKEN")
# Puerto del panel web. Evitamos el 5000 porque en macOS lo ocupa AirPlay.
ADMIN_PORT = int(os.getenv("ADMIN_PORT", "8000"))

# Clave para las sesiones de login del panel (cámbiala en producción).
SECRET_KEY = _env("SECRET_KEY", "carniceria-secreto-dev-cambiar")

# Precio de la licencia inicial y la mensualidad. Pago SIMULADO hasta tener Stripe.
LICENCIA_PRECIO = float(os.getenv("LICENCIA_PRECIO", "60"))
MENSUALIDAD = float(os.getenv("MENSUALIDAD", "20"))

# Precio del servicio premium para compradores (tipo Glovo). Pago SIMULADO.
PREMIUM_PRECIO = float(os.getenv("PREMIUM_PRECIO", "5"))

# Zona horaria de las carnicerías (para horarios y franjas de recogida).
TZ = _env("TZ", "Europe/Madrid")

# Datos del titular para el aviso legal / privacidad (RGPD). Pon los reales en el
# hosting; mientras, salen entre corchetes como recordatorio de completarlos.
LEGAL_TITULAR = _env("LEGAL_TITULAR", "[TU NOMBRE O RAZÓN SOCIAL]")
LEGAL_NIF = _env("LEGAL_NIF", "[TU NIF / DNI]")
LEGAL_DIR = _env("LEGAL_DIR", "[TU DIRECCIÓN]")
LEGAL_EMAIL = _env("LEGAL_EMAIL") or _env("OWNER_EMAIL") or "[TU EMAIL DE CONTACTO]"

# Notificaciones push del navegador (PWA). Claves VAPID: se generan una vez con
# scripts/generar_vapid.py y se ponen en el hosting. Si faltan, el push queda
# desactivado (la app funciona igual, solo que no manda notificaciones web).
VAPID_PUBLIC_KEY = _env("VAPID_PUBLIC_KEY")
VAPID_PRIVATE_KEY = _env("VAPID_PRIVATE_KEY")
VAPID_SUBJECT = _env("VAPID_SUBJECT", "mailto:danelconde@gmail.com")

def push_habilitado():
    return bool(VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY)

# Chat de Telegram del dueño: si se pone, se le avisa por el bot cuando un
# carnicero reporta una foto de reseña (moderación). Opcional.
OWNER_CHAT_ID = _env("OWNER_CHAT_ID")

# Envío de correo (recuperar contraseña). Lo más fácil: Gmail con una "contraseña
# de aplicación". Pon en el hosting SMTP_USER (tu gmail) y SMTP_PASS (la de app).
SMTP_HOST = _env("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = _env("SMTP_USER")
SMTP_PASS = os.getenv("SMTP_PASS", "")  # sin strip: una contraseña puede llevar espacios
SMTP_FROM = _env("SMTP_FROM") or SMTP_USER
# URL pública para construir los enlaces de los correos.
PUBLIC_URL_BASE = _env("PUBLIC_URL") or "https://pedidos-carniceria.onrender.com"

def email_habilitado():
    return bool(SMTP_USER and SMTP_PASS)

# Contraseña para la zona de gestión de descuentos (solo tú, el dueño). Ponla en
# el hosting como ADMIN_KEY; si está vacía, la zona /gestion queda deshabilitada.
ADMIN_KEY = _env("ADMIN_KEY")

# Email del dueño de la plataforma: al iniciar sesión con esa cuenta de tienda,
# se entra al PANEL DEL DUEÑO en vez de al panel de carnicero.
OWNER_EMAIL = _env("OWNER_EMAIL").lower()

# Base de datos en la nube (Postgres) para producción. Si está vacía, se usa
# SQLite local (desarrollo). En el hosting se pone DATABASE_URL de Supabase.
DATABASE_URL = _env("DATABASE_URL")

# En el hosting, un único proceso web arranca también el bot (en un hilo) si
# RUN_BOT=1. En local seguimos usando run_bot.py por separado.
RUN_BOT = _env("RUN_BOT") == "1"

# URL pública del servicio (la da el hosting). Solo informativa por ahora.
PUBLIC_URL = _env("PUBLIC_URL")

# --- IA (asistente conversacional) ---
# Clave de Anthropic (https://console.anthropic.com/). Si está vacía, el bot
# funciona igualmente con los comandos clásicos (/pedir, /catalogo).
ANTHROPIC_API_KEY = _env("ANTHROPIC_API_KEY")

# Modelo de Claude. claude-opus-4-8 es el más capaz; para abaratar y acelerar
# puedes poner claude-haiku-4-5 o claude-sonnet-4-6 en el .env.
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-4-8")

# ¿Está disponible la IA? (hay clave configurada)
def ai_habilitada():
    return bool(ANTHROPIC_API_KEY)
