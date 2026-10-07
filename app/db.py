"""Capa de acceso a SQLite — versión multi-tienda (plataforma SaaS).

Modelo:
  - tiendas   : cada carnicería que se da de alta (nombre, dirección, login).
  - licencias : códigos que habilitan el alta (simulan el "pagar y activar").
  - productos : pertenecen a una tienda (precio, stock, activo).
  - pedidos   : de un cliente a una tienda.
  - clientes  : usuarios del bot (chat_id); recuerdan la tienda elegida.
  - ofertas   : "oferta del día" por tienda.
  - resenas   : valoraciones (1-5 estrellas) de un cliente a una tienda.

Una conexión por llamada; WAL activado para lecturas del panel mientras el bot
escribe.
"""
import difflib
import json
import os
import secrets
import sqlite3
import threading
import unicodedata
from datetime import datetime, timedelta, timezone

from werkzeug.security import check_password_hash
from werkzeug.security import generate_password_hash as _gph

from . import config


def _hash(password):
    # pbkdf2 en vez del scrypt por defecto (no disponible en algunos Python).
    return _gph(password, method="pbkdf2:sha256")

# Dos carnicerías de ejemplo con productos a distinto precio, para poder ver
# la elección de tienda y la recomendación por precio funcionando.
TIENDAS_DEMO = [
    {
        "nombre": "Carnicería Paco",
        "direccion": "Calle Mayor 1",
        "email": "paco@demo.com",
        "password": "paco1234",
        "productos": [
            ("Lomo de cerdo", 8.50, 12.0),
            ("Chuletas de cordero", 14.90, 8.0),
            ("Filetes de ternera", 16.50, 10.0),
            ("Pechuga de pollo", 6.90, 15.0),
            ("Carne picada mixta", 7.50, 9.0),
        ],
    },
    {
        "nombre": "Carnicería La Moderna",
        "direccion": "Avenida Nueva 5",
        "email": "moderna@demo.com",
        "password": "moderna1234",
        "productos": [
            ("Lomo de cerdo", 7.90, 20.0),          # más barato que Paco
            ("Chuletas de cordero", 15.50, 6.0),
            ("Filetes de ternera", 15.90, 12.0),    # más barato que Paco
            ("Pechuga de pollo", 7.20, 18.0),
            ("Solomillo de cerdo", 12.00, 6.0),
        ],
    },
]

LICENCIAS_DEMO = ["CARNI-2026-AAA", "CARNI-2026-BBB", "CARNI-2026-CCC"]

# Sin códigos de descuento de ejemplo (no regalar licencias). Los descuentos
# reales se crearán a propósito (carnicerías conocidas, promociones puntuales).
DESCUENTOS_DEMO = []


# ¿Usamos Postgres (hosting) o SQLite (local)?
USE_PG = bool(config.DATABASE_URL)
# Tipo de clave primaria autoincremental según el motor.
PK = "SERIAL PRIMARY KEY" if USE_PG else "INTEGER PRIMARY KEY AUTOINCREMENT"


def _q(sql):
    """Adapta los marcadores '?' (estilo SQLite) a '%s' (estilo Postgres)."""
    return sql.replace("?", "%s") if USE_PG else sql


class _PgCursor:
    """Envuelve un cursor de psycopg2 para que se comporte como el de sqlite3
    (filas accesibles por nombre, .fetchone/.fetchall/.rowcount)."""
    def __init__(self, cur):
        self._cur = cur
    def fetchone(self):
        return self._cur.fetchone()
    def fetchall(self):
        return self._cur.fetchall()
    @property
    def rowcount(self):
        return self._cur.rowcount


class _PgConn:
    """Emula la API mínima de una conexión sqlite3 sobre psycopg2, pero REUTILIZA
    la conexión (no se reconecta en cada consulta). Si la conexión se ha caído
    (inactividad, reinicio), se vuelve a abrir y se reintenta una vez. Así cada
    clic no paga el coste de un saludo TLS nuevo con Supabase."""
    def __init__(self):
        import psycopg2
        import psycopg2.extras
        self._psycopg2 = psycopg2
        self._extras = psycopg2.extras
        self._c = None
        self._abrir()
    def _abrir(self):
        self._c = self._psycopg2.connect(config.DATABASE_URL, sslmode="require")
    def vivo(self):
        try:
            return self._c is not None and self._c.closed == 0
        except Exception:  # noqa: BLE001
            return False
    def _reabrir(self):
        try:
            self._c.close()
        except Exception:  # noqa: BLE001
            pass
        self._abrir()
    def _run(self, sql, params):
        cur = self._c.cursor(cursor_factory=self._extras.RealDictCursor)
        cur.execute(_q(sql), params)
        return _PgCursor(cur)
    def execute(self, sql, params=()):
        try:
            return self._run(sql, params)
        except (self._psycopg2.OperationalError, self._psycopg2.InterfaceError):
            # La conexión estaba caída: reabrimos y reintentamos una vez.
            self._reabrir()
            return self._run(sql, params)
    def executemany(self, sql, seq):
        cur = self._c.cursor()
        cur.executemany(_q(sql), list(seq))
        cur.close()
    def executescript(self, script):
        cur = self._c.cursor()
        cur.execute(script)  # Postgres ejecuta varias sentencias de una vez
        cur.close()
    def commit(self):
        self._c.commit()
    def rollback(self):
        self._c.rollback()
    def close(self):
        # NO cerramos la conexión: la reutilizamos. Solo limpiamos la transacción
        # para que la siguiente operación empiece limpia.
        try:
            self._c.rollback()
        except Exception:  # noqa: BLE001
            self._reabrir()


# Conexión persistente por hilo (web, bot, programador tienen la suya).
_tls = threading.local()


def _connect():
    if USE_PG:
        c = getattr(_tls, "conn", None)
        if c is None or not c.vivo():
            c = _PgConn()
            _tls.conn = c
        return c
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _insert_id(conn, sql, params):
    """Inserta y devuelve el id nuevo, funcione en Postgres o SQLite."""
    if USE_PG:
        row = conn.execute(sql + " RETURNING id", params).fetchone()
        return row["id"]
    cur = conn.execute(sql, params)
    return cur.lastrowid


def _columna_existe(conn, tabla, columna):
    if USE_PG:
        row = conn.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_name = ? AND column_name = ?",
            (tabla, columna),
        ).fetchone()
        return row is not None
    cols = conn.execute("PRAGMA table_info(%s)" % tabla).fetchall()
    return any(c["name"] == columna for c in cols)


def _migraciones(conn):
    """Cambios de esquema para bases de datos que ya existían."""
    if not _columna_existe(conn, "ofertas", "expira_en"):
        conn.execute("ALTER TABLE ofertas ADD COLUMN expira_en TEXT")
    if not _columna_existe(conn, "tiendas", "abierta"):
        conn.execute("ALTER TABLE tiendas ADD COLUMN abierta INTEGER NOT NULL DEFAULT 1")
    if not _columna_existe(conn, "resenas", "comentario"):
        conn.execute("ALTER TABLE resenas ADD COLUMN comentario TEXT")
    if not _columna_existe(conn, "tiendas", "mensualidad_gratis"):
        conn.execute("ALTER TABLE tiendas ADD COLUMN mensualidad_gratis INTEGER NOT NULL DEFAULT 0")
    if not _columna_existe(conn, "descuentos", "maestro"):
        conn.execute("ALTER TABLE descuentos ADD COLUMN maestro INTEGER NOT NULL DEFAULT 0")
    if not _columna_existe(conn, "licencias", "maestro"):
        conn.execute("ALTER TABLE licencias ADD COLUMN maestro INTEGER NOT NULL DEFAULT 0")
    # Fase B: pedidos con hora de recogida y notas.
    if not _columna_existe(conn, "pedidos", "hora_recogida"):
        conn.execute("ALTER TABLE pedidos ADD COLUMN hora_recogida TEXT")
    if not _columna_existe(conn, "pedidos", "notas"):
        conn.execute("ALTER TABLE pedidos ADD COLUMN notas TEXT")
    # Fase B: categoría del producto (para agrupar el catálogo).
    if not _columna_existe(conn, "productos", "categoria"):
        conn.execute("ALTER TABLE productos ADD COLUMN categoria TEXT")
    # Fase B: horario semanal (JSON) y tiempo de preparación estimado (minutos).
    if not _columna_existe(conn, "tiendas", "horario"):
        conn.execute("ALTER TABLE tiendas ADD COLUMN horario TEXT")
    if not _columna_existe(conn, "tiendas", "tiempo_prep"):
        conn.execute("ALTER TABLE tiendas ADD COLUMN tiempo_prep INTEGER NOT NULL DEFAULT 0")
    # Fase B: respuesta del carnicero a una reseña.
    if not _columna_existe(conn, "resenas", "respuesta"):
        conn.execute("ALTER TABLE resenas ADD COLUMN respuesta TEXT")
    # Fase B: tablón de avisos por tienda.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS avisos (
               id         %s,
               tienda_id  INTEGER NOT NULL REFERENCES tiendas(id),
               texto      TEXT NOT NULL,
               created_at TEXT NOT NULL
           )""" % PK
    )
    # Fase C: forma de pago del pedido ('tienda' físico | 'online' simulado) y si
    # está ya pagado.
    if not _columna_existe(conn, "pedidos", "pago"):
        conn.execute("ALTER TABLE pedidos ADD COLUMN pago TEXT NOT NULL DEFAULT 'tienda'")
    if not _columna_existe(conn, "pedidos", "pagado"):
        conn.execute("ALTER TABLE pedidos ADD COLUMN pagado INTEGER NOT NULL DEFAULT 0")
    # Fase C: fidelidad (sellos). meta=0 desactiva la fidelidad.
    if not _columna_existe(conn, "tiendas", "fidelidad_meta"):
        conn.execute("ALTER TABLE tiendas ADD COLUMN fidelidad_meta INTEGER NOT NULL DEFAULT 0")
    if not _columna_existe(conn, "tiendas", "fidelidad_premio"):
        conn.execute("ALTER TABLE tiendas ADD COLUMN fidelidad_premio TEXT")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS fidelidad (
               tienda_id INTEGER NOT NULL REFERENCES tiendas(id),
               chat_id   TEXT NOT NULL,
               sellos    INTEGER NOT NULL DEFAULT 0,
               premios   INTEGER NOT NULL DEFAULT 0,
               PRIMARY KEY (tienda_id, chat_id)
           )"""
    )
    # Fase C: clientes eximidos de pagar online los pedidos recurrentes (de fiar).
    conn.execute(
        """CREATE TABLE IF NOT EXISTS exentos_pago (
               tienda_id INTEGER NOT NULL REFERENCES tiendas(id),
               chat_id   TEXT NOT NULL,
               PRIMARY KEY (tienda_id, chat_id)
           )"""
    )
    # Foto de portada de la carnicería (base64, como las de producto).
    conn.execute(
        """CREATE TABLE IF NOT EXISTS tienda_portada (
               tienda_id  INTEGER PRIMARY KEY REFERENCES tiendas(id),
               datos      TEXT NOT NULL,
               mime       TEXT NOT NULL,
               created_at TEXT NOT NULL
           )"""
    )
    # Compradores premium (tipo Glovo): ofertas y prioridad de stock. Simulado.
    if not _columna_existe(conn, "compradores", "premium"):
        conn.execute("ALTER TABLE compradores ADD COLUMN premium INTEGER NOT NULL DEFAULT 0")
    # % de descuento extra para clientes premium, por tienda (0 = sin descuento).
    if not _columna_existe(conn, "tiendas", "premium_desc"):
        conn.execute("ALTER TABLE tiendas ADD COLUMN premium_desc REAL NOT NULL DEFAULT 0")
    # Foto opcional en la reseña del cliente.
    if not _columna_existe(conn, "resenas", "foto"):
        conn.execute("ALTER TABLE resenas ADD COLUMN foto TEXT")
    # Foto de reseña reportada por el carnicero (pendiente de que la revise el dueño).
    if not _columna_existe(conn, "resenas", "foto_reportada"):
        conn.execute("ALTER TABLE resenas ADD COLUMN foto_reportada INTEGER NOT NULL DEFAULT 0")
    # Límite de pedidos por franja de recogida (0 = sin límite). Lo pone el carnicero.
    if not _columna_existe(conn, "tiendas", "max_por_franja"):
        conn.execute("ALTER TABLE tiendas ADD COLUMN max_por_franja INTEGER NOT NULL DEFAULT 0")
    # Unidad de venta del producto: 'kg' (por peso) o 'ud' (por unidad/pieza).
    if not _columna_existe(conn, "productos", "unidad"):
        conn.execute("ALTER TABLE productos ADD COLUMN unidad TEXT NOT NULL DEFAULT 'kg'")
    if not _columna_existe(conn, "pedidos", "unidad"):
        conn.execute("ALTER TABLE pedidos ADD COLUMN unidad TEXT NOT NULL DEFAULT 'kg'")
    # Tokens de recuperación de contraseña por correo (compradores y tiendas).
    conn.execute(
        """CREATE TABLE IF NOT EXISTS reset_tokens (
               token      TEXT PRIMARY KEY,
               email      TEXT NOT NULL,
               tipo       TEXT NOT NULL,   -- 'comprador' | 'tienda'
               expira_en  TEXT NOT NULL,
               created_at TEXT NOT NULL
           )"""
    )
    # Ubicación de la tienda para el mapa (latitud/longitud).
    if not _columna_existe(conn, "tiendas", "lat"):
        conn.execute("ALTER TABLE tiendas ADD COLUMN lat REAL")
    if not _columna_existe(conn, "tiendas", "lng"):
        conn.execute("ALTER TABLE tiendas ADD COLUMN lng REAL")
    # Suscripciones a notificaciones push del navegador (PWA).
    conn.execute(
        """CREATE TABLE IF NOT EXISTS push_subs (
               web_id     TEXT NOT NULL,
               endpoint   TEXT NOT NULL,
               p256dh     TEXT NOT NULL,
               auth       TEXT NOT NULL,
               created_at TEXT NOT NULL,
               PRIMARY KEY (endpoint)
           )"""
    )
    # Reservas de carrito (para mostrar "X kg en tu carrito" / "en carrito de
    # otros"). Caducan solas para no bloquear el stock si el cliente no confirma.
    # 'firme'=1 son reservas de premium que SÍ bloquean el stock a los demás.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS reservas (
               tienda_id   INTEGER NOT NULL REFERENCES tiendas(id),
               web_id      TEXT    NOT NULL,
               producto_id INTEGER NOT NULL REFERENCES productos(id),
               cantidad_kg REAL    NOT NULL,
               expira_en   TEXT    NOT NULL,
               firme       INTEGER NOT NULL DEFAULT 0,
               PRIMARY KEY (tienda_id, web_id, producto_id)
           )"""
    )
    # Para BD ya creadas antes de existir 'firme'.
    if not _columna_existe(conn, "reservas", "firme"):
        conn.execute("ALTER TABLE reservas ADD COLUMN firme INTEGER NOT NULL DEFAULT 0")
    # Fase C: pedidos recurrentes indefinidos ("cada semana lo mismo, para siempre").
    conn.execute(
        """CREATE TABLE IF NOT EXISTS recurrentes (
               id              %s,
               tienda_id       INTEGER NOT NULL REFERENCES tiendas(id),
               chat_id         TEXT    NOT NULL,
               cliente         TEXT    NOT NULL,
               producto_id     INTEGER NOT NULL REFERENCES productos(id),
               producto_nombre TEXT    NOT NULL,
               cantidad_kg     REAL    NOT NULL,
               cada_dias       INTEGER NOT NULL DEFAULT 7,
               hora            TEXT,
               pago            TEXT    NOT NULL DEFAULT 'online',
               activo          INTEGER NOT NULL DEFAULT 1,
               proxima         TEXT    NOT NULL,
               created_at      TEXT    NOT NULL
           )""" % PK
    )
    # INVITADO es el código maestro (gratis licencia + mensualidad) durante pruebas.
    conn.execute(
        """INSERT INTO descuentos (codigo, tipo, valor, activo, maestro, usos, created_at)
           VALUES ('INVITADO', 'porcentaje', 100, 1, 1, 0, ?)
           ON CONFLICT (codigo) DO UPDATE SET maestro = 1, activo = 1,
               tipo = 'porcentaje', valor = 100""",
        (_now(),),
    )


def _now():
    return datetime.now(timezone.utc).isoformat()


def _respaldar_bd_antigua_si_hace_falta():
    """Si existe una BD de la versión antigua (una sola tienda), la aparta para
    empezar limpia con el esquema multi-tienda (los datos quedan en el .bak)."""
    if USE_PG or not os.path.exists(config.DB_PATH):
        return
    conn = sqlite3.connect(config.DB_PATH)
    try:
        tablas = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}
        if "productos" in tablas and "tiendas" not in tablas:
            antigua = True
        else:
            antigua = False
    finally:
        conn.close()
    if antigua:
        destino = config.DB_PATH.replace(".db", "_pre_saas.db")
        os.replace(config.DB_PATH, destino)


_db_lista = False


def init_db():
    # El esquema y las migraciones solo hace falta prepararlos UNA vez por proceso.
    # Varias rutas llaman a init_db() por si acaso; con este guardia esas llamadas
    # repetidas no cuestan nada (antes recreaban todo el esquema en cada clic).
    global _db_lista
    if _db_lista:
        return
    _respaldar_bd_antigua_si_hace_falta()
    conn = _connect()
    try:
        _esquema = (
            """
            CREATE TABLE IF NOT EXISTS tiendas (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                nombre           TEXT NOT NULL,
                direccion        TEXT NOT NULL,
                email            TEXT NOT NULL UNIQUE,
                password_hash    TEXT NOT NULL,
                activa           INTEGER NOT NULL DEFAULT 1,
                abierta          INTEGER NOT NULL DEFAULT 1,
                mensualidad_gratis INTEGER NOT NULL DEFAULT 0,
                created_at       TEXT NOT NULL
            );

            -- Compradores (clientes con cuenta propia en la web).
            CREATE TABLE IF NOT EXISTS compradores (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                nombre        TEXT NOT NULL,
                email         TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at    TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS licencias (
                codigo     TEXT PRIMARY KEY,
                usada      INTEGER NOT NULL DEFAULT 0,
                maestro    INTEGER NOT NULL DEFAULT 0,
                tienda_id  INTEGER REFERENCES tiendas(id),
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS productos (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                tienda_id INTEGER NOT NULL REFERENCES tiendas(id),
                nombre    TEXT    NOT NULL,
                precio_kg REAL    NOT NULL,
                stock_kg  REAL    NOT NULL DEFAULT 0,
                activo    INTEGER NOT NULL DEFAULT 1,
                UNIQUE (tienda_id, nombre)
            );

            CREATE TABLE IF NOT EXISTS pedidos (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                tienda_id       INTEGER NOT NULL REFERENCES tiendas(id),
                cliente         TEXT    NOT NULL,
                producto_id     INTEGER NOT NULL REFERENCES productos(id),
                producto_nombre TEXT    NOT NULL,
                cantidad_kg     REAL    NOT NULL,
                precio_kg       REAL    NOT NULL,
                estado          TEXT    NOT NULL DEFAULT 'pendiente',
                chat_id         TEXT,
                created_at      TEXT    NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_pedidos_tienda ON pedidos(tienda_id, estado, id);

            CREATE TABLE IF NOT EXISTS clientes (
                chat_id    TEXT PRIMARY KEY,
                nombre     TEXT,
                tienda_id  INTEGER REFERENCES tiendas(id),  -- tienda elegida
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS ofertas (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                tienda_id  INTEGER NOT NULL REFERENCES tiendas(id),
                texto      TEXT NOT NULL,
                expira_en  TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS resenas (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                tienda_id  INTEGER NOT NULL REFERENCES tiendas(id),
                chat_id    TEXT NOT NULL,
                estrellas  INTEGER NOT NULL,
                comentario TEXT,
                created_at TEXT NOT NULL,
                UNIQUE (tienda_id, chat_id)
            );

            -- Foto de un producto (guardada en base64 para que persista en la
            -- nube aunque el hosting borre los archivos al reiniciar).
            CREATE TABLE IF NOT EXISTS producto_fotos (
                producto_id INTEGER PRIMARY KEY REFERENCES productos(id),
                datos       TEXT NOT NULL,
                mime        TEXT NOT NULL,
                created_at  TEXT NOT NULL
            );

            -- Precios originales guardados para revertir un descuento global
            -- cuando su oferta caduque.
            CREATE TABLE IF NOT EXISTS revertir_precios (
                tienda_id  INTEGER PRIMARY KEY REFERENCES tiendas(id),
                expira_en  TEXT NOT NULL,
                datos      TEXT NOT NULL,   -- JSON: [[producto_id, precio], ...]
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS descuentos (
                codigo     TEXT PRIMARY KEY,
                tipo       TEXT NOT NULL,   -- 'porcentaje' | 'fijo'
                valor      REAL NOT NULL,
                activo     INTEGER NOT NULL DEFAULT 1,
                maestro    INTEGER NOT NULL DEFAULT 0,  -- gratis licencia + mensualidad
                usos       INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            -- Un cliente puede SEGUIR varias carnicerías y recibe las ofertas
            -- de todas las que sigue.
            CREATE TABLE IF NOT EXISTS seguidores (
                chat_id    TEXT NOT NULL,
                tienda_id  INTEGER NOT NULL REFERENCES tiendas(id),
                created_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, tienda_id)
            );
            """
        )
        conn.executescript(_esquema.replace("INTEGER PRIMARY KEY AUTOINCREMENT", PK))
        _migraciones(conn)

        # Siembra inicial: licencias demo + dos tiendas de ejemplo.
        if conn.execute("SELECT COUNT(*) c FROM licencias").fetchone()["c"] == 0:
            conn.executemany(
                "INSERT INTO licencias (codigo, usada, created_at) VALUES (?, 0, ?)",
                [(c, _now()) for c in LICENCIAS_DEMO],
            )
        if conn.execute("SELECT COUNT(*) c FROM descuentos").fetchone()["c"] == 0:
            conn.executemany(
                "INSERT INTO descuentos (codigo, tipo, valor, created_at) VALUES (?, ?, ?, ?)",
                [(c, t, v, _now()) for (c, t, v) in DESCUENTOS_DEMO],
            )
        if conn.execute("SELECT COUNT(*) c FROM tiendas").fetchone()["c"] == 0:
            for t in TIENDAS_DEMO:
                tid = _insert_id(
                    conn,
                    """INSERT INTO tiendas (nombre, direccion, email, password_hash, activa, created_at)
                       VALUES (?, ?, ?, ?, 1, ?)""",
                    (t["nombre"], t["direccion"], t["email"],
                     _hash(t["password"]), _now()),
                )
                conn.executemany(
                    "INSERT INTO productos (tienda_id, nombre, precio_kg, stock_kg) VALUES (?, ?, ?, ?)",
                    [(tid, n, p, s) for (n, p, s) in t["productos"]],
                )
        conn.commit()
        _db_lista = True
    finally:
        conn.close()


# ----------------------------------------------------------------- tiendas ---

def licencia_valida(codigo):
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT usada FROM licencias WHERE codigo = ?", (codigo,)
        ).fetchone()
    finally:
        conn.close()
    return row is not None and row["usada"] == 0


# --------------------------------------------------- descuentos / compra ---

def get_descuento(codigo):
    """Descuento activo por su código, o None."""
    if not codigo:
        return None
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM descuentos WHERE codigo = ? AND activo = 1",
            (codigo.strip().upper(),),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def calcular_precio(precio_base, descuento):
    """Aplica un descuento (dict de get_descuento) a un precio. Devuelve € final."""
    if not descuento:
        return round(precio_base, 2)
    if descuento["tipo"] == "porcentaje":
        final = precio_base * (1 - descuento["valor"] / 100.0)
    else:  # 'fijo'
        final = precio_base - descuento["valor"]
    return round(max(final, 0.0), 2)


def _registrar_uso_descuento(conn, codigo):
    if codigo:
        conn.execute(
            "UPDATE descuentos SET usos = usos + 1 WHERE codigo = ?",
            (codigo.strip().upper(),),
        )


def generar_licencia(codigo_descuento=None):
    """Genera una licencia nueva (tras 'pagar') y anota el uso del descuento.
    Si el descuento es MAESTRO, la licencia queda marcada como maestra (dará
    también la mensualidad gratis). Devuelve el código de licencia creado."""
    conn = _connect()
    try:
        maestro = 0
        if codigo_descuento:
            d = conn.execute(
                "SELECT maestro FROM descuentos WHERE codigo = ?",
                (codigo_descuento.strip().upper(),),
            ).fetchone()
            maestro = 1 if (d and d["maestro"]) else 0
        while True:
            codigo = "CARNI-" + secrets.token_hex(3).upper()
            if conn.execute("SELECT 1 FROM licencias WHERE codigo = ?", (codigo,)).fetchone() is None:
                break
        conn.execute(
            "INSERT INTO licencias (codigo, usada, maestro, created_at) VALUES (?, 0, ?, ?)",
            (codigo, maestro, _now()),
        )
        _registrar_uso_descuento(conn, codigo_descuento)
        conn.commit()
        return codigo
    finally:
        conn.close()


def crear_tienda(nombre, direccion, email, password, licencia):
    """Da de alta una tienda si la licencia es válida y el email no existe.

    Devuelve (True, tienda_id) o (False, motivo)."""
    conn = _connect()
    try:
        lic = conn.execute(
            "SELECT usada, maestro FROM licencias WHERE codigo = ?", (licencia,)
        ).fetchone()
        if lic is None:
            return (False, "El código de licencia no existe.")
        if lic["usada"] == 1:
            return (False, "Ese código de licencia ya se ha usado.")
        if conn.execute("SELECT 1 FROM tiendas WHERE email = ?", (email,)).fetchone():
            return (False, "Ya hay una cuenta con ese email.")

        gratis = 1 if lic["maestro"] else 0  # licencia maestra → mensualidad gratis
        tienda_id = _insert_id(
            conn,
            """INSERT INTO tiendas (nombre, direccion, email, password_hash, activa,
                                    mensualidad_gratis, created_at)
               VALUES (?, ?, ?, ?, 1, ?, ?)""",
            (nombre, direccion, email, _hash(password), gratis, _now()),
        )
        conn.execute(
            "UPDATE licencias SET usada = 1, tienda_id = ? WHERE codigo = ?",
            (tienda_id, licencia),
        )
        conn.commit()
        return (True, tienda_id)
    finally:
        conn.close()


def login_tienda(email, password):
    """Devuelve la tienda (dict) si email+password son correctos, o None."""
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM tiendas WHERE email = ?", (email,)).fetchone()
    finally:
        conn.close()
    if row and check_password_hash(row["password_hash"], password):
        return dict(row)
    return None


def get_tienda(tienda_id):
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM tiendas WHERE id = ?", (tienda_id,)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def actualizar_tienda(tienda_id, nombre, direccion):
    """Actualiza el nombre y la dirección de una carnicería."""
    nombre = (nombre or "").strip()
    direccion = (direccion or "").strip()
    if not nombre or not direccion:
        return
    conn = _connect()
    try:
        conn.execute(
            "UPDATE tiendas SET nombre = ?, direccion = ? WHERE id = ?",
            (nombre, direccion, tienda_id),
        )
        conn.commit()
    finally:
        conn.close()


def set_portada(tienda_id, datos_b64, mime):
    conn = _connect()
    try:
        conn.execute(
            """INSERT INTO tienda_portada (tienda_id, datos, mime, created_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(tienda_id) DO UPDATE SET
                   datos = excluded.datos, mime = excluded.mime, created_at = excluded.created_at""",
            (tienda_id, datos_b64, mime, _now()),
        )
        conn.commit()
    finally:
        conn.close()


def get_portada(tienda_id):
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT datos, mime FROM tienda_portada WHERE tienda_id = ?", (tienda_id,)
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def tiendas_con_portada():
    conn = _connect()
    try:
        rows = conn.execute("SELECT tienda_id FROM tienda_portada").fetchall()
    finally:
        conn.close()
    return {r["tienda_id"] for r in rows}


def cambiar_password_tienda(tienda_id, nueva_password):
    """Cambia la contraseña de una tienda (el propio carnicero ya identificado)."""
    conn = _connect()
    try:
        conn.execute(
            "UPDATE tiendas SET password_hash = ? WHERE id = ?",
            (_hash(nueva_password), tienda_id),
        )
        conn.commit()
    finally:
        conn.close()


def recuperar_password_tienda(email, licencia, nueva_password):
    """Restablece la contraseña de una carnicería demostrando la identidad con el
    CÓDIGO DE LICENCIA con el que se dio de alta (no hace falta enviar emails).
    Devuelve (True, None) o (False, motivo)."""
    email = (email or "").strip().lower()
    licencia = (licencia or "").strip()
    if len(nueva_password or "") < 4:
        return (False, "La contraseña debe tener al menos 4 caracteres.")
    conn = _connect()
    try:
        t = conn.execute("SELECT id FROM tiendas WHERE LOWER(email) = ?", (email,)).fetchone()
        if not t:
            return (False, "No hay ninguna carnicería con ese email.")
        lic = conn.execute(
            "SELECT tienda_id FROM licencias WHERE codigo = ?", (licencia,)
        ).fetchone()
        if not lic or lic["tienda_id"] != t["id"]:
            return (False, "El código de licencia no corresponde a esa carnicería.")
        conn.execute(
            "UPDATE tiendas SET password_hash = ? WHERE id = ?",
            (_hash(nueva_password), t["id"]),
        )
        conn.commit()
        return (True, None)
    finally:
        conn.close()


def borrar_tienda(tienda_id):
    """Elimina por completo una carnicería y todos sus datos (pedidos, productos,
    fotos, ofertas, reseñas, avisos, recurrentes, fidelidad...). Irreversible.
    Libera la licencia con la que se dio de alta para poder reutilizarla."""
    conn = _connect()
    try:
        # Fotos de sus productos (referencian producto_id).
        conn.execute(
            "DELETE FROM producto_fotos WHERE producto_id IN "
            "(SELECT id FROM productos WHERE tienda_id = ?)",
            (tienda_id,),
        )
        for tabla in ("pedidos", "productos", "ofertas", "resenas", "seguidores",
                      "avisos", "recurrentes", "exentos_pago", "fidelidad",
                      "revertir_precios", "reservas", "tienda_portada"):
            conn.execute("DELETE FROM %s WHERE tienda_id = ?" % tabla, (tienda_id,))
        # Libera la licencia (queda disponible otra vez).
        conn.execute(
            "UPDATE licencias SET usada = 0, tienda_id = NULL WHERE tienda_id = ?",
            (tienda_id,),
        )
        conn.execute("DELETE FROM tiendas WHERE id = ?", (tienda_id,))
        conn.commit()
    finally:
        conn.close()


# ------------------------------------------------ compradores (cuentas web) ---

def crear_comprador(nombre, email, password):
    """Registra un comprador. Devuelve (True, id) o (False, motivo)."""
    conn = _connect()
    try:
        if conn.execute("SELECT 1 FROM compradores WHERE email = ?", (email,)).fetchone():
            return (False, "Ya hay una cuenta con ese email.")
        cid = _insert_id(
            conn,
            "INSERT INTO compradores (nombre, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
            (nombre, email, _hash(password), _now()),
        )
        conn.commit()
        return (True, cid)
    finally:
        conn.close()


def login_comprador(email, password):
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM compradores WHERE email = ?", (email,)).fetchone()
    finally:
        conn.close()
    if row and check_password_hash(row["password_hash"], password):
        return dict(row)
    return None


def get_comprador(comprador_id):
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT id, nombre, email, premium FROM compradores WHERE id = ?", (comprador_id,)
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def set_comprador_premium(comprador_id, premium):
    """Activa o cancela el premium de un comprador (pago simulado)."""
    conn = _connect()
    try:
        conn.execute(
            "UPDATE compradores SET premium = ? WHERE id = ?",
            (1 if premium else 0, comprador_id),
        )
        conn.commit()
    finally:
        conn.close()


def get_comprador_by_email(email):
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT id, nombre, email FROM compradores WHERE LOWER(email) = ?",
            ((email or "").strip().lower(),),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def actualizar_comprador(comprador_id, nombre):
    nombre = (nombre or "").strip()
    if not nombre:
        return
    conn = _connect()
    try:
        conn.execute("UPDATE compradores SET nombre = ? WHERE id = ?", (nombre, comprador_id))
        conn.commit()
    finally:
        conn.close()


def cambiar_password_comprador(comprador_id, nueva_password):
    conn = _connect()
    try:
        conn.execute(
            "UPDATE compradores SET password_hash = ? WHERE id = ?",
            (_hash(nueva_password), comprador_id),
        )
        conn.commit()
    finally:
        conn.close()


def password_comprador_ok(comprador_id, password):
    """Comprueba la contraseña actual de un comprador (para cambios seguros)."""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT password_hash FROM compradores WHERE id = ?", (comprador_id,)
        ).fetchone()
    finally:
        conn.close()
    return bool(row) and check_password_hash(row["password_hash"], password)


def tiene_tienda_email(email):
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT 1 FROM tiendas WHERE LOWER(email) = ?",
            ((email or "").strip().lower(),),
        ).fetchone()
    finally:
        conn.close()
    return row is not None


def set_password_tienda_email(email, nueva_password):
    conn = _connect()
    try:
        conn.execute(
            "UPDATE tiendas SET password_hash = ? WHERE LOWER(email) = ?",
            (_hash(nueva_password), (email or "").strip().lower()),
        )
        conn.commit()
    finally:
        conn.close()


def set_password_comprador_email(email, nueva_password):
    conn = _connect()
    try:
        conn.execute(
            "UPDATE compradores SET password_hash = ? WHERE LOWER(email) = ?",
            (_hash(nueva_password), (email or "").strip().lower()),
        )
        conn.commit()
    finally:
        conn.close()


# --------------------------------------- recuperar contraseña por correo ---

def crear_reset_token(email, tipo, horas=2):
    """Crea un token de recuperación (caduca en 'horas'). Devuelve el token."""
    token = secrets.token_urlsafe(32)
    expira = (datetime.now(timezone.utc) + timedelta(hours=horas)).isoformat()
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO reset_tokens (token, email, tipo, expira_en, created_at) VALUES (?, ?, ?, ?, ?)",
            (token, (email or "").strip().lower(), tipo, expira, _now()),
        )
        conn.commit()
    finally:
        conn.close()
    return token


def get_reset_token(token):
    """Devuelve el token si existe y no ha caducado, o None."""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT email, tipo, expira_en FROM reset_tokens WHERE token = ?", (token,)
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    if row["expira_en"] < _now():
        borrar_reset_token(token)
        return None
    return dict(row)


def borrar_reset_token(token):
    conn = _connect()
    try:
        conn.execute("DELETE FROM reset_tokens WHERE token = ?", (token,))
        conn.commit()
    finally:
        conn.close()


def set_premium_desc(tienda_id, pct):
    """% de descuento que la tienda da a los clientes premium (0 = ninguno)."""
    try:
        pct = max(0.0, min(90.0, float(pct or 0)))
    except (TypeError, ValueError):
        pct = 0.0
    conn = _connect()
    try:
        conn.execute("UPDATE tiendas SET premium_desc = ? WHERE id = ?", (pct, tienda_id))
        conn.commit()
    finally:
        conn.close()


def set_ubicacion(tienda_id, lat, lng):
    """Guarda la ubicación (lat/lng) de la tienda para el mapa. Valores fuera de
    rango se ignoran (quedan sin ubicación)."""
    try:
        lat = float(lat); lng = float(lng)
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            return
    except (TypeError, ValueError):
        return
    conn = _connect()
    try:
        conn.execute("UPDATE tiendas SET lat = ?, lng = ? WHERE id = ?", (lat, lng, tienda_id))
        conn.commit()
    finally:
        conn.close()


def tiendas_para_mapa():
    """Tiendas activas CON ubicación, para pintarlas en el mapa."""
    owner = _owner_email()
    excl = " AND LOWER(email) != ?" if owner else ""
    p = (owner,) if owner else ()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, nombre, direccion, lat, lng, abierta FROM tiendas "
            "WHERE activa = 1 AND lat IS NOT NULL AND lng IS NOT NULL" + excl,
            p,
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


# ---------------------------------------------- notificaciones push (PWA) ---

def guardar_push_sub(web_id, endpoint, p256dh, auth):
    conn = _connect()
    try:
        conn.execute(
            """INSERT INTO push_subs (web_id, endpoint, p256dh, auth, created_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(endpoint) DO UPDATE SET
                   web_id = excluded.web_id, p256dh = excluded.p256dh, auth = excluded.auth""",
            (str(web_id), endpoint, p256dh, auth, _now()),
        )
        conn.commit()
    finally:
        conn.close()


def borrar_push_sub(endpoint):
    conn = _connect()
    try:
        conn.execute("DELETE FROM push_subs WHERE endpoint = ?", (endpoint,))
        conn.commit()
    finally:
        conn.close()


def get_push_subs(web_id):
    """Suscripciones push de un comprador (puede tener varias: móvil, PC...)."""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT endpoint, p256dh, auth FROM push_subs WHERE web_id = ?", (str(web_id),)
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_push_subs_de_varios(web_ids):
    """Suscripciones push de una lista de web_ids (para avisar a varios a la vez)."""
    ids = [str(w) for w in web_ids if w]
    if not ids:
        return []
    marcas = ",".join(["?"] * len(ids))
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT web_id, endpoint, p256dh, auth FROM push_subs WHERE web_id IN (%s)" % marcas,
            ids,
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


# ------------------------------------------------ estadísticas del dueño ---

def _owner_email():
    """Email del dueño de la plataforma (en minúsculas) o None. Su 'tienda' es
    solo la llave para entrar al panel del dueño: NO es una carnicería real, así
    que se oculta de los listados públicos y de las estadísticas."""
    email = (config.OWNER_EMAIL or "").strip().lower()
    return email or None


def estadisticas_dueno():
    """Métricas globales de la plataforma (para el panel del dueño). No cuenta la
    cuenta-administrador del dueño como si fuera una carnicería."""
    owner = _owner_email()
    # Cláusula para excluir la tienda del dueño (si hay email configurado).
    excl = " AND LOWER(email) != ?" if owner else ""
    p = (owner,) if owner else ()
    conn = _connect()
    try:
        def n(sql, params=()):
            return conn.execute(sql, params).fetchone()["c"]
        return {
            "tiendas": n("SELECT COUNT(*) c FROM tiendas WHERE activa = 1" + excl, p),
            "compradores": n("SELECT COUNT(*) c FROM compradores"),
            "pedidos": n("SELECT COUNT(*) c FROM pedidos"),
            "licencias_usadas": n("SELECT COUNT(*) c FROM licencias WHERE usada = 1"),
            "licencias_libres": n("SELECT COUNT(*) c FROM licencias WHERE usada = 0"),
            "de_pago": n("SELECT COUNT(*) c FROM tiendas WHERE activa = 1 AND mensualidad_gratis = 0" + excl, p),
            "gratis": n("SELECT COUNT(*) c FROM tiendas WHERE activa = 1 AND mensualidad_gratis = 1" + excl, p),
        }
    finally:
        conn.close()


def get_tiendas_todas():
    """Lista de carnicerías para el panel del dueño (excluye su cuenta-administrador)."""
    owner = _owner_email()
    excl = " WHERE LOWER(email) != ?" if owner else ""
    p = (owner,) if owner else ()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, nombre, email, activa, mensualidad_gratis, created_at "
            "FROM tiendas" + excl + " ORDER BY id DESC",
            p,
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_tiendas_activas():
    """Tiendas activas con su valoración media, ordenadas de mejor valorada a
    peor (las sin valoración al final). Oculta la cuenta-administrador del dueño."""
    owner = _owner_email()
    excl = " AND LOWER(t.email) != ?" if owner else ""
    p = (owner,) if owner else ()
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT t.*,
                      (SELECT ROUND(AVG(estrellas),1) FROM resenas r WHERE r.tienda_id=t.id) AS media,
                      (SELECT COUNT(*) FROM resenas r WHERE r.tienda_id=t.id) AS n_resenas
               FROM tiendas t WHERE t.activa = 1""" + excl + """
               ORDER BY media DESC NULLS LAST, t.nombre""",
            p,
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def set_tienda_activa(tienda_id, activa):
    """Activa o suspende una carnicería en la plataforma (la usa el dueño). Una
    tienda suspendida no aparece a los compradores ni puede operar."""
    conn = _connect()
    try:
        conn.execute(
            "UPDATE tiendas SET activa = ? WHERE id = ?",
            (1 if activa else 0, tienda_id),
        )
        conn.commit()
    finally:
        conn.close()


def set_tienda_abierta(tienda_id, abierta):
    conn = _connect()
    try:
        conn.execute(
            "UPDATE tiendas SET abierta = ? WHERE id = ?",
            (1 if abierta else 0, tienda_id),
        )
        conn.commit()
    finally:
        conn.close()


# ------------------------------------------------ horario / tiempo de prep ---
# El horario es un JSON: {"0": [["09:00","14:00"],["17:00","20:00"]], ...}
# donde la clave es el día de la semana (0=lunes ... 6=domingo) y el valor es
# una lista de franjas [apertura, cierre]. Si un día no aparece, está cerrado.

_DIAS = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]


def set_horario(tienda_id, horario_dict):
    """Guarda el horario semanal (dict) como JSON. Pasa {} para 'sin horario'."""
    conn = _connect()
    try:
        conn.execute(
            "UPDATE tiendas SET horario = ? WHERE id = ?",
            (json.dumps(horario_dict or {}), tienda_id),
        )
        conn.commit()
    finally:
        conn.close()


def set_tiempo_prep(tienda_id, minutos):
    conn = _connect()
    try:
        conn.execute(
            "UPDATE tiendas SET tiempo_prep = ? WHERE id = ?",
            (int(minutos or 0), tienda_id),
        )
        conn.commit()
    finally:
        conn.close()


def _serie_dias(rows_map, dias):
    """Construye la lista de los últimos 'dias' días con sus valores (0 si faltan).
    rows_map: {'YYYY-MM-DD': (n, ingresos)}."""
    dias_es = ["L", "M", "X", "J", "V", "S", "D"]
    hoy = _ahora_local().date()
    serie = []
    for i in range(dias - 1, -1, -1):
        d = hoy - timedelta(days=i)
        clave = d.isoformat()
        n, ing = rows_map.get(clave, (0, 0.0))
        serie.append({
            "fecha": clave,
            "etiqueta": "%s %d" % (dias_es[d.weekday()], d.day),
            "n": n,
            "ingresos": round(float(ing or 0), 2),
        })
    return serie


def ventas_por_dia(tienda_id, dias=7):
    """Ventas (nº de pedidos e ingresos) de los últimos 'dias' días de una tienda."""
    desde = (_ahora_local().date() - timedelta(days=dias - 1)).isoformat()
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT SUBSTR(created_at, 1, 10) d, COUNT(*) n,
                      COALESCE(SUM(cantidad_kg * precio_kg), 0) ingresos
               FROM pedidos
               WHERE tienda_id = ? AND estado != 'cancelado' AND SUBSTR(created_at,1,10) >= ?
               GROUP BY SUBSTR(created_at, 1, 10)""",
            (tienda_id, desde),
        ).fetchall()
    finally:
        conn.close()
    return _serie_dias({r["d"]: (r["n"], r["ingresos"]) for r in rows}, dias)


def ventas_plataforma_por_dia(dias=7):
    """Ventas de TODA la plataforma por día (para el panel del dueño)."""
    desde = (_ahora_local().date() - timedelta(days=dias - 1)).isoformat()
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT SUBSTR(created_at, 1, 10) d, COUNT(*) n,
                      COALESCE(SUM(cantidad_kg * precio_kg), 0) ingresos
               FROM pedidos
               WHERE estado != 'cancelado' AND SUBSTR(created_at,1,10) >= ?
               GROUP BY SUBSTR(created_at, 1, 10)""",
            (desde,),
        ).fetchall()
    finally:
        conn.close()
    return _serie_dias({r["d"]: (r["n"], r["ingresos"]) for r in rows}, dias)


def set_max_por_franja(tienda_id, n):
    """Máximo de pedidos por franja de recogida (0 = sin límite)."""
    conn = _connect()
    try:
        conn.execute(
            "UPDATE tiendas SET max_por_franja = ? WHERE id = ?",
            (max(0, int(n or 0)), tienda_id),
        )
        conn.commit()
    finally:
        conn.close()


def pedidos_por_franja_hoy(tienda_id):
    """Cuántos pedidos activos (no cancelados) hay para cada hora de recogida HOY.
    Devuelve {'HH:MM': n}. Para no pasarse del límite por franja."""
    desde = (datetime.now(timezone.utc) - timedelta(hours=18)).isoformat()
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT hora_recogida, COUNT(*) n FROM pedidos
               WHERE tienda_id = ? AND hora_recogida IS NOT NULL
                     AND estado != 'cancelado' AND created_at >= ?
               GROUP BY hora_recogida""",
            (tienda_id, desde),
        ).fetchall()
    finally:
        conn.close()
    return {r["hora_recogida"]: r["n"] for r in rows}


def get_horario(tienda):
    """Devuelve el horario (dict) de una tienda (dict) o {} si no tiene."""
    if not tienda:
        return {}
    bruto = tienda.get("horario") if isinstance(tienda, dict) else None
    if not bruto:
        return {}
    try:
        return json.loads(bruto)
    except (ValueError, TypeError):
        return {}


try:
    from zoneinfo import ZoneInfo
    _ZONA = ZoneInfo(config.TZ)
except Exception:  # noqa: BLE001  (sin tz disponible: usamos UTC)
    _ZONA = None


def _ahora_local():
    """Hora actual EN LA ZONA de la carnicería (por defecto España, Europe/Madrid),
    para que el horario y las franjas de recogida cuadren con el reloj real."""
    if _ZONA is not None:
        return datetime.now(_ZONA)
    return datetime.now(timezone.utc)


def esta_en_horario(tienda, momento=None):
    """¿La tienda está dentro de su horario de apertura ahora mismo?
    Si no tiene horario configurado, se considera SIEMPRE dentro de horario
    (manda entonces el interruptor manual 'abierta')."""
    horario = get_horario(tienda)
    if not horario:
        return True
    m = momento or _ahora_local()
    franjas = horario.get(str(m.weekday())) or []
    hhmm = m.strftime("%H:%M")
    for franja in franjas:
        if len(franja) == 2 and franja[0] <= hhmm < franja[1]:
            return True
    return False


def franjas_horas_disponibles(tienda, dia_weekday=None, paso_min=30, momento=None):
    """Lista de horas ('HH:MM') a las que se puede recoger un pedido HOY (o el
    día indicado), dentro del horario de apertura y ya pasadas de la hora actual.
    Si la tienda no tiene horario, devuelve [] (el cliente escribe la hora libre)."""
    horario = get_horario(tienda)
    if not horario:
        return []
    m = momento or _ahora_local()
    dia = m.weekday() if dia_weekday is None else dia_weekday
    franjas = horario.get(str(dia)) or []
    ahora_hhmm = m.strftime("%H:%M") if dia == m.weekday() else "00:00"
    horas = []
    for apertura, cierre in franjas:
        h, mnt = int(apertura[:2]), int(apertura[3:5])
        fin_h, fin_m = int(cierre[:2]), int(cierre[3:5])
        actual = h * 60 + mnt
        fin = fin_h * 60 + fin_m
        while actual < fin:
            etq = "%02d:%02d" % (actual // 60, actual % 60)
            if etq >= ahora_hhmm:
                horas.append(etq)
            actual += paso_min
    return horas


# ------------------------------------------------------------------ avisos ---

def crear_aviso(tienda_id, texto):
    texto = (texto or "").strip()
    if not texto:
        return
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO avisos (tienda_id, texto, created_at) VALUES (?, ?, ?)",
            (tienda_id, texto, _now()),
        )
        conn.commit()
    finally:
        conn.close()


def get_avisos(tienda_id, limite=10):
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, texto, created_at FROM avisos WHERE tienda_id = ? ORDER BY id DESC LIMIT ?",
            (tienda_id, limite),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def borrar_aviso(tienda_id, aviso_id):
    conn = _connect()
    try:
        conn.execute(
            "DELETE FROM avisos WHERE id = ? AND tienda_id = ?", (aviso_id, tienda_id)
        )
        conn.commit()
    finally:
        conn.close()


# ------------------------------------------------ reservas de carrito ---

def sincronizar_reservas(tienda_id, web_id, lineas, minutos=30, firme=0):
    """Refleja en la BD lo que un cliente tiene en su carrito de una tienda, para
    que otros vean "X kg en carrito de otros". Reescribe sus reservas (suma por
    producto) con una caducidad de 'minutos'. lineas: [{producto_id, cantidad}].
    firme=1 (clientes premium) hace que la reserva SÍ bloquee el stock a los demás."""
    expira = (datetime.now(timezone.utc) + timedelta(minutes=minutos)).isoformat()
    por_producto = {}
    for l in lineas:
        por_producto[l["producto_id"]] = por_producto.get(l["producto_id"], 0) + l["cantidad"]
    conn = _connect()
    try:
        conn.execute(
            "DELETE FROM reservas WHERE tienda_id = ? AND web_id = ?",
            (tienda_id, str(web_id)),
        )
        for pid, kg in por_producto.items():
            conn.execute(
                """INSERT INTO reservas (tienda_id, web_id, producto_id, cantidad_kg, expira_en, firme)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (tienda_id, str(web_id), pid, kg, expira, 1 if firme else 0),
            )
        conn.commit()
    finally:
        conn.close()


def web_ids_clientes_de_tienda(tienda_id):
    """web_ids (compradores de la app) que han pedido alguna vez en esa tienda,
    para avisarles de ofertas por push."""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT DISTINCT chat_id FROM pedidos WHERE tienda_id = ? AND chat_id LIKE 'user-%'",
            (tienda_id,),
        ).fetchall()
    finally:
        conn.close()
    return [r["chat_id"] for r in rows]


def web_ids_con_producto(tienda_id, producto_id, excluir_web_id):
    """web_ids de OTROS clientes que tienen ese producto reservado en su carrito
    (no caducado). Para avisarles de que se está agotando."""
    ahora = _now()
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT DISTINCT web_id FROM reservas
               WHERE tienda_id = ? AND producto_id = ? AND web_id != ? AND expira_en >= ?""",
            (tienda_id, producto_id, str(excluir_web_id), ahora),
        ).fetchall()
    finally:
        conn.close()
    return [r["web_id"] for r in rows]


def reservas_firmes_de_otros(tienda_id, web_id):
    """kg reservados EN FIRME (premium) por OTROS clientes, por producto. Estos sí
    bloquean el stock disponible para los demás."""
    ahora = _now()
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT producto_id, SUM(cantidad_kg) kg FROM reservas
               WHERE tienda_id = ? AND web_id != ? AND firme = 1 AND expira_en >= ?
               GROUP BY producto_id""",
            (tienda_id, str(web_id), ahora),
        ).fetchall()
    finally:
        conn.close()
    return {r["producto_id"]: r["kg"] for r in rows}


def limpiar_reservas(tienda_id, web_id):
    """Borra las reservas de un cliente en una tienda (al confirmar o vaciar)."""
    conn = _connect()
    try:
        conn.execute(
            "DELETE FROM reservas WHERE tienda_id = ? AND web_id = ?",
            (tienda_id, str(web_id)),
        )
        conn.commit()
    finally:
        conn.close()


def reservas_de_otros(tienda_id, web_id):
    """kg reservados en carritos de OTROS clientes (no caducados), por producto.
    Devuelve {producto_id: kg}. De paso limpia las reservas ya caducadas."""
    ahora = _now()
    conn = _connect()
    try:
        conn.execute("DELETE FROM reservas WHERE expira_en < ?", (ahora,))
        rows = conn.execute(
            """SELECT producto_id, SUM(cantidad_kg) kg FROM reservas
               WHERE tienda_id = ? AND web_id != ? AND expira_en >= ?
               GROUP BY producto_id""",
            (tienda_id, str(web_id), ahora),
        ).fetchall()
        conn.commit()
    finally:
        conn.close()
    return {r["producto_id"]: r["kg"] for r in rows}


# --------------------------------------------------------------- fidelidad ---

def set_fidelidad(tienda_id, meta, premio):
    """Configura la tarjeta de fidelidad: cada 'meta' sellos, el 'premio'.
    meta=0 desactiva la fidelidad."""
    premio = (premio or "").strip() or None
    conn = _connect()
    try:
        conn.execute(
            "UPDATE tiendas SET fidelidad_meta = ?, fidelidad_premio = ? WHERE id = ?",
            (int(meta or 0), premio, tienda_id),
        )
        conn.commit()
    finally:
        conn.close()


def _sumar_sello(conn, tienda_id, chat_id):
    """Suma un sello y, si se alcanza la meta, cuenta un premio y reinicia.
    Se llama DENTRO de la transacción de crear_pedido (usa su conn)."""
    meta = conn.execute(
        "SELECT fidelidad_meta FROM tiendas WHERE id = ?", (tienda_id,)
    ).fetchone()
    meta = meta["fidelidad_meta"] if meta else 0
    if not meta or meta <= 0:
        return
    conn.execute(
        """INSERT INTO fidelidad (tienda_id, chat_id, sellos, premios)
           VALUES (?, ?, 1, 0)
           ON CONFLICT (tienda_id, chat_id) DO UPDATE SET sellos = fidelidad.sellos + 1""",
        (tienda_id, chat_id),
    )
    fila = conn.execute(
        "SELECT sellos, premios FROM fidelidad WHERE tienda_id = ? AND chat_id = ?",
        (tienda_id, chat_id),
    ).fetchone()
    if fila and fila["sellos"] >= meta:
        conn.execute(
            "UPDATE fidelidad SET sellos = sellos - ?, premios = premios + 1 "
            "WHERE tienda_id = ? AND chat_id = ?",
            (meta, tienda_id, chat_id),
        )


def get_fidelidad(tienda_id, chat_id):
    """Estado de fidelidad de un cliente en una tienda: sellos, meta, premio y
    premios pendientes. Devuelve None si la tienda no tiene fidelidad activa."""
    conn = _connect()
    try:
        t = conn.execute(
            "SELECT fidelidad_meta, fidelidad_premio FROM tiendas WHERE id = ?",
            (tienda_id,),
        ).fetchone()
        if not t or not t["fidelidad_meta"]:
            return None
        f = conn.execute(
            "SELECT sellos, premios FROM fidelidad WHERE tienda_id = ? AND chat_id = ?",
            (tienda_id, str(chat_id)),
        ).fetchone()
    finally:
        conn.close()
    return {
        "sellos": f["sellos"] if f else 0,
        "premios": f["premios"] if f else 0,
        "meta": t["fidelidad_meta"],
        "premio": t["fidelidad_premio"] or "un regalo",
    }


# ----------------------------------------------------- exenciones de pago ---

def es_exento_pago(tienda_id, chat_id):
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT 1 FROM exentos_pago WHERE tienda_id = ? AND chat_id = ?",
            (tienda_id, str(chat_id)),
        ).fetchone()
    finally:
        conn.close()
    return row is not None


def set_exento_pago(tienda_id, chat_id, exento):
    conn = _connect()
    try:
        if exento:
            conn.execute(
                "INSERT INTO exentos_pago (tienda_id, chat_id) VALUES (?, ?) "
                "ON CONFLICT (tienda_id, chat_id) DO NOTHING",
                (tienda_id, str(chat_id)),
            )
        else:
            conn.execute(
                "DELETE FROM exentos_pago WHERE tienda_id = ? AND chat_id = ?",
                (tienda_id, str(chat_id)),
            )
        conn.commit()
    finally:
        conn.close()


# ------------------------------------------------------ pedidos recurrentes ---

def crear_recurrente(tienda_id, chat_id, cliente, producto_id, cantidad_kg,
                     cada_dias=7, hora=None, pago="online"):
    """Crea una suscripción de pedido recurrente. Devuelve el id o None."""
    hora = (hora or "").strip() or None
    pago = "online" if pago == "online" else "tienda"
    conn = _connect()
    try:
        prod = conn.execute(
            "SELECT nombre FROM productos WHERE id = ? AND tienda_id = ?",
            (producto_id, tienda_id),
        ).fetchone()
        if prod is None:
            return None
        proxima = datetime.now(timezone.utc).date().isoformat()  # el primero, ya
        nuevo_id = _insert_id(
            conn,
            """INSERT INTO recurrentes
                 (tienda_id, chat_id, cliente, producto_id, producto_nombre,
                  cantidad_kg, cada_dias, hora, pago, activo, proxima, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            (tienda_id, str(chat_id), cliente, producto_id, prod["nombre"],
             cantidad_kg, int(cada_dias or 7), hora, pago, proxima, _now()),
        )
        conn.commit()
        return nuevo_id
    finally:
        conn.close()


def get_recurrentes_de_cliente(chat_id):
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT r.*, t.nombre AS tienda FROM recurrentes r
               JOIN tiendas t ON t.id = r.tienda_id
               WHERE r.chat_id = ? ORDER BY r.id DESC""",
            (str(chat_id),),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_recurrentes_de_tienda(tienda_id):
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM recurrentes WHERE tienda_id = ? ORDER BY id DESC",
            (tienda_id,),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def set_recurrente_activo(recurrente_id, chat_id, activo):
    """Activa/pausa una suscripción (solo su dueño, por chat_id)."""
    conn = _connect()
    try:
        conn.execute(
            "UPDATE recurrentes SET activo = ? WHERE id = ? AND chat_id = ?",
            (1 if activo else 0, recurrente_id, str(chat_id)),
        )
        conn.commit()
    finally:
        conn.close()


def generar_pedidos_recurrentes():
    """Crea los pedidos de las suscripciones cuya fecha 'proxima' ya llegó y
    avanza su próxima fecha. Idempotente por día. Devuelve la lista de pedidos
    creados [(pedido_id, chat_id, tienda_id, producto_nombre, cantidad_kg)]."""
    hoy = datetime.now(timezone.utc).date()
    creados = []
    conn = _connect()
    try:
        pendientes = conn.execute(
            "SELECT * FROM recurrentes WHERE activo = 1 AND proxima <= ?",
            (hoy.isoformat(),),
        ).fetchall()
    finally:
        conn.close()
    for r in pendientes:
        # El recurrente online se marca pagado (pago simulado). El exento paga en tienda.
        exento = es_exento_pago(r["tienda_id"], r["chat_id"])
        pago = "tienda" if (exento or r["pago"] != "online") else "online"
        pagado = 0 if pago == "tienda" else 1
        ok, pid = crear_pedido(
            tienda_id=r["tienda_id"], cliente=r["cliente"],
            producto_id=r["producto_id"], cantidad_kg=r["cantidad_kg"],
            chat_id=r["chat_id"], hora_recogida=r["hora"], notas="Pedido recurrente",
            pago=pago, pagado=pagado,
        )
        # Avanza la próxima fecha aunque falle por falta de stock (no se acumula).
        proxima = (hoy + timedelta(days=int(r["cada_dias"] or 7))).isoformat()
        conn2 = _connect()
        try:
            conn2.execute(
                "UPDATE recurrentes SET proxima = ? WHERE id = ?", (proxima, r["id"])
            )
            conn2.commit()
        finally:
            conn2.close()
        if ok:
            creados.append((pid, r["chat_id"], r["tienda_id"],
                            r["producto_nombre"], r["cantidad_kg"]))
    return creados


def resumen_dia(tienda_id):
    """Resumen de las últimas 24h de una tienda: nº de pedidos, ingresos y el
    producto más pedido (en kg)."""
    desde = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    conn = _connect()
    try:
        r = conn.execute(
            """SELECT COUNT(*) n, COALESCE(SUM(cantidad_kg * precio_kg), 0) ingresos
               FROM pedidos WHERE tienda_id = ? AND created_at >= ?""",
            (tienda_id, desde),
        ).fetchone()
        top = conn.execute(
            """SELECT producto_nombre, SUM(cantidad_kg) kg FROM pedidos
               WHERE tienda_id = ? AND created_at >= ?
               GROUP BY producto_nombre ORDER BY kg DESC LIMIT 1""",
            (tienda_id, desde),
        ).fetchone()
    finally:
        conn.close()
    return {
        "pedidos": r["n"],
        "ingresos": round(float(r["ingresos"] or 0), 2),
        "top": top["producto_nombre"] if top else None,
    }


# --------------------------------------------------------------- productos ---

def get_productos(tienda_id, solo_con_stock=False):
    conn = _connect()
    try:
        sql = "SELECT * FROM productos WHERE tienda_id = ?"
        if solo_con_stock:
            sql += " AND stock_kg > 0 AND activo = 1"
        sql += " ORDER BY nombre"
        rows = conn.execute(sql, (tienda_id,)).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_producto(producto_id):
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM productos WHERE id = ?", (producto_id,)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def crear_producto(tienda_id, nombre, precio_kg, stock_kg, categoria=None, unidad="kg"):
    categoria = (categoria or "").strip() or None
    unidad = "ud" if unidad == "ud" else "kg"
    conn = _connect()
    try:
        conn.execute(
            """INSERT INTO productos (tienda_id, nombre, precio_kg, stock_kg, categoria, unidad)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT (tienda_id, nombre) DO UPDATE SET
                   precio_kg = excluded.precio_kg, stock_kg = excluded.stock_kg,
                   categoria = excluded.categoria, unidad = excluded.unidad, activo = 1""",
            (tienda_id, nombre, precio_kg, stock_kg, categoria, unidad),
        )
        conn.commit()
    finally:
        conn.close()


def actualizar_precio(producto_id, precio_kg):
    _update_producto(producto_id, "precio_kg", precio_kg)


def actualizar_stock(producto_id, stock_kg):
    _update_producto(producto_id, "stock_kg", stock_kg)


def _update_producto(producto_id, campo, valor):
    conn = _connect()
    try:
        conn.execute(f"UPDATE productos SET {campo} = ? WHERE id = ?", (valor, producto_id))
        conn.commit()
    finally:
        conn.close()


def aplicar_descuento_global(tienda_id, tipo, valor):
    """Baja el precio de TODOS los productos de una tienda a la vez.
    tipo: 'porcentaje' (resta ese %) o 'fijo' (resta esos €). Nunca baja de 0.
    Devuelve cuántos productos se han actualizado."""
    conn = _connect()
    try:
        mayor = "GREATEST" if USE_PG else "MAX"  # función 'el mayor de dos' por motor
        if tipo == "porcentaje":
            factor = max(0.0, 1 - valor / 100.0)
            cur = conn.execute(
                "UPDATE productos SET precio_kg = ROUND(CAST(precio_kg * ? AS NUMERIC), 2) "
                "WHERE tienda_id = ?",
                (factor, tienda_id),
            )
        else:  # 'fijo'
            cur = conn.execute(
                f"UPDATE productos SET precio_kg = ROUND(CAST({mayor}(precio_kg - ?, 0) AS NUMERIC), 2) "
                "WHERE tienda_id = ?",
                (valor, tienda_id),
            )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def toggle_producto_activo(producto_id):
    conn = _connect()
    try:
        conn.execute("UPDATE productos SET activo = 1 - activo WHERE id = ?", (producto_id,))
        conn.commit()
        row = conn.execute("SELECT activo FROM productos WHERE id = ?", (producto_id,)).fetchone()
    finally:
        conn.close()
    return row["activo"] if row else None


def nombres_productos_disponibles():
    """Nombres únicos de productos disponibles (activos, con stock) en cualquier
    carnicería activa. Para ofrecerlos como botones en el bot."""
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT DISTINCT p.nombre
               FROM productos p JOIN tiendas t ON t.id = p.tienda_id
               WHERE t.activa = 1 AND p.activo = 1 AND p.stock_kg > 0
               ORDER BY p.nombre"""
        ).fetchall()
    finally:
        conn.close()
    return [r["nombre"] for r in rows]


def _normaliza(texto):
    """Minúsculas y sin tildes, para comparar escribas como escribas."""
    t = unicodedata.normalize("NFKD", (texto or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c)).strip()


def _parecido(consulta, nombre):
    """Puntúa 0..1 cuánto se parece la 'consulta' al 'nombre' del producto,
    tolerando tildes, plurales y faltas de ortografía (solomiyo ~ solomillo)."""
    nq = _normaliza(consulta)
    nn = _normaliza(nombre)
    if not nq:
        return 0.0
    if nq in nn:
        return 1.0
    # Ignoramos palabras cortas ("de", "la"...) para que no cuelen falsos positivos.
    palabras = [w for w in nn.split() if len(w) > 2] or nn.split()
    tokens = [t for t in nq.split() if len(t) > 2] or nq.split()
    puntos = []
    for tok in tokens:
        if any(tok in w or w in tok for w in palabras):
            puntos.append(1.0)
        else:
            puntos.append(max((difflib.SequenceMatcher(None, tok, w).ratio()
                               for w in palabras), default=0.0))
    base = sum(puntos) / len(puntos) if puntos else 0.0
    return max(base, difflib.SequenceMatcher(None, nq, nn).ratio())


def buscar_producto_en_tiendas(nombre, umbral=0.6):
    """Busca un producto en todas las tiendas activas tolerando erratas y tildes,
    y lo devuelve ordenado por mejor coincidencia y, a igualdad, del más barato al
    más caro. Para recomendar dónde comprar."""
    if not (nombre or "").strip():
        return []
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT p.id AS producto_id, p.nombre, p.precio_kg, p.stock_kg, p.unidad,
                      t.id AS tienda_id, t.nombre AS tienda, t.direccion,
                      (SELECT ROUND(AVG(estrellas),1) FROM resenas r WHERE r.tienda_id=t.id) AS media
               FROM productos p JOIN tiendas t ON t.id = p.tienda_id
               WHERE t.activa = 1 AND p.activo = 1 AND p.stock_kg > 0
               ORDER BY p.precio_kg ASC"""
        ).fetchall()
    finally:
        conn.close()
    res = []
    for r in rows:
        s = _parecido(nombre, r["nombre"])
        if s >= umbral:
            d = dict(r); d["_score"] = s; res.append(d)
    res.sort(key=lambda d: (-d["_score"], d["precio_kg"]))
    return res


# ----------------------------------------------------------------- pedidos ---

def crear_pedido(tienda_id, cliente, producto_id, cantidad_kg, chat_id=None,
                 hora_recogida=None, notas=None, pago="tienda", pagado=0,
                 precio_kg=None):
    """Registra un pedido descontando stock de forma atómica.
    pago: 'tienda' (paga físicamente) | 'online' (pago simulado). pagado: 0/1.
    precio_kg: si se indica, se cobra ese precio (p. ej. con descuento premium);
    si es None, se usa el precio actual del producto.
    Devuelve (True, pedido_id) o (False, stock_disponible)."""
    hora_recogida = (hora_recogida or "").strip() or None
    notas = (notas or "").strip() or None
    pago = "online" if pago == "online" else "tienda"
    pagado = 1 if pagado else 0
    conn = _connect()
    try:
        prod = conn.execute(
            "SELECT * FROM productos WHERE id = ? AND tienda_id = ?",
            (producto_id, tienda_id),
        ).fetchone()
        if prod is None:
            return (False, 0.0)
        cur = conn.execute(
            "UPDATE productos SET stock_kg = stock_kg - ? WHERE id = ? AND stock_kg >= ?",
            (cantidad_kg, producto_id, cantidad_kg),
        )
        if cur.rowcount == 0:
            conn.rollback()
            return (False, prod["stock_kg"])
        precio = prod["precio_kg"] if precio_kg is None else round(float(precio_kg), 2)
        unidad = prod["unidad"] if "unidad" in prod.keys() else "kg"
        nuevo_id = _insert_id(
            conn,
            """INSERT INTO pedidos
                 (tienda_id, cliente, producto_id, producto_nombre, cantidad_kg,
                  precio_kg, estado, chat_id, hora_recogida, notas, pago, pagado, unidad, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 'pendiente', ?, ?, ?, ?, ?, ?, ?)""",
            (tienda_id, cliente, producto_id, prod["nombre"], cantidad_kg,
             precio, str(chat_id) if chat_id is not None else None,
             hora_recogida, notas, pago, pagado, unidad, _now()),
        )
        # Fidelidad: cada pedido suma un sello (si el cliente está identificado).
        if chat_id is not None:
            _sumar_sello(conn, tienda_id, str(chat_id))
        conn.commit()
        return (True, nuevo_id)
    finally:
        conn.close()


def get_pedidos(tienda_id, estado=None):
    conn = _connect()
    try:
        if estado:
            rows = conn.execute(
                "SELECT * FROM pedidos WHERE tienda_id = ? AND estado = ? ORDER BY id DESC",
                (tienda_id, estado),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM pedidos WHERE tienda_id = ? ORDER BY id DESC", (tienda_id,)
            ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def marcar_listo(pedido_id):
    conn = _connect()
    try:
        conn.execute("UPDATE pedidos SET estado = 'listo' WHERE id = ?", (pedido_id,))
        conn.commit()
        row = conn.execute("SELECT * FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def marcar_recogido(pedido_id, tienda_id):
    """Marca un pedido como recogido/entregado (sale de la lista activa)."""
    conn = _connect()
    try:
        conn.execute(
            "UPDATE pedidos SET estado = 'recogido' WHERE id = ? AND tienda_id = ?",
            (pedido_id, tienda_id),
        )
        conn.commit()
    finally:
        conn.close()


def cancelar_pedido(pedido_id, tienda_id):
    """Cancela un pedido y DEVUELVE su stock al producto. Solo si aún no estaba
    cancelado/recogido. Devuelve el pedido (dict) para poder avisar al cliente, o None."""
    conn = _connect()
    try:
        p = conn.execute(
            "SELECT * FROM pedidos WHERE id = ? AND tienda_id = ?",
            (pedido_id, tienda_id),
        ).fetchone()
        if p is None or p["estado"] in ("cancelado", "recogido"):
            return None
        conn.execute(
            "UPDATE productos SET stock_kg = stock_kg + ? WHERE id = ?",
            (p["cantidad_kg"], p["producto_id"]),
        )
        conn.execute("UPDATE pedidos SET estado = 'cancelado' WHERE id = ?", (pedido_id,))
        conn.commit()
        return dict(p)
    finally:
        conn.close()


def cancelar_pendientes(tienda_id):
    """Cancela TODOS los pedidos pendientes o listos de una tienda devolviendo el
    stock. Para el 'modo problema'. Devuelve la lista de pedidos cancelados."""
    conn = _connect()
    try:
        pend = conn.execute(
            "SELECT * FROM pedidos WHERE tienda_id = ? AND estado IN ('pendiente','listo')",
            (tienda_id,),
        ).fetchall()
        for p in pend:
            conn.execute(
                "UPDATE productos SET stock_kg = stock_kg + ? WHERE id = ?",
                (p["cantidad_kg"], p["producto_id"]),
            )
        conn.execute(
            "UPDATE pedidos SET estado = 'cancelado' WHERE tienda_id = ? AND estado IN ('pendiente','listo')",
            (tienda_id,),
        )
        conn.commit()
    finally:
        conn.close()
    return [dict(p) for p in pend]


# ---------------------------------------------------------------- clientes ---

def registrar_cliente(chat_id):
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO clientes (chat_id, nombre, created_at) VALUES (?, NULL, ?) "
            "ON CONFLICT (chat_id) DO NOTHING",
            (str(chat_id), _now()),
        )
        conn.commit()
    finally:
        conn.close()


def guardar_cliente(chat_id, nombre):
    conn = _connect()
    try:
        conn.execute(
            """INSERT INTO clientes (chat_id, nombre, created_at) VALUES (?, ?, ?)
               ON CONFLICT(chat_id) DO UPDATE SET nombre = excluded.nombre""",
            (str(chat_id), nombre, _now()),
        )
        conn.commit()
    finally:
        conn.close()


def get_cliente_nombre(chat_id):
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT nombre FROM clientes WHERE chat_id = ?", (str(chat_id),)
        ).fetchone()
    finally:
        conn.close()
    return row["nombre"] if row and row["nombre"] else None


def set_cliente_tienda(chat_id, tienda_id):
    """Recuerda qué tienda ha elegido el cliente."""
    conn = _connect()
    try:
        conn.execute(
            """INSERT INTO clientes (chat_id, tienda_id, created_at) VALUES (?, ?, ?)
               ON CONFLICT(chat_id) DO UPDATE SET tienda_id = excluded.tienda_id""",
            (str(chat_id), tienda_id, _now()),
        )
        conn.commit()
    finally:
        conn.close()


def get_cliente_tienda(chat_id):
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT tienda_id FROM clientes WHERE chat_id = ?", (str(chat_id),)
        ).fetchone()
    finally:
        conn.close()
    return row["tienda_id"] if row and row["tienda_id"] else None


def historial_cliente(chat_id, tienda_id, limite=5):
    """Productos que el cliente ha pedido antes en una tienda (para 'lo de siempre')."""
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT producto_nombre, COUNT(*) veces, MAX(id) ultimo_id
               FROM pedidos WHERE chat_id = ? AND tienda_id = ?
               GROUP BY producto_nombre ORDER BY veces DESC, ultimo_id DESC LIMIT ?""",
            (str(chat_id), tienda_id, limite),
        ).fetchall()
        salida = []
        for r in rows:
            ult = conn.execute(
                "SELECT cantidad_kg FROM pedidos WHERE id = ?", (r["ultimo_id"],)
            ).fetchone()
            salida.append({"producto": r["producto_nombre"], "veces": r["veces"],
                           "ultima_cantidad_kg": ult["cantidad_kg"]})
        return salida
    finally:
        conn.close()


def pedidos_de_cliente(chat_id, limite=20):
    """Historial de pedidos de un cliente (todas las tiendas), del más reciente
    al más antiguo, con el nombre de la carnicería."""
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT p.*, t.nombre AS tienda
               FROM pedidos p JOIN tiendas t ON t.id = p.tienda_id
               WHERE p.chat_id = ?
               ORDER BY p.id DESC LIMIT ?""",
            (str(chat_id), limite),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_chat_ids_de_tienda(tienda_id):
    """chat_ids de clientes de una tienda (la eligieron o le han pedido algo)."""
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT chat_id FROM clientes WHERE tienda_id = ?
               UNION
               SELECT chat_id FROM pedidos WHERE tienda_id = ? AND chat_id IS NOT NULL""",
            (tienda_id, tienda_id),
        ).fetchall()
    finally:
        conn.close()
    return [r["chat_id"] for r in rows]


# --------------------------------------------------------------- seguidores ---

def seguir(chat_id, tienda_id):
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO seguidores (chat_id, tienda_id, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT (chat_id, tienda_id) DO NOTHING",
            (str(chat_id), tienda_id, _now()),
        )
        conn.commit()
    finally:
        conn.close()


def dejar_de_seguir(chat_id, tienda_id):
    conn = _connect()
    try:
        conn.execute(
            "DELETE FROM seguidores WHERE chat_id = ? AND tienda_id = ?",
            (str(chat_id), tienda_id),
        )
        conn.commit()
    finally:
        conn.close()


def es_seguidor(chat_id, tienda_id):
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT 1 FROM seguidores WHERE chat_id = ? AND tienda_id = ?",
            (str(chat_id), tienda_id),
        ).fetchone()
    finally:
        conn.close()
    return row is not None


def get_tiendas_seguidas(chat_id):
    """Tiendas que sigue un cliente (dicts de tienda)."""
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT t.* FROM tiendas t JOIN seguidores s ON s.tienda_id = t.id
               WHERE s.chat_id = ? AND t.activa = 1 ORDER BY t.nombre""",
            (str(chat_id),),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_seguidores_ids(tienda_id):
    """chat_ids que siguen a una tienda (destinatarios de sus ofertas)."""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT chat_id FROM seguidores WHERE tienda_id = ?", (tienda_id,)
        ).fetchall()
    finally:
        conn.close()
    return [r["chat_id"] for r in rows]


# ----------------------------------------------------------------- ofertas ---

def guardar_oferta(tienda_id, texto, expira_en):
    """Publica una oferta con su fecha de caducidad (ISO en UTC)."""
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO ofertas (tienda_id, texto, expira_en, created_at) VALUES (?, ?, ?, ?)",
            (tienda_id, texto, expira_en, _now()),
        )
        conn.commit()
    finally:
        conn.close()


def ultima_oferta(tienda_id):
    """Última oferta VIGENTE (no caducada) de una tienda, o None."""
    conn = _connect()
    try:
        row = conn.execute(
            """SELECT texto, expira_en, created_at FROM ofertas
               WHERE tienda_id = ? AND expira_en IS NOT NULL AND expira_en > ?
               ORDER BY id DESC LIMIT 1""",
            (tienda_id, _now()),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


# ----------------------------------------------------------------- reseñas ---

def guardar_resena(tienda_id, chat_id, estrellas, comentario=None, foto=None):
    """Guarda/actualiza la valoración (1-5), un comentario y una foto opcionales.
    Si foto es None se conserva la que hubiera (no se borra al reeditar texto)."""
    estrellas = max(1, min(5, int(estrellas)))
    comentario = (comentario or "").strip() or None
    conn = _connect()
    try:
        if foto is None:
            conn.execute(
                """INSERT INTO resenas (tienda_id, chat_id, estrellas, comentario, created_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(tienda_id, chat_id) DO UPDATE SET
                       estrellas = excluded.estrellas, comentario = excluded.comentario,
                       created_at = excluded.created_at""",
                (tienda_id, str(chat_id), estrellas, comentario, _now()),
            )
        else:
            conn.execute(
                """INSERT INTO resenas (tienda_id, chat_id, estrellas, comentario, foto, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(tienda_id, chat_id) DO UPDATE SET
                       estrellas = excluded.estrellas, comentario = excluded.comentario,
                       foto = excluded.foto, created_at = excluded.created_at""",
                (tienda_id, str(chat_id), estrellas, comentario, foto, _now()),
            )
        conn.commit()
    finally:
        conn.close()


def get_resenas(tienda_id, limite=20):
    """Reseñas con comentario de una tienda, de la más reciente a la más antigua.
    Incluye la respuesta del carnicero y si tiene foto (no los datos, solo el id)."""
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT id, estrellas, comentario, respuesta, created_at, foto_reportada,
                      (foto IS NOT NULL) AS tiene_foto
               FROM resenas
               WHERE tienda_id = ? AND comentario IS NOT NULL
               ORDER BY id DESC LIMIT ?""",
            (tienda_id, limite),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def reportar_foto_resena(tienda_id, resena_id):
    """El carnicero avisa al dueño de una foto de reseña (verifica que es suya).
    No borra nada: la deja marcada para que el dueño la revise. Devuelve la reseña."""
    conn = _connect()
    try:
        conn.execute(
            "UPDATE resenas SET foto_reportada = 1 WHERE id = ? AND tienda_id = ? AND foto IS NOT NULL",
            (resena_id, tienda_id),
        )
        conn.commit()
        row = conn.execute(
            """SELECT r.id, r.estrellas, r.comentario, t.nombre AS tienda
               FROM resenas r JOIN tiendas t ON t.id = r.tienda_id WHERE r.id = ?""",
            (resena_id,),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def quitar_foto_resena(resena_id):
    """El dueño elimina la foto de una reseña (mantiene el texto/estrellas)."""
    conn = _connect()
    try:
        conn.execute(
            "UPDATE resenas SET foto = NULL, foto_reportada = 0 WHERE id = ?", (resena_id,)
        )
        conn.commit()
    finally:
        conn.close()


def mantener_foto_resena(resena_id):
    """El dueño decide dejar la foto: quita la marca de reportada."""
    conn = _connect()
    try:
        conn.execute("UPDATE resenas SET foto_reportada = 0 WHERE id = ?", (resena_id,))
        conn.commit()
    finally:
        conn.close()


def resenas_foto_reportada():
    """Reseñas con foto reportada (para que el dueño las revise), con el nombre
    de la tienda. No incluye los datos de la foto, solo el id para servirla."""
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT r.id, r.estrellas, r.comentario, t.nombre AS tienda, t.id AS tienda_id
               FROM resenas r JOIN tiendas t ON t.id = r.tienda_id
               WHERE r.foto_reportada = 1 AND r.foto IS NOT NULL
               ORDER BY r.id DESC"""
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def get_resena_foto(resena_id):
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT foto FROM resenas WHERE id = ?", (resena_id,)
        ).fetchone()
    finally:
        conn.close()
    return row["foto"] if row and row["foto"] else None


def responder_resena(tienda_id, resena_id, respuesta):
    """El carnicero responde a una reseña de SU tienda (verifica tienda_id)."""
    respuesta = (respuesta or "").strip() or None
    conn = _connect()
    try:
        conn.execute(
            "UPDATE resenas SET respuesta = ? WHERE id = ? AND tienda_id = ?",
            (respuesta, resena_id, tienda_id),
        )
        conn.commit()
    finally:
        conn.close()


def media_valoracion(tienda_id):
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT ROUND(AVG(estrellas),1) media, COUNT(*) n FROM resenas WHERE tienda_id = ?",
            (tienda_id,),
        ).fetchone()
    finally:
        conn.close()
    return {"media": row["media"], "n": row["n"]}


# ------------------------------------------------------ fotos de productos ---

def set_foto(producto_id, datos_b64, mime):
    conn = _connect()
    try:
        conn.execute(
            """INSERT INTO producto_fotos (producto_id, datos, mime, created_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(producto_id) DO UPDATE SET
                   datos = excluded.datos, mime = excluded.mime, created_at = excluded.created_at""",
            (producto_id, datos_b64, mime, _now()),
        )
        conn.commit()
    finally:
        conn.close()


def get_foto(producto_id):
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT datos, mime FROM producto_fotos WHERE producto_id = ?", (producto_id,)
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def ids_con_foto(tienda_id):
    """IDs de productos de una tienda que tienen foto (para mostrar el icono)."""
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT f.producto_id FROM producto_fotos f
               JOIN productos p ON p.id = f.producto_id WHERE p.tienda_id = ?""",
            (tienda_id,),
        ).fetchall()
    finally:
        conn.close()
    return {r["producto_id"] for r in rows}


# ----------------------------------------------- descuentos (gestión) ---

def crear_descuento(codigo, tipo, valor):
    conn = _connect()
    try:
        conn.execute(
            """INSERT INTO descuentos (codigo, tipo, valor, activo, usos, created_at)
               VALUES (?, ?, ?, 1, 0, ?)
               ON CONFLICT(codigo) DO UPDATE SET
                   tipo = excluded.tipo, valor = excluded.valor, activo = 1""",
            (codigo.strip().upper(), tipo, valor, _now()),
        )
        conn.commit()
    finally:
        conn.close()


def listar_descuentos():
    conn = _connect()
    try:
        rows = conn.execute("SELECT * FROM descuentos ORDER BY codigo").fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def borrar_descuento(codigo):
    conn = _connect()
    try:
        conn.execute("DELETE FROM descuentos WHERE codigo = ?", (codigo.strip().upper(),))
        conn.commit()
    finally:
        conn.close()


# ------------------------------------ revertir descuento global al caducar ---

def programar_revert(tienda_id, expira_en):
    """Guarda los precios ACTUALES de la tienda para poder restaurarlos cuando
    caduque el descuento global. Si ya hay uno pendiente, conserva los precios
    originales (no los ya rebajados) y solo actualiza la fecha."""
    conn = _connect()
    try:
        existe = conn.execute(
            "SELECT 1 FROM revertir_precios WHERE tienda_id = ?", (tienda_id,)
        ).fetchone()
        if existe:
            conn.execute(
                "UPDATE revertir_precios SET expira_en = ? WHERE tienda_id = ?",
                (expira_en, tienda_id),
            )
        else:
            precios = conn.execute(
                "SELECT id, precio_kg FROM productos WHERE tienda_id = ?", (tienda_id,)
            ).fetchall()
            datos = json.dumps([[r["id"], r["precio_kg"]] for r in precios])
            conn.execute(
                "INSERT INTO revertir_precios (tienda_id, expira_en, datos, created_at) VALUES (?, ?, ?, ?)",
                (tienda_id, expira_en, datos, _now()),
            )
        conn.commit()
    finally:
        conn.close()


def revisar_revert(tienda_id):
    """Si el descuento global de la tienda ya caducó, restaura los precios
    originales. Se llama al cargar catálogo/panel/tienda."""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT expira_en, datos FROM revertir_precios WHERE tienda_id = ?",
            (tienda_id,),
        ).fetchone()
        if row and row["expira_en"] <= _now():
            for pid, precio in json.loads(row["datos"]):
                conn.execute(
                    "UPDATE productos SET precio_kg = ? WHERE id = ?", (precio, pid)
                )
            conn.execute("DELETE FROM revertir_precios WHERE tienda_id = ?", (tienda_id,))
            conn.commit()
    finally:
        conn.close()


# --------------------------------------------------- pedido (repetir) ---

def get_pedido(pedido_id):
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None
