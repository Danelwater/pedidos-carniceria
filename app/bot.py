"""Bot de Telegram multi-tienda (polling).

El cliente primero elige una carnicería (o pide un producto y le recomendamos
la más barata). Luego pide a esa tienda. Puede valorar con estrellas.

Comandos:
    /start     saludo
    /tiendas   elegir carnicería (con su valoración)
    /buscar    buscar un producto y ver dónde está más barato
    /pedir     hacer un pedido en la tienda elegida (carrito con botones)
    /ofertas   ver la última oferta de tu tienda
    /valorar   puntuar tu tienda (1-5 estrellas)
    /cancelar  anular el pedido en curso
"""
import asyncio
import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    TypeHandler,
    filters,
)

from . import ai, config, db

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("carniceria")

# Estados de las conversaciones.
PRODUCTO, CANTIDAD, NOMBRE, CONFIRMAR = range(4)
BUSCAR = 10


def _estrellas(media, n=None):
    if not media:
        return "sin valoraciones"
    txt = f"{media}⭐"
    if n:
        txt += f" ({n})"
    return txt


# ------------------------------------------------------------ básicos ---

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tid = db.get_cliente_tienda(update.effective_chat.id)
    if tid:
        t = db.get_tienda(tid)
        destino = f"Estás comprando en *{t['nombre']}*.\n\n" if t else ""
    else:
        destino = "Aún no has elegido carnicería.\n\n"
    await update.message.reply_text(
        "¡Hola! 👋 Bienvenido a la plataforma de carnicerías.\n\n"
        f"{destino}"
        "• /tiendas — elegir carnicería (y seguirla)\n"
        "• /seguidas — carnicerías que sigues\n"
        "• /buscar — buscar un producto y ver dónde está más barato\n"
        "• /pedir — hacer un pedido\n"
        "• /historial — tus pedidos anteriores\n"
        "• /ofertas — ver la oferta del día\n"
        "• /valorar — puntuar tu carnicería",
        parse_mode="Markdown",
    )


async def tiendas(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lista = db.get_tiendas_activas()
    if not lista:
        await update.message.reply_text("Todavía no hay carnicerías dadas de alta.")
        return
    lineas = ["🏪 *Carnicerías* (mejor valoradas primero):\n"]
    botones = []
    for t in lista:
        val = _estrellas(t.get("media"), t.get("n_resenas"))
        estado = "" if t.get("abierta", 1) else " · 🔴 cerrada"
        lineas.append(f"• *{t['nombre']}* — {t['direccion']} · {val}{estado}")
        botones.append([InlineKeyboardButton(
            f"{t['nombre']}", callback_data=f"tienda:{t['id']}")])
    await update.message.reply_text(
        "\n".join(lineas), parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(botones),
    )


async def elegir_tienda(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    tid = int(query.data.split(":", 1)[1])
    t = db.get_tienda(tid)
    if not t:
        await query.edit_message_text("Esa carnicería ya no está disponible.")
        return
    db.set_cliente_tienda(query.message.chat_id, tid)
    db.seguir(query.message.chat_id, tid)  # al elegirla, pasas a seguirla
    await query.edit_message_text(
        f"✅ Has elegido *{t['nombre']}* ({t['direccion']}).\n"
        "Ahora la sigues y recibirás sus ofertas. 🔔\n\n"
        "Haz tu pedido con /pedir, mira /ofertas, o gestiona a quién sigues con /seguidas.",
        parse_mode="Markdown",
    )


async def seguidas(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Muestra las carnicerías que sigue el cliente, con opción de dejar de seguir."""
    lista = db.get_tiendas_seguidas(update.effective_chat.id)
    if not lista:
        await update.message.reply_text(
            "No sigues ninguna carnicería todavía. Elige una con /tiendas para "
            "recibir sus ofertas. 🔔"
        )
        return
    lineas = ["🔔 *Sigues a:*\n"]
    botones = []
    for t in lista:
        lineas.append(f"• *{t['nombre']}* — {t['direccion']}")
        botones.append([InlineKeyboardButton(
            f"Dejar de seguir a {t['nombre']}", callback_data=f"dejar:{t['id']}")])
    await update.message.reply_text(
        "\n".join(lineas), parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(botones),
    )


async def dejar_seguir_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    tid = int(query.data.split(":", 1)[1])
    db.dejar_de_seguir(query.message.chat_id, tid)
    t = db.get_tienda(tid)
    nombre = t["nombre"] if t else "esa carnicería"
    await query.edit_message_text(
        f"Has dejado de seguir a {nombre}. Ya no recibirás sus ofertas.\n"
        "Puedes volver a seguirla con /tiendas."
    )


# ------------------------------------------------- buscar (recomendación) ---

async def buscar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Muestra los productos disponibles como botones (sin escribir nada)."""
    nombres = db.nombres_productos_disponibles()
    if not nombres:
        await update.message.reply_text(
            "Ahora mismo no hay productos disponibles en ninguna carnicería."
        )
        return
    botones = [[InlineKeyboardButton(n, callback_data=f"busca:{n}")] for n in nombres]
    await update.message.reply_text(
        "¿Qué producto buscas? Toca uno y te digo dónde está más barato:",
        reply_markup=InlineKeyboardMarkup(botones),
    )


async def buscar_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    nombre = query.data.split(":", 1)[1]
    resultados = db.buscar_producto_en_tiendas(nombre)
    if not resultados:
        await query.edit_message_text(f"Ya no queda «{nombre}» disponible.")
        return

    lineas = [f"🔎 *{nombre}* — de más barato a más caro:\n"]
    botones = []
    vistas = set()
    for r in resultados[:8]:
        val = _estrellas(r.get("media"))
        lineas.append(
            f"• *{r['precio_kg']:.2f} €/kg* — en {r['tienda']} ({r['direccion']}, {val})"
        )
        if r["tienda_id"] not in vistas:
            vistas.add(r["tienda_id"])
            botones.append([InlineKeyboardButton(
                f"Comprar en {r['tienda']} · {r['precio_kg']:.2f} €/kg",
                callback_data=f"tienda:{r['tienda_id']}")])
    await query.edit_message_text(
        "\n".join(lineas), parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(botones),
    )


# ------------------------------------------------------ catálogo / ofertas ---

async def catalogo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tid = db.get_cliente_tienda(update.effective_chat.id)
    if not tid:
        await update.message.reply_text("Primero elige una carnicería con /tiendas.")
        return
    productos = [p for p in db.get_productos(tid) if p["activo"]]
    if not productos:
        await update.message.reply_text("Esta carnicería aún no tiene productos.")
        return
    t = db.get_tienda(tid)
    lineas = [f"🥩 *Catálogo de {t['nombre']}*\n"]
    for p in productos:
        estado = f"{p['stock_kg']:g} kg" if p["stock_kg"] > 0 else "agotado ❌"
        lineas.append(f"• *{p['nombre']}* — {p['precio_kg']:.2f} €/kg  ({estado})")
    await update.message.reply_text("\n".join(lineas), parse_mode="Markdown")


async def ofertas(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tid = db.get_cliente_tienda(update.effective_chat.id)
    if not tid:
        await update.message.reply_text("Primero elige una carnicería con /tiendas.")
        return
    oferta = db.ultima_oferta(tid)
    if oferta:
        t = db.get_tienda(tid)
        await update.message.reply_text(f"📣 {t['nombre'].upper()}\n\n{oferta['texto']}")
    else:
        await update.message.reply_text("Tu carnicería no tiene ofertas ahora mismo.")


# --------------------------------------------------------------- valorar ---

async def historial(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Muestra los pedidos anteriores del cliente (todas las carnicerías)."""
    pedidos = db.pedidos_de_cliente(update.effective_chat.id)
    if not pedidos:
        await update.message.reply_text(
            "Todavía no has hecho ningún pedido. Empieza con /tiendas y /pedir. 🥩"
        )
        return
    lineas = ["🧾 *Tus pedidos*\n"]
    for p in pedidos:
        fecha = (p["created_at"] or "")[:10]  # AAAA-MM-DD
        try:
            a, m, d = fecha.split("-")
            fecha = f"{d}/{m}/{a}"
        except ValueError:
            pass
        total = p["cantidad_kg"] * p["precio_kg"]
        estado = "✅ listo" if p["estado"] == "listo" else "⏳ pendiente"
        lineas.append(
            f"• {fecha} · {p['cantidad_kg']:g} kg {p['producto_nombre']} "
            f"en {p['tienda']} — {total:.2f} € ({estado})"
        )
    await update.message.reply_text("\n".join(lineas), parse_mode="Markdown")


async def valorar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tid = db.get_cliente_tienda(update.effective_chat.id)
    if not tid:
        await update.message.reply_text("Primero elige una carnicería con /tiendas.")
        return
    t = db.get_tienda(tid)
    fila = [InlineKeyboardButton("⭐" * n, callback_data=f"estrellas:{n}") for n in range(1, 6)]
    await update.message.reply_text(
        f"¿Cómo valoras *{t['nombre']}*? Pulsa las estrellas.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[b] for b in fila]),
    )


async def valorar_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    tid = db.get_cliente_tienda(query.message.chat_id)
    if not tid:
        await query.edit_message_text("Primero elige una carnicería con /tiendas.")
        return
    estrellas = int(query.data.split(":", 1)[1])
    db.guardar_resena(tid, query.message.chat_id, estrellas)
    await query.edit_message_text(f"¡Gracias por tu valoración! {'⭐' * estrellas}")


# --------------------------- conversación de pedido (carrito con botones) ---

def _carrito(context):
    return context.user_data.setdefault("carrito", [])


def _cant_en_carrito(carrito, producto_id):
    return sum(l["cantidad_kg"] for l in carrito if l["producto_id"] == producto_id)


def _teclado_seleccion(tid, carrito):
    botones = []
    for p in db.get_productos(tid, solo_con_stock=True):
        disponible = p["stock_kg"] - _cant_en_carrito(carrito, p["id"])
        if disponible <= 0:
            continue
        botones.append([InlineKeyboardButton(
            f"{p['nombre']} · {p['precio_kg']:.2f} €/kg", callback_data=f"prod:{p['id']}")])
    fila = []
    if carrito:
        fila.append(InlineKeyboardButton("✅ Finalizar", callback_data="finalizar"))
    fila.append(InlineKeyboardButton("❌ Cancelar", callback_data="cancelar"))
    botones.append(fila)
    return InlineKeyboardMarkup(botones)


def _texto_carrito(carrito):
    if not carrito:
        return ""
    lineas = ["🛒 *Tu pedido:*"]
    total = 0.0
    for l in carrito:
        sub = l["cantidad_kg"] * l["precio_kg"]
        total += sub
        lineas.append(f"• {l['cantidad_kg']:g} kg {l['nombre']} — {sub:.2f} €")
    lineas.append(f"*Total: {total:.2f} €*")
    return "\n".join(lineas)


async def pedir(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tid = db.get_cliente_tienda(update.effective_chat.id)
    if not tid:
        await update.message.reply_text(
            "Antes de pedir, elige una carnicería con /tiendas 🏪"
        )
        return ConversationHandler.END
    if not db.get_productos(tid, solo_con_stock=True):
        await update.message.reply_text("Esta carnicería no tiene productos disponibles ahora. 😔")
        return ConversationHandler.END

    context.user_data["carrito"] = []
    context.user_data["tienda_id"] = tid
    t = db.get_tienda(tid)
    await update.message.reply_text(
        f"Pedido en *{t['nombre']}*. ¿Qué quieres? (podrás añadir más)",
        parse_mode="Markdown",
        reply_markup=_teclado_seleccion(tid, []),
    )
    return PRODUCTO


async def elegir_producto(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    producto_id = int(query.data.split(":", 1)[1])
    prod = db.get_producto(producto_id)
    carrito = _carrito(context)
    disponible = (prod["stock_kg"] - _cant_en_carrito(carrito, producto_id)) if prod else 0
    if prod is None or disponible <= 0:
        await query.edit_message_text("Ese producto ya no está disponible. Usa /pedir de nuevo.")
        return ConversationHandler.END
    context.user_data["producto"] = prod
    await query.edit_message_text(
        f"Has elegido *{prod['nombre']}* ({prod['precio_kg']:.2f} €/kg).\n"
        f"Disponible: {disponible:g} kg.\n\n¿Cuántos kilos? (ej. 1, 0.5, 2.5)",
        parse_mode="Markdown",
    )
    return CANTIDAD


async def recibir_cantidad(update: Update, context: ContextTypes.DEFAULT_TYPE):
    texto = update.message.text.strip().replace(",", ".")
    try:
        cantidad = float(texto)
    except ValueError:
        await update.message.reply_text("Escribe un número, por ejemplo 1.5")
        return CANTIDAD
    if cantidad <= 0:
        await update.message.reply_text("La cantidad debe ser mayor que cero.")
        return CANTIDAD

    prod = context.user_data["producto"]
    carrito = _carrito(context)
    actual = db.get_producto(prod["id"])
    disponible = (actual["stock_kg"] - _cant_en_carrito(carrito, prod["id"])) if actual else 0
    if disponible < cantidad:
        await update.message.reply_text(
            f"Solo quedan {disponible:g} kg de {prod['nombre']}. Dime una cantidad menor."
        )
        return CANTIDAD

    carrito.append({
        "producto_id": prod["id"], "nombre": prod["nombre"],
        "precio_kg": prod["precio_kg"], "cantidad_kg": cantidad,
    })
    await update.message.reply_text(
        f"Añadido: {cantidad:g} kg de {prod['nombre']}. ✅\n\n{_texto_carrito(carrito)}\n\n"
        "¿Añadir algo más o finalizar?",
        parse_mode="Markdown",
        reply_markup=_teclado_seleccion(context.user_data["tienda_id"], carrito),
    )
    return PRODUCTO


async def finalizar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    carrito = _carrito(context)
    if not carrito:
        await query.edit_message_text("Tu pedido está vacío. Usa /pedir para empezar.")
        return ConversationHandler.END

    guardado = db.get_cliente_nombre(query.message.chat_id)
    if guardado:
        context.user_data["cliente"] = guardado
        await query.edit_message_reply_markup(reply_markup=None)
        return await _mostrar_resumen(query.message, context)

    user = query.from_user
    nombre_sugerido = user.full_name if user else None
    await query.edit_message_reply_markup(reply_markup=None)
    if nombre_sugerido:
        context.user_data["nombre_sugerido"] = nombre_sugerido
        botones = InlineKeyboardMarkup(
            [[InlineKeyboardButton(f"Usar «{nombre_sugerido}»", callback_data="nombre_tg")]]
        )
        await query.message.reply_text(
            "¿A nombre de quién es el pedido? Escríbelo o pulsa el botón.", reply_markup=botones)
    else:
        await query.message.reply_text("¿A nombre de quién es el pedido?")
    return NOMBRE


async def recibir_nombre_texto(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["cliente"] = update.message.text.strip()
    db.guardar_cliente(update.message.chat_id, context.user_data["cliente"])
    return await _mostrar_resumen(update.message, context)


async def recibir_nombre_boton(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    context.user_data["cliente"] = context.user_data.get("nombre_sugerido", "Cliente")
    db.guardar_cliente(query.message.chat_id, context.user_data["cliente"])
    await query.edit_message_reply_markup(reply_markup=None)
    return await _mostrar_resumen(query.message, context)


async def _mostrar_resumen(message, context: ContextTypes.DEFAULT_TYPE):
    carrito = _carrito(context)
    cliente = context.user_data["cliente"]
    botones = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Confirmar", callback_data="confirmar"),
        InlineKeyboardButton("❌ Cancelar", callback_data="cancelar"),
    ]])
    await message.reply_text(
        f"*Resumen del pedido de {cliente}*\n\n{_texto_carrito(carrito)}\n\n¿Confirmas?",
        parse_mode="Markdown", reply_markup=botones,
    )
    return CONFIRMAR


async def confirmar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    carrito = _carrito(context)
    cliente = context.user_data.get("cliente", "Cliente")
    tid = context.user_data.get("tienda_id") or db.get_cliente_tienda(query.message.chat_id)

    registrados, fallos = [], []
    for linea in carrito:
        ok, dato = db.crear_pedido(
            tienda_id=tid, cliente=cliente, producto_id=linea["producto_id"],
            cantidad_kg=linea["cantidad_kg"], chat_id=query.message.chat_id,
        )
        if ok:
            registrados.append(f"• {linea['cantidad_kg']:g} kg {linea['nombre']} (nº {dato})")
        else:
            fallos.append(f"• {linea['nombre']}: solo quedaban {dato:g} kg")

    partes = []
    estrellas_kb = None
    if registrados:
        partes.append("✅ ¡Pedido registrado a nombre de " + cliente + "!\n" + "\n".join(registrados)
                      + "\n\nTe avisaremos cuando esté listo. ¡Gracias! 🥩")
        # Valoración en un solo paso: ¿cuántas estrellas? y ya.
        partes.append("¿Cómo valoras la carnicería?")
        estrellas_kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton(f"{n}⭐", callback_data=f"estrellas:{n}") for n in range(1, 6)]]
        )
    if fallos:
        partes.append("⚠️ Sin stock:\n" + "\n".join(fallos))
    if not partes:
        partes.append("El pedido estaba vacío.")
    await query.edit_message_text("\n\n".join(partes), reply_markup=estrellas_kb)
    context.user_data.clear()
    return ConversationHandler.END


async def cancelar_boton(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    await query.edit_message_text("Pedido cancelado. Cuando quieras, usa /pedir.")
    context.user_data.clear()
    return ConversationHandler.END


async def cancelar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("Pedido cancelado. Cuando quieras, usa /pedir.")
    return ConversationHandler.END


# --------------------------------------------------- chat natural con IA ---

async def chat_ia(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.text:
        return
    if not config.ai_habilitada():
        await msg.reply_text(
            "Elige carnicería con /tiendas, busca lo más barato con /buscar, o pide con /pedir. 🥩"
        )
        return

    tid = db.get_cliente_tienda(msg.chat_id)
    if not tid:
        await msg.reply_text("Primero elige una carnicería con /tiendas.")
        return

    historia = context.chat_data.setdefault("historia_ia", [])
    sesion = context.chat_data.get("sesion_ia")
    if sesion is None or sesion.chat_id != msg.chat_id or sesion.tienda_id != tid:
        sesion = ai.Sesion(msg.chat_id, tid)
        context.chat_data["sesion_ia"] = sesion
        historia.clear()
    historia.append({"role": "user", "content": msg.text})

    await context.bot.send_chat_action(chat_id=msg.chat_id, action=ChatAction.TYPING)
    try:
        respuesta = await asyncio.to_thread(ai.responder, historia, sesion)
    except Exception as e:  # noqa: BLE001
        log.error("Error en el asistente IA: %s", e)
        await msg.reply_text("Uy, problema técnico con el asistente. Usa /pedir.")
        return
    await msg.reply_text(respuesta)


# ------------------------------------------------------ registro + errores ---

async def _registrar_y_log(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat is not None:
        try:
            db.registrar_cliente(chat.id)
        except Exception as e:  # noqa: BLE001
            log.warning("No se pudo registrar el cliente %s: %s", chat.id, e)
    if update.message and update.message.text:
        log.info("MENSAJE de chat %s: %r", update.message.chat_id, update.message.text)
    elif update.callback_query:
        log.info("BOTÓN de chat %s: %r", update.callback_query.message.chat_id,
                 update.callback_query.data)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    log.error("Error procesando update: %s", context.error)
    try:
        if isinstance(update, Update) and update.message:
            await update.message.reply_text("Uy, problema técnico. Inténtalo de nuevo.")
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------- arranque ---

def construir_app():
    """Crea la Application del bot con todos sus handlers registrados."""
    app = Application.builder().token(config.TELEGRAM_BOT_TOKEN).build()

    conv_pedido = ConversationHandler(
        entry_points=[CommandHandler("pedir", pedir)],
        states={
            PRODUCTO: [
                CallbackQueryHandler(elegir_producto, pattern=r"^prod:\d+$"),
                CallbackQueryHandler(finalizar, pattern=r"^finalizar$"),
                CallbackQueryHandler(cancelar_boton, pattern=r"^cancelar$"),
            ],
            CANTIDAD: [MessageHandler(filters.TEXT & ~filters.COMMAND, recibir_cantidad)],
            NOMBRE: [
                CallbackQueryHandler(recibir_nombre_boton, pattern=r"^nombre_tg$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, recibir_nombre_texto),
            ],
            CONFIRMAR: [
                CallbackQueryHandler(confirmar, pattern=r"^confirmar$"),
                CallbackQueryHandler(cancelar_boton, pattern=r"^cancelar$"),
            ],
        },
        fallbacks=[CommandHandler("cancelar", cancelar)],
    )

    app.add_handler(TypeHandler(Update, _registrar_y_log), group=-1)
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("tiendas", tiendas))
    app.add_handler(CommandHandler("seguidas", seguidas))
    app.add_handler(CommandHandler("catalogo", catalogo))
    app.add_handler(CommandHandler("ofertas", ofertas))
    app.add_handler(CommandHandler("historial", historial))
    app.add_handler(CommandHandler("valorar", valorar))
    app.add_handler(CommandHandler("buscar", buscar))
    app.add_handler(CallbackQueryHandler(elegir_tienda, pattern=r"^tienda:\d+$"))
    app.add_handler(CallbackQueryHandler(buscar_cb, pattern=r"^busca:"))
    app.add_handler(CallbackQueryHandler(dejar_seguir_cb, pattern=r"^dejar:\d+$"))
    app.add_handler(CallbackQueryHandler(valorar_cb, pattern=r"^estrellas:\d$"))
    app.add_handler(conv_pedido)
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, chat_ia))
    app.add_error_handler(on_error)
    return app


def main():
    """Arranque normal en local: crea la BD y hace polling (proceso propio)."""
    db.init_db()
    if not config.TELEGRAM_BOT_TOKEN:
        raise SystemExit("Falta TELEGRAM_BOT_TOKEN. Configúralo en .env (lo da @BotFather).")
    log.info("Bot multi-tienda iniciado (IA %s).",
             "activada" if config.ai_habilitada() else "desactivada")
    construir_app().run_polling(allowed_updates=Update.ALL_TYPES)


def iniciar_en_hilo():
    """Arranca el bot en un hilo aparte (para correr dentro del servicio web
    en el hosting). Se auto-reinicia si se cae por un fallo puntual."""
    if not config.TELEGRAM_BOT_TOKEN:
        log.warning("Sin TELEGRAM_BOT_TOKEN: el bot no se arranca.")
        return
    import time
    while True:
        try:
            asyncio.set_event_loop(asyncio.new_event_loop())
            log.info("Bot arrancado dentro del servicio web (hilo).")
            construir_app().run_polling(
                allowed_updates=Update.ALL_TYPES, stop_signals=None, close_loop=False
            )
            log.warning("El bot se detuvo solo; reintentando en 15s...")
        except Exception as e:  # noqa: BLE001
            log.error("El bot cayó (%s); reintentando en 15s...", e)
        time.sleep(15)


if __name__ == "__main__":
    main()
