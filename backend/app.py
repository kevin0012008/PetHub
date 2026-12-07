"""
PetHub - Prototipo EFSRT
Plataforma para reportar y encontrar mascotas perdidas (Lima)
Stack: Python + Flask + SQLite (pethub.db se crea sola)
"""

import os
import hashlib
import hmac
import re
import sqlite3
import uuid
import base64
import json, urllib.request, urllib.error
from io import BytesIO
from PIL import Image
import qrcode
from datetime import datetime
from functools import wraps
from werkzeug.security import generate_password_hash, check_password_hash
from flask import (
    Flask, render_template, request, redirect, url_for,
    session, flash, g, send_from_directory, stream_with_context
)

# ---------------------------------------------------------------------------
# Configuración
# ---------------------------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FRONTEND_DIR = os.path.abspath(os.path.join(BASE_DIR, "..", "frontend"))
DATA_DIR = os.path.join(BASE_DIR, "data")
app = Flask(__name__, template_folder=os.path.join(FRONTEND_DIR, "templates"), static_folder=os.path.join(FRONTEND_DIR, "static"))
# La clave puede configurarse mediante variable de entorno en despliegue.
# El valor de respaldo es únicamente para desarrollo local.
app.secret_key = os.environ.get("PETHUB_SECRET_KEY", "pethub-local-dev-key-change-before-deploy")
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=os.environ.get("PETHUB_HTTPS", "0") == "1")
app.config["UPLOAD_FOLDER"] = os.path.join(DATA_DIR, "uploads")
app.config["MAX_CONTENT_LENGTH"] = 30 * 1024 * 1024  # Hasta 10 imágenes, 30 MB por solicitud
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}

DATABASE = os.path.abspath(os.path.join(BASE_DIR, "..", "database", "pethub.db"))

# ---------------------------------------------------------------------------
# Base de datos
# ---------------------------------------------------------------------------
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(error):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    """Crea las tablas si no existen (9 tablas según el DER corregido)."""
    db = get_db()
    db.executescript("""
        CREATE TABLE IF NOT EXISTS rol (
            id_rol INTEGER PRIMARY KEY,
            nombre TEXT NOT NULL UNIQUE
        );

        CREATE TABLE IF NOT EXISTS usuario (
            id_usuario INTEGER PRIMARY KEY AUTOINCREMENT,
            id_rol INTEGER NOT NULL DEFAULT 2,
            nombre TEXT NOT NULL,
            correo TEXT NOT NULL UNIQUE,
            telefono TEXT,
            contrasena TEXT NOT NULL,
            fecha_registro TEXT NOT NULL,
            FOREIGN KEY (id_rol) REFERENCES rol(id_rol)
        );

        CREATE TABLE IF NOT EXISTS distrito (
            id_distrito INTEGER PRIMARY KEY AUTOINCREMENT,
            nombre TEXT NOT NULL UNIQUE
        );

        CREATE TABLE IF NOT EXISTS reporte (
            id_reporte INTEGER PRIMARY KEY AUTOINCREMENT,
            id_usuario INTEGER NOT NULL,
            tipo TEXT NOT NULL CHECK(tipo IN ('perdida', 'encontrada')),
            nombre_mascota TEXT,
            especie TEXT NOT NULL,
            raza TEXT,
            color TEXT,
            sexo TEXT,
            edad_aprox TEXT,
            descripcion TEXT,
            estado TEXT NOT NULL DEFAULT 'activo'
                CHECK(estado IN ('activo', 'observado', 'cerrado')),
            fecha_evento TEXT NOT NULL,
            fecha_publicacion TEXT NOT NULL,
            FOREIGN KEY (id_usuario) REFERENCES usuario(id_usuario)
        );

        CREATE TABLE IF NOT EXISTS ubicacion (
            id_ubicacion INTEGER PRIMARY KEY AUTOINCREMENT,
            id_reporte INTEGER NOT NULL UNIQUE,
            id_distrito INTEGER NOT NULL,
            referencia TEXT,
            FOREIGN KEY (id_reporte) REFERENCES reporte(id_reporte),
            FOREIGN KEY (id_distrito) REFERENCES distrito(id_distrito)
        );

        CREATE TABLE IF NOT EXISTS foto (
            id_foto INTEGER PRIMARY KEY AUTOINCREMENT,
            id_reporte INTEGER NOT NULL,
            url TEXT NOT NULL,
            orden INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY (id_reporte) REFERENCES reporte(id_reporte)
        );

        CREATE TABLE IF NOT EXISTS contacto (
            id_contacto INTEGER PRIMARY KEY AUTOINCREMENT,
            id_reporte INTEGER NOT NULL,
            id_usuario INTEGER NOT NULL,
            mensaje TEXT NOT NULL,
            fecha TEXT NOT NULL,
            FOREIGN KEY (id_reporte) REFERENCES reporte(id_reporte),
            FOREIGN KEY (id_usuario) REFERENCES usuario(id_usuario)
        );

        CREATE TABLE IF NOT EXISTS alerta (
            id_alerta INTEGER PRIMARY KEY AUTOINCREMENT,
            id_usuario INTEGER NOT NULL,
            id_reporte INTEGER,
            mensaje TEXT NOT NULL,
            leida INTEGER NOT NULL DEFAULT 0,
            fecha TEXT NOT NULL,
            FOREIGN KEY (id_usuario) REFERENCES usuario(id_usuario),
            FOREIGN KEY (id_reporte) REFERENCES reporte(id_reporte)
        );

        CREATE TABLE IF NOT EXISTS reporte_busqueda (
            id_rb INTEGER PRIMARY KEY AUTOINCREMENT,
            id_usuario INTEGER NOT NULL,
            id_distrito INTEGER,
            tipo TEXT,
            especie TEXT,
            color TEXT,
            fecha_generacion TEXT NOT NULL,
            total_resultados INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (id_usuario) REFERENCES usuario(id_usuario),
            FOREIGN KEY (id_distrito) REFERENCES distrito(id_distrito)
        );
    """)

    # Chat privado entre usuarios (mensajes independientes del muro del reporte).
    db.execute("""CREATE TABLE IF NOT EXISTS conversacion (
        id_conversacion INTEGER PRIMARY KEY AUTOINCREMENT,
        id_reporte INTEGER,
        id_usuario1 INTEGER NOT NULL,
        id_usuario2 INTEGER NOT NULL,
        fecha_creacion TEXT NOT NULL,
        UNIQUE(id_reporte, id_usuario1, id_usuario2),
        FOREIGN KEY (id_reporte) REFERENCES reporte(id_reporte),
        FOREIGN KEY (id_usuario1) REFERENCES usuario(id_usuario),
        FOREIGN KEY (id_usuario2) REFERENCES usuario(id_usuario)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS mensaje_privado (
        id_mensaje INTEGER PRIMARY KEY AUTOINCREMENT,
        id_conversacion INTEGER NOT NULL,
        id_usuario INTEGER NOT NULL,
        mensaje TEXT NOT NULL,
        fecha TEXT NOT NULL,
        FOREIGN KEY (id_conversacion) REFERENCES conversacion(id_conversacion),
        FOREIGN KEY (id_usuario) REFERENCES usuario(id_usuario)
    )""")

    # Solicitudes para ampliar el destacado (prototipo, sin cobro real).
    db.execute("""CREATE TABLE IF NOT EXISTS solicitud_destacado (
        id_solicitud INTEGER PRIMARY KEY AUTOINCREMENT,
        id_reporte INTEGER NOT NULL,
        id_usuario INTEGER NOT NULL,
        fecha_solicitud TEXT NOT NULL,
        estado TEXT NOT NULL DEFAULT 'pendiente' CHECK(estado IN ('pendiente','aprobada','rechazada')),
        fecha_resolucion TEXT,
        FOREIGN KEY (id_reporte) REFERENCES reporte(id_reporte),
        FOREIGN KEY (id_usuario) REFERENCES usuario(id_usuario)
    )""")
    columnas_ubicacion = [row[1] for row in db.execute("PRAGMA table_info(ubicacion)").fetchall()]
    if "latitud" not in columnas_ubicacion:
        db.execute("ALTER TABLE ubicacion ADD COLUMN latitud REAL")
    if "longitud" not in columnas_ubicacion:
        db.execute("ALTER TABLE ubicacion ADD COLUMN longitud REAL")

    columnas_usuario = [row[1] for row in db.execute("PRAGMA table_info(usuario)").fetchall()]
    if "dni_hash" not in columnas_usuario:
        db.execute("ALTER TABLE usuario ADD COLUMN dni_hash TEXT")
    if "vip_hasta" not in columnas_usuario:
        db.execute("ALTER TABLE usuario ADD COLUMN vip_hasta TEXT")

    columnas_reporte = [row[1] for row in db.execute("PRAGMA table_info(reporte)").fetchall()]
    if "destacado_hasta" not in columnas_reporte:
        db.execute("ALTER TABLE reporte ADD COLUMN destacado_hasta TEXT")
    if "destacado_gratis_hasta" not in columnas_reporte:
        db.execute("ALTER TABLE reporte ADD COLUMN destacado_gratis_hasta TEXT")

    # Módulos sociales (perfil, comunidades, publicaciones, reacciones y membresías).
    db.execute("CREATE TABLE IF NOT EXISTS perfil (id_usuario INTEGER PRIMARY KEY, bio TEXT DEFAULT '', distrito TEXT DEFAULT '', foto TEXT DEFAULT '', mostrar_telefono INTEGER NOT NULL DEFAULT 0, notificaciones INTEGER NOT NULL DEFAULT 1, alertas_zona INTEGER NOT NULL DEFAULT 1, FOREIGN KEY(id_usuario) REFERENCES usuario(id_usuario))")
    perfil_cols=[row[1] for row in db.execute('PRAGMA table_info(perfil)').fetchall()]
    if 'mostrar_telefono' not in perfil_cols: db.execute('ALTER TABLE perfil ADD COLUMN mostrar_telefono INTEGER NOT NULL DEFAULT 0')
    if 'notificaciones' not in perfil_cols: db.execute('ALTER TABLE perfil ADD COLUMN notificaciones INTEGER NOT NULL DEFAULT 1')
    if 'alertas_zona' not in perfil_cols: db.execute('ALTER TABLE perfil ADD COLUMN alertas_zona INTEGER NOT NULL DEFAULT 1')
    db.execute("CREATE TABLE IF NOT EXISTS comunidad (id_comunidad INTEGER PRIMARY KEY AUTOINCREMENT, nombre TEXT NOT NULL UNIQUE, descripcion TEXT NOT NULL, categoria TEXT NOT NULL DEFAULT 'Mascotas', creado TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS comunidad_miembro (id_comunidad INTEGER NOT NULL, id_usuario INTEGER NOT NULL, fecha TEXT NOT NULL, PRIMARY KEY(id_comunidad,id_usuario), FOREIGN KEY(id_comunidad) REFERENCES comunidad(id_comunidad), FOREIGN KEY(id_usuario) REFERENCES usuario(id_usuario))")
    db.execute("CREATE TABLE IF NOT EXISTS comunidad_post (id_post INTEGER PRIMARY KEY AUTOINCREMENT, id_comunidad INTEGER NOT NULL, id_usuario INTEGER NOT NULL, texto TEXT NOT NULL, fecha TEXT NOT NULL, FOREIGN KEY(id_comunidad) REFERENCES comunidad(id_comunidad), FOREIGN KEY(id_usuario) REFERENCES usuario(id_usuario))")
    db.execute("CREATE TABLE IF NOT EXISTS reaccion (id_reaccion INTEGER PRIMARY KEY AUTOINCREMENT, id_reporte INTEGER NOT NULL, id_usuario INTEGER NOT NULL, tipo TEXT DEFAULT 'like', UNIQUE(id_reporte,id_usuario), FOREIGN KEY(id_reporte) REFERENCES reporte(id_reporte), FOREIGN KEY(id_usuario) REFERENCES usuario(id_usuario))")
    db.execute("CREATE TABLE IF NOT EXISTS comentario (id_comentario INTEGER PRIMARY KEY AUTOINCREMENT, id_reporte INTEGER NOT NULL, id_usuario INTEGER NOT NULL, texto TEXT NOT NULL, fecha TEXT NOT NULL, FOREIGN KEY(id_reporte) REFERENCES reporte(id_reporte), FOREIGN KEY(id_usuario) REFERENCES usuario(id_usuario))")
    # Juego Fusiona Mascotas y puntos de la comunidad (rankings separados).
    db.execute("CREATE TABLE IF NOT EXISTS pet_game_inventory (id_usuario INTEGER NOT NULL, nivel INTEGER NOT NULL, cantidad INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(id_usuario,nivel), FOREIGN KEY(id_usuario) REFERENCES usuario(id_usuario))")
    db.execute("CREATE TABLE IF NOT EXISTS pet_game_stats (id_usuario INTEGER PRIMARY KEY, puntos INTEGER NOT NULL DEFAULT 0, monedas INTEGER NOT NULL DEFAULT 0, fusiones INTEGER NOT NULL DEFAULT 0, max_nivel INTEGER NOT NULL DEFAULT 1, FOREIGN KEY(id_usuario) REFERENCES usuario(id_usuario))")
    db.execute("CREATE TABLE IF NOT EXISTS comunidad_puntos_evento (id_evento INTEGER PRIMARY KEY AUTOINCREMENT, id_usuario INTEGER NOT NULL, tipo TEXT NOT NULL, referencia TEXT NOT NULL, puntos INTEGER NOT NULL, fecha TEXT NOT NULL, UNIQUE(id_usuario,tipo,referencia), FOREIGN KEY(id_usuario) REFERENCES usuario(id_usuario))")
    db.execute("CREATE TABLE IF NOT EXISTS pet_game_evento (id_evento INTEGER PRIMARY KEY AUTOINCREMENT, id_usuario INTEGER NOT NULL, tipo TEXT NOT NULL, referencia TEXT NOT NULL, puntos INTEGER NOT NULL, fecha TEXT NOT NULL, UNIQUE(id_usuario,tipo,referencia), FOREIGN KEY(id_usuario) REFERENCES usuario(id_usuario))")
    db.execute("CREATE TABLE IF NOT EXISTS pet_game_claim (id_usuario INTEGER PRIMARY KEY, fecha TEXT NOT NULL, FOREIGN KEY(id_usuario) REFERENCES usuario(id_usuario))")
    db.execute("CREATE TABLE IF NOT EXISTS virtual_pet (id_usuario INTEGER PRIMARY KEY, nombre TEXT NOT NULL DEFAULT 'Mi mascota', especie TEXT NOT NULL DEFAULT 'perro', emoji TEXT NOT NULL DEFAULT '🐶', energia INTEGER NOT NULL DEFAULT 80, hambre INTEGER NOT NULL DEFAULT 20, higiene INTEGER NOT NULL DEFAULT 80, felicidad INTEGER NOT NULL DEFAULT 80, fecha_cuidado TEXT NOT NULL DEFAULT '', FOREIGN KEY(id_usuario) REFERENCES usuario(id_usuario))")
    db.execute("CREATE TABLE IF NOT EXISTS pet_achievements (id_usuario INTEGER NOT NULL, logro TEXT NOT NULL, fecha TEXT NOT NULL, PRIMARY KEY(id_usuario,logro), FOREIGN KEY(id_usuario) REFERENCES usuario(id_usuario))")
    virtual_cols=[row[1] for row in db.execute('PRAGMA table_info(virtual_pet)').fetchall()]
    for col in ('last_feed','last_play','last_clean','last_rest'):
        if col not in virtual_cols: db.execute("ALTER TABLE virtual_pet ADD COLUMN " + col + " TEXT DEFAULT ''")
    db.execute("CREATE TABLE IF NOT EXISTS shop_orders (id_pedido INTEGER PRIMARY KEY AUTOINCREMENT, id_usuario INTEGER NOT NULL, productos TEXT NOT NULL, total REAL NOT NULL, estado TEXT NOT NULL DEFAULT 'pendiente de comprobante', fecha TEXT NOT NULL, FOREIGN KEY(id_usuario) REFERENCES usuario(id_usuario))")

    # Revisión 32: suscripciones, pagos Yape, moderación, bloqueos y verificación.
    db.executescript("""
    CREATE TABLE IF NOT EXISTS suscripcion (id_suscripcion INTEGER PRIMARY KEY AUTOINCREMENT, id_usuario INTEGER NOT NULL, inicio TEXT NOT NULL, fin TEXT NOT NULL, estado TEXT NOT NULL DEFAULT 'activa', pago_id INTEGER, FOREIGN KEY(id_usuario) REFERENCES usuario(id_usuario));
    CREATE TABLE IF NOT EXISTS pago_suscripcion (id_pago INTEGER PRIMARY KEY AUTOINCREMENT, id_usuario INTEGER NOT NULL, monto REAL NOT NULL DEFAULT 10, comprobante TEXT, estado TEXT NOT NULL DEFAULT 'pendiente' CHECK(estado IN ('pendiente','aprobado','rechazado')), creado TEXT NOT NULL, resuelto TEXT, resuelto_por INTEGER, FOREIGN KEY(id_usuario) REFERENCES usuario(id_usuario));
    CREATE TABLE IF NOT EXISTS reporte_denuncia (id_denuncia INTEGER PRIMARY KEY AUTOINCREMENT, id_reporte INTEGER NOT NULL, id_usuario INTEGER NOT NULL, motivo TEXT NOT NULL, detalle TEXT DEFAULT '', estado TEXT NOT NULL DEFAULT 'pendiente', creado TEXT NOT NULL, FOREIGN KEY(id_reporte) REFERENCES reporte(id_reporte), FOREIGN KEY(id_usuario) REFERENCES usuario(id_usuario), UNIQUE(id_reporte,id_usuario));
    CREATE TABLE IF NOT EXISTS usuario_bloqueo (id_bloqueo INTEGER PRIMARY KEY AUTOINCREMENT, bloqueador INTEGER NOT NULL, bloqueado INTEGER NOT NULL, creado TEXT NOT NULL, UNIQUE(bloqueador,bloqueado), CHECK(bloqueador != bloqueado), FOREIGN KEY(bloqueador) REFERENCES usuario(id_usuario), FOREIGN KEY(bloqueado) REFERENCES usuario(id_usuario));
    CREATE TABLE IF NOT EXISTS verificacion_usuario (id_usuario INTEGER PRIMARY KEY, correo_verificado INTEGER NOT NULL DEFAULT 0, telefono_verificado INTEGER NOT NULL DEFAULT 0, actualizado TEXT, FOREIGN KEY(id_usuario) REFERENCES usuario(id_usuario));
    CREATE TABLE IF NOT EXISTS auditoria_admin (id_evento INTEGER PRIMARY KEY AUTOINCREMENT, id_admin INTEGER NOT NULL, accion TEXT NOT NULL, objetivo TEXT, fecha TEXT NOT NULL, FOREIGN KEY(id_admin) REFERENCES usuario(id_usuario));
    """)
    db.execute("INSERT OR IGNORE INTO verificacion_usuario(id_usuario) SELECT id_usuario FROM usuario")

    # Perfil extendido sin alterar datos existentes.
    db.execute("INSERT OR IGNORE INTO perfil(id_usuario) SELECT id_usuario FROM usuario")
    grupos = [('Amantes de los perros','Fotos, consejos y experiencias para quienes viven con perritos.','Perros'),('Amantes de los gatos','Comunidad gatuna para compartir cuidados y ocurrencias.','Gatos'),('Rescatistas de Lima','Apoyo comunitario para rescates, hogares temporales y adopciones responsables.','Rescate'),('Mascotas perdidas y encontradas','Ayudemos a compartir avisos y encontrar familias.','Ayuda'),('Veterinaria y cuidados','Consejos generales de bienestar y cuidado animal.','Cuidados')]
    for nombre,desc,cat in grupos:
        db.execute('INSERT OR IGNORE INTO comunidad(nombre,descripcion,categoria,creado) VALUES(?,?,?,?)',(nombre,desc,cat,datetime.now().isoformat(timespec='seconds')))

    # Backfill community ranking for reports created before the ranking module.
    db.execute("INSERT OR IGNORE INTO comunidad_puntos_evento(id_usuario,tipo,referencia,puntos,fecha) SELECT id_usuario,'reporte',CAST(id_reporte AS TEXT),15,fecha_publicacion FROM reporte")
    db.execute("INSERT OR IGNORE INTO comunidad_puntos_evento(id_usuario,tipo,referencia,puntos,fecha) SELECT id_usuario,'comunidad_join',CAST(id_comunidad AS TEXT),5,fecha FROM comunidad_miembro")
    db.execute("INSERT OR IGNORE INTO comunidad_puntos_evento(id_usuario,tipo,referencia,puntos,fecha) SELECT id_usuario,'comunidad_post',CAST(id_post AS TEXT),5,fecha FROM comunidad_post")

    # Roles por defecto
    db.execute("INSERT OR IGNORE INTO rol (id_rol, nombre) VALUES (1, 'administrador')")
    db.execute("INSERT OR IGNORE INTO rol (id_rol, nombre) VALUES (2, 'usuario')")

    # Distritos de Lima (catálogo)
    distritos = [
        "Ate", "Barranco", "Breña", "Carabayllo", "Chaclacayo", "Chorrillos",
        "Cieneguilla", "Comas", "El Agustino", "Independencia", "Jesús María",
        "La Molina", "La Victoria", "Lima", "Lince", "Los Olivos", "Lurigancho",
        "Lurín", "Magdalena del Mar", "Miraflores", "Pachacámac", "Pueblo Libre",
        "Puente Piedra", "Punta Hermosa", "Rímac", "San Borja", "San Isidro",
        "San Juan de Lurigancho", "San Juan de Miraflores", "San Luis",
        "San Martín de Porres", "San Miguel", "Santa Anita", "Santiago de Surco",
        "Surquillo", "Villa El Salvador", "Villa María del Triunfo", "Callao"
    ]
    for d in distritos:
        db.execute("INSERT OR IGNORE INTO distrito (nombre) VALUES (?)", (d,))

    # Usuario administrador de prueba (correo: admin@pethub.pe / clave: admin123)
    admin = db.execute("SELECT id_usuario FROM usuario WHERE correo = ?", ("admin@pethub.pe",)).fetchone()
    if not admin:
        db.execute(
            """INSERT INTO usuario (id_rol, nombre, correo, telefono, contrasena, fecha_registro)
               VALUES (1, 'Administrador', 'admin@pethub.pe', '999000111', ?, ?)""",
            (generate_password_hash("admin123"), datetime.now().isoformat(timespec="seconds"))
        )

    db.commit()


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------
def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user_id" not in session:
            flash("Debes iniciar sesión para continuar.", "warning")
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user_id" not in session or session.get("rol") != 1:
            flash("Solo el administrador puede acceder.", "danger")
            return redirect(url_for("index"))
        return f(*args, **kwargs)
    return decorated


def current_user():
    if "user_id" not in session:
        return None
    db = get_db()
    return db.execute("SELECT * FROM usuario WHERE id_usuario = ?", (session["user_id"],)).fetchone()


@app.context_processor
def nav_context():
    if 'user_id' not in session:
        return {'notificaciones_no_leidas': 0}
    try:
        count = get_db().execute('SELECT COUNT(*) FROM alerta WHERE id_usuario=? AND leida=0',(session['user_id'],)).fetchone()[0]
        return {'notificaciones_no_leidas': count}
    except Exception:
        return {'notificaciones_no_leidas': 0}

def award_community_points(db, user_id, event_type, reference, points):
    """Award points once per user/event key, preventing duplicate refresh awards."""
    cur = db.execute("INSERT OR IGNORE INTO comunidad_puntos_evento(id_usuario,tipo,referencia,puntos,fecha) VALUES(?,?,?,?,?)",
                    (user_id, event_type, str(reference), points, datetime.now().isoformat(timespec="seconds")))
    return cur.rowcount == 1

# ---------------------------------------------------------------------------
# Rutas públicas
# ---------------------------------------------------------------------------
@app.route("/", methods=["GET", "POST"])
def index():
    db = get_db()
    tipo = request.args.get("tipo", "")
    especie = request.args.get("especie", "")
    color = request.args.get("color", "")
    distrito = request.args.get("distrito", "")
    imagen_referencia = request.files.get("imagen_referencia") if request.method == "POST" else None
    imagen_ref_path = None
    imagen_hash = None
    if imagen_referencia and imagen_referencia.filename:
        os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
        imagen_ref_path = os.path.join(app.config["UPLOAD_FOLDER"], "home_search_" + uuid.uuid4().hex + os.path.splitext(imagen_referencia.filename)[1].lower())
        imagen_referencia.save(imagen_ref_path)
        imagen_hash = _image_dhash(imagen_ref_path)

    query = """
        SELECT r.*, u.nombre AS autor, d.nombre AS distrito_nombre,
               CASE WHEN r.destacado_hasta IS NOT NULL AND r.destacado_hasta > datetime('now') THEN 1 ELSE 0 END AS destacado_activo,
               (SELECT url FROM foto WHERE id_reporte = r.id_reporte ORDER BY orden LIMIT 1) AS foto,
               (SELECT COUNT(*) FROM reaccion re WHERE re.id_reporte=r.id_reporte) AS likes,
               (SELECT COUNT(*) FROM comentario co WHERE co.id_reporte=r.id_reporte) AS comentarios
        FROM reporte r
        JOIN usuario u ON u.id_usuario = r.id_usuario
        JOIN ubicacion ub ON ub.id_reporte = r.id_reporte
        JOIN distrito d ON d.id_distrito = ub.id_distrito
        WHERE r.estado = 'activo'
    """
    params = []
    if tipo:
        query += " AND r.tipo = ?"
        params.append(tipo)
    if especie:
        query += " AND r.especie LIKE ?"
        params.append(f"%{especie}%")
    if color:
        query += " AND r.color LIKE ?"
        params.append(f"%{color}%")
    if distrito:
        query += " AND ub.id_distrito = ?"
        params.append(distrito)

    query += " ORDER BY CASE WHEN r.destacado_hasta IS NOT NULL AND r.destacado_hasta > datetime('now') THEN 0 ELSE 1 END, r.fecha_publicacion DESC LIMIT 50"
    reportes = [dict(r) for r in db.execute(query, params).fetchall()]
    if imagen_hash is not None:
        scored=[]
        for r in reportes:
            fp=os.path.join(app.config["UPLOAD_FOLDER"],r.get("foto") or "")
            rh=_image_dhash(fp)
            dist=(imagen_hash ^ rh).bit_count() if rh is not None else 64
            r["similitud_visual"]=max(0,100-int(dist*100/64))
            scored.append((dist,r))
        reportes=[r for _,r in sorted(scored,key=lambda item:item[0])]
        if imagen_ref_path and os.environ.get("GEMINI_API_KEY"):
            candidates=[]
            for r in reportes[:12]:
                fp=os.path.join(app.config["UPLOAD_FOLDER"],r.get("foto") or "")
                if os.path.isfile(fp): candidates.append({"id":r["id_reporte"],"path":fp})
            ranking=_gemini_image_match(imagen_ref_path,candidates)
            if ranking:
                rankmap={int(x["id"]):int(x.get("score",0)) for x in ranking if str(x.get("id","")).isdigit()}
                reportes.sort(key=lambda r:rankmap.get(int(r["id_reporte"]),-1),reverse=True)
                for r in reportes: r["similitud_visual"]=rankmap.get(int(r["id_reporte"]),r.get("similitud_visual",0))
        if imagen_ref_path and os.path.exists(imagen_ref_path): os.remove(imagen_ref_path)
    distritos = db.execute("SELECT * FROM distrito ORDER BY nombre").fetchall()
    top_contributors = db.execute("""SELECT u.nombre,COALESCE(SUM(e.puntos),0) puntos FROM usuario u LEFT JOIN comunidad_puntos_evento e ON e.id_usuario=u.id_usuario GROUP BY u.id_usuario ORDER BY puntos DESC,u.nombre LIMIT 5""").fetchall()

    return render_template(
        "index.html",
        reportes=reportes,
        distritos=distritos,
        top_contributors=top_contributors,
        filtros={"tipo": tipo, "especie": especie, "color": color, "distrito": distrito},
        user=current_user()
    )


@app.route("/registro", methods=["GET", "POST"])
def registro():
    if request.method == "POST":
        nombre = request.form.get("nombre", "").strip()
        correo = request.form.get("correo", "").strip().lower()
        telefono = request.form.get("telefono", "").strip()
        dni = re.sub(r"\D", "", request.form.get("dni", ""))
        distrito = request.form.get("distrito", "").strip()
        clave = request.form.get("contrasena", "")
        clave2 = request.form.get("contrasena2", "")

        if not nombre or not correo or not telefono or len(dni) != 8 or not distrito or not clave:
            flash("Nombre, correo, DNI de 8 dígitos, teléfono, distrito y contraseña son obligatorios.", "danger")
            return render_template("registro.html", user=current_user(), form_nombre=nombre, form_correo=correo, form_telefono=telefono, form_dni=dni)

        if len(clave) < 6:
            flash("La contraseña debe tener al menos 6 caracteres.", "danger")
            return render_template("registro.html", user=current_user(), form_nombre=nombre, form_correo=correo, form_telefono=telefono, form_dni=dni)

        if clave != clave2:
            flash("Las contraseñas no coinciden.", "danger")
            return render_template("registro.html", user=current_user(), form_nombre=nombre, form_correo=correo, form_telefono=telefono, form_dni=dni)

        db = get_db()
        dni_hash = hmac.new(app.secret_key.encode("utf-8"), dni.encode("utf-8"), hashlib.sha256).hexdigest()
        existe = db.execute("SELECT id_usuario FROM usuario WHERE correo = ?", (correo,)).fetchone()
        existe_dni = db.execute("SELECT id_usuario FROM usuario WHERE dni_hash = ?", (dni_hash,)).fetchone()
        if existe:
            flash("Ese correo ya está registrado. Inicia sesión o utiliza otro correo.", "danger")
            return render_template("registro.html", user=current_user(), form_nombre=nombre, form_correo=correo, form_telefono=telefono, form_dni=dni)
        if existe_dni:
            flash("Ese DNI ya está asociado a otra cuenta.", "danger")
            return render_template("registro.html", user=current_user(), form_nombre=nombre, form_correo=correo, form_telefono=telefono, form_dni=dni)

        try:
            db.execute(
                """INSERT INTO usuario (nombre, correo, telefono, dni_hash, contrasena, fecha_registro)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (nombre, correo, telefono, dni_hash, generate_password_hash(clave),
                 datetime.now().isoformat(timespec="seconds"))
            )
            nuevo_uid = db.execute("SELECT id_usuario FROM usuario WHERE correo=?", (correo,)).fetchone()[0]
            db.execute("INSERT OR REPLACE INTO perfil(id_usuario,distrito) VALUES(?,?)", (nuevo_uid, distrito))
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            flash("No se pudo crear la cuenta: ese correo ya está registrado o hay datos inválidos. Revisa el correo e intenta con otro.", "danger")
            return render_template("registro.html", user=current_user(), form_nombre=nombre, form_correo=correo, form_telefono=telefono, form_dni=dni)
        except sqlite3.Error as error:
            db.rollback()
            print("Error al registrar usuario:", error)
            flash("La base de datos no pudo guardar la cuenta. Revisa el error en la consola y vuelve a intentarlo.", "danger")
            return render_template("registro.html", user=current_user(), form_nombre=nombre, form_correo=correo, form_telefono=telefono, form_dni=dni)
        flash("Cuenta creada correctamente. Ahora inicia sesión con el correo y contraseña que registraste.", "success")
        return redirect(url_for("login"))

    return render_template("registro.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        correo = request.form.get("correo", "").strip().lower()
        clave = request.form.get("contrasena", "")

        db = get_db()
        user = db.execute("SELECT * FROM usuario WHERE correo = ?", (correo,)).fetchone()

        if user and check_password_hash(user["contrasena"], clave):
            session.clear()
            session["user_id"] = user["id_usuario"]
            session["nombre"] = user["nombre"]
            session["rol"] = user["id_rol"]
            flash(f"Bienvenido/a, {user['nombre']}.", "success")
            return redirect(url_for("index"))

        flash("Correo o contraseña incorrectos.", "danger")

    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("Sesión cerrada.", "info")
    return redirect(url_for("index"))


# ---------------------------------------------------------------------------
# Publicar aviso (pérdida o hallazgo)
# ---------------------------------------------------------------------------
@app.route("/publicar", methods=["GET", "POST"])
@login_required
def publicar():
    db = get_db()
    distritos = db.execute("SELECT * FROM distrito ORDER BY nombre").fetchall()

    if request.method == "POST":
        uid = session["user_id"]
        publicados = db.execute("SELECT COUNT(*) FROM reporte WHERE id_usuario=?", (uid,)).fetchone()[0]
        activo = db.execute("SELECT 1 FROM suscripcion WHERE id_usuario=? AND estado='activa' AND fin > ? ORDER BY fin DESC LIMIT 1", (uid, datetime.now().isoformat(timespec="seconds"))).fetchone()
        if publicados >= 1 and not activo:
            flash("Tu primer reporte ya fue utilizado. Para publicar más avisos, activa la suscripción mensual de S/ 10 y espera la aprobación del comprobante.", "warning")
            return redirect(url_for("suscripcion"))
        tipo = request.form.get("tipo")
        nombre_mascota = request.form.get("nombre_mascota", "").strip()
        especie = request.form.get("especie", "").strip()
        raza = request.form.get("raza", "").strip()
        color = request.form.get("color", "").strip()
        sexo = request.form.get("sexo", "")
        edad = request.form.get("edad_aprox", "").strip()
        descripcion = request.form.get("descripcion", "").strip()
        fecha_evento = request.form.get("fecha_evento", "")
        id_distrito = request.form.get("id_distrito")
        referencia = request.form.get("referencia", "").strip()
        latitud = request.form.get("latitud", "").strip()
        longitud = request.form.get("longitud", "").strip()

        if tipo not in ("perdida", "encontrada") or not especie or not id_distrito or not fecha_evento or not latitud or not longitud:
            flash("Tipo, especie, distrito, fecha y ubicación seleccionada en el mapa son obligatorios.", "danger")
            return render_template("publicar.html", distritos=distritos, user=current_user())

        # Validar fotografías obligatorias (mínimo 1 y máximo 10).
        files = [f for f in request.files.getlist("fotos") if f and f.filename]
        if not files:
            flash("Debes subir al menos una fotografía de la mascota para publicar el aviso.", "danger")
            return render_template("publicar.html", distritos=distritos, user=current_user())
        if len(files) > 10:
            flash("Puedes subir como máximo 10 fotografías por aviso.", "danger")
            return render_template("publicar.html", distritos=distritos, user=current_user())
        for file in files:
            if not allowed_file(file.filename):
                flash("Una de las fotos no tiene un formato permitido (PNG, JPG, JPEG, GIF o WEBP).", "danger")
                return render_template("publicar.html", distritos=distritos, user=current_user())

        # Guardar reporte
        cur = db.execute(
            """INSERT INTO reporte
               (id_usuario, tipo, nombre_mascota, especie, raza, color, sexo,
                edad_aprox, descripcion, fecha_evento, fecha_publicacion, destacado_hasta, destacado_gratis_hasta)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)""",
            (session["user_id"], tipo, nombre_mascota, especie, raza, color, sexo,
             edad, descripcion, fecha_evento,
             datetime.now().isoformat(timespec="seconds"))
        )
        id_reporte = cur.lastrowid

        # Ubicación
        db.execute(
            "INSERT INTO ubicacion (id_reporte, id_distrito, referencia, latitud, longitud) VALUES (?, ?, ?, ?, ?)",
            (id_reporte, id_distrito, referencia, float(latitud), float(longitud))
        )

        # Guardar las fotografías seleccionadas, con nombres aleatorios.
        os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
        for orden, file in enumerate(files, start=1):
            extension = file.filename.rsplit(".", 1)[1].lower()
            filename = f"{uuid.uuid4().hex}.{extension}"
            file.save(os.path.join(app.config["UPLOAD_FOLDER"], filename))
            db.execute("INSERT INTO foto (id_reporte, url, orden) VALUES (?, ?, ?)",
                       (id_reporte, filename, orden))

        db.commit()
        award_community_points(db, session["user_id"], "reporte", id_reporte, 15)
        db.commit()

        # Alerta simple a otros usuarios (misma especie + distrito)
        otros = db.execute(
            """SELECT DISTINCT u.id_usuario FROM usuario u
               JOIN reporte r ON r.id_usuario = u.id_usuario
               JOIN ubicacion ub ON ub.id_reporte = r.id_reporte
               WHERE ub.id_distrito = ? AND r.especie LIKE ? AND u.id_usuario != ?
               AND r.estado = 'activo'""",
            (id_distrito, f"%{especie}%", session["user_id"])
        ).fetchall()

        msg = f"Nuevo aviso de {tipo}: {especie} en tu zona."
        for o in otros:
            db.execute(
                "INSERT INTO alerta (id_usuario, id_reporte, mensaje, fecha) VALUES (?, ?, ?, ?)",
                (o["id_usuario"], id_reporte, msg, datetime.now().isoformat(timespec="seconds"))
            )
        db.commit()

        flash("Aviso publicado correctamente.", "success")
        return redirect(url_for("detalle", id_reporte=id_reporte))

    return render_template("publicar.html", distritos=distritos, user=current_user())


@app.route("/reporte/<int:id_reporte>")
def detalle(id_reporte):
    db = get_db()
    reporte = db.execute(
        """SELECT r.*, u.nombre AS autor, u.correo AS autor_correo,
                  d.nombre AS distrito_nombre, ub.referencia, ub.latitud, ub.longitud,
                  CASE WHEN r.destacado_hasta IS NOT NULL AND r.destacado_hasta > datetime('now') THEN 1 ELSE 0 END AS destacado_activo
           FROM reporte r
           JOIN usuario u ON u.id_usuario = r.id_usuario
           JOIN ubicacion ub ON ub.id_reporte = r.id_reporte
           JOIN distrito d ON d.id_distrito = ub.id_distrito
           WHERE r.id_reporte = ?""",
        (id_reporte,)
    ).fetchone()

    if not reporte:
        flash("Aviso no encontrado.", "warning")
        return redirect(url_for("index"))

    fotos = db.execute(
        "SELECT * FROM foto WHERE id_reporte = ? ORDER BY orden", (id_reporte,)
    ).fetchall()

    comentarios_publicos = db.execute("SELECT co.*,u.nombre autor FROM comentario co JOIN usuario u ON u.id_usuario=co.id_usuario WHERE co.id_reporte=? ORDER BY co.id_comentario DESC LIMIT 50", (id_reporte,)).fetchall()
    mensajes = []
    if "user_id" in session:
        mensajes = db.execute(
            """SELECT c.*, u.nombre AS autor_msg
               FROM contacto c JOIN usuario u ON u.id_usuario = c.id_usuario
               WHERE c.id_reporte = ? ORDER BY c.fecha""",
            (id_reporte,)
        ).fetchall()

    return render_template(
        "detalle.html",
        reporte=reporte,
        fotos=fotos,
        mensajes=mensajes,
        comentarios_publicos=comentarios_publicos,
        user=current_user()
    )


# ---------------------------------------------------------------------------
# Contacto interno
# ---------------------------------------------------------------------------
@app.route("/reporte/<int:id_reporte>/mensaje", methods=["POST"])
@login_required
def enviar_mensaje(id_reporte):
    mensaje = request.form.get("mensaje", "").strip()
    if not mensaje:
        flash("El mensaje no puede estar vacío.", "warning")
        return redirect(url_for("detalle", id_reporte=id_reporte))

    db = get_db()
    db.execute(
        "INSERT INTO contacto (id_reporte, id_usuario, mensaje, fecha) VALUES (?, ?, ?, ?)",
        (id_reporte, session["user_id"], mensaje, datetime.now().isoformat(timespec="seconds"))
    )

    # Alerta al dueño del reporte
    dueño = db.execute("SELECT id_usuario FROM reporte WHERE id_reporte = ?", (id_reporte,)).fetchone()
    if dueño and dueño["id_usuario"] != session["user_id"]:
        db.execute(
            """INSERT INTO alerta (id_usuario, id_reporte, mensaje, fecha)
               VALUES (?, ?, ?, ?)""",
            (dueño["id_usuario"], id_reporte,
             f"Nuevo mensaje sobre tu aviso #{id_reporte}.",
             datetime.now().isoformat(timespec="seconds"))
        )
    db.commit()
    flash("Mensaje enviado.", "success")
    return redirect(url_for("detalle", id_reporte=id_reporte))


# ---------------------------------------------------------------------------
# Mensajería privada tipo chat
# ---------------------------------------------------------------------------
@app.route("/mensajes")
@login_required
def mensajes():
    db = get_db()
    uid = session["user_id"]
    chats = db.execute("""
        SELECT c.id_conversacion, c.id_reporte, c.fecha_creacion,
               CASE WHEN c.id_usuario1 = ? THEN u2.nombre ELSE u1.nombre END AS otra_persona,
               (SELECT mp.mensaje FROM mensaje_privado mp WHERE mp.id_conversacion=c.id_conversacion ORDER BY mp.id_mensaje DESC LIMIT 1) AS ultimo_mensaje,
               (SELECT mp.fecha FROM mensaje_privado mp WHERE mp.id_conversacion=c.id_conversacion ORDER BY mp.id_mensaje DESC LIMIT 1) AS fecha_ultimo,
               r.nombre_mascota, r.especie, r.tipo
        FROM conversacion c
        JOIN usuario u1 ON u1.id_usuario=c.id_usuario1
        JOIN usuario u2 ON u2.id_usuario=c.id_usuario2
        LEFT JOIN reporte r ON r.id_reporte=c.id_reporte
        WHERE c.id_usuario1=? OR c.id_usuario2=?
        ORDER BY COALESCE(fecha_ultimo,c.fecha_creacion) DESC
    """, (uid, uid, uid)).fetchall()
    return render_template("mensajes.html", chats=chats, user=current_user())

@app.route("/mensajes/iniciar/<int:id_reporte>", methods=["GET", "POST"])
@login_required
def iniciar_chat(id_reporte):
    db = get_db()
    reporte = db.execute("SELECT id_usuario, estado FROM reporte WHERE id_reporte=?", (id_reporte,)).fetchone()
    if not reporte:
        flash("No se encontró el reporte.", "warning")
        return redirect(url_for("index"))
    otro = reporte["id_usuario"]
    uid = session["user_id"]
    if otro == uid:
        flash("No puedes iniciar un chat contigo mismo.", "warning")
        return redirect(url_for("detalle", id_reporte=id_reporte))
    uno, dos = sorted((uid, otro))
    chat = db.execute("SELECT id_conversacion FROM conversacion WHERE id_reporte=? AND id_usuario1=? AND id_usuario2=?", (id_reporte, uno, dos)).fetchone()
    if not chat:
        db.execute("INSERT INTO conversacion (id_reporte,id_usuario1,id_usuario2,fecha_creacion) VALUES (?,?,?,?)", (id_reporte, uno, dos, datetime.now().isoformat(timespec="seconds")))
        db.commit()
        chat = db.execute("SELECT id_conversacion FROM conversacion WHERE id_reporte=? AND id_usuario1=? AND id_usuario2=?", (id_reporte, uno, dos)).fetchone()
    return redirect(url_for("chat_privado", id_conversacion=chat["id_conversacion"]))

@app.route("/mensajes/<int:id_conversacion>", methods=["GET", "POST"])
@login_required
def chat_privado(id_conversacion):
    db = get_db()
    uid = session["user_id"]
    chat = db.execute("""SELECT c.*, u1.nombre AS nombre1, u2.nombre AS nombre2, r.nombre_mascota, r.especie
                       FROM conversacion c JOIN usuario u1 ON u1.id_usuario=c.id_usuario1
                       JOIN usuario u2 ON u2.id_usuario=c.id_usuario2 LEFT JOIN reporte r ON r.id_reporte=c.id_reporte
                       WHERE c.id_conversacion=? AND (c.id_usuario1=? OR c.id_usuario2=?)""", (id_conversacion, uid, uid)).fetchone()
    if not chat:
        flash("No tienes acceso a este chat.", "danger")
        return redirect(url_for("mensajes"))
    if db.execute("SELECT 1 FROM usuario_bloqueo WHERE (bloqueador=? AND bloqueado=?) OR (bloqueador=? AND bloqueado=?)", (uid, chat["id_usuario1"] if chat["id_usuario1"] != uid else chat["id_usuario2"], chat["id_usuario1"] if chat["id_usuario1"] != uid else chat["id_usuario2"], uid)).fetchone():
        flash("La conversación está bloqueada.", "warning")
        return redirect(url_for("mensajes"))
    if request.method == "POST":
        texto = request.form.get("mensaje", "").strip()
        if texto and len(texto) <= 2000:
            fecha_mensaje = datetime.now().isoformat(timespec="seconds")
            cur = db.execute("INSERT INTO mensaje_privado (id_conversacion,id_usuario,mensaje,fecha) VALUES (?,?,?,?)", (id_conversacion, uid, texto, fecha_mensaje))
            db.commit()
            if request.headers.get("X-Requested-With") == "fetch":
                return {"ok": True, "id_mensaje": cur.lastrowid, "id_usuario": uid, "mensaje": texto, "fecha": fecha_mensaje}
        elif texto:
            if request.headers.get("X-Requested-With") == "fetch": return {"ok": False, "error": "Mensaje demasiado largo."}, 400
            flash("El mensaje es demasiado largo (máximo 2000 caracteres).", "warning")
        if request.headers.get("X-Requested-With") == "fetch": return {"ok": True}
        return redirect(url_for("chat_privado", id_conversacion=id_conversacion))
    mensajes_chat = db.execute("SELECT mp.*, u.nombre FROM mensaje_privado mp JOIN usuario u ON u.id_usuario=mp.id_usuario WHERE mp.id_conversacion=? ORDER BY mp.id_mensaje", (id_conversacion,)).fetchall()
    otro_nombre = chat["nombre2"] if chat["id_usuario1"] == uid else chat["nombre1"]
    return render_template("chat_privado.html", chat=chat, mensajes_chat=mensajes_chat, otro_nombre=otro_nombre, user=current_user())


# ---------------------------------------------------------------------------
# Extensión de destacado: solicitud de demo, sin procesar pagos
# ---------------------------------------------------------------------------
@app.route("/reporte/<int:id_reporte>/destacar", methods=["POST"])
@login_required
def solicitar_destacado(id_reporte):
    db = get_db()
    reporte = db.execute("SELECT * FROM reporte WHERE id_reporte = ?", (id_reporte,)).fetchone()
    if not reporte:
        flash("Aviso no encontrado.", "warning")
        return redirect(url_for("index"))
    if reporte["id_usuario"] != session["user_id"]:
        flash("Solo quien publicó el aviso puede solicitar la extensión.", "danger")
        return redirect(url_for("detalle", id_reporte=id_reporte))
    if reporte["estado"] != "activo":
        flash("Solo los avisos activos pueden destacarse.", "warning")
        return redirect(url_for("detalle", id_reporte=id_reporte))
    month_key = datetime.now().strftime("%Y-%m")
    used = db.execute("SELECT 1 FROM solicitud_destacado WHERE id_usuario=? AND estado='aprobada' AND substr(fecha_resolucion,1,7)=? LIMIT 1", (session["user_id"], month_key)).fetchone()
    if used:
        flash("Ya utilizaste tu ampliación gratuita este mes. Podrás solicitar otra el próximo mes.", "warning")
        return redirect(url_for("detalle", id_reporte=id_reporte))
    pending = db.execute("SELECT id_solicitud FROM solicitud_destacado WHERE id_usuario = ? AND estado = 'pendiente'", (session["user_id"],)).fetchone()
    if pending:
        flash("Ya tienes una solicitud de destacado pendiente.", "info")
    else:
        db.execute("INSERT INTO solicitud_destacado (id_reporte, id_usuario, fecha_solicitud) VALUES (?, ?, ?)",
                  (id_reporte, session["user_id"], datetime.now().isoformat(timespec="seconds")))
        db.commit()
        flash("Solicitud registrada. La extensión por 7 días requiere aprobación administrativa; no se realizó ningún cobro.", "success")
    return redirect(url_for("detalle", id_reporte=id_reporte))

@app.route("/admin/destacado/<int:id_solicitud>/<accion>", methods=["POST"])
@admin_required
def resolver_destacado(id_solicitud, accion):
    if accion not in ("aprobar", "rechazar"):
        return redirect(url_for("admin"))
    db = get_db()
    solicitud = db.execute("SELECT * FROM solicitud_destacado WHERE id_solicitud = ? AND estado = 'pendiente'", (id_solicitud,)).fetchone()
    if not solicitud:
        flash("La solicitud ya fue resuelta o no existe.", "warning")
        return redirect(url_for("admin"))
    now = datetime.now().isoformat(timespec="seconds")
    if accion == "aprobar":
        db.execute("UPDATE reporte SET destacado_hasta = CASE WHEN destacado_hasta > datetime('now') THEN datetime(destacado_hasta, '+7 days') ELSE datetime('now', '+7 days') END WHERE id_reporte = ?", (solicitud["id_reporte"],))
        estado = "aprobada"
        flash("Extensión gratuita aprobada por 7 días.", "success")
    else:
        estado = "rechazada"
        flash("Solicitud rechazada.", "info")
    db.execute("UPDATE solicitud_destacado SET estado = ?, fecha_resolucion = ? WHERE id_solicitud = ?", (estado, now, id_solicitud))
    db.commit()
    return redirect(url_for("admin"))

# ---------------------------------------------------------------------------
# Cerrar aviso
# ---------------------------------------------------------------------------
@app.route("/reporte/<int:id_reporte>/cerrar", methods=["POST"])
@login_required
def cerrar(id_reporte):
    db = get_db()
    reporte = db.execute("SELECT * FROM reporte WHERE id_reporte = ?", (id_reporte,)).fetchone()
    if not reporte:
        flash("Aviso no encontrado.", "warning")
        return redirect(url_for("index"))

    if reporte["id_usuario"] != session["user_id"] and session.get("rol") != 1:
        flash("Solo el autor o el administrador pueden cerrar el aviso.", "danger")
        return redirect(url_for("detalle", id_reporte=id_reporte))

    db.execute("UPDATE reporte SET estado = 'cerrado' WHERE id_reporte = ?", (id_reporte,))
    db.commit()
    flash("Aviso cerrado.", "success")
    return redirect(url_for("index"))



def _image_dhash(path):
    try:
        im = Image.open(path).convert("L").resize((9, 8))
        px = list(im.getdata())
        bits = []
        for y in range(8):
            for x in range(8):
                bits.append(px[y*9+x] > px[y*9+x+1])
        return sum((1 << i) for i, b in enumerate(bits) if b)
    except Exception:
        return None

def _make_qr_data(url):
    qr = qrcode.QRCode(box_size=5, border=2)
    qr.add_data(url); qr.make(fit=True)
    im = qr.make_image(fill_color="black", back_color="white")
    bio = BytesIO(); im.save(bio, format="PNG")
    return "data:image/png;base64," + base64.b64encode(bio.getvalue()).decode("ascii")

def _gemini_image_match(reference_path, candidates):
    """Rank candidate pet-report photos using Gemini (API key from environment)."""
    key=os.environ.get("GEMINI_API_KEY")
    if not key or not candidates: return None
    import mimetypes
    def image_part(path):
        with open(path,"rb") as f: raw=f.read()
        mime=mimetypes.guess_type(path)[0] or "image/jpeg"
        return {"inline_data":{"mime_type":mime,"data":base64.b64encode(raw).decode()}}
    parts=[{"text":"Compara la foto de referencia de una mascota con las fotos de avisos numerados. Considera especie, color/patrón, rasgos, tamaño aparente y pelaje. No inventes. Devuelve JSON estricto: {\"ranking\":[{\"id\":numero,\"score\":0-100,\"reason\":\"breve\"}]} . Foto de referencia:"},image_part(reference_path)]
    for item in candidates: parts.extend([{"text":"Aviso ID "+str(item["id"])+":"},image_part(item["path"])] )
    payload={"contents":[{"parts":parts}],"generationConfig":{"responseMimeType":"application/json","temperature":0}}
    url="https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent?key="+key
    req=urllib.request.Request(url,data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(req,timeout=60) as resp: data=json.loads(resp.read())
        text=data["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(text).get("ranking",[])
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Reporte de búsqueda (HU-07)
# ---------------------------------------------------------------------------
@app.route("/buscar", methods=["GET", "POST"])
@login_required
def buscar():
    db = get_db()
    distritos = db.execute("SELECT * FROM distrito ORDER BY nombre").fetchall()

    if request.method == "POST":
        telefono_afiche=request.form.get("telefono_afiche", "").strip()
        if not telefono_afiche:
            flash("Para generar un afiche imprimible, escribe un número de contacto. Este campo es obligatorio.", "warning")
            return render_template("buscar.html", distritos=distritos, user=current_user(), form_telefono_afiche="")
        tipo = request.form.get("tipo") or None
        especie = request.form.get("especie", "").strip() or None
        color = request.form.get("color", "").strip() or None
        id_distrito = request.form.get("id_distrito") or None
        nombre = request.form.get("nombre", "").strip() or None
        raza = request.form.get("raza", "").strip() or None
        imagen_referencia = request.files.get("imagen_referencia")
        imagen_hash = None
        imagen_ref_path = None
        if imagen_referencia and imagen_referencia.filename:
            temp_img = os.path.join(app.config["UPLOAD_FOLDER"], "busqueda_" + uuid.uuid4().hex + ".jpg")
            os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
            try:
                imagen_referencia.save(temp_img)
                imagen_hash = _image_dhash(temp_img)
                imagen_ref_path = temp_img
            except Exception:
                imagen_hash = None

        query = """
            SELECT r.*, d.nombre AS distrito_nombre,
                   (SELECT url FROM foto WHERE id_reporte = r.id_reporte ORDER BY orden LIMIT 1) AS foto
            FROM reporte r
            JOIN ubicacion ub ON ub.id_reporte = r.id_reporte
            JOIN distrito d ON d.id_distrito = ub.id_distrito
            WHERE r.estado = 'activo'
        """
        params = []
        if tipo:
            query += " AND r.tipo = ?"
            params.append(tipo)
        if especie:
            query += " AND r.especie LIKE ?"
            params.append(f"%{especie}%")
        if color:
            query += " AND r.color LIKE ?"
            params.append(f"%{color}%")
        if nombre:
            query += " AND r.nombre_mascota LIKE ?"
            params.append(f"%{nombre}%")
        if raza:
            query += " AND r.raza LIKE ?"
            params.append(f"%{raza}%")
        if id_distrito:
            query += " AND ub.id_distrito = ?"
            params.append(id_distrito)

        query += " ORDER BY r.fecha_publicacion DESC"
        resultados = db.execute(query, params).fetchall()
        resultados = [dict(r) for r in resultados]
        if imagen_hash is not None:
            scored=[]
            for r in resultados:
                fp=os.path.join(app.config["UPLOAD_FOLDER"],r.get("foto") or "")
                rh=_image_dhash(fp); dist=(imagen_hash ^ rh).bit_count() if rh is not None else 64
                r["similitud_visual"]=max(0,100-int(dist*100/64)); scored.append((dist,r))
            resultados=[r for _,r in sorted(scored,key=lambda x:x[0])]
            # Reconocimiento/comparación semántica multimodal real, si hay API configurada.
            if imagen_ref_path and os.environ.get("GEMINI_API_KEY"):
                candidates=[]
                for r in resultados[:12]:
                    path=os.path.join(app.config["UPLOAD_FOLDER"],r.get("foto") or "")
                    if os.path.isfile(path): candidates.append({"id":r["id_reporte"],"path":path})
                ranked=_gemini_image_match(imagen_ref_path,candidates)
                if ranked:
                    rankmap={int(x["id"]):int(x.get("score",0)) for x in ranked if str(x.get("id","")).isdigit()}
                    resultados.sort(key=lambda r:rankmap.get(int(r["id_reporte"]),-1),reverse=True)
                    for r in resultados: r["similitud_visual"]=rankmap.get(int(r["id_reporte"]),r.get("similitud_visual",0))
            if imagen_ref_path and os.path.exists(imagen_ref_path): os.remove(imagen_ref_path)

        # Guardar el reporte de búsqueda
        cur = db.execute(
            """INSERT INTO reporte_busqueda
               (id_usuario, id_distrito, tipo, especie, color, fecha_generacion, total_resultados)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (session["user_id"], id_distrito, tipo, especie, color,
             datetime.now().isoformat(timespec="seconds"), len(resultados))
        )
        db.commit()
        id_rb = cur.lastrowid

        for r in resultados:
            detail_url = request.url_root.rstrip("/") + url_for("detalle", id_reporte=r["id_reporte"])
            r["qr"] = _make_qr_data(detail_url)
            r["detail_url"] = detail_url
            r["telefono_afiche"] = telefono_afiche

        return render_template(
            "reporte_busqueda.html",
            resultados=resultados,
            criterios={"tipo": tipo, "especie": especie, "color": color, "id_distrito": id_distrito, "nombre": nombre, "raza": raza},
            distritos=distritos,
            id_rb=id_rb,
            total=len(resultados),
            user=current_user()
        )

    return render_template("buscar.html", distritos=distritos, user=current_user(), form_telefono_afiche="")



@app.route("/ayuda/chat", methods=["POST"])
@login_required
def pethub_help_chat():
    question=request.json.get("message","").strip() if request.is_json else request.form.get("message","").strip()
    if not question: return {"answer":"Escribe tu consulta para poder ayudarte."},400
    key=os.environ.get("GEMINI_API_KEY")
    if not key: return {"answer":"El asistente aún no está configurado. Define GEMINI_API_KEY (Google AI Studio) en el entorno de PetHub."},503
    guide="PetHub permite crear cuenta, publicar avisos de mascotas perdidas/encontradas con fotos y ubicación en mapa, buscar avisos, generar afiches con QR, ver mapa, enviar mensajes, comunidades, ranking, notificaciones y opciones de destacado VIP/gratuito. Explica en español claro, pasos breves y no inventes funciones. Si pregunta sobre casos de emergencia o privacidad, recomienda no publicar datos sensibles."
    payload={"contents":[{"parts":[{"text":"Eres el asistente de soporte de PetHub. Responde en español claro, breve y práctico. "+guide+"\nConsulta: "+question}]}],"generationConfig":{"temperature":0.2,"maxOutputTokens":350}}
    req=urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent?key="+key,data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(req,timeout=15) as resp: data=json.loads(resp.read())
        return {"answer":data["candidates"][0]["content"]["parts"][0]["text"]}
    except Exception as exc:
        detail=str(exc)
        if isinstance(exc, urllib.error.HTTPError):
            try: detail=exc.read().decode("utf-8",errors="replace")
            except Exception: detail=str(exc)
        app.logger.warning("Gemini help request failed: %s", detail[:1000])
        if isinstance(exc, urllib.error.HTTPError) and exc.code in (400,401,403,404):
            return {"answer":"Gemini rechazó la solicitud ("+str(exc.code)+"). Revisa que tu clave de Google AI Studio sea válida y que la API esté habilitada. Detalle: "+detail[:300]},502
        return {"answer":"No pude conectarme al asistente. Revisa conexión y cuota de Google AI Studio. Detalle técnico: "+detail[:250]},502


# ---------------------------------------------------------------------------
# Moderación (admin)
# ---------------------------------------------------------------------------
@app.route("/admin")
@admin_required
def admin():
    db = get_db()
    reportes = db.execute(
        """SELECT r.*, u.nombre AS autor, d.nombre AS distrito_nombre
           FROM reporte r
           JOIN usuario u ON u.id_usuario = r.id_usuario
           JOIN ubicacion ub ON ub.id_reporte = r.id_reporte
           JOIN distrito d ON d.id_distrito = ub.id_distrito
           ORDER BY r.fecha_publicacion DESC"""
    ).fetchall()
    solicitudes_destacado = db.execute("""SELECT sd.*, r.nombre_mascota, r.especie, u.nombre AS solicitante
        FROM solicitud_destacado sd JOIN reporte r ON r.id_reporte = sd.id_reporte
        JOIN usuario u ON u.id_usuario = sd.id_usuario
        WHERE sd.estado = 'pendiente' ORDER BY sd.fecha_solicitud""").fetchall()
    usuarios_vip = db.execute("SELECT id_usuario, nombre, correo, vip_hasta FROM usuario ORDER BY nombre").fetchall()
    pagos_pendientes = db.execute("SELECT p.*,u.nombre,u.correo FROM pago_suscripcion p JOIN usuario u ON u.id_usuario=p.id_usuario WHERE p.estado='pendiente' ORDER BY p.creado").fetchall()
    usuarios_verificacion = db.execute("SELECT u.id_usuario,u.nombre,u.correo,u.telefono,v.correo_verificado,v.telefono_verificado FROM usuario u JOIN verificacion_usuario v ON v.id_usuario=u.id_usuario WHERE v.correo_verificado=0 OR v.telefono_verificado=0 ORDER BY u.nombre").fetchall()
    denuncias = db.execute("SELECT d.*,r.nombre_mascota,r.especie,u.nombre AS denunciante FROM reporte_denuncia d JOIN reporte r ON r.id_reporte=d.id_reporte JOIN usuario u ON u.id_usuario=d.id_usuario WHERE d.estado='pendiente' ORDER BY d.creado").fetchall()
    return render_template("admin.html", reportes=reportes, solicitudes_destacado=solicitudes_destacado, usuarios_vip=usuarios_vip, pagos_pendientes=pagos_pendientes, denuncias=denuncias, usuarios_verificacion=usuarios_verificacion, user=current_user())


@app.route("/admin/vip/<int:id_usuario>/<accion>", methods=["POST"])
@admin_required
def gestionar_vip(id_usuario, accion):
    if accion not in ("activar", "desactivar"):
        return redirect(url_for("admin"))
    db = get_db()
    if accion == "activar":
        db.execute("UPDATE usuario SET vip_hasta = CASE WHEN vip_hasta > datetime('now') THEN datetime(vip_hasta, '+30 days') ELSE datetime('now', '+30 days') END WHERE id_usuario = ?", (id_usuario,))
        flash("VIP activado o ampliado por 30 días tras la verificación manual del pago.", "success")
    else:
        db.execute("UPDATE usuario SET vip_hasta = NULL WHERE id_usuario = ?", (id_usuario,))
        flash("VIP desactivado.", "info")
    db.commit()
    return redirect(url_for("admin"))

@app.route("/admin/suscripcion/<int:id_pago>/<accion>", methods=["POST"])
@admin_required
def resolver_pago_suscripcion(id_pago, accion):
    if accion not in ("aprobar", "rechazar"):
        return redirect(url_for("admin"))
    db=get_db(); pago=db.execute("SELECT * FROM pago_suscripcion WHERE id_pago=? AND estado='pendiente'",(id_pago,)).fetchone()
    if not pago:
        flash("El pago ya fue resuelto o no existe.","warning"); return redirect(url_for("admin"))
    now=datetime.now().isoformat(timespec="seconds")
    if accion == "aprobar":
        fin=db.execute("SELECT MAX(fin) FROM suscripcion WHERE id_usuario=? AND estado='activa' AND fin>?",(pago["id_usuario"],now)).fetchone()[0]
        from datetime import timedelta
        inicio=max(datetime.fromisoformat(fin),datetime.now()) if fin else datetime.now()
        nuevo_fin=(inicio+timedelta(days=30)).isoformat(timespec="seconds")
        cur=db.execute("INSERT INTO suscripcion(id_usuario,inicio,fin,estado,pago_id) VALUES(?,?,?,'activa',?)",(pago["id_usuario"],inicio.isoformat(timespec="seconds"),nuevo_fin,id_pago))
        db.execute("UPDATE pago_suscripcion SET estado='aprobado',resuelto=?,resuelto_por=? WHERE id_pago=?",(now,session['user_id'],id_pago))
        db.execute("INSERT INTO auditoria_admin(id_admin,accion,objetivo,fecha) VALUES(?,?,?,?)",(session['user_id'],'Aprobó suscripción',str(id_pago),now))
        flash("Suscripción aprobada por 30 días.","success")
    else:
        db.execute("UPDATE pago_suscripcion SET estado='rechazado',resuelto=?,resuelto_por=? WHERE id_pago=?",(now,session['user_id'],id_pago)); flash("Pago rechazado.","info")
    db.commit(); return redirect(url_for("admin"))

@app.route("/admin/comprobante/<path:filename>")
@admin_required
def ver_comprobante_suscripcion(filename):
    if not re.fullmatch(r"pago_[a-f0-9]{32}\.(png|jpg|jpeg|webp|gif)", filename.lower()):
        return "Archivo no válido", 404
    return send_from_directory(app.config["UPLOAD_FOLDER"], filename)

@app.route("/admin/denuncia/<int:id_denuncia>/<accion>", methods=["POST"])
@admin_required
def resolver_denuncia(id_denuncia, accion):
    if accion not in ("revisada", "ocultar"):
        return redirect(url_for("admin"))
    db=get_db(); row=db.execute("SELECT * FROM reporte_denuncia WHERE id_denuncia=?",(id_denuncia,)).fetchone()
    if not row: return redirect(url_for("admin"))
    estado='revisada' if accion=='revisada' else 'resuelta'
    if accion=='ocultar': db.execute("UPDATE reporte SET estado='observado' WHERE id_reporte=?",(row['id_reporte'],))
    db.execute("UPDATE reporte_denuncia SET estado=? WHERE id_denuncia=?",(estado,id_denuncia)); db.commit()
    flash("Denuncia procesada.","success"); return redirect(url_for("admin"))

@app.route("/admin/verificacion/<int:id_usuario>/<campo>", methods=["POST"])
@admin_required
def verificar_usuario(id_usuario,campo):
    if campo not in ('correo_verificado','telefono_verificado'): return redirect(url_for('admin'))
    db=get_db(); db.execute("UPDATE verificacion_usuario SET "+campo+"=1,actualizado=? WHERE id_usuario=?",(datetime.now().isoformat(timespec='seconds'),id_usuario)); db.commit()
    flash("Dato marcado como verificado por administración.","success"); return redirect(url_for('admin'))

@app.route("/suscripcion", methods=["GET"])
@login_required
def suscripcion():
    db=get_db(); uid=session['user_id']; now=datetime.now().isoformat(timespec='seconds')
    activa=db.execute("SELECT * FROM suscripcion WHERE id_usuario=? AND estado='activa' AND fin>? ORDER BY fin DESC LIMIT 1",(uid,now)).fetchone()
    pagos=db.execute("SELECT * FROM pago_suscripcion WHERE id_usuario=? ORDER BY creado DESC LIMIT 10",(uid,)).fetchall()
    reportes=db.execute("SELECT COUNT(*) FROM reporte WHERE id_usuario=?",(uid,)).fetchone()[0]
    return render_template('suscripcion.html',user=current_user(),activa=activa,pagos=pagos,reportes=reportes,yape_qr=url_for('static',filename='img/yape_vip_qr.jpeg'))

@app.route("/suscripcion/solicitar", methods=["POST"])
@login_required
def solicitar_suscripcion():
    db=get_db(); uid=session['user_id']; now=datetime.now().isoformat(timespec='seconds')
    active=db.execute("SELECT 1 FROM suscripcion WHERE id_usuario=? AND estado='activa' AND fin>? LIMIT 1",(uid,now)).fetchone()
    if active: flash("Ya tienes una suscripción activa.","info"); return redirect(url_for('suscripcion'))
    pending=db.execute("SELECT 1 FROM pago_suscripcion WHERE id_usuario=? AND estado='pendiente' LIMIT 1",(uid,)).fetchone()
    if pending: flash("Ya tienes un pago pendiente de revisión.","info"); return redirect(url_for('suscripcion'))
    f=request.files.get('comprobante'); filename=None
    if not f or not f.filename or not allowed_file(f.filename):
        flash("Adjunta la captura del comprobante (PNG, JPG o WEBP).", "danger"); return redirect(url_for('suscripcion'))
    os.makedirs(app.config['UPLOAD_FOLDER'],exist_ok=True); ext=f.filename.rsplit('.',1)[1].lower(); filename='pago_'+uuid.uuid4().hex+'.'+ext; f.save(os.path.join(app.config['UPLOAD_FOLDER'],filename))
    db.execute("INSERT INTO pago_suscripcion(id_usuario,monto,comprobante,estado,creado) VALUES(?,10,?,'pendiente',?)",(uid,filename,now)); db.commit()
    flash("Comprobante recibido. La suscripción se activará cuando administración verifique el pago.","success"); return redirect(url_for('suscripcion'))

@app.route("/api/reportes/similares")
@login_required
def reportes_similares():
    especie=request.args.get('especie','').strip()[:40]; color=request.args.get('color','').strip()[:40]; distrito=request.args.get('distrito','').strip()[:80]
    sql="SELECT r.id_reporte,r.nombre_mascota,r.especie,r.color,r.tipo,r.fecha_publicacion,d.nombre AS distrito, (SELECT f.url FROM foto f WHERE f.id_reporte=r.id_reporte ORDER BY f.orden LIMIT 1) AS foto FROM reporte r JOIN ubicacion ub ON ub.id_reporte=r.id_reporte JOIN distrito d ON d.id_distrito=ub.id_distrito WHERE r.estado='activo'"
    args=[]
    if especie: sql+=" AND lower(r.especie) LIKE ?"; args.append('%'+especie.lower()+'%')
    if color: sql+=" AND lower(coalesce(r.color,'')) LIKE ?"; args.append('%'+color.lower()+'%')
    if distrito: sql+=" AND lower(d.nombre) LIKE ?"; args.append('%'+distrito.lower()+'%')
    sql+=" ORDER BY r.fecha_publicacion DESC LIMIT 30"
    rows=get_db().execute(sql,args).fetchall()
    return {"results":[dict(x) for x in rows]}

@app.route("/reporte/<int:rid>/denunciar", methods=["POST"])
@login_required
def denunciar_reporte(rid):
    motivo=request.form.get('motivo','').strip()[:100]; detalle=request.form.get('detalle','').strip()[:500]
    if not motivo: flash("Selecciona un motivo para denunciar.","warning"); return redirect(url_for('detalle',id_reporte=rid))
    db=get_db(); db.execute("INSERT OR IGNORE INTO reporte_denuncia(id_reporte,id_usuario,motivo,detalle,creado) VALUES(?,?,?,?,?)",(rid,session['user_id'],motivo,detalle,datetime.now().isoformat(timespec='seconds'))); db.commit()
    flash("Gracias. Tu denuncia fue enviada al equipo de moderación.","success"); return redirect(url_for('detalle',id_reporte=rid))

@app.route("/usuario/<int:uid>/bloquear", methods=["POST"])
@login_required
def bloquear_usuario(uid):
    if uid==session['user_id']: return redirect(url_for('index'))
    db=get_db(); db.execute("INSERT OR IGNORE INTO usuario_bloqueo(bloqueador,bloqueado,creado) VALUES(?,?,?)",(session['user_id'],uid,datetime.now().isoformat(timespec='seconds'))); db.commit()
    flash("Usuario bloqueado. Esta acción queda registrada en tu cuenta.","success"); return redirect(request.referrer or url_for('index'))

@app.route("/admin/estado/<int:id_reporte>", methods=["POST"])
@admin_required
def cambiar_estado(id_reporte):
    nuevo = request.form.get("estado")
    if nuevo not in ("activo", "observado", "cerrado"):
        flash("Estado no válido.", "danger")
        return redirect(url_for("admin"))

    db = get_db()
    db.execute("UPDATE reporte SET estado = ? WHERE id_reporte = ?", (nuevo, id_reporte))
    db.commit()
    flash(f"Estado cambiado a '{nuevo}'.", "success")
    return redirect(url_for("admin"))


# ---------------------------------------------------------------------------
# Alertas del usuario
# ---------------------------------------------------------------------------
@app.route("/alertas")
@login_required
def alertas():
    db = get_db()
    lista = db.execute(
        """SELECT a.*, r.nombre_mascota, r.especie
           FROM alerta a
           LEFT JOIN reporte r ON r.id_reporte = a.id_reporte
           WHERE a.id_usuario = ?
           ORDER BY a.fecha DESC LIMIT 30""",
        (session["user_id"],)
    ).fetchall()
    # Marcar como leídas
    db.execute("UPDATE alerta SET leida = 1 WHERE id_usuario = ?", (session["user_id"],))
    db.commit()
    return render_template("alertas.html", alertas=lista, user=current_user())


# ---------------------------------------------------------------------------
# Mapa, perfil, comunidades, feed social y chat actualizado sin recargar.
# ---------------------------------------------------------------------------
@app.route('/alertas/stream')
@login_required
def alertas_stream():
    """Stream open for newly-created alerts; initial badge is rendered server-side."""
    uid=session['user_id']
    after=get_db().execute('SELECT COALESCE(MAX(id_alerta),0) FROM alerta WHERE id_usuario=?',(uid,)).fetchone()[0]
    @stream_with_context
    def events():
        import time, json
        last=after
        while True:
            db=sqlite3.connect(DATABASE,timeout=5);db.row_factory=sqlite3.Row
            rows=db.execute('SELECT id_alerta,id_reporte,mensaje,fecha FROM alerta WHERE id_usuario=? AND id_alerta>? ORDER BY id_alerta',(uid,last)).fetchall();db.close()
            for row in rows:
                payload=dict(row);last=payload['id_alerta']
                yield 'id: %s\ndata: %s\n\n' % (last,json.dumps(payload,ensure_ascii=False))
            if not rows: yield ': keep-alive\n\n'
            time.sleep(1.0)
    return app.response_class(events(),mimetype='text/event-stream',headers={'Cache-Control':'no-cache','X-Accel-Buffering':'no'})

@app.route('/mapa')
def mapa():
    db=get_db()
    rows=db.execute("""SELECT r.id_reporte,r.tipo,r.especie,r.nombre_mascota,r.descripcion,r.fecha_publicacion,d.nombre distrito,
      (SELECT url FROM foto WHERE id_reporte=r.id_reporte ORDER BY orden LIMIT 1) foto
      FROM reporte r JOIN ubicacion ub ON ub.id_reporte=r.id_reporte JOIN distrito d ON d.id_distrito=ub.id_distrito
      WHERE r.estado='activo' ORDER BY r.fecha_publicacion DESC""").fetchall()
    # Centros aproximados por distrito para el mapa; no se exponen domicilios exactos.
    coords={'Ate':(-12.026,-76.920),'Barranco':(-12.148,-77.021),'Breña':(-12.057,-77.050),'Carabayllo':(-11.853,-77.037),'Chaclacayo':(-11.982,-76.767),'Chorrillos':(-12.171,-77.018),'Cieneguilla':(-12.083,-76.765),'Comas':(-11.939,-77.058),'El Agustino':(-12.043,-76.999),'Independencia':(-11.997,-77.050),'Jesús María':(-12.071,-77.048),'La Molina':(-12.083,-76.938),'La Victoria':(-12.065,-77.030),'Lima':(-12.046,-77.043),'Lince':(-12.083,-77.036),'Los Olivos':(-11.984,-77.070),'Lurigancho':(-11.936,-76.990),'Lurín':(-12.270,-76.875),'Magdalena del Mar':(-12.091,-77.073),'Miraflores':(-12.119,-77.029),'Pachacámac':(-12.231,-76.865),'Pueblo Libre':(-12.076,-77.062),'Puente Piedra':(-11.865,-77.076),'Punta Hermosa':(-12.337,-76.822),'Rímac':(-12.028,-77.035),'San Borja':(-12.101,-76.999),'San Isidro':(-12.097,-77.035),'San Juan de Lurigancho':(-11.970,-76.998),'San Juan de Miraflores':(-12.163,-76.963),'San Luis':(-12.075,-76.997),'San Martín de Porres':(-12.018,-77.080),'San Miguel':(-12.077,-77.090),'Santa Anita':(-12.043,-76.972),'Santiago de Surco':(-12.135,-76.990),'Surquillo':(-12.115,-77.012),'Villa El Salvador':(-12.210,-76.940),'Villa María del Triunfo':(-12.160,-76.920),'Callao':(-12.056,-77.118)}
    data=[]
    for r in rows:
        latlon=coords.get(r['distrito'],(-12.046,-77.043))
        data.append(dict(id=r['id_reporte'],tipo=r['tipo'],especie=r['especie'],nombre=r['nombre_mascota'] or r['especie'],distrito=r['distrito'],lat=latlon[0],lon=latlon[1],foto=r['foto']))
    return render_template('mapa.html',reportes=data,user=current_user())

@app.route('/perfil',methods=['GET','POST'])
@login_required
def perfil():
    db=get_db(); uid=session['user_id']
    if request.method=='POST':
        action=request.form.get('action','profile')
        if action=='settings':
            mostrar=1 if request.form.get('mostrar_telefono')=='on' else 0
            notificaciones=1 if request.form.get('notificaciones')=='on' else 0
            alertas_zona=1 if request.form.get('alertas_zona')=='on' else 0
            db.execute('UPDATE perfil SET mostrar_telefono=?,notificaciones=?,alertas_zona=? WHERE id_usuario=?',(mostrar,notificaciones,alertas_zona,uid))
            db.commit(); flash('Configuración guardada.','success'); return redirect(url_for('perfil'))
        bio=request.form.get('bio','').strip()[:500]
        distrito=request.form.get('distrito','').strip()[:80]
        foto_file=request.files.get('foto_perfil')
        foto_path=None
        if foto_file and foto_file.filename:
            ext=os.path.splitext(foto_file.filename)[1].lower()
            if ext not in ALLOWED_EXTENSIONS:
                flash('La foto de perfil debe ser PNG, JPG, JPEG, GIF o WEBP.','warning'); return redirect(url_for('perfil'))
            os.makedirs(app.config['UPLOAD_FOLDER'],exist_ok=True)
            foto_path='perfil_'+uuid.uuid4().hex+ext
            foto_file.save(os.path.join(app.config['UPLOAD_FOLDER'],foto_path))
        if foto_path:
            db.execute('UPDATE perfil SET bio=?,distrito=?,foto=? WHERE id_usuario=?',(bio,distrito,foto_path,uid))
        else:
            db.execute('UPDATE perfil SET bio=?,distrito=? WHERE id_usuario=?',(bio,distrito,uid))
        db.commit(); flash('Perfil actualizado.','success'); return redirect(url_for('perfil'))
    user=db.execute('SELECT u.*,p.bio,p.distrito,p.foto,p.mostrar_telefono,p.notificaciones,p.alertas_zona FROM usuario u LEFT JOIN perfil p ON p.id_usuario=u.id_usuario WHERE u.id_usuario=?',(uid,)).fetchone()
    posts=db.execute("""SELECT r.*,d.nombre distrito,(SELECT url FROM foto WHERE id_reporte=r.id_reporte ORDER BY orden LIMIT 1) foto FROM reporte r JOIN ubicacion ub ON ub.id_reporte=r.id_reporte JOIN distrito d ON d.id_distrito=ub.id_distrito WHERE r.id_usuario=? ORDER BY r.fecha_publicacion DESC""",(uid,)).fetchall()
    report_count=db.execute('SELECT COUNT(*) FROM reporte WHERE id_usuario=?',(uid,)).fetchone()[0]
    community_points=db.execute('SELECT COALESCE(SUM(puntos),0) FROM comunidad_puntos_evento WHERE id_usuario=?',(uid,)).fetchone()[0]
    game_stats=db.execute('SELECT puntos,monedas,fusiones,max_nivel FROM pet_game_stats WHERE id_usuario=?',(uid,)).fetchone()
    community_place=db.execute('SELECT COUNT(*)+1 FROM (SELECT id_usuario,SUM(puntos) puntos FROM comunidad_puntos_evento GROUP BY id_usuario HAVING SUM(puntos) > ?) ',(community_points,)).fetchone()[0]
    return render_template('perfil.html',profile=user,posts=posts,report_count=report_count,community_points=community_points,game_stats=game_stats,community_place=community_place,user=current_user())

@app.route('/comunidades')
@login_required
def comunidades():
    db=get_db(); groups=db.execute("""SELECT c.*, (SELECT COUNT(*) FROM comunidad_miembro cm WHERE cm.id_comunidad=c.id_comunidad) miembros,
      (SELECT COUNT(*) FROM comunidad_miembro cm WHERE cm.id_comunidad=c.id_comunidad AND cm.id_usuario=?) unido FROM comunidad c ORDER BY c.nombre""",(session['user_id'],)).fetchall()
    return render_template('comunidades.html',groups=groups,user=current_user())

@app.route('/comunidad/<int:gid>',methods=['GET','POST'])
@login_required
def comunidad_detalle(gid):
    db=get_db(); group=db.execute('SELECT * FROM comunidad WHERE id_comunidad=?',(gid,)).fetchone()
    if not group: return redirect(url_for('comunidades'))
    if request.method=='POST':
        action=request.form.get('action')
        if action=='join':
            cur=db.execute('INSERT OR IGNORE INTO comunidad_miembro VALUES(?,?,?)',(gid,session['user_id'],datetime.now().isoformat(timespec='seconds')))
            if cur.rowcount: award_community_points(db,session['user_id'],'comunidad_join',gid,5)
        elif action=='leave': db.execute('DELETE FROM comunidad_miembro WHERE id_comunidad=? AND id_usuario=?',(gid,session['user_id']))
        elif action=='post':
            text=request.form.get('texto','').strip()[:2000]
            member=db.execute('SELECT 1 FROM comunidad_miembro WHERE id_comunidad=? AND id_usuario=?',(gid,session['user_id'])).fetchone()
            if text and member:
                cur=db.execute('INSERT INTO comunidad_post(id_comunidad,id_usuario,texto,fecha) VALUES(?,?,?,?)',(gid,session['user_id'],text,datetime.now().isoformat(timespec='seconds')))
                award_community_points(db,session['user_id'],'comunidad_post',cur.lastrowid,5)
            else: flash('Únete al grupo para publicar.','warning')
        db.commit(); return redirect(url_for('comunidad_detalle',gid=gid))
    joined=db.execute('SELECT 1 FROM comunidad_miembro WHERE id_comunidad=? AND id_usuario=?',(gid,session['user_id'])).fetchone()
    posts=db.execute('SELECT cp.*,u.nombre autor FROM comunidad_post cp JOIN usuario u ON u.id_usuario=cp.id_usuario WHERE cp.id_comunidad=? ORDER BY cp.id_post DESC',(gid,)).fetchall()
    return render_template('comunidad_detalle.html',group=group,joined=bool(joined),posts=posts,user=current_user())


# Fusiona Mascotas - tablero de juego arcade, progreso e historial
@app.route('/mascotas/jugar')
@login_required
def fusiona_full():
    return render_template('fusiona_full.html', user=current_user())

@app.route('/api/fusiona/guardar', methods=['POST'])
@login_required
def fusiona_save():
    data=request.get_json(silent=True) or {}
    try: score=max(0,min(10000000,int(data.get('score',0))))
    except (TypeError,ValueError): score=0
    try: max_level=max(1,min(200,int(data.get('max_level',1))))
    except (TypeError,ValueError): max_level=1
    try: reached=max(1,min(200,int(data.get('reached',1))))
    except (TypeError,ValueError): reached=1
    db=get_db(); uid=session['user_id']
    db.execute('CREATE TABLE IF NOT EXISTS fusiona_history(id INTEGER PRIMARY KEY AUTOINCREMENT,id_usuario INTEGER NOT NULL,score INTEGER NOT NULL,reached INTEGER NOT NULL,fecha TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS fusiona_progress(id_usuario INTEGER PRIMARY KEY,best_score INTEGER NOT NULL DEFAULT 0,max_level INTEGER NOT NULL DEFAULT 1,points INTEGER NOT NULL DEFAULT 0,FOREIGN KEY(id_usuario) REFERENCES usuario(id_usuario))')
    db.execute('INSERT INTO fusiona_progress(id_usuario) VALUES(?) ON CONFLICT(id_usuario) DO NOTHING',(uid,))
    db.execute('INSERT INTO fusiona_history(id_usuario,score,reached,fecha) VALUES(?,?,?,?)',(uid,score,reached,datetime.now().isoformat(timespec='seconds')))
    db.execute('UPDATE fusiona_progress SET best_score=MAX(best_score,?),max_level=MAX(max_level,?),points=MAX(points,?) WHERE id_usuario=?',(score,reached,score,uid))
    db.commit(); row=db.execute('SELECT best_score,max_level,points FROM fusiona_progress WHERE id_usuario=?',(uid,)).fetchone()
    milestones=[m for m in [10,25,50,100,150,200] if max_level>=m]
    return {'ok':True,'best_score':row['best_score'],'max_level':row['max_level'],'points':row['points'],'emblems':milestones}

@app.route('/api/fusiona/record')
@login_required
def fusiona_record():
    db=get_db(); uid=session['user_id']
    db.execute('CREATE TABLE IF NOT EXISTS fusiona_progress(id_usuario INTEGER PRIMARY KEY,best_score INTEGER NOT NULL DEFAULT 0,max_level INTEGER NOT NULL DEFAULT 1,points INTEGER NOT NULL DEFAULT 0,FOREIGN KEY(id_usuario) REFERENCES usuario(id_usuario))')
    row=db.execute('SELECT best_score,max_level,points FROM fusiona_progress WHERE id_usuario=?',(uid,)).fetchone()
    return dict(row) if row else {'best_score':0,'max_level':1,'points':0}

# ---------------------------------------------------------------------------
# Mini juego Fusiona Mascotas + clasificaciones independientes
# ---------------------------------------------------------------------------
PET_LEVEL_NAMES = {1:'Bebé',2:'Cachorro',3:'Perrito',4:'Perrito juguetón',5:'Perrito aventurero',6:'Compañero',7:'Mascota especial'}
PET_LEVEL_NAMES.update({nivel: f'Mascota nivel {nivel}' for nivel in range(8, 51)})
PET_LEVEL_EMOJIS = {nivel: ['🐶','🐱','🐰','🐹','🦊','🐻','🐼','🐨','🐸','🐵'][((nivel-1)//2)%10] for nivel in range(1,51)}


@app.route('/mascotas', methods=['GET','POST'])
@login_required
def mascotas_juego():
    db=get_db(); uid=session['user_id']
    db.execute('INSERT OR IGNORE INTO pet_game_stats(id_usuario) VALUES(?)',(uid,))
    db.execute('INSERT OR IGNORE INTO pet_game_inventory(id_usuario,nivel,cantidad) VALUES(?,1,6)',(uid,))
    if request.method=='POST':
        action=request.form.get('action','merge')
        message=''; success=False
        if action=='claim':
            today=datetime.now().date().isoformat()
            last=db.execute('SELECT fecha FROM pet_game_claim WHERE id_usuario=?',(uid,)).fetchone()
            if last and last['fecha'][:10]==today:
                message='Ya reclamaste tus mascotas gratuitas de hoy.'
            else:
                db.execute('INSERT INTO pet_game_inventory(id_usuario,nivel,cantidad) VALUES(?,1,4) ON CONFLICT(id_usuario,nivel) DO UPDATE SET cantidad=cantidad+4',(uid,))
                db.execute('INSERT INTO pet_game_claim(id_usuario,fecha) VALUES(?,?) ON CONFLICT(id_usuario) DO UPDATE SET fecha=excluded.fecha',(uid,datetime.now().isoformat(timespec='seconds')))
                message='¡Recibiste 4 mascotas nivel 1!'; success=True
        elif action=='spawn':
            db.execute('INSERT INTO pet_game_inventory(id_usuario,nivel,cantidad) VALUES(?,1,1) ON CONFLICT(id_usuario,nivel) DO UPDATE SET cantidad=cantidad+1',(uid,))
            message='¡Nueva mascota lista para caer!'; success=True
        else:
            try: level=int(request.form.get('nivel','0'))
            except (TypeError,ValueError): level=0
            if level<1 or level>=50:
                message='Este nivel no se puede fusionar.'
            else:
                row=db.execute('SELECT cantidad FROM pet_game_inventory WHERE id_usuario=? AND nivel=?',(uid,level)).fetchone()
                if not row or row['cantidad']<2:
                    message='Necesitas dos mascotas del mismo nivel.'
                else:
                    db.execute('UPDATE pet_game_inventory SET cantidad=cantidad-2 WHERE id_usuario=? AND nivel=?',(uid,level))
                    db.execute('INSERT INTO pet_game_inventory(id_usuario,nivel,cantidad) VALUES(?,?,1) ON CONFLICT(id_usuario,nivel) DO UPDATE SET cantidad=cantidad+1',(uid,level+1))
                    points=level*10; coins=level*5
                    db.execute('UPDATE pet_game_stats SET puntos=puntos+?,monedas=monedas+?,fusiones=fusiones+1,max_nivel=MAX(max_nivel,?) WHERE id_usuario=?',(points,coins,level+1,uid))
                    db.execute('INSERT INTO pet_game_evento(id_usuario,tipo,referencia,puntos,fecha) VALUES(?,?,?,?,?)',(uid,'fusion',uuid.uuid4().hex,points,datetime.now().isoformat(timespec='seconds')))
                    message=f'¡Fusionaste dos mascotas! Nivel {level+1}. +{points} puntos y +{coins} monedas.'; success=True
        db.commit()
        if request.headers.get('X-Requested-With') == 'fetch':
            fresh_inventory=db.execute('SELECT nivel,cantidad FROM pet_game_inventory WHERE id_usuario=? AND cantidad>0 ORDER BY nivel',(uid,)).fetchall()
            fresh_stats=db.execute('SELECT puntos,monedas,fusiones,max_nivel FROM pet_game_stats WHERE id_usuario=?',(uid,)).fetchone()
            claim_row=db.execute('SELECT fecha FROM pet_game_claim WHERE id_usuario=?',(uid,)).fetchone()
            claimed=bool(claim_row and claim_row['fecha'][:10]==datetime.now().date().isoformat())
            return {'ok':success,'message':message,'inventory':[dict(x) for x in fresh_inventory], 'stats':dict(fresh_stats), 'claimed_today':claimed}
        flash(message, 'success' if success else 'info')
        return redirect(url_for('mascotas_juego'))
    inventory=db.execute('SELECT nivel,cantidad FROM pet_game_inventory WHERE id_usuario=? AND cantidad>0 ORDER BY nivel',(uid,)).fetchall()
    claim_row=db.execute('SELECT fecha FROM pet_game_claim WHERE id_usuario=?',(uid,)).fetchone()
    claimed_today=bool(claim_row and claim_row['fecha'][:10]==datetime.now().date().isoformat())
    stats=db.execute('SELECT * FROM pet_game_stats WHERE id_usuario=?',(uid,)).fetchone()
    top=db.execute('SELECT s.puntos,s.monedas,s.fusiones,s.max_nivel,u.nombre FROM pet_game_stats s JOIN usuario u ON u.id_usuario=s.id_usuario ORDER BY s.puntos DESC,s.fusiones DESC LIMIT 10').fetchall()
    place=db.execute('SELECT COUNT(*)+1 FROM pet_game_stats s WHERE s.puntos>(SELECT puntos FROM pet_game_stats WHERE id_usuario=?)',(uid,)).fetchone()[0]
    return render_template('mascotas_juego.html',inventory=[dict(x) for x in inventory],stats=dict(stats) if stats else {'puntos':0,'monedas':0,'fusiones':0,'max_nivel':1},top=top,place=place,claimed_today=claimed_today,pet_names=PET_LEVEL_NAMES,pet_emojis=PET_LEVEL_EMOJIS,user=current_user())

# Juego de mascota virtual, logros y tienda PetHub
VIRTUAL_PETS=[('perro','🐶','Perro'),('gato','🐱','Gato'),('conejo','🐰','Conejo'),('hamster','🐹','Hámster'),('tortuga','🐢','Tortuga'),('loro','🦜','Loro'),('zorro','🦊','Zorro'),('panda','🐼','Panda'),('capibara','🦫','Capibara'),('dragon','🐲','Dragón fantástico')]
SHOP_PRODUCTS=[
 {'id':'collar','name':'Collar ajustable','price':18,'emoji':'🦮','desc':'Collar cómodo con ajuste seguro para paseos.'},
 {'id':'correa','name':'Correa resistente','price':22,'emoji':'🪢','desc':'Correa práctica para paseos diarios.'},
 {'id':'plato','name':'Plato de comida','price':12,'emoji':'🥣','desc':'Plato fácil de lavar para comida y agua.'},
 {'id':'cama','name':'Cama acolchada','price':45,'emoji':'🛏️','desc':'Espacio suave para descansar.'},
 {'id':'juguete','name':'Juguete mordedor','price':10,'emoji':'🦴','desc':'Juguete para entretenimiento y enriquecimiento.'},
 {'id':'cepillo','name':'Cepillo de pelaje','price':16,'emoji':'🪮','desc':'Ayuda a retirar pelo suelto y mantener el pelaje.'},
 {'id':'transportador','name':'Transportadora','price':65,'emoji':'🧳','desc':'Transportadora para viajes y visitas veterinarias.'},
 {'id':'arena','name':'Arena para gatos','price':25,'emoji':'🐈','desc':'Arena absorbente para el cuidado del arenero.'},
 {'id':'gps','name':'GPS para mascotas','price':120,'emoji':'📍','desc':'Dispositivo GPS; requiere plan/conectividad compatible.'},
 {'id':'botiquin','name':'Botiquín básico','price':28,'emoji':'🩹','desc':'Kit de accesorios básicos; no sustituye atención veterinaria.'}]

@app.route('/mascota-virtual',methods=['GET','POST'])
@login_required
def mascota_virtual():
 db=get_db(); uid=session['user_id']; db.execute("INSERT OR IGNORE INTO virtual_pet(id_usuario) VALUES(?)",(uid,))
 pet=db.execute('SELECT * FROM virtual_pet WHERE id_usuario=?',(uid,)).fetchone()
 if request.method=='POST':
  action=request.form.get('action')
  if action=='adopt':
   species=request.form.get('especie','perro'); found=next((x for x in VIRTUAL_PETS if x[0]==species),VIRTUAL_PETS[0]); name=request.form.get('nombre','Mi mascota').strip()[:30] or 'Mi mascota'
   db.execute('UPDATE virtual_pet SET nombre=?,especie=?,emoji=?,energia=80, hambre=20,higiene=80,felicidad=80,fecha_cuidado=? WHERE id_usuario=?',(name,found[0],found[1],datetime.now().date().isoformat(),uid)); db.commit(); flash('¡Adoptaste tu mascota virtual!','success')
  else:
   today=datetime.now().date().isoformat()
   cooldown={'feed':'last_feed','play':'last_play','clean':'last_clean','rest':'last_rest'}.get(action)
   if not cooldown: flash('Acción no reconocida.','warning')
   elif pet[cooldown] and pet[cooldown][:10]==today: flash('Ya realizaste esta acción hoy. Prueba otra forma de cuidar a tu mascota.','info')
   else:
    if action=='feed': field='hambre'; val=max(0,pet[field]-40)
    elif action=='clean': field='higiene'; val=min(100,pet[field]+35)
    elif action=='play': field='felicidad'; val=min(100,pet[field]+30); energy=max(0,pet['energia']-15); db.execute('UPDATE virtual_pet SET energia=? WHERE id_usuario=?',(energy,uid))
    elif action=='rest': field='energia'; val=min(100,pet[field]+35)
    db.execute(f'UPDATE virtual_pet SET {field}=?,{cooldown}=?,fecha_cuidado=? WHERE id_usuario=?',(val,today,today,uid)); db.commit(); flash('¡Cuidado registrado! Tu mascota virtual te agradece.','success')
    db.execute('INSERT OR IGNORE INTO pet_achievements(id_usuario,logro,fecha) VALUES(?,?,?)',(uid,'primer_cuidado',today))
   db.commit()
  return redirect(url_for('mascota_virtual'))
 pet=db.execute('SELECT * FROM virtual_pet WHERE id_usuario=?',(uid,)).fetchone(); achievements=db.execute('SELECT logro,fecha FROM pet_achievements WHERE id_usuario=?',(uid,)).fetchall()
 return render_template('mascota_virtual.html',pet=pet,pets=VIRTUAL_PETS,achievements=achievements,user=current_user())

@app.route('/tienda',methods=['GET','POST'])
@login_required
def tienda():
 cart=session.get('shop_cart',{})
 if request.method=='POST':
  action=request.form.get('action'); pid=request.form.get('product'); product=next((x for x in SHOP_PRODUCTS if x['id']==pid),None)
  if action=='add' and product: cart[pid]=int(cart.get(pid,0))+1
  elif action=='remove' and product: cart[pid]=max(0,int(cart.get(pid,0))-1);
  cart={k:v for k,v in cart.items() if v>0}; session['shop_cart']=cart
  if request.headers.get('X-Requested-With') == 'fetch':
   items=[dict(p,quantity=int(cart.get(p['id'],0))) for p in SHOP_PRODUCTS if cart.get(p['id'])]; total=sum(p['price']*p['quantity'] for p in items)
   return {'ok':True,'items':items,'total':total,'cart_count':sum(x['quantity'] for x in items)}
  return redirect(url_for('tienda'))
 cart_items=[dict(p,quantity=int(cart.get(p['id'],0))) for p in SHOP_PRODUCTS if cart.get(p['id'])]; total=sum(p['price']*p['quantity'] for p in cart_items)
 order_message=session.pop('shop_order_message',None) if request.args.get('order') else None
 return render_template('tienda.html',products=SHOP_PRODUCTS,cart=cart_items,total=total,order_message=order_message,yape_qr=url_for('static',filename='img/yape_vip_qr.jpeg'),user=current_user())

@app.route('/tienda/checkout',methods=['POST'])
@login_required
def shop_checkout():
 cart=session.get('shop_cart',{}); items=[p for p in SHOP_PRODUCTS if cart.get(p['id'])];
 if not items: flash('Tu carrito está vacío.','warning'); return redirect(url_for('tienda'))
 total=sum(p['price']*int(cart[p['id']]) for p in items); summary='; '.join(f'{p["name"]} x{int(cart[p["id"]])} (S/ {p["price"]*int(cart[p["id"]]):.2f})' for p in items)
 db=get_db(); cur=db.execute('INSERT INTO shop_orders(id_usuario,productos,total,fecha) VALUES(?,?,?,?)',(session['user_id'],summary,total,datetime.now().isoformat(timespec='seconds'))); db.commit(); order_id=cur.lastrowid
 session['shop_order_message']=f'Hola PetHub, quiero coordinar mi pedido #{order_id}: {summary}. Total S/ {total:.2f}. Enviaré mi comprobante de Yape y quedo pendiente de entrega.'
 return redirect(url_for('tienda',order=order_id))

@app.route('/logros')
@login_required
def logros():
 db=get_db(); uid=session['user_id']; report_count=db.execute('SELECT COUNT(*) FROM reporte WHERE id_usuario=?',(uid,)).fetchone()[0]; joined=db.execute('SELECT COUNT(*) FROM comunidad_miembro WHERE id_usuario=?',(uid,)).fetchone()[0]; posts=db.execute('SELECT COUNT(*) FROM comunidad_post WHERE id_usuario=?',(uid,)).fetchone()[0]; stats=db.execute('SELECT fusiones,max_nivel FROM pet_game_stats WHERE id_usuario=?',(uid,)).fetchone()
 stats=stats or {'fusiones':0,'max_nivel':1}
 achieved=[('Primer reporte','Publicaste tu primer aviso',report_count>=1),('Protector de mascotas','Publicaste 5 avisos',report_count>=5),('Amigo de la comunidad','Te uniste a una comunidad',joined>=1),('Conversador','Publicaste en una comunidad',posts>=1),('Fusionador','Fusionaste 10 mascotas',stats['fusiones']>=10),('Evolución','Alcanzaste nivel 5 de fusión',stats['max_nivel']>=5)]
 for title,desc,ok in achieved:
  if ok: db.execute('INSERT OR IGNORE INTO pet_achievements(id_usuario,logro,fecha) VALUES(?,?,?)',(uid,title,datetime.now().isoformat()))
 db.commit(); saved=db.execute('SELECT logro,fecha FROM pet_achievements WHERE id_usuario=?',(uid,)).fetchall(); return render_template('logros.html',achieved=achieved,saved=saved,user=current_user())

@app.route('/ranking')
def ranking_comunidad():
    db=get_db()
    ranking=db.execute('SELECT u.id_usuario,u.nombre,COALESCE(SUM(e.puntos),0) puntos,COUNT(e.id_evento) aportes FROM usuario u LEFT JOIN comunidad_puntos_evento e ON e.id_usuario=u.id_usuario GROUP BY u.id_usuario ORDER BY puntos DESC,aportes DESC,u.nombre LIMIT 100').fetchall()
    return render_template('ranking.html',ranking=ranking,user=current_user())

@app.route('/reporte/<int:rid>/reaccion',methods=['POST'])
@login_required
def reaccion(rid):
    db=get_db(); exists=db.execute('SELECT id_reaccion FROM reaccion WHERE id_reporte=? AND id_usuario=?',(rid,session['user_id'])).fetchone()
    if exists: db.execute('DELETE FROM reaccion WHERE id_reporte=? AND id_usuario=?',(rid,session['user_id']))
    else: db.execute("INSERT OR IGNORE INTO reaccion(id_reporte,id_usuario,tipo) VALUES(?,?,'like')",(rid,session['user_id']))
    db.commit();
    if request.headers.get('X-Requested-With') == 'fetch':
        total=db.execute('SELECT COUNT(*) FROM reaccion WHERE id_reporte=?',(rid,)).fetchone()[0]
        liked=bool(db.execute('SELECT 1 FROM reaccion WHERE id_reporte=? AND id_usuario=?',(rid,session['user_id'])).fetchone())
        return {'ok':True,'likes':total,'liked':liked}
    return redirect(request.referrer or url_for('index'))

@app.route('/reporte/<int:rid>/comentario',methods=['POST'])
@login_required
def comentar(rid):
    texto=request.form.get('texto','').strip()[:1000]
    if texto:
        db=get_db(); db.execute('INSERT INTO comentario(id_reporte,id_usuario,texto,fecha) VALUES(?,?,?,?)',(rid,session['user_id'],texto,datetime.now().isoformat(timespec='seconds'))); db.commit()
    return redirect(request.referrer or url_for('detalle',id_reporte=rid))

@app.route('/mensajes/<int:cid>/stream')
@login_required
def chat_stream(cid):
    uid = session['user_id']
    allowed = get_db().execute('SELECT 1 FROM conversacion WHERE id_conversacion=? AND (id_usuario1=? OR id_usuario2=?)', (cid, uid, uid)).fetchone()
    if not allowed:
        return {'error': 'forbidden'}, 403
    try:
        after = max(0, int(request.args.get('after', 0)))
    except (TypeError, ValueError):
        after = 0

    @stream_with_context
    def events():
        import time, json
        last = after
        while True:
            db = sqlite3.connect(DATABASE, timeout=5)
            db.row_factory = sqlite3.Row
            rows = db.execute('SELECT mp.id_mensaje,mp.id_usuario,mp.mensaje,mp.fecha,u.nombre FROM mensaje_privado mp JOIN usuario u ON u.id_usuario=mp.id_usuario WHERE mp.id_conversacion=? AND mp.id_mensaje>? ORDER BY mp.id_mensaje', (cid, last)).fetchall()
            db.close()
            for row in rows:
                payload = dict(row)
                last = payload['id_mensaje']
                yield 'id: %s\ndata: %s\n\n' % (last, json.dumps(payload, ensure_ascii=False))
            if not rows:
                yield ': keep-alive\n\n'
            time.sleep(0.45)
    return app.response_class(events(), mimetype='text/event-stream', headers={'Cache-Control':'no-cache','X-Accel-Buffering':'no'})


@app.route('/mensajes/<int:cid>/nuevos')
@login_required
def chat_nuevos(cid):
    db=get_db(); uid=session['user_id']; after=int(request.args.get('after',0))
    allowed=db.execute('SELECT 1 FROM conversacion WHERE id_conversacion=? AND (id_usuario1=? OR id_usuario2=?)',(cid,uid,uid)).fetchone()
    if not allowed: return {'error':'forbidden'},403
    rows=db.execute('SELECT mp.id_mensaje,mp.id_usuario,mp.mensaje,mp.fecha,u.nombre FROM mensaje_privado mp JOIN usuario u ON u.id_usuario=mp.id_usuario WHERE mp.id_conversacion=? AND mp.id_mensaje>? ORDER BY mp.id_mensaje',(cid,after)).fetchall()
    return {'messages':[dict(x) for x in rows]}

# ---------------------------------------------------------------------------
# Archivos subidos
# ---------------------------------------------------------------------------
@app.route("/uploads/<path:filename>")
def uploaded_file(filename):
    return send_from_directory(app.config["UPLOAD_FOLDER"], filename)


# ---------------------------------------------------------------------------
# Arranque
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    with app.app_context():
        init_db()
    print("=" * 50)
    print("  PetHub listo → puerto único 8000 (PC y celulares en la misma red)")
    print("  Admin: admin@pethub.pe / admin123")
    print("=" * 50)
    app.run(host="0.0.0.0", port=8000, debug=False, threaded=True)
