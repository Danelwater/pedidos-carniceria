"""Panel web multi-tienda (Flask).

Cada carnicero se registra (con un código de licencia), inicia sesión y solo ve
y gestiona SU tienda: pedidos, catálogo y oferta del día.
"""
import uuid
from datetime import datetime, timezone
from functools import wraps

from flask import (
    Flask, redirect, render_template, request, session, url_for
)

from . import config, db, notify

app = Flask(__name__, template_folder="../templates", static_folder="../static")
app.secret_key = config.SECRET_KEY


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


# ----------------------------------------------- COMPRADOR (todo en la app) ---

def _web_id():
    """Identificador del comprador guardado en su navegador (para su historial)."""
    if "web_id" not in session:
        session["web_id"] = "web-" + uuid.uuid4().hex[:12]
        session.permanent = True
    return session["web_id"]


def _carrito():
    return session.get("carrito", {"tienda_id": None, "lineas": []})


@app.route("/comprador")
def comprador():
    """Home del comprador: lista de carnicerías."""
    db.init_db()
    _web_id()
    return render_template("comprador.html", tiendas=db.get_tiendas_activas())


@app.route("/c/<int:tid>")
def tienda_publica(tid):
    t = db.get_tienda(tid)
    if not t or not t["activa"]:
        return redirect(url_for("comprador"))
    car = _carrito()
    n_carrito = sum(l["cantidad"] for l in car["lineas"]) if car.get("tienda_id") == tid else 0
    return render_template(
        "tienda_publica.html",
        tienda=t,
        productos=db.get_productos(tid, solo_con_stock=True),
        oferta=db.ultima_oferta(tid),
        n_carrito=n_carrito,
    )


@app.route("/c/<int:tid>/agregar", methods=["POST"])
def agregar_carrito(tid):
    pid = request.form.get("producto_id", type=int)
    cant = _numero(request.form.get("cantidad"))
    prod = db.get_producto(pid) if pid else None
    if prod and prod["tienda_id"] == tid and cant and cant > 0:
        car = _carrito()
        if car.get("tienda_id") != tid:
            car = {"tienda_id": tid, "lineas": []}  # un carrito por carnicería
        ya = sum(l["cantidad"] for l in car["lineas"] if l["producto_id"] == pid)
        if cant <= prod["stock_kg"] - ya:
            car["lineas"].append({
                "producto_id": pid, "nombre": prod["nombre"],
                "precio": prod["precio_kg"], "cantidad": cant,
            })
            session["carrito"] = car
    return redirect(url_for("tienda_publica", tid=tid))


@app.route("/c/carrito")
def carrito():
    car = _carrito()
    if not car.get("lineas"):
        return render_template("carrito.html", car=None)
    total = sum(l["precio"] * l["cantidad"] for l in car["lineas"])
    return render_template(
        "carrito.html", car=car, tienda=db.get_tienda(car["tienda_id"]),
        total=total, nombre=session.get("cliente_nombre", ""),
    )


@app.route("/c/carrito/quitar/<int:idx>", methods=["POST"])
def quitar_carrito(idx):
    car = _carrito()
    if 0 <= idx < len(car.get("lineas", [])):
        car["lineas"].pop(idx)
        session["carrito"] = car
    return redirect(url_for("carrito"))


@app.route("/c/confirmar", methods=["POST"])
def confirmar_web():
    nombre = (request.form.get("nombre") or "").strip()
    car = _carrito()
    if not nombre or not car.get("lineas"):
        return redirect(url_for("carrito"))
    session["cliente_nombre"] = nombre
    wid = _web_id()
    tid = car["tienda_id"]
    registrados = 0
    for l in car["lineas"]:
        ok, _ = db.crear_pedido(
            tienda_id=tid, cliente=nombre, producto_id=l["producto_id"],
            cantidad_kg=l["cantidad"], chat_id=wid,
        )
        if ok:
            registrados += 1
    session["carrito"] = {"tienda_id": None, "lineas": []}
    return redirect(url_for("mis_pedidos", ok=registrados))


@app.route("/c/pedidos")
def mis_pedidos():
    return render_template(
        "mis_pedidos.html",
        pedidos=db.pedidos_de_cliente(_web_id()),
        ok=request.args.get("ok"),
    )


# ------------------------------------------------------ registro / login ---

@app.route("/registro", methods=["GET", "POST"])
def registro():
    db.init_db()
    if request.method == "POST":
        f = request.form
        ok, resultado = db.crear_tienda(
            nombre=(f.get("nombre") or "").strip(),
            direccion=(f.get("direccion") or "").strip(),
            email=(f.get("email") or "").strip().lower(),
            password=f.get("password") or "",
            licencia=(f.get("licencia") or "").strip(),
        )
        if ok:
            session["tienda_id"] = resultado
            return redirect(url_for("panel"))
        return render_template("registro.html", error=resultado, datos=f)
    return render_template("registro.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    db.init_db()
    if request.method == "POST":
        tienda = db.login_tienda(
            (request.form.get("email") or "").strip().lower(),
            request.form.get("password") or "",
        )
        if tienda:
            session["tienda_id"] = tienda["id"]
            return redirect(url_for("panel"))
        return render_template("login.html", error="Email o contraseña incorrectos.")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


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
    return render_template(
        "pedidos.html",
        tienda=_tienda_actual(),
        pendientes=db.get_pedidos(tid, "pendiente"),
        listos=db.get_pedidos(tid, "listo")[:8],
        resumen=db.resumen_dia(tid),
        tab="pedidos",
    )


@app.route("/abierta", methods=["POST"])
@login_requerido
def cambiar_abierta():
    t = _tienda_actual()
    db.set_tienda_abierta(session["tienda_id"], 0 if t["abierta"] else 1)
    return redirect(url_for("panel"))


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
    return redirect(url_for("panel"))


# ------------------------------------------------------------ 2) Catálogo ---

@app.route("/catalogo")
@login_requerido
def catalogo():
    return render_template(
        "catalogo.html",
        tienda=_tienda_actual(),
        productos=db.get_productos(session["tienda_id"]),
        tab="catalogo",
    )


@app.route("/producto/nuevo", methods=["POST"])
@login_requerido
def nuevo_producto():
    nombre = (request.form.get("nombre") or "").strip()
    precio = _numero(request.form.get("precio"))
    stock = _numero(request.form.get("stock"))
    if nombre and precio is not None and stock is not None:
        db.crear_producto(session["tienda_id"], nombre, precio, stock)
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


# ------------------------------------------------------------- 3) Ofertas ---

def _difundir(tid, texto, expira_en):
    """Guarda la oferta (con caducidad) y la manda a los seguidores de la tienda,
    firmada con su nombre. Devuelve (enviados, total)."""
    tienda = _tienda_actual()
    db.guardar_oferta(tid, texto, expira_en)
    mensaje = f"📣 {tienda['nombre'].upper()}\n\n{texto}"
    chat_ids = db.get_seguidores_ids(tid)   # llega a quienes SIGUEN la tienda
    enviados = sum(1 for cid in chat_ids if notify.enviar_mensaje(cid, mensaje, parse_mode=None))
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
    db.aplicar_descuento_global(tid, tipo, valor)
    if tipo == "porcentaje":
        texto = f"🔥 ¡HOY {valor:g}% de descuento en TODOS los productos!"
    else:
        texto = f"🔥 ¡HOY {valor:g} € menos por kilo en TODOS los productos!"
    enviados, total = _difundir(tid, texto, expira)
    return redirect(url_for("ofertas", enviados=enviados, total=total))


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
