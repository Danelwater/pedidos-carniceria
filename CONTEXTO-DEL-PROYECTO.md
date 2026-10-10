# CONTEXTO DEL PROYECTO — Pedidos Carnicería

> **Para qué es este documento:** que cualquier asistente (otro chat de Claude Code) o persona
> entienda **de cero y por completo** qué es esta app, para qué sirve, qué hace, cómo está montada,
> qué está hecho, qué falta y cómo trabaja el usuario. Léelo entero antes de tocar nada.
>
> Última actualización: 10 de octubre de 2026.

---

## 1. Qué es (en una frase)

**Pedidos Carnicería** es una **plataforma SaaS multi-tienda** para carnicerías de barrio: el
"**mostrador digital**" de la carnicería. Los clientes **piden carne desde el móvil** y **recogen en
tienda** (no hay reparto a domicilio, es a propósito). Varias carnicerías conviven en la misma
plataforma; cada carnicero se da de alta con una **licencia** y gestiona solo su tienda.

No es una tienda única: es un **SaaS** que el dueño (el usuario) vende a carniceros.

## 2. Qué problema resuelve / a quién sirve

- **Al carnicero:** vende "con la persiana bajada" (pedidos 24/7 aunque esté cerrado), reduce colas
  y errores en el mostrador, fideliza clientela, **sin comisiones por venta** (cuota fija) y **sin
  repartidores**. Lo maneja entero desde el móvil, sin saber de informática.
- **Al cliente:** pide a cualquier hora desde el móvil, ve el género fresco con foto/precio/stock,
  elige hora de recogida y paga como quiera (en tienda o adelantado). Recoge sin esperar.
- **Al dueño de la plataforma (el usuario):** cobra una licencia inicial + mensualidad por cada
  carnicería; tiene un panel para controlar todas las tiendas.

**Modelo de negocio:** licencia inicial (`LICENCIA_PRECIO`, 60 € por defecto) + mensualidad
(`MENSUALIDAD`, 20 €/mes). Hay un plan premium opcional para compradores (tipo Glovo,
`PREMIUM_PRECIO`, 5 €). **Todos los pagos están SIMULADOS** hasta enchufar Stripe (ver §12).

## 3. Cómo funciona (3 roles)

1. **Comprador (cliente):** entra por la web/PWA o por el bot de Telegram. Elige carnicería (o busca
   por precio más barato, o por mapa), ve el catálogo, añade al carrito, elige hora de recogida y
   notas, paga (en tienda o online simulado) y recoge. Puede valorar con estrellas + comentario +
   foto, seguir tiendas para recibir ofertas, repetir pedidos, suscribirse a pedidos recurrentes y
   hacerse premium. También hay **modo invitado** ("solo mirar", sin cuenta).
2. **Carnicero (vendedor):** se da de alta con un **código de licencia**, crea su tienda y la
   gestiona desde `/panel`: catálogo (fotos, precios por kg o unidad, categorías, stock), horario
   semanal, ofertas, fidelidad, pedidos (vista normal + **vista cocina**), ajustes, portada,
   ubicación en mapa, moderación de fotos de reseña, etc. Botón "**Tengo un problema**" que cierra la
   tienda y cancela/avisa de golpe.
3. **Dueño de la plataforma (el usuario):** entra con una cuenta de tienda cuyo email == `OWNER_EMAIL`
   (o `OWNER_EMAIL` + `ADMIN_KEY`). Va a `/dueno`: estadísticas globales, lista de todas las
   carnicerías (plegable + buscador), suspender/reactivar/resetear tiendas, gestión de códigos de
   descuento, moderación de fotos reportadas. Su "tienda llave" (llamada **NXR**) se oculta de los
   listados: no es una carnicería real.

## 4. Dos formas de usar la app

- **Bot de Telegram** (`run_bot.py`, `app/bot.py`): comandos `/pedir`, `/catalogo`, `/tiendas`,
  `/ofertas`, `/seguidas`, `/historial`, `/valorar`, etc. Valoración con botones 1⭐–5⭐ tras cada
  pedido. En producción el bot corre en un hilo del proceso web si `RUN_BOT=1`.
- **Web + PWA** (`run_admin.py` / `wsgi.py`, `app/admin.py`): el panel del carnicero, la tienda del
  comprador y la web de marketing. Instalable como PWA (manifest + service worker). En el móvil la
  PWA **requiere HTTPS** (la URL de Render lo da).

## 5. Stack técnico

- **Python 3.11** (en prod; en local el sistema tiene 3.9, pero la app corre en su **`.venv`**).
- **Flask 3.0.3** (panel web + rutas).
- **python-telegram-bot 21.6** (bot).
- **Base de datos dual**: SQLite en local (`carniceria.db`) / **Postgres (Supabase)** en producción.
  Se elige por `DATABASE_URL` (si está, usa Postgres). `app/db.py` abstrae ambos: convierte `?`→`%s`,
  tiene wrappers `_PgConn`/`_PgCursor`, conexión **persistente por hilo** con reintento.
- **Werkzeug** para hash de contraseñas: `pbkdf2:sha256` (scrypt no disponible en este Python).
- **Pillow** (imágenes/iconos/fotos base64), **qrcode** (QR por tienda), **pywebpush** (Web Push
  VAPID), **gunicorn** (servidor prod), **psycopg2-binary** (Postgres).
- **Anthropic** (IA conversacional construida pero **desactivada**; sin `ANTHROPIC_API_KEY`).
- Front: HTML + CSS propio (`static/style.css`) + JS vanilla. Fuentes Google
  (Bricolage Grotesque / Hanken Grotesk / JetBrains Mono). **Modo oscuro** automático
  (`prefers-color-scheme`). Zona horaria `Europe/Madrid` vía `zoneinfo`.

## 6. Estructura de archivos

```
pedidos-carniceria/
├── run_admin.py        # arranca el panel web (local): .venv/bin/python run_admin.py
├── run_bot.py          # arranca el bot de Telegram (local)
├── wsgi.py             # entry point de producción (gunicorn): panel + bot en hilo
├── requirements.txt
├── .env                # variables locales (NO en git)
├── carniceria.db       # SQLite local (NO en git)
├── app/
│   ├── admin.py        # TODAS las rutas Flask (el archivo grande). main() en el final.
│   ├── db.py           # capa de datos dual SQLite/Postgres + migraciones + lógica
│   ├── bot.py          # bot de Telegram
│   ├── config.py       # configuración leída de .env (precios, env vars, VAPID, SMTP…)
│   ├── notify.py       # avisos (Telegram); ignora ids 'user-' (compradores web)
│   ├── push.py         # Web Push (VAPID / pywebpush)
│   ├── mail.py         # envío de correo (SMTP) para recuperar contraseña
│   └── ai.py           # IA conversacional (Claude) — desactivada
├── templates/          # ~37 plantillas Jinja2 (ver abajo las clave)
├── static/             # style.css, tabbar.js, push.js, sw.js, manifest.json, fotos, iconos
└── scripts/
    └── generar_vapid.py
```

**Plantillas clave:** `inicio.html` (home con roles), `web.html` (**landing de marketing**, ver §11),
`como_funciona.html` (pasos dentro de la app), `legal.html` (RGPD), `base.html`/`base_cliente.html`
(layouts panel/cliente con tabbar), `comprador.html`, `catalogo.html`, `carrito.html`,
`pedidos.html`, `cocina.html` (vista cocina), `ajustes.html`, `dueno.html`, `tienda_publica.html`
(tienda para el cliente logueado), `tienda_web.html` (**página pública compartible** con Open Graph),
`ticket.html`, `_pwa.html` (incluido en todas: PWA + fuentes + banner cookies).

## 7. Base de datos (resumen)

~19 tablas. Las principales: `tiendas`, `licencias`, `descuentos` (códigos), `productos`,
`pedidos`, `compradores` (cuentas web), `resenas`, `seguidores`, `fidelidad`, `recurrentes`,
`reservas` (stock en carrito, `firme=1` para premium), `avisos`, `push_subs`, `reset_tokens`,
`producto_fotos`, `tienda_portada`, `exentos_pago`, `revertir_precios`.

**Detalles importantes de `db.py`:**
- `init_db()` corre **una sola vez por proceso** (guard `_db_lista`); crea esquema + aplica
  `_migraciones` (añade columnas/tablas nuevas sin romper datos).
- `_ahora_local()` usa `zoneinfo(config.TZ)` = Europe/Madrid (antes todo iba en UTC → bug corregido).
- Búsqueda tolerante a tildes/erratas: `_normaliza` + `_parecido` (difflib, ignora palabras ≤2
  letras), umbral 0.6, ordena por parecido y luego por precio (`buscar_producto_en_tiendas`).
- La cuenta del dueño (email == `OWNER_EMAIL`) se **excluye** de los listados vía `_owner_email()`.

## 8. Despliegue (producción)

- **Repo:** GitHub privado `Danelwater/pedidos-carniceria`. **Rama `main`**. **Auto-deploy en Render
  al hacer push a main** (1–2 min). Por eso: cada cambio se commitea y se pushea a main, y el usuario
  lo revisa en la URL pública.
- **Hosting:** **Render** plan free (se **duerme a los 15 min** de inactividad; se despierta solo al
  recibir una visita, tarda unos segundos). `startCommand`: `gunicorn wsgi:app --workers 1`.
- **Base de datos:** **Supabase Postgres** (session pooler), vía `DATABASE_URL`.
- **URL pública:** https://pedidos-carniceria.onrender.com  (web marketing en `/web`).
- **UptimeRobot** (gratis) hace ping cada 5 min para que no se duerma.
- **Env vars en Render:** `TELEGRAM_BOT_TOKEN`, `DATABASE_URL`, `SECRET_KEY`, `RUN_BOT=1`,
  `PYTHON_VERSION=3.11.9` (ojo: psycopg2 rompe en 3.14), `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`,
  y **pendientes de poner por el usuario**: `OWNER_EMAIL`, `ADMIN_KEY`, `SMTP_USER`, `SMTP_PASS`.
- Gotchas resueltos: Start Command debe ser `wsgi:app` (no `app:app`); el token traía `\n` pegado
  (se sanea en `config._token`). Endpoint `/estado` = diagnóstico (token/telegram/db).

## 9. Cómo desarrollar en LOCAL

- **Entorno:** usar siempre el venv del proyecto: `/Users/danelconde/Downloads/pedidos-carniceria/.venv/bin/python`.
- **Arrancar el panel:** `.venv/bin/python run_admin.py` → http://localhost:**8000** (el 5000 lo ocupa
  AirPlay en macOS). El bot aparte: `.venv/bin/python run_bot.py`.
- **Puerto:** `config.ADMIN_PORT` (8000 por defecto).
- **Las plantillas se cachean** con `debug=False`. Para iterar sin reiniciar, hay un runner de
  desarrollo con auto-recarga en el scratchpad de la sesión (`dev_web.py`: importa `app.admin.app`,
  activa `TEMPLATES_AUTO_RELOAD` y corre en 127.0.0.1:8000). No está en el repo.
- **GOTCHA del navegador integrado (Claude Code):** `preview_start` busca `.claude/launch.json` en
  `/Users/danelconde/Downloads/recepcionista-ia` (la carpeta raíz de la **sesión**), NO en
  `pedidos-carniceria`. Por eso se arranca el server con Bash en segundo plano y se navega con el
  navegador a `http://127.0.0.1:8000/web`. Al hacer screenshots: el bucle de scroll usa
  `requestAnimationFrame`, que **se pausa si la pestaña está oculta** → poner la pestaña en primer
  plano (`tabs_select`) antes de medir, o fiarse del screenshot (que la activa). El panel a veces se
  escala pequeño en desktop; el viewport **móvil (375×812)** se ve a tamaño completo y es cómodo para
  testear.

## 10. Credenciales / accesos demo (NO son secretos de producción)

- Logins de carnicería demo: `paco@demo.com` / `paco1234` · `moderna@demo.com` / `moderna1234`.
- Licencias demo (un solo uso): `CARNI-2026-AAA`, `-BBB`, `-CCC`.
- Código maestro **INVITADO** = licencia + mensualidad gratis (cadena maestro verificada en DB).
- Códigos de descuento demo en `/comprar`: `AMIGO100` (gratis), `PRUEBA50` (50%), `MENOS5` (5€).
- El **panel del dueño** se entra con una cuenta de tienda cuyo email == `OWNER_EMAIL`
  (la del usuario; la "tienda llave" se llama NXR).

## 11. La web de marketing — `/web` (lo que estamos puliendo AHORA)

`templates/web.html` es una **landing premium** en el propio dominio (dark, temática carnicería,
fuentes Bricolage+Hanken, muy cuidada visualmente). Sirve para enseñar/vender la plataforma a
carniceros. Secciones: **hero** (ver abajo), marquee, ventajas (grid con tilt 3D), bandas de foto con
parallax, cómo funciona (pasos), stats con count-up, precio, FAQ, CTA final. Enlaza a `/comprar`,
`/como-funciona`, `/legal`, `/inicio`. Tiene meta **Open Graph**.

### El HERO (foco de las últimas iteraciones)
Concepto: una **pieza de carne recortada que GIRA** al hacer scroll y, mientras gira, **"madura"
(maduración / dry-aged)** para **simbolizar el paso del tiempo**; el fondo cambia de día a atardecer.
Al terminar el giro, la carne se asienta arriba y aparece el titular. Detalles técnicos:

- **Recorte de la carne:** `static/carne-recorte.png` es un **PNG con fondo transparente** sacado de
  `static/hero-carne.jpg` (dos entrecots) con el modelo **U²-Net (ONNX)** — el mismo que usa rembg —
  corriendo en un venv del scratchpad (`cutenv`, con onnxruntime+Pillow+numpy y el modelo
  `u2netp.onnx`). El script está en el scratchpad (`recorta.py`). Así SOLO gira la carne, no el fondo.
- **Grosor / canto 3D:** la carne tiene profundidad real hecha con **capas apiladas** (`transform-style:
  preserve-3d`, cada capa en un `translateZ`) que siguen la **silueta** (máscara con el mismo PNG). El
  canto se texturiza con **carne veteada real** (`static/carne-canto.jpg`, recortada de la propia foto)
  y se **desplaza la textura por capa** (`backgroundPositionX`) para que el costado se vea como una
  **superficie continua** y no como lonchas apiladas. Sombreado por capa (`brightness`) para dar volumen.
- **IMPORTANTE (bug que costó encontrar):** un `filter` (p.ej. `drop-shadow`) sobre un elemento con
  `transform-style:preserve-3d` lo **aplana** (rompe el 3D). Por eso el `drop-shadow` va en el
  contenedor padre `.meat-wrap`, no en `.meat`.
- **Giro:** scroll-scrubbed con un bucle `requestAnimationFrame` que lee `scrollY`. El `intro` mide
  `320vh` y el `.stage` es `position:sticky`. La rotación va de **-58° (de lado, enseñando el canto) a
  0° (de frente)** con **easing** (easeInOutQuad). Empezar demasiado de perfil (-82°) sacaba estrías
  feas (las capas vistas casi de canto) → se dejó en -58° para que quede **limpio**.
- **Maduración = SOLO color** (el usuario lo pidió así, y **sin contador de días**, que se quitó): un
  `filter` sobre `.meat-wrap` interpola de carne fresca (identidad) a curada:
  `saturate ~1.3, contrast ~1.2, brightness ~0.86, sepia ~0.26, hue-rotate ~-14°`.
- **Fondo = paso del tiempo:** tres fotos reales que se funden (`tabla.jpg`→`filete.jpg`→`corte.jpg`,
  borrosas) + un **tinte que pasa de día (claro/frío) a atardecer (cálido)** (`#timewash`, soft-light)
  + un oscurecido progresivo (`#timedark`). La parte de abajo se oscurece para que el texto se lea.
- **Final:** la carne (ya madurada) **sube y encoge** (`translateY` + `scale`) y el texto (eyebrow +
  titular + subtítulo + 2 botones) aparece **anclado abajo** sincronizado con el scroll. Layout
  **absoluto determinista** para que todo quepa sin cortarse (en 760px de alto también).
- Fotos reales libres (Unsplash) descargadas: `hero-carne.jpg`, `tabla.jpg`, `filete.jpg`, `corte.jpg`.
  (La app Flask NO tiene las restricciones de CSP de los artifacts, así que fuentes/CDN/imágenes van.)

## 12. Estado: qué está HECHO

**TODO el gran plan (Fases A+B+C) está hecho y desplegado.** En resumen:
- Cuentas de comprador, modo invitado, sesión persistente (60 días), perfil.
- Multi-tienda con licencias, panel carnicero completo, panel dueño oculto.
- Catálogo (fotos, kg/unidad, categorías, stock, ofertas x3 formas, descuento global).
- Carrito con reservas de stock, hora de recogida, notas, límite por franja.
- Horario semanal, tiempo de preparación, abierto/cerrado, avisos, "Tengo un problema".
- Pedidos: estados (pendiente/listo/recogido/cancelado), cancelar (devuelve stock), **vista cocina**.
- Pago **simulado** (tienda/online), fidelidad (sellos), pedidos recurrentes (con pago obligatorio o
  exención), premium compradores (prioridad de stock + descuento).
- Reseñas con estrellas/comentario/foto + respuesta del carnicero + **moderación** de fotos.
- Mapa de carnicerías (Leaflet/OSM), buscador por precio tolerante a erratas.
- Recuperar contraseña: carnicero por código de licencia (siempre) y por correo (si SMTP puesto).
- **PWA** instalable + **Web Push** (VAPID; en iPhone requiere instalar la PWA en la pantalla inicio).
- **RGPD**: `/legal` + banner de cookies (una vez por dispositivo) + consentimiento en registros.
- Gráficas de ventas 7 días, onboarding checklist, modo oscuro, timezone Madrid.
- Páginas públicas: `/tienda/<id>` (compartible, Open Graph), `/como-funciona`, `/web` (marketing).

## 13. Qué FALTA / pendiente

- **Stripe real** (cobro de licencia/mensualidad/premium): hoy TODO es **pago SIMULADO**. Es el gran
  pendiente para cobrar de verdad. Falta webhook → generar licencia → email, y UI para crear descuentos.
- **Env vars en Render que debe poner el usuario:** `OWNER_EMAIL`, `ADMIN_KEY`, `SMTP_USER`, `SMTP_PASS`.
- **Correo (SMTP):** configurado en código; falta que el usuario ponga una "contraseña de aplicación"
  de Gmail en Render para que envíe (si no, el carnicero conserva la recuperación por código).
- **Datos legales reales** (`LEGAL_TITULAR/NIF/DIR/EMAIL`): el usuario **NO quiere exponer su nombre/DNI**
  hasta abrir al público real; mientras, `/legal` sale en "fase de pruebas" sin esos datos.
- Ejecutar en Supabase `alter table public.<tabla> enable row level security;` en todas (inofensivo).
- Reinstalar la PWA en el móvil desde la URL de Render.
- Opcional: Render de pago (~7$/mes) para que no se duerma.

## 14. RESTRICCIONES Y PREFERENCIAS DEL USUARIO (⚠️ leer antes de actuar)

- **El usuario NO es técnico** y trabaja **en español**. Explícale en español, claro y sin tecnicismos.
  Revisa los cambios **más tarde** (no en tiempo real); suele decir "vemos cómo queda y ajustamos".
- **NO tiene dinero ni tarjeta ahora mismo** → **TODOS los pagos deben seguir SIMULADOS** hasta que
  pida conectar Stripe. No montes cobros reales por iniciativa propia.
- **La imagen/presentación le importa MUCHÍSIMO** ("calidad de 10.000 €"). Cuida lo visual al máximo.
- **"No rompas nada, solo mejorar."** Cambios incrementales; no tocar lo que funciona.
- **Usar fotos de licencia libre** (Unsplash) si hacen falta imágenes.
- **No hacer reparto a domicilio** (descartado a propósito: recogida en tienda).
- **IA/API conversacional descartada** por el usuario (la app es intuitiva).
- Flujo de trabajo: se hacen cambios → **commit + push a `main`** → Render despliega → el usuario lo
  mira en https://pedidos-carniceria.onrender.com (sobre todo en el **móvil**). Atribución en commits:
  `Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>`.
- **OJO con la carpeta `recepcionista-ia`:** la sesión se abrió ahí, pero **el proyecto va SIEMPRE en
  `pedidos-carniceria`**, NUNCA en `recepcionista-ia`. Usar rutas absolutas a `pedidos-carniceria`.

## 15. Mapa rápido de rutas (web)

- Público: `/` (inicio), `/web` (marketing), `/como-funciona`, `/legal`, `/tienda/<id>` (compartible),
  `/comprar` (contratar licencia), `/estado` (diagnóstico).
- Comprador: `/comprador` (+ `/comprador/invitado`, `/comprador/perfil`, `/comprador/premium`,
  `/comprador/buscar`, `/comprador/mapa`, `/comprador/entrar|registro|salir`), carrito y `/c/...`.
- Carnicero: `/login`, `/registro`, `/panel`, `/catalogo`, `/pedidos`, `/panel/cocina`,
  `/panel/problema`, `/ajustes` (+ horario/tiempo/franja/fidelidad/exento/ubicacion/password/portada),
  `/gestion` (protegida con ADMIN_KEY), borrar/recuperar.
- Dueño: `/dueno` (+ descuentos, suspender/reactivar/reset, moderación de fotos).
- PWA/push: `/sw.js`, `/push/clave|suscribir|baja`. Imágenes: `/foto/<id>`, `/portada/<tid>`,
  `/resena/<id>/foto`, `/qr.png`.

---

*Si cambias algo relevante del proyecto, actualiza también la memoria del asistente
(`pedidos-carniceria-saas`) y, si procede, este documento.*
