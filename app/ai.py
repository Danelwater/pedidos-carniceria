"""Asistente conversacional de la carnicería (Claude + tool use).

Idea clave: la IA SOLO interpreta lo que escribe el cliente y decide qué
herramienta llamar. El código de este módulo es quien ejecuta de verdad las
acciones contra la base de datos —consultar catálogo, comprobar stock, calcular
precios y registrar pedidos—, así que la IA nunca inventa stock ni importes.

El bucle de herramientas ("agentic loop") es manual para tener control total:
llamamos a la API, si Claude pide una herramienta la ejecutamos y le devolvemos
el resultado, y repetimos hasta que Claude da su respuesta final al cliente.
"""
import json
import logging
import unicodedata

from . import config, db

log = logging.getLogger("carniceria.ai")

# Cliente de Anthropic creado de forma perezosa (así el import no falla sin key).
_cliente = None


def _get_cliente():
    global _cliente
    if _cliente is None:
        import anthropic  # import local: solo se necesita si hay IA
        _cliente = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    return _cliente


# --------------------------------------------------------------- sesión ---

class Sesion:
    """Estado de una conversación: quién es y qué lleva en el carrito.

    El carrito vive en memoria durante la charla; solo se vuelca a la base de
    datos (descontando stock) cuando se confirma el pedido.
    """

    def __init__(self, chat_id, tienda_id):
        self.chat_id = chat_id
        self.tienda_id = tienda_id
        self.carrito = []  # lista de {producto_id, nombre, precio_kg, cantidad_kg}

    def cantidad_en_carrito(self, producto_id):
        return sum(
            l["cantidad_kg"] for l in self.carrito if l["producto_id"] == producto_id
        )


# --------------------------------------------------- utilidades internas ---

def _normalizar(texto):
    """minúsculas y sin acentos, para comparar nombres de forma tolerante."""
    texto = unicodedata.normalize("NFKD", texto.lower())
    return "".join(c for c in texto if not unicodedata.combining(c)).strip()


def _buscar_producto(nombre, tienda_id):
    """Empareja un nombre escrito por el cliente con un producto del catálogo
    de su tienda. Devuelve (producto, None) o (None, [candidatos])."""
    productos = [p for p in db.get_productos(tienda_id) if p.get("activo", 1)]
    objetivo = _normalizar(nombre)

    # 1) Coincidencia exacta normalizada.
    for p in productos:
        if _normalizar(p["nombre"]) == objetivo:
            return p, None

    # 2) El nombre del cliente está contenido en el del producto o al revés
    #    (ej. "ternera" -> "Filetes de ternera", "lomo cerdo" -> "Lomo de cerdo").
    palabras = [w for w in objetivo.split() if len(w) > 2]
    coincidencias = []
    for p in productos:
        pn = _normalizar(p["nombre"])
        if objetivo in pn or pn in objetivo:
            coincidencias.append(p)
        elif palabras and all(w in pn for w in palabras):
            coincidencias.append(p)

    if len(coincidencias) == 1:
        return coincidencias[0], None
    if len(coincidencias) > 1:
        return None, coincidencias
    return None, productos  # nada encaja: devolvemos todo el catálogo como ayuda


# ------------------------------------------------------------ herramientas ---
# Esquemas que ve Claude. Las descripciones le dicen CUÁNDO usar cada una.

TOOLS = [
    {
        "name": "ver_catalogo",
        "description": (
            "Consulta el catálogo actual con productos, precio por kilo y stock "
            "disponible. Úsala siempre que el cliente pregunte qué hay, precios o "
            "disponibilidad, antes de dar cualquier dato: nunca inventes productos "
            "ni precios."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "historial_cliente",
        "description": (
            "Devuelve los productos que este cliente ha pedido otras veces, para "
            "poder sugerirle 'lo de siempre'. Úsala si el cliente pide una "
            "recomendación, dice 'lo de siempre' o quieres personalizar el saludo."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "agregar_al_carrito",
        "description": (
            "Añade una cantidad (en kilos) de un producto al pedido en curso. "
            "Comprueba el stock automáticamente. Úsala cuando el cliente diga qué "
            "quiere y cuánto. Si no dice la cantidad, pregúntasela antes."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "producto": {
                    "type": "string",
                    "description": "Nombre del producto tal y como lo dijo el cliente.",
                },
                "cantidad_kg": {
                    "type": "number",
                    "description": "Cantidad en kilogramos (ej. 0.5, 1, 2.5).",
                },
            },
            "required": ["producto", "cantidad_kg"],
        },
    },
    {
        "name": "quitar_del_carrito",
        "description": "Quita un producto del pedido en curso.",
        "input_schema": {
            "type": "object",
            "properties": {
                "producto": {"type": "string", "description": "Producto a quitar."}
            },
            "required": ["producto"],
        },
    },
    {
        "name": "ver_carrito",
        "description": "Muestra el pedido en curso con líneas y total. Úsala para repasar antes de confirmar.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "guardar_nombre_cliente",
        "description": (
            "Guarda el nombre del cliente para el pedido y para futuras veces. "
            "Úsala en cuanto sepas su nombre."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "nombre": {"type": "string", "description": "Nombre del cliente."}
            },
            "required": ["nombre"],
        },
    },
    {
        "name": "confirmar_pedido",
        "description": (
            "Registra definitivamente el pedido en curso (descuenta stock). Úsala "
            "solo cuando el cliente confirme y haya al menos un producto en el "
            "carrito. Necesita saber el nombre del cliente."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
]


def _tool_ver_catalogo(entrada, sesion):
    productos = [p for p in db.get_productos(sesion.tienda_id) if p.get("activo", 1)]
    return {
        "productos": [
            {
                "nombre": p["nombre"],
                "precio_kg": p["precio_kg"],
                "stock_kg": p["stock_kg"],
                "disponible": p["stock_kg"] > 0,
            }
            for p in productos
        ]
    }


def _tool_historial(entrada, sesion):
    hist = db.historial_cliente(sesion.chat_id, sesion.tienda_id)
    if not hist:
        return {"historial": [], "nota": "El cliente no tiene pedidos anteriores."}
    return {"historial": hist}


def _tool_agregar(entrada, sesion):
    nombre = entrada.get("producto", "")
    cantidad = entrada.get("cantidad_kg")
    if not isinstance(cantidad, (int, float)) or cantidad <= 0:
        return {"error": "La cantidad debe ser un número de kilos mayor que cero."}

    prod, candidatos = _buscar_producto(nombre, sesion.tienda_id)
    if prod is None:
        opciones = [c["nombre"] for c in candidatos][:6]
        return {
            "error": f"No tengo claro qué producto es '{nombre}'.",
            "sugerencias": opciones,
        }

    # Stock disponible teniendo en cuenta lo que ya lleva en el carrito.
    disponible = prod["stock_kg"] - sesion.cantidad_en_carrito(prod["id"])
    if cantidad > disponible:
        return {
            "error": "No hay stock suficiente.",
            "producto": prod["nombre"],
            "disponible_kg": max(disponible, 0),
        }

    sesion.carrito.append(
        {
            "producto_id": prod["id"],
            "nombre": prod["nombre"],
            "precio_kg": prod["precio_kg"],
            "cantidad_kg": float(cantidad),
        }
    )
    return {
        "ok": True,
        "anadido": f"{cantidad:g} kg de {prod['nombre']}",
        "subtotal": round(cantidad * prod["precio_kg"], 2),
        "carrito": _resumen_carrito(sesion),
    }


def _tool_quitar(entrada, sesion):
    nombre = entrada.get("producto", "")
    prod, _ = _buscar_producto(nombre, sesion.tienda_id)
    objetivo_id = prod["id"] if prod else None
    antes = len(sesion.carrito)
    sesion.carrito = [
        l for l in sesion.carrito
        if not (l["producto_id"] == objetivo_id or _normalizar(l["nombre"]) == _normalizar(nombre))
    ]
    if len(sesion.carrito) == antes:
        return {"error": f"No encontré '{nombre}' en el pedido."}
    return {"ok": True, "carrito": _resumen_carrito(sesion)}


def _tool_ver_carrito(entrada, sesion):
    return {"carrito": _resumen_carrito(sesion)}


def _tool_guardar_nombre(entrada, sesion):
    nombre = (entrada.get("nombre") or "").strip()
    if not nombre:
        return {"error": "Nombre vacío."}
    db.guardar_cliente(sesion.chat_id, nombre)
    return {"ok": True, "nombre": nombre}


def _tool_confirmar(entrada, sesion):
    if not sesion.carrito:
        return {"error": "El carrito está vacío; no hay nada que confirmar."}

    cliente = db.get_cliente_nombre(sesion.chat_id)
    if not cliente:
        return {
            "error": "No sé a nombre de quién es el pedido.",
            "accion": "Pregunta el nombre y guárdalo con guardar_nombre_cliente antes de confirmar.",
        }

    registrados = []
    fallos = []
    for linea in sesion.carrito:
        ok, dato = db.crear_pedido(
            tienda_id=sesion.tienda_id,
            cliente=cliente,
            producto_id=linea["producto_id"],
            cantidad_kg=linea["cantidad_kg"],
            chat_id=sesion.chat_id,
        )
        if ok:
            registrados.append({"pedido_id": dato, "producto": linea["nombre"],
                                "cantidad_kg": linea["cantidad_kg"]})
        else:
            fallos.append({"producto": linea["nombre"], "disponible_kg": dato})

    sesion.carrito = []  # se vacía tras intentar registrar
    resultado = {"registrados": registrados, "cliente": cliente}
    if fallos:
        resultado["no_registrados_por_falta_de_stock"] = fallos
    return resultado


_DISPATCH = {
    "ver_catalogo": _tool_ver_catalogo,
    "historial_cliente": _tool_historial,
    "agregar_al_carrito": _tool_agregar,
    "quitar_del_carrito": _tool_quitar,
    "ver_carrito": _tool_ver_carrito,
    "guardar_nombre_cliente": _tool_guardar_nombre,
    "confirmar_pedido": _tool_confirmar,
}


def _resumen_carrito(sesion):
    lineas = [
        {
            "producto": l["nombre"],
            "cantidad_kg": l["cantidad_kg"],
            "precio_kg": l["precio_kg"],
            "subtotal": round(l["cantidad_kg"] * l["precio_kg"], 2),
        }
        for l in sesion.carrito
    ]
    total = round(sum(l["subtotal"] for l in lineas), 2)
    return {"lineas": lineas, "total": total}


def ejecutar_tool(nombre, entrada, sesion):
    """Ejecuta una herramienta y devuelve su resultado como texto (JSON)."""
    fn = _DISPATCH.get(nombre)
    if fn is None:
        return json.dumps({"error": f"herramienta desconocida: {nombre}"})
    try:
        return json.dumps(fn(entrada, sesion), ensure_ascii=False)
    except Exception as e:  # noqa: BLE001
        log.exception("Error en herramienta %s", nombre)
        return json.dumps({"error": f"fallo interno: {e}"}, ensure_ascii=False)


# ----------------------------------------------------------- system prompt ---

def _system_prompt(sesion):
    nombre = db.get_cliente_nombre(sesion.chat_id)
    saludo = f"Ya conoces al cliente: se llama {nombre}." if nombre else (
        "Aún no sabes el nombre del cliente; pídelo de forma natural cuando vaya "
        "a confirmar un pedido."
    )
    return (
        "Eres el asistente de una carnicería y atiendes a los clientes por chat. "
        "Hablas en español de España, con cercanía y trato de tú, de forma breve y "
        "clara. Ayudas a hacer pedidos de carne al peso (en kilos).\n\n"
        "Reglas importantes:\n"
        "- Usa SIEMPRE las herramientas para consultar catálogo, stock, precios y "
        "para registrar pedidos. Nunca te inventes productos, precios ni "
        "disponibilidad: si no lo sabes, consúltalo con una herramienta.\n"
        "- El cliente puede pedir varias cosas de golpe y con lenguaje natural "
        "('ponme medio kilo de lomo y dos filetes de ternera'). Interpreta y añade "
        "cada producto al carrito.\n"
        "- Un producto se vende al peso: si el cliente habla de piezas o unidades, "
        "sugiere una cantidad razonable en kilos y confírmala.\n"
        "- Antes de confirmar, repasa el pedido y el total con el cliente.\n"
        "- Cuando el cliente diga 'lo de siempre' o pida recomendación, mira su "
        "historial.\n"
        "- Tras confirmar, dile que le avisaremos cuando esté listo para recoger.\n\n"
        f"{saludo}"
    )


# --------------------------------------------------------------- respuesta ---

def responder(historia, sesion, max_iter=6):
    """Procesa el último mensaje del cliente y devuelve la respuesta del bot.

    `historia` es la lista de mensajes (formato Anthropic) de esta conversación;
    se modifica in situ añadiendo los turnos del asistente y de las herramientas,
    para que la memoria de la charla persista entre mensajes.
    """
    cliente = _get_cliente()
    system = _system_prompt(sesion)

    for _ in range(max_iter):
        resp = cliente.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=1024,
            system=system,
            tools=TOOLS,
            messages=historia,
        )
        # Guardamos el turno del asistente (texto + posibles tool_use).
        historia.append({"role": "assistant", "content": resp.content})

        if resp.stop_reason != "tool_use":
            # Respuesta final para el cliente: extraemos el texto.
            texto = "".join(b.text for b in resp.content if b.type == "text")
            return texto.strip() or "¿En qué te puedo ayudar?"

        # Ejecutamos todas las herramientas que ha pedido y devolvemos resultados.
        resultados = []
        for bloque in resp.content:
            if bloque.type == "tool_use":
                salida = ejecutar_tool(bloque.name, bloque.input, sesion)
                resultados.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": bloque.id,
                        "content": salida,
                    }
                )
        historia.append({"role": "user", "content": resultados})

    return ("Perdona, me he liado un poco. ¿Puedes repetirme qué quieres pedir?")
