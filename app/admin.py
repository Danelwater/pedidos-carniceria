"""Panel web multi-tienda (Flask).

Cada carnicero se registra (con un código de licencia), inicia sesión y solo ve
y gestiona SU tienda: pedidos, catálogo y oferta del día.
"""
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import (
    Flask, redirect, render_template, request, session, url_for
)

from . import config, db, mail, notify, push

app = Flask(__name__, template_folder="../templates", static_folder="../static")
app.secret_key = config.SECRET_KEY
# La sesión dura 60 días y es "permanente": NO se cierra al cerrar la app/navegador.
app.permanent_session_lifetime = timedelta(days=60)


@app.context_processor
def _valores_comunes():
    return {
        "MENSUALIDAD": config.MENSUALIDAD,
        "LICENCIA_PRECIO": config.LICENCIA_PRECIO,
        "invitado": bool(session.get("invitado") and not session.get("comprador_id")),
    }


@app.before_request
def _sesion_permanente():
    # Toda sesión activa se marca permanente (cookie con caducidad, no de sesión).
    session.permanent = True


def _numero(valor):
    if valor is None:
        return None
    try:
        n = float(valor.strip().replace(",", "."))
    except (ValueError, AttributeError):
        return None
    return n if n >= 0 else None


def _expira(form):
    """Fecha de caducidad de la oferta que envía el navegador (ISO). Devuelve el
    ISO en UTC si es válida y futura, o None si falta (no se puede lanzar sin ella)."""
    v = (form.get("expira_en") or "").strip()
    if not v:
        return None
    try:
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc)
    if dt <= datetime.now(timezone.utc):
        return None
    return dt.isoformat()


def login_requerido(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get("tienda_id"):
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return wrapper


def _tienda_actual():
    return db.get_tienda(session["tienda_id"])


def _es_mio_producto(pid):
    p = db.get_producto(pid)
    return p is not None and p["tienda_id"] == session.get("tienda_id")


# ---------------------------------------------------- inicio (dos roles) ---

@app.route("/")
def inicio():
    if session.get("tienda_id"):
        return redirect(url_for("panel"))
    return render_template("inicio.html")


@app.route("/como-funciona")
def como_funciona():
    return render_template("como_funciona.html")


@app.route("/web")
def web():
    """Web de presentación/venta del producto (para carnicerías)."""
    return render_template("web.html")


@app.route("/legal")
def legal():
    # Si no has puesto tus datos reales (siguen con corchetes), la página sale en
    # modo "pruebas" sin exponer nombre/DNI: solo un correo de contacto.
    configurado = not config.LEGAL_TITULAR.startswith("[")
    email = config.LEGAL_EMAIL if not config.LEGAL_EMAIL.startswith("[") else None
    return render_template(
        "legal.html",
        configurado=configurado, email=email,
        titular=config.LEGAL_TITULAR, nif=config.LEGAL_NIF, dir=config.LEGAL_DIR,
        hoy=datetime.now(timezone.utc).strftime("%d/%m/%Y"),
    )


@app.route("/tienda/<int:tid>")
def tienda_web(tid):
    """Página PÚBLICA de una carnicería (sin login): para compartir por WhatsApp,
    Instagram, QR... Cualquiera la ve; para pedir, crea cuenta."""
    db.revisar_revert(tid)
    t = db.get_tienda(tid)
    if not t or not t["activa"]:
        return redirect(url_for("inicio"))
    prods = db.get_productos(tid, solo_con_stock=True)
    grupos_d = {}
    for p in prods:
        grupos_d.setdefault(p["categoria"] or "Otros", []).append(p)
    grupos = sorted(grupos_d.items(), key=lambda kv: (kv[0] == "Otros", kv[0].lower()))
    base = request.url_root.rstrip("/")
    og_img = base + (url_for("portada", tid=tid) if db.get_portada(tid)
                     else url_for("static", filename="icon-512-v2.png"))
    return render_template(
        "tienda_web.html",
        tienda=t, grupos=grupos,
        mostrar_cats=len(grupos) > 1 or (grupos and grupos[0][0] != "Otros"),
        productos=prods, con_foto=db.ids_con_foto(tid),
        resenas=db.get_resenas(tid, 8), valoracion=db.media_valoracion(tid),
        avisos=db.get_avisos(tid, 5), oferta=db.ultima_oferta(tid),
        en_horario=db.esta_en_horario(t), horario=db.get_horario(t),
        dia_hoy=db._ahora_local().weekday(),
        tiene_portada=db.get_portada(tid) is not None,
        og_img=og_img, url_actual=base + url_for("tienda_web", tid=tid),
    )


# ----------------------------------------------- COMPRADOR (todo en la app) ---

def _web_id():
    """Identidad del comprador logueado, para enlazar sus pedidos/historial.
    El invitado (modo solo mirar) no tiene identidad real."""
    cid = session.get("comprador_id")
    return "user-%s" % cid if cid else "invitado"


def _es_invitado():
    return bool(session.get("invitado") and not session.get("comprador_id"))


def _comprador_actual():
    """Datos del comprador, o un placeholder si es invitado (solo mirar)."""
    cid = session.get("comprador_id")
    if cid:
        return db.get_comprador(cid)
    return {"nombre": "Invitado", "email": "", "premium": 0}


def _carrito():
    return session.get("carrito", {"tienda_id": None, "lineas": []})


def _es_premium():
    """¿El comprador logueado es premium? (el invitado nunca)."""
    cid = session.get("comprador_id")
    c = db.get_comprador(cid) if cid else None
    return bool(c and c.get("premium"))


def _precio_premium(precio_base, tienda, es_prem):
    """Aplica el % de descuento premium de la tienda si el cliente es premium."""
    pct = (tienda or {}).get("premium_desc") or 0
    if es_prem and pct:
        return round(precio_base * (1 - pct / 100.0), 2)
    return round(precio_base, 2)


def comprador_requerido(f):
    """Permite navegar: comprador de verdad O invitado (modo solo mirar)."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get("comprador_id") and not session.get("invitado"):
            return redirect(url_for("comprador_entrar"))
        return f(*args, **kwargs)
    return wrapper


def comprador_real(f):
    """Exige una cuenta de verdad (no invitado) para acciones: pedir, pagar,
    valorar, suscripciones, perfil... El invitado solo puede mirar."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get("comprador_id"):
            if session.get("invitado"):
                return redirect(url_for("comprador_entrar", crear=1))
            return redirect(url_for("comprador_entrar"))
        return f(*args, **kwargs)
    return wrapper


@app.route("/comprador/invitado")
def entrar_invitado():
    """Entra en modo 'solo mirar': ver tiendas, productos y reseñas, sin pedir
    ni comentar ni pagar. Para revisar la app sin cuenta."""
    session["invitado"] = True
    session.pop("comprador_id", None)
    session.permanent = True
    return redirect(url_for("comprador"))


@app.route("/comprador/registro", methods=["GET", "POST"])
def comprador_registro():
    db.init_db()
    if request.method == "POST":
        f = request.form
        if not f.get("acepto"):
            return render_template("comprador_auth.html", modo="registro", datos=f,
                                   error="Debes aceptar la política de privacidad.")
        ok, res = db.crear_comprador(
            (f.get("nombre") or "").strip(),
            (f.get("email") or "").strip().lower(),
            f.get("password") or "",
        )
        if ok:
            session["comprador_id"] = res
            session.permanent = True
            return redirect(url_for("comprador"))
        return render_template("comprador_auth.html", modo="registro", error=res, datos=f)
    return render_template("comprador_auth.html", modo="registro")


@app.route("/comprador/entrar", methods=["GET", "POST"])
def comprador_entrar():
    db.init_db()
    if request.method == "POST":
        c = db.login_comprador(
            (request.form.get("email") or "").strip().lower(),
            request.form.get("password") or "",
        )
        if c:
            session["comprador_id"] = c["id"]
            session.permanent = True
            return redirect(url_for("comprador"))
        return render_template("comprador_auth.html", modo="entrar", error="Email o contraseña incorrectos.")
    return render_template("comprador_auth.html", modo="entrar")


@app.route("/comprador/salir")
def comprador_salir():
    session.pop("comprador_id", None)
    session.pop("carrito", None)
    session.pop("invitado", None)
    return redirect(url_for("comprador_entrar"))


@app.route("/comprador/perfil")
@comprador_real
def perfil():
    return render_template(
        "perfil.html",
        comprador=db.get_comprador(session["comprador_id"]),
        ok=request.args.get("ok"),
        err=request.args.get("err"),
    )


@app.route("/comprador/perfil/nombre", methods=["POST"])
@comprador_real
def perfil_nombre():
    db.actualizar_comprador(session["comprador_id"], request.form.get("nombre"))
    return redirect(url_for("perfil", ok="nombre"))


@app.route("/comprador/perfil/password", methods=["POST"])
@comprador_real
def perfil_password():
    actual = request.form.get("actual") or ""
    nueva = request.form.get("nueva") or ""
    if not db.password_comprador_ok(session["comprador_id"], actual):
        return redirect(url_for("perfil", err="pass"))
    if len(nueva) < 4:
        return redirect(url_for("perfil", err="corta"))
    db.cambiar_password_comprador(session["comprador_id"], nueva)
    return redirect(url_for("perfil", ok="pass"))


@app.route("/comprador")
@comprador_requerido
def comprador():
    """Home del comprador: lista de carnicerías."""
    db.generar_pedidos_recurrentes()  # crea los pedidos recurrentes que toquen hoy
    return render_template(
        "comprador.html",
        tiendas=db.get_tiendas_activas(),
        portadas=db.tiendas_con_portada(),
        comprador=_comprador_actual(),
    )


@app.route("/comprador/premium", methods=["GET", "POST"])
@comprador_real
def premium():
    """Alta/baja del servicio premium (pago simulado). Da descuentos premium en
    las tiendas que los ofrecen y PRIORIDAD de stock cuando queda poco."""
    cid = session["comprador_id"]
    if request.method == "POST":
        activar = request.form.get("accion") == "alta"
        db.set_comprador_premium(cid, activar)
        return redirect(url_for("premium", hecho=1))
    return render_template(
        "premium.html",
        comprador=db.get_comprador(cid),
        precio_premium=config.PREMIUM_PRECIO,
        hecho=request.args.get("hecho"),
    )


@app.route("/comprador/buscar")
@comprador_requerido
def buscar():
    """Busca un producto en todas las carnicerías, del más barato al más caro."""
    q = (request.args.get("q") or "").strip()
    resultados = db.buscar_producto_en_tiendas(q) if q else []
    return render_template(
        "buscar.html", q=q, resultados=resultados,
        comprador=_comprador_actual(),
    )


@app.route("/push/clave")
def push_clave():
    """Clave pública VAPID para que el navegador se suscriba (o vacío si está off)."""
    return {"key": config.VAPID_PUBLIC_KEY if config.push_habilitado() else ""}


@app.route("/push/suscribir", methods=["POST"])
@comprador_real
def push_suscribir():
    d = request.get_json(silent=True) or {}
    keys = d.get("keys") or {}
    endpoint = d.get("endpoint")
    if endpoint and keys.get("p256dh") and keys.get("auth"):
        db.guardar_push_sub(_web_id(), endpoint, keys["p256dh"], keys["auth"])
        return {"ok": True}
    return {"ok": False}, 400


@app.route("/push/baja", methods=["POST"])
@comprador_real
def push_baja():
    d = request.get_json(silent=True) or {}
    if d.get("endpoint"):
        db.borrar_push_sub(d["endpoint"])
    return {"ok": True}


@app.route("/comprador/mapa")
@comprador_requerido
def mapa():
    """Mapa con todas las carnicerías que tienen ubicación."""
    import json as _json
    tiendas = db.tiendas_para_mapa()
    return render_template(
        "mapa.html",
        tiendas=tiendas,
        tiendas_json=_json.dumps([{
            "id": t["id"], "nombre": t["nombre"], "dir": t["direccion"],
            "lat": t["lat"], "lng": t["lng"], "abierta": t["abierta"],
        } for t in tiendas]),
    )


@app.route("/c/<int:tid>")
@comprador_requerido
def tienda_publica(tid):
    db.revisar_revert(tid)
    t = db.get_tienda(tid)
    if not t or not t["activa"]:
        return redirect(url_for("comprador"))
    car = _carrito()
    mismo = car.get("tienda_id") == tid
    n_carrito = sum(l["cantidad"] for l in car["lineas"]) if mismo else 0
    # kg ya reservados en el carrito por producto, para restarlos del stock visible.
    reservado = {}
    if mismo:
        for l in car["lineas"]:
            reservado[l["producto_id"]] = reservado.get(l["producto_id"], 0) + l["cantidad"]
    # Agrupa los productos por categoría (los sin categoría van a "Otros").
    prods = db.get_productos(tid, solo_con_stock=True)
    grupos_d = {}
    for p in prods:
        grupos_d.setdefault(p["categoria"] or "Otros", []).append(p)
    grupos = sorted(grupos_d.items(), key=lambda kv: (kv[0] == "Otros", kv[0].lower()))
    mostrar_cats = len(grupos) > 1 or (grupos and grupos[0][0] != "Otros")
    return render_template(
        "tienda_publica.html",
        tienda=t,
        productos=prods,
        grupos=grupos,
        mostrar_cats=mostrar_cats,
        reservado=reservado,
        otros=db.reservas_de_otros(tid, _web_id()),
        firme_otros=db.reservas_firmes_de_otros(tid, _web_id()),
        es_premium=_es_premium(),
        con_foto=db.ids_con_foto(tid),
        oferta=db.ultima_oferta(tid),
        resenas=db.get_resenas(tid, 8),
        valoracion=db.media_valoracion(tid),
        avisos=db.get_avisos(tid, 5),
        en_horario=db.esta_en_horario(t),
        fidelidad=db.get_fidelidad(tid, _web_id()),
        tiene_portada=db.get_portada(tid) is not None,
        horario=db.get_horario(t),
        dia_hoy=db._ahora_local().weekday(),
        n_carrito=n_carrito,
    )


@app.route("/c/<int:tid>/valorar", methods=["POST"])
@comprador_real
def valorar_web(tid):
    estrellas = request.form.get("estrellas", type=int)
    comentario = request.form.get("comentario")
    if estrellas and 1 <= estrellas <= 5 and db.get_tienda(tid):
        res = _imagen_a_base64(request.files.get("foto"), max_px=900)
        foto = ("data:%s;base64,%s" % (res[1], res[0])) if res else None
        db.guardar_resena(tid, _web_id(), estrellas, comentario, foto=foto)
    return redirect(url_for("tienda_publica", tid=tid))


@app.route("/resena/<int:resena_id>/foto")
def resena_foto(resena_id):
    import base64
    from flask import Response
    datos = db.get_resena_foto(resena_id)
    if not datos:
        return redirect(url_for("static", filename="icon-192-v2.png"))
    # Guardada como data URI: separamos mime y base64.
    try:
        cab, b64 = datos.split(",", 1)
        mime = cab.split(";")[0].replace("data:", "") or "image/jpeg"
    except ValueError:
        mime, b64 = "image/jpeg", datos
    return Response(base64.b64decode(b64), mimetype=mime,
                    headers={"Cache-Control": "public, max-age=86400"})


@app.route("/c/repetir/<int:pedido_id>", methods=["POST"])
@comprador_real
def repetir_pedido(pedido_id):
    p = db.get_pedido(pedido_id)
    if not p or p["chat_id"] != _web_id():
        return redirect(url_for("mis_pedidos"))
    prod = db.get_producto(p["producto_id"])
    if prod and prod["stock_kg"] >= p["cantidad_kg"]:
        premium = _es_premium()
        tienda = db.get_tienda(p["tienda_id"])
        car = _carrito()
        if car.get("tienda_id") != p["tienda_id"]:
            car = {"tienda_id": p["tienda_id"], "lineas": []}
        car["lineas"].append({
            "producto_id": prod["id"], "nombre": prod["nombre"],
            "precio": _precio_premium(prod["precio_kg"], tienda, premium),
            "cantidad": p["cantidad_kg"], "unidad": prod.get("unidad", "kg"),
        })
        session["carrito"] = car
        db.sincronizar_reservas(car["tienda_id"], _web_id(), car["lineas"], firme=1 if premium else 0)
    return redirect(url_for("carrito"))


@app.route("/c/<int:tid>/agregar", methods=["POST"])
@comprador_real
def agregar_carrito(tid):
    pid = request.form.get("producto_id", type=int)
    cant = _numero(request.form.get("cantidad"))
    prod = db.get_producto(pid) if pid else None
    if prod and prod["tienda_id"] == tid and cant and cant > 0:
        premium = _es_premium()
        tienda = db.get_tienda(tid)
        car = _carrito()
        if car.get("tienda_id") != tid:
            car = {"tienda_id": tid, "lineas": []}  # un carrito por carnicería
        ya = sum(l["cantidad"] for l in car["lineas"] if l["producto_id"] == pid)
        # Disponible = stock - lo mío - lo reservado EN FIRME por otros (premium).
        firme_otros = db.reservas_firmes_de_otros(tid, _web_id()).get(pid, 0)
        disponible = prod["stock_kg"] - ya - firme_otros
        if cant <= disponible:
            car["lineas"].append({
                "producto_id": pid, "nombre": prod["nombre"],
                "precio": _precio_premium(prod["precio_kg"], tienda, premium),
                "cantidad": cant, "unidad": prod.get("unidad", "kg"),
            })
            session["carrito"] = car
            db.sincronizar_reservas(tid, _web_id(), car["lineas"], firme=1 if premium else 0)
            # Si queda poco de este producto, avisa a otros que lo tienen en su carrito.
            if prod["stock_kg"] - ya - cant <= 1.5:
                otros = db.web_ids_con_producto(tid, pid, _web_id())
                if otros:
                    push.notificar_varios(
                        otros, "⏳ ¡Se está agotando!",
                        "Queda poco de %s en %s, que tienes en el carrito. ¡Date prisa!" % (
                            prod["nombre"], tienda["nombre"]),
                        url="/c/%s" % tid,
                    )
    return redirect(url_for("tienda_publica", tid=tid))


@app.route("/c/carrito")
@comprador_requerido
def carrito():
    car = _carrito()
    if not car.get("lineas"):
        return render_template("carrito.html", car=None)
    total = sum(l["precio"] * l["cantidad"] for l in car["lineas"])
    tienda = db.get_tienda(car["tienda_id"])
    horas = db.franjas_horas_disponibles(tienda)
    # Quita las franjas que ya están llenas (límite por franja del carnicero).
    tope = tienda.get("max_por_franja") or 0
    if tope and horas:
        usados = db.pedidos_por_franja_hoy(tienda["id"])
        horas = [h for h in horas if usados.get(h, 0) < tope]
    return render_template(
        "carrito.html", car=car, tienda=tienda,
        total=total, comprador=_comprador_actual(),
        horas=horas,
        tiene_horario=bool(db.get_horario(tienda)),
    )


@app.route("/c/carrito/quitar/<int:idx>", methods=["POST"])
@comprador_real
def quitar_carrito(idx):
    car = _carrito()
    if 0 <= idx < len(car.get("lineas", [])):
        tid = car.get("tienda_id")
        car["lineas"].pop(idx)
        session["carrito"] = car
        if tid:
            if car["lineas"]:
                db.sincronizar_reservas(tid, _web_id(), car["lineas"], firme=1 if _es_premium() else 0)
            else:
                db.limpiar_reservas(tid, _web_id())
    return redirect(url_for("carrito"))


@app.route("/c/confirmar", methods=["POST"])
@comprador_real
def confirmar_web():
    car = _carrito()
    if not car.get("lineas"):
        return redirect(url_for("carrito"))
    nombre = db.get_comprador(session["comprador_id"])["nombre"]
    wid = _web_id()
    tid = car["tienda_id"]
    tienda = db.get_tienda(tid)
    hora = (request.form.get("hora_recogida") or "").strip()
    notas = (request.form.get("notas") or "").strip()
    # Pago: 'online' (simulado, queda pagado) u 'tienda' (paga al recoger).
    pago = "online" if request.form.get("pago") == "online" else "tienda"
    pagado = 1 if pago == "online" else 0
    # Si la tienda tiene horario, la hora de recogida debe caer en una franja
    # abierta (no se puede recoger con la tienda cerrada).
    horas_validas = db.franjas_horas_disponibles(tienda)
    if horas_validas and hora and hora not in horas_validas:
        hora = ""  # hora inválida: se ignora y el carnicero la fija luego
    # Si la franja se llenó entre medias (límite por franja), la dejamos sin hora.
    tope = tienda.get("max_por_franja") or 0
    if tope and hora and db.pedidos_por_franja_hoy(tid).get(hora, 0) >= tope:
        hora = ""
    registrados = 0
    fallidos = 0
    for l in car["lineas"]:
        ok, _ = db.crear_pedido(
            tienda_id=tid, cliente=nombre, producto_id=l["producto_id"],
            cantidad_kg=l["cantidad"], chat_id=wid,
            hora_recogida=hora, notas=notas, pago=pago, pagado=pagado,
            precio_kg=l.get("precio"),
        )
        if ok:
            registrados += 1
        else:
            fallidos += 1  # se quedó sin stock entre que lo añadió y confirmó
    db.limpiar_reservas(tid, wid)
    session["carrito"] = {"tienda_id": None, "lineas": []}
    return redirect(url_for("mis_pedidos", ok=registrados, fallidos=fallidos))


@app.route("/c/pedidos")
@comprador_requerido
def mis_pedidos():
    db.generar_pedidos_recurrentes()
    return render_template(
        "mis_pedidos.html",
        pedidos=db.pedidos_de_cliente(_web_id()),
        recurrentes=db.get_recurrentes_de_cliente(_web_id()),
        ok=request.args.get("ok"),
        fallidos=request.args.get("fallidos"),
    )


@app.route("/c/recurrente/crear", methods=["POST"])
@comprador_real
def crear_recurrente():
    """Convierte un pedido en recurrente indefinido. El pago online es
    obligatorio salvo que el carnicero haya eximido a este cliente."""
    p = db.get_pedido(request.form.get("pedido_id", type=int))
    if not p or p["chat_id"] != _web_id():
        return redirect(url_for("mis_pedidos"))
    cada = request.form.get("cada_dias", type=int) or 7
    exento = db.es_exento_pago(p["tienda_id"], _web_id())
    pago = "tienda" if exento else "online"  # recurrente: online obligatorio si no está exento
    db.crear_recurrente(
        tienda_id=p["tienda_id"], chat_id=_web_id(), cliente=p["cliente"],
        producto_id=p["producto_id"], cantidad_kg=p["cantidad_kg"],
        cada_dias=cada, hora=p["hora_recogida"], pago=pago,
    )
    return redirect(url_for("mis_pedidos"))


@app.route("/c/recurrente/<int:rec_id>/activo", methods=["POST"])
@comprador_real
def toggle_recurrente(rec_id):
    activar = request.form.get("activo") == "1"
    db.set_recurrente_activo(rec_id, _web_id(), activar)
    return redirect(url_for("mis_pedidos"))


@app.route("/c/ticket/<int:pedido_id>")
@comprador_requerido
def ticket(pedido_id):
    """Ticket digital de un pedido (solo el dueño del pedido puede verlo)."""
    p = db.get_pedido(pedido_id)
    if not p or p["chat_id"] != _web_id():
        return redirect(url_for("mis_pedidos"))
    return render_template(
        "ticket.html", pedido=p, tienda=db.get_tienda(p["tienda_id"]),
    )


# ------------------------------------------------------ registro / login ---

@app.route("/registro", methods=["GET", "POST"])
def registro():
    db.init_db()
    if request.method == "POST":
        f = request.form
        if not f.get("acepto"):
            return render_template("registro.html", datos=f,
                                   error="Debes aceptar la política de privacidad.")
        email = (f.get("email") or "").strip().lower()
        ok, resultado = db.crear_tienda(
            nombre=(f.get("nombre") or "").strip(),
            direccion=(f.get("direccion") or "").strip(),
            email=email,
            password=f.get("password") or "",
            licencia=(f.get("licencia") or "").strip(),
        )
        if ok:
            session["tienda_id"] = resultado
            # Si se registra con el email del dueño, va directo al panel del dueño.
            if config.OWNER_EMAIL and email == config.OWNER_EMAIL:
                return redirect(url_for("dueno"))
            return redirect(url_for("panel"))
        return render_template("registro.html", error=resultado, datos=f)
    # La licencia puede venir en la URL (desde la página de "licencia lista"),
    # así el usuario no tiene que copiarla a mano y no la pierde.
    return render_template("registro.html", licencia=request.args.get("licencia", ""))


@app.route("/login", methods=["GET", "POST"])
def login():
    db.init_db()
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        # Acceso del DUEÑO: con su email (OWNER_EMAIL) y la contraseña ADMIN_KEY
        # entra siempre al panel del dueño, exista o no una tienda con ese email.
        if (config.OWNER_EMAIL and config.ADMIN_KEY
                and email == config.OWNER_EMAIL and password == config.ADMIN_KEY):
            session["es_dueno"] = True
            session.pop("tienda_id", None)
            return redirect(url_for("dueno"))
        tienda = db.login_tienda(email, password)
        if tienda:
            session["tienda_id"] = tienda["id"]
            # Si es la cuenta del dueño de la plataforma, va al panel del dueño.
            if config.OWNER_EMAIL and tienda["email"].lower() == config.OWNER_EMAIL:
                session["es_dueno"] = True
                return redirect(url_for("dueno"))
            return redirect(url_for("panel"))
        return render_template("login.html", error="Email o contraseña incorrectos.")
    return render_template("login.html")


@app.route("/recuperar", methods=["GET", "POST"])
def recuperar():
    """Recuperar la contraseña de una carnicería con su código de licencia."""
    db.init_db()
    if request.method == "POST":
        f = request.form
        ok, motivo = db.recuperar_password_tienda(
            f.get("email"), f.get("licencia"), f.get("password") or "",
        )
        if ok:
            return render_template("recuperar.html", ok=True)
        return render_template("recuperar.html", error=motivo, datos=f)
    return render_template("recuperar.html")


@app.route("/recuperar-correo", methods=["GET", "POST"])
def recuperar_correo():
    """Recuperar contraseña por correo (compradores y carnicerías). Envía un enlace
    con un token temporal. No revela si el email existe o no."""
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        tipo = None
        if db.get_comprador_by_email(email):
            tipo = "comprador"
        elif db.tiene_tienda_email(email):
            tipo = "tienda"
        if tipo and config.email_habilitado():
            token = db.crear_reset_token(email, tipo)
            enlace = config.PUBLIC_URL_BASE.rstrip("/") + url_for("reset_password", token=token)
            mail.enviar_email(
                email, "Recupera tu contraseña · Carnicerías",
                "Hola,\n\nPara cambiar tu contraseña entra en este enlace (caduca en 2 horas):\n\n"
                "%s\n\nSi no has sido tú, ignora este correo." % enlace,
            )
        # Mensaje genérico siempre (no decimos si el email existe).
        return render_template("recuperar_correo.html", enviado=True,
                               sin_email=not config.email_habilitado())
    return render_template("recuperar_correo.html")


@app.route("/reset/<token>", methods=["GET", "POST"])
def reset_password(token):
    datos = db.get_reset_token(token)
    if not datos:
        return render_template("reset.html", invalido=True)
    if request.method == "POST":
        nueva = request.form.get("password") or ""
        if len(nueva) < 4:
            return render_template("reset.html", token=token, error="La contraseña debe tener al menos 4 caracteres.")
        if datos["tipo"] == "comprador":
            db.set_password_comprador_email(datos["email"], nueva)
        else:
            db.set_password_tienda_email(datos["email"], nueva)
        db.borrar_reset_token(token)
        return render_template("reset.html", ok=True, tipo=datos["tipo"])
    return render_template("reset.html", token=token)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ------------------------------------------------- panel del DUEÑO (privado) ---

def _es_dueno():
    # Acceso por ADMIN_KEY (bandera de sesión puesta en el login).
    if session.get("es_dueno"):
        return True
    tid = session.get("tienda_id")
    if not tid or not config.OWNER_EMAIL:
        return False
    t = db.get_tienda(tid)
    return t is not None and t["email"].lower() == config.OWNER_EMAIL


@app.route("/dueno")
def dueno():
    if not _es_dueno():
        return redirect(url_for("login"))
    return render_template(
        "dueno.html",
        stats=db.estadisticas_dueno(),
        tiendas=db.get_tiendas_todas(),
        descuentos=db.listar_descuentos(),
        reportadas=db.resenas_foto_reportada(),
        ventas=db.ventas_plataforma_por_dia(),
        precio=config.LICENCIA_PRECIO,
        mensualidad=config.MENSUALIDAD,
    )


@app.route("/dueno/descuento", methods=["POST"])
def dueno_descuento():
    if not _es_dueno():
        return redirect(url_for("login"))
    codigo = (request.form.get("codigo") or "").strip()
    tipo = request.form.get("tipo")
    valor = _numero(request.form.get("valor"))
    if codigo and tipo in ("porcentaje", "fijo") and valor is not None:
        db.crear_descuento(codigo, tipo, valor)
    return redirect(url_for("dueno"))


@app.route("/dueno/descuento/borrar/<codigo>", methods=["POST"])
def dueno_descuento_borrar(codigo):
    if _es_dueno():
        db.borrar_descuento(codigo)
    return redirect(url_for("dueno"))


@app.route("/dueno/tienda/<int:tid>/activa", methods=["POST"])
def dueno_tienda_activa(tid):
    """El dueño suspende o reactiva una carnicería."""
    if not _es_dueno():
        return redirect(url_for("login"))
    activar = request.form.get("activa") == "1"
    db.set_tienda_activa(tid, activar)
    return redirect(url_for("dueno"))


@app.route("/dueno/tienda/<int:tid>/password", methods=["POST"])
def dueno_tienda_password(tid):
    """El dueño le pone una contraseña nueva a una carnicería (si la ha perdido)."""
    if not _es_dueno():
        return redirect(url_for("login"))
    nueva = (request.form.get("nueva") or "").strip()
    if len(nueva) >= 4 and db.get_tienda(tid):
        db.cambiar_password_tienda(tid, nueva)
    return redirect(url_for("dueno"))


@app.route("/dueno/foto/<int:resena_id>/quitar", methods=["POST"])
def dueno_foto_quitar(resena_id):
    """El dueño elimina la foto reportada (mantiene el texto de la reseña)."""
    if not _es_dueno():
        return redirect(url_for("login"))
    db.quitar_foto_resena(resena_id)
    return redirect(url_for("dueno"))


@app.route("/dueno/foto/<int:resena_id>/mantener", methods=["POST"])
def dueno_foto_mantener(resena_id):
    """El dueño decide dejar la foto (la reseña era legítima)."""
    if not _es_dueno():
        return redirect(url_for("login"))
    db.mantener_foto_resena(resena_id)
    return redirect(url_for("dueno"))


# --------------------------------------------- comprar licencia (público) ---

@app.route("/comprar", methods=["GET", "POST"])
def comprar():
    db.init_db()
    precio_base = config.LICENCIA_PRECIO

    if request.method == "POST":
        accion = request.form.get("accion")
        codigo = (request.form.get("descuento") or "").strip().upper()
        descuento = db.get_descuento(codigo) if codigo else None
        if codigo and descuento is None:
            return render_template(
                "comprar.html", precio_base=precio_base, precio=precio_base,
                descuento_codigo=codigo, error="Ese código de descuento no es válido.",
            )
        precio_final = db.calcular_precio(precio_base, descuento)

        if accion == "aplicar":
            # Solo previsualiza el precio con el descuento aplicado.
            aviso = None
            if descuento:
                aviso = "Descuento aplicado ✅" if precio_final > 0 else "¡Licencia gratis con este código! 🎉"
            return render_template(
                "comprar.html", precio_base=precio_base, precio=precio_final,
                descuento_codigo=codigo, descuento=descuento, aviso=aviso,
            )

        # accion == "comprar": aquí en el futuro se cobraría con Stripe. De momento
        # simulamos el pago y generamos la licencia.
        licencia = db.generar_licencia(codigo if descuento else None)
        return render_template(
            "comprar_ok.html", licencia=licencia, precio=precio_final,
            precio_base=precio_base, descuento=descuento,
        )

    return render_template("comprar.html", precio_base=precio_base, precio=precio_base)


# ------------------------------------------------------------- 1) Pedidos ---

@app.route("/panel")
@login_requerido
def panel():
    tid = session["tienda_id"]
    db.revisar_revert(tid)
    tienda = _tienda_actual()
    pasos = {
        "productos": len(db.get_productos(tid)) > 0,
        "horario": bool(db.get_horario(tienda)),
        "portada": db.get_portada(tid) is not None,
        "ubicacion": tienda.get("lat") is not None,
    }
    return render_template(
        "pedidos.html",
        tienda=tienda,
        pendientes=db.get_pedidos(tid, "pendiente"),
        listos=db.get_pedidos(tid, "listo")[:8],
        resumen=db.resumen_dia(tid),
        ventas=db.ventas_por_dia(tid),
        pasos=pasos,
        onboarding_completo=all(pasos.values()),
        problema=request.args.get("problema"),
        tab="pedidos",
    )


@app.route("/panel/cocina")
@login_requerido
def cocina():
    """Vista a lo grande para el mostrador/cocina: pedidos ordenados por hora con
    colores de urgencia. Para tener puesta en una tablet mientras se trabaja."""
    tid = session["tienda_id"]
    ahora = db._ahora_local()
    ahora_min = ahora.hour * 60 + ahora.minute
    pendientes = db.get_pedidos(tid, "pendiente")
    # Urgencia por hora de recogida (en reloj UTC, como el resto del horario).
    for p in pendientes:
        p["urg"] = "gris"
        p["_orden"] = 9999
        h = p.get("hora_recogida")
        if h and len(h) == 5 and h[2] == ":":
            try:
                m = int(h[:2]) * 60 + int(h[3:5])
                p["_orden"] = m
                faltan = m - ahora_min
                p["urg"] = "rojo" if faltan <= 10 else ("ambar" if faltan <= 30 else "verde")
            except ValueError:
                pass
    pendientes.sort(key=lambda p: p["_orden"])
    return render_template("cocina.html", tienda=_tienda_actual(),
                           pendientes=pendientes, n=len(pendientes))


@app.route("/abierta", methods=["POST"])
@login_requerido
def cambiar_abierta():
    t = _tienda_actual()
    db.set_tienda_abierta(session["tienda_id"], 0 if t["abierta"] else 1)
    return redirect(url_for("panel"))


def _volver_pedidos():
    """A dónde volver tras marcar un pedido: a cocina si vino de ahí, si no al panel."""
    return "cocina" if request.form.get("next") == "cocina" else "panel"


@app.route("/listo/<int:pedido_id>", methods=["POST"])
@login_requerido
def marcar_listo(pedido_id):
    p = db.marcar_listo(pedido_id)
    if p and p["tienda_id"] == session["tienda_id"]:
        tienda = _tienda_actual()
        texto = notify.aviso_pedido_listo(
            p["cliente"], p["producto_nombre"], p["cantidad_kg"], tienda["nombre"]
        )
        notify.enviar_mensaje(p["chat_id"], texto)
        push.notificar_web_id(
            p["chat_id"], "✅ Pedido listo",
            "Tu pedido en %s ya está listo para recoger." % tienda["nombre"],
            url="/c/pedidos",
        )
    return redirect(url_for(_volver_pedidos()))


@app.route("/recogido/<int:pedido_id>", methods=["POST"])
@login_requerido
def marcar_recogido(pedido_id):
    db.marcar_recogido(pedido_id, session["tienda_id"])
    return redirect(url_for("panel"))


@app.route("/cancelar/<int:pedido_id>", methods=["POST"])
@login_requerido
def cancelar_pedido(pedido_id):
    """Rechaza/cancela un pedido: devuelve el stock y avisa al cliente (Telegram)."""
    p = db.cancelar_pedido(pedido_id, session["tienda_id"])
    if p:
        tienda = _tienda_actual()
        notify.enviar_mensaje(
            p["chat_id"],
            "❌ %s ha tenido que cancelar tu pedido de %g kg de %s. Disculpa las molestias." % (
                tienda["nombre"], p["cantidad_kg"], p["producto_nombre"]),
        )
    return redirect(url_for("panel"))


@app.route("/panel/problema", methods=["GET", "POST"])
@login_requerido
def modo_problema():
    """El carnicero avisa de que ha tenido un problema y no puede con los pedidos:
    cierra la tienda, cancela los pedidos pendientes (devolviendo stock) y publica
    un aviso para los clientes."""
    tienda = _tienda_actual()
    if request.method == "POST":
        tid = session["tienda_id"]
        motivo = (request.form.get("motivo") or "").strip() or \
            "Hemos tenido un problema y hoy no podemos preparar pedidos."
        db.set_tienda_abierta(tid, 0)
        cancelados = db.cancelar_pendientes(tid)
        db.crear_aviso(tid, "⚠️ " + motivo)
        for p in cancelados:
            notify.enviar_mensaje(
                p["chat_id"],
                "❌ %s ha cancelado tu pedido: %s" % (tienda["nombre"], motivo),
            )
        return redirect(url_for("panel", problema=len(cancelados)))
    return render_template("problema.html", tienda=tienda,
                           pendientes=len(db.get_pedidos(session["tienda_id"], "pendiente")))


# ------------------------------------------------------------ 2) Catálogo ---

@app.route("/catalogo")
@login_requerido
def catalogo():
    tid = session["tienda_id"]
    db.revisar_revert(tid)
    return render_template(
        "catalogo.html",
        tienda=_tienda_actual(),
        productos=db.get_productos(tid),
        con_foto=db.ids_con_foto(tid),
        tab="catalogo",
    )


@app.route("/producto/<int:pid>/foto", methods=["POST"])
@login_requerido
def subir_foto(pid):
    if not _es_mio_producto(pid):
        return redirect(url_for("catalogo"))
    archivo = request.files.get("foto")
    if archivo and archivo.filename:
        try:
            import base64
            import io
            from PIL import Image
            img = Image.open(archivo.stream).convert("RGB")
            img.thumbnail((600, 600))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=80)
            datos = base64.b64encode(buf.getvalue()).decode("ascii")
            db.set_foto(pid, datos, "image/jpeg")
        except Exception:  # noqa: BLE001
            pass  # si la imagen no es válida, no rompemos nada
    return redirect(url_for("catalogo"))


@app.route("/foto/<int:pid>")
def foto(pid):
    import base64
    from flask import Response
    f = db.get_foto(pid)
    if not f:
        return redirect(url_for("static", filename="icon-192-v2.png"))
    return Response(base64.b64decode(f["datos"]), mimetype=f["mime"],
                    headers={"Cache-Control": "public, max-age=86400"})


def _imagen_a_base64(archivo, max_px=800):
    """Convierte una imagen subida en (datos_base64, 'image/jpeg') redimensionada,
    o None si no es válida."""
    if not archivo or not archivo.filename:
        return None
    try:
        import base64
        import io
        from PIL import Image
        img = Image.open(archivo.stream).convert("RGB")
        img.thumbnail((max_px, max_px))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=80)
        return base64.b64encode(buf.getvalue()).decode("ascii"), "image/jpeg"
    except Exception:  # noqa: BLE001
        return None


@app.route("/portada/<int:tid>")
def portada(tid):
    import base64
    from flask import Response
    f = db.get_portada(tid)
    if not f:
        return redirect(url_for("static", filename="icon-192-v2.png"))
    return Response(base64.b64decode(f["datos"]), mimetype=f["mime"],
                    headers={"Cache-Control": "public, max-age=3600"})


@app.route("/ajustes/tienda", methods=["POST"])
@login_requerido
def editar_tienda():
    db.actualizar_tienda(
        session["tienda_id"],
        request.form.get("nombre"), request.form.get("direccion"),
    )
    return redirect(url_for("ajustes", ok=1))


@app.route("/ajustes/portada", methods=["POST"])
@login_requerido
def subir_portada():
    res = _imagen_a_base64(request.files.get("portada"), max_px=1000)
    if res:
        db.set_portada(session["tienda_id"], res[0], res[1])
    return redirect(url_for("ajustes", ok=1))


@app.route("/producto/nuevo", methods=["POST"])
@login_requerido
def nuevo_producto():
    nombre = (request.form.get("nombre") or "").strip()
    precio = _numero(request.form.get("precio"))
    stock = _numero(request.form.get("stock"))
    categoria = (request.form.get("categoria") or "").strip()
    unidad = "ud" if request.form.get("unidad") == "ud" else "kg"
    if nombre and precio is not None and stock is not None:
        db.crear_producto(session["tienda_id"], nombre, precio, stock, categoria, unidad)
    return redirect(url_for("catalogo"))


@app.route("/producto/<int:pid>/precio", methods=["POST"])
@login_requerido
def editar_precio(pid):
    precio = _numero(request.form.get("precio"))
    if precio is not None and _es_mio_producto(pid):
        db.actualizar_precio(pid, precio)
    return redirect(url_for("catalogo"))


@app.route("/producto/<int:pid>/stock", methods=["POST"])
@login_requerido
def editar_stock(pid):
    stock = _numero(request.form.get("stock"))
    if stock is not None and _es_mio_producto(pid):
        db.actualizar_stock(pid, stock)
    return redirect(url_for("catalogo"))


@app.route("/producto/<int:pid>/activo", methods=["POST"])
@login_requerido
def cambiar_activo(pid):
    if _es_mio_producto(pid):
        db.toggle_producto_activo(pid)
    return redirect(url_for("catalogo"))


# ------------------------------------------------------------ 2b) Ajustes ---

@app.route("/ajustes")
@login_requerido
def ajustes():
    tid = session["tienda_id"]
    tienda = _tienda_actual()
    # Suscripciones recurrentes con el estado de exención de pago de cada cliente.
    recurrentes = db.get_recurrentes_de_tienda(tid)
    for r in recurrentes:
        r["exento"] = db.es_exento_pago(tid, r["chat_id"])
    return render_template(
        "ajustes.html",
        tienda=tienda,
        horario=db.get_horario(tienda),
        dias=list(enumerate(db._DIAS)),
        avisos=db.get_avisos(tid, 10),
        resenas=db.get_resenas(tid, 20),
        recurrentes=recurrentes,
        tiene_portada=db.get_portada(tid) is not None,
        guardado=request.args.get("ok") is not None,
        tab="ajustes",
    )


@app.route("/ajustes/horario", methods=["POST"])
@login_requerido
def guardar_horario():
    """Construye el horario semanal desde el formulario (mañana y tarde por día)."""
    f = request.form
    horario = {}
    for d in range(7):
        franjas = []
        for turno in ("m", "t"):
            ini = (f.get(f"d{d}_{turno}_ini") or "").strip()
            fin = (f.get(f"d{d}_{turno}_fin") or "").strip()
            if ini and fin and ini < fin:
                franjas.append([ini, fin])
        if franjas:
            horario[str(d)] = franjas
    db.set_horario(session["tienda_id"], horario)
    return redirect(url_for("ajustes", ok=1))


@app.route("/ajustes/tiempo", methods=["POST"])
@login_requerido
def guardar_tiempo():
    minutos = _numero(request.form.get("tiempo_prep"))
    db.set_tiempo_prep(session["tienda_id"], int(minutos or 0))
    return redirect(url_for("ajustes", ok=1))


@app.route("/ajustes/franja", methods=["POST"])
@login_requerido
def guardar_max_franja():
    db.set_max_por_franja(session["tienda_id"], _numero(request.form.get("max_por_franja")) or 0)
    return redirect(url_for("ajustes", ok=1))


@app.route("/aviso", methods=["POST"])
@login_requerido
def crear_aviso():
    texto = (request.form.get("texto") or "").strip()
    if texto:
        db.crear_aviso(session["tienda_id"], texto)
    return redirect(url_for("ajustes"))


@app.route("/aviso/borrar/<int:aviso_id>", methods=["POST"])
@login_requerido
def borrar_aviso(aviso_id):
    db.borrar_aviso(session["tienda_id"], aviso_id)
    return redirect(url_for("ajustes"))


@app.route("/resena/<int:resena_id>/responder", methods=["POST"])
@login_requerido
def responder_resena(resena_id):
    respuesta = (request.form.get("respuesta") or "").strip()
    db.responder_resena(session["tienda_id"], resena_id, respuesta)
    return redirect(url_for("ajustes"))


@app.route("/resena/<int:resena_id>/reportar-foto", methods=["POST"])
@login_requerido
def reportar_foto(resena_id):
    """El carnicero avisa al dueño de una foto de reseña (no la borra: la revisa
    el dueño). Si hay chat del dueño configurado, se le avisa por Telegram."""
    r = db.reportar_foto_resena(session["tienda_id"], resena_id)
    if r and config.OWNER_CHAT_ID:
        notify.enviar_mensaje(
            config.OWNER_CHAT_ID,
            "🚩 %s ha reportado una foto de reseña (%s★). Revísala en el panel del dueño." % (
                r["tienda"], r["estrellas"]),
            parse_mode=None,
        )
    return redirect(url_for("ajustes", reportada=1))


@app.route("/ajustes/fidelidad", methods=["POST"])
@login_requerido
def guardar_fidelidad():
    meta = _numero(request.form.get("meta"))
    premio = (request.form.get("premio") or "").strip()
    db.set_fidelidad(session["tienda_id"], int(meta or 0), premio)
    return redirect(url_for("ajustes", ok=1))


@app.route("/ajustes/premium", methods=["POST"])
@login_requerido
def guardar_premium_desc():
    db.set_premium_desc(session["tienda_id"], _numero(request.form.get("premium_desc")) or 0)
    return redirect(url_for("ajustes", ok=1))


@app.route("/ajustes/ubicacion", methods=["POST"])
@login_requerido
def guardar_ubicacion():
    db.set_ubicacion(session["tienda_id"],
                     request.form.get("lat"), request.form.get("lng"))
    return redirect(url_for("ajustes", ok=1))


@app.route("/ajustes/exento", methods=["POST"])
@login_requerido
def cambiar_exento():
    """Exime (o no) a un cliente de pagar online sus pedidos recurrentes."""
    chat_id = request.form.get("chat_id")
    exento = request.form.get("exento") == "1"
    if chat_id:
        db.set_exento_pago(session["tienda_id"], chat_id, exento)
    return redirect(url_for("ajustes"))


@app.route("/ajustes/password", methods=["POST"])
@login_requerido
def cambiar_password():
    """Cambia la contraseña estando ya dentro (pide la actual por seguridad)."""
    tienda = _tienda_actual()
    actual = request.form.get("actual") or ""
    nueva = request.form.get("nueva") or ""
    if not db.login_tienda(tienda["email"], actual):
        return redirect(url_for("ajustes", err="pass"))
    if len(nueva) < 4:
        return redirect(url_for("ajustes", err="corta"))
    db.cambiar_password_tienda(session["tienda_id"], nueva)
    return redirect(url_for("ajustes", ok=1))


@app.route("/ajustes/borrar", methods=["GET", "POST"])
@login_requerido
def borrar_tienda():
    """Elimina la carnicería. Doble verificación: hay que escribir el nombre
    exacto y confirmar dos veces (aquí y con el aviso del navegador)."""
    tienda = _tienda_actual()
    if request.method == "POST":
        confirmado = request.form.get("confirmar") == "1"
        nombre_escrito = (request.form.get("nombre") or "").strip()
        if confirmado and nombre_escrito == tienda["nombre"]:
            db.borrar_tienda(session["tienda_id"])
            session.clear()
            return redirect(url_for("inicio"))
        return render_template("borrar_tienda.html", tienda=tienda,
                               error="El nombre no coincide o falta confirmar.")
    return render_template("borrar_tienda.html", tienda=tienda)


# ------------------------------------------------------------- 3) Ofertas ---

def _difundir(tid, texto, expira_en):
    """Guarda la oferta (con caducidad) y la manda a los seguidores de la tienda,
    firmada con su nombre. Devuelve (enviados, total)."""
    tienda = _tienda_actual()
    db.guardar_oferta(tid, texto, expira_en)
    mensaje = f"📣 {tienda['nombre'].upper()}\n\n{texto}"
    chat_ids = db.get_seguidores_ids(tid)   # llega a quienes SIGUEN la tienda (Telegram)
    enviados = sum(1 for cid in chat_ids if notify.enviar_mensaje(cid, mensaje, parse_mode=None))
    # Push a los clientes de la app que han pedido en esta tienda.
    push.notificar_varios(
        db.web_ids_clientes_de_tienda(tid),
        "📣 Oferta en %s" % tienda["nombre"], texto, url="/c/%s" % tid,
    )
    return enviados, len(chat_ids)


@app.route("/ofertas")
@login_requerido
def ofertas():
    tid = session["tienda_id"]
    aviso = None
    if request.args.get("enviados") is not None:
        aviso = {"enviados": request.args.get("enviados"), "total": request.args.get("total")}
    return render_template(
        "ofertas.html",
        tienda=_tienda_actual(),
        productos=db.get_productos(tid),
        oferta=db.ultima_oferta(tid),
        n_clientes=len(db.get_seguidores_ids(tid)),
        aviso=aviso,
        falta_duracion=request.args.get("falta") is not None,
        tab="ofertas",
    )


@app.route("/oferta", methods=["POST"])
@login_requerido
def enviar_oferta():
    """Mensaje libre de oferta del día."""
    tid = session["tienda_id"]
    texto = (request.form.get("texto") or "").strip()
    expira = _expira(request.form)
    if not texto:
        return redirect(url_for("ofertas"))
    if not expira:
        return redirect(url_for("ofertas", falta=1))
    enviados, total = _difundir(tid, texto, expira)
    return redirect(url_for("ofertas", enviados=enviados, total=total))


@app.route("/oferta/producto", methods=["POST"])
@login_requerido
def oferta_producto():
    """Pone un producto a precio de oferta (actualiza el precio) y lo anuncia."""
    tid = session["tienda_id"]
    pid = request.form.get("producto_id", type=int)
    nuevo = _numero(request.form.get("precio"))
    expira = _expira(request.form)
    prod = db.get_producto(pid) if pid else None
    if prod is None or prod["tienda_id"] != tid or nuevo is None:
        return redirect(url_for("ofertas"))
    if not expira:
        return redirect(url_for("ofertas", falta=1))
    anterior = prod["precio_kg"]
    db.actualizar_precio(pid, nuevo)
    if nuevo < anterior:
        texto = (f"🔥 ¡OFERTA! {prod['nombre']} ahora a {nuevo:.2f} €/kg "
                 f"(antes {anterior:.2f} €/kg).")
    else:
        texto = f"Novedad: {prod['nombre']} a {nuevo:.2f} €/kg."
    enviados, total = _difundir(tid, texto, expira)
    return redirect(url_for("ofertas", enviados=enviados, total=total))


@app.route("/oferta/global", methods=["POST"])
@login_requerido
def oferta_global():
    """Baja el precio de TODO el catálogo (porcentaje o € fijo) y lo anuncia."""
    tid = session["tienda_id"]
    tipo = request.form.get("tipo")  # 'porcentaje' | 'fijo'
    valor = _numero(request.form.get("valor"))
    expira = _expira(request.form)
    if tipo not in ("porcentaje", "fijo") or not valor:
        return redirect(url_for("ofertas"))
    if not expira:
        return redirect(url_for("ofertas", falta=1))
    db.programar_revert(tid, expira)   # guarda precios actuales para revertir
    db.aplicar_descuento_global(tid, tipo, valor)
    if tipo == "porcentaje":
        texto = f"🔥 ¡HOY {valor:g}% de descuento en TODOS los productos!"
    else:
        texto = f"🔥 ¡HOY {valor:g} € menos por kilo en TODOS los productos!"
    enviados, total = _difundir(tid, texto, expira)
    return redirect(url_for("ofertas", enviados=enviados, total=total))


# --------------------------------------- QR de la tienda (para el carnicero) ---

@app.route("/qr.png")
@login_requerido
def qr_tienda():
    import io
    from flask import Response
    import qrcode
    url = request.url_root.rstrip("/") + url_for("tienda_web", tid=session["tienda_id"])
    img = qrcode.make(url)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Response(buf.getvalue(), mimetype="image/png")


# ------------------------------------ gestión de descuentos (dueño, privado) ---

@app.route("/gestion", methods=["GET", "POST"])
def gestion():
    db.init_db()
    if not config.ADMIN_KEY:
        return "Zona deshabilitada (falta ADMIN_KEY).", 403
    if request.method == "POST" and request.form.get("clave") is not None:
        if request.form.get("clave") == config.ADMIN_KEY:
            session["admin"] = True
        else:
            return render_template("gestion.html", logueado=False, error="Contraseña incorrecta.")
    if not session.get("admin"):
        return render_template("gestion.html", logueado=False)
    return render_template("gestion.html", logueado=True, descuentos=db.listar_descuentos())


@app.route("/gestion/crear", methods=["POST"])
def gestion_crear():
    if not session.get("admin"):
        return redirect(url_for("gestion"))
    codigo = (request.form.get("codigo") or "").strip()
    tipo = request.form.get("tipo")
    valor = _numero(request.form.get("valor"))
    if codigo and tipo in ("porcentaje", "fijo") and valor is not None:
        db.crear_descuento(codigo, tipo, valor)
    return redirect(url_for("gestion"))


@app.route("/gestion/borrar/<codigo>", methods=["POST"])
def gestion_borrar(codigo):
    if session.get("admin"):
        db.borrar_descuento(codigo)
    return redirect(url_for("gestion"))


@app.route("/gestion/salir")
def gestion_salir():
    session.pop("admin", None)
    return redirect(url_for("gestion"))


@app.route("/estado")
def estado():
    """Diagnóstico: token, Telegram y base de datos."""
    import json
    import urllib.request
    t = config.TELEGRAM_BOT_TOKEN
    info = {"run_bot": config.RUN_BOT, "token_ok": len(t) == 46,
            "base_datos": "postgres" if db.USE_PG else "sqlite"}
    try:
        info["tiendas"] = len(db.get_tiendas_activas())
    except Exception as e:  # noqa: BLE001
        info["db_error"] = str(e)
    if t:
        try:
            with urllib.request.urlopen("https://api.telegram.org/bot%s/getMe" % t, timeout=10) as r:
                info["telegram_ok"] = json.loads(r.read()).get("ok")
        except Exception as e:  # noqa: BLE001
            info["telegram_error"] = str(e)
    return info


@app.route("/sw.js")
def service_worker():
    """Sirve el service worker desde la raíz para que controle toda la app."""
    resp = app.send_static_file("sw.js")
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


def main():
    db.init_db()
    # debug=False por seguridad (sin depurador expuesto si hay un túnel abierto).
    app.run(host="0.0.0.0", port=config.ADMIN_PORT, debug=False)


if __name__ == "__main__":
    main()
