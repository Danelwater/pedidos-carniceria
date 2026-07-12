# Carnicerías — plataforma de pedidos

Plataforma multi‑tienda para carnicerías: los carniceros gestionan su tienda
desde un panel web (instalable como app / PWA) y los clientes piden por un bot
de Telegram, eligiendo carnicería o comparando precios.

## Qué incluye
- **Bot de Telegram** (clientes): elegir/seguir carnicerías, buscar el producto
  más barato, pedir (carrito), historial, valoraciones y avisos de "pedido listo".
- **Panel web del carnicero** (Flask, PWA): pedidos, catálogo (precio/stock,
  activar/desactivar), ofertas (por producto, descuento global, mensaje libre).
- **Web pública**: contratar licencia (con códigos de descuento) y alta/login.
- **IA opcional** (Claude): asistente conversacional; desactivado si no hay clave.

## Estructura
```
app/        config.py · db.py · bot.py · admin.py · notify.py · ai.py
templates/  panel + web pública (Jinja)
static/     estilos, iconos de la app, manifest y service worker (PWA)
run_bot.py · run_admin.py
```

## Puesta en marcha (local)
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env      # pon tu TELEGRAM_BOT_TOKEN (de @BotFather)
.venv/bin/python run_bot.py      # bot
.venv/bin/python run_admin.py    # panel → http://localhost:8000
```

Cuentas demo del panel: `paco@demo.com` / `paco1234`.

## Variables de entorno (.env)
- `TELEGRAM_BOT_TOKEN` — token del bot (obligatorio para el bot).
- `ADMIN_PORT` — puerto del panel (por defecto 8000; en macOS evita el 5000).
- `SECRET_KEY` — clave de sesión del panel.
- `LICENCIA_PRECIO` — precio de la licencia (€).
- `ANTHROPIC_API_KEY`, `CLAUDE_MODEL` — opcionales, para la IA.

> El `.env` y los ficheros `*.db` están en `.gitignore`: no se suben al repo.
