#!/usr/bin/env python3
"""
EventOS Backend — Flask + SQLite
Corre con: python3 server.py
Accede en: http://localhost:4000
"""

import sqlite3, json, hashlib, hmac, secrets, os, io, base64, re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from functools import wraps
from flask import Flask, request, jsonify, send_from_directory, send_file, g

import jwt as pyjwt
from cryptography.hazmat.primitives import hashes
from PIL import Image, ImageDraw

# ─── Config ────────────────────────────────────────────────────
BASE_DIR   = Path(__file__).resolve().parent          # backend_py/
PROJECT    = BASE_DIR.parent                           # eventos/
SECRET     = os.environ.get('JWT_SECRET', 'eventos_secret_2025_change_in_prod')
APP_URL    = os.environ.get('APP_URL', 'http://localhost:4000')
PORT       = int(os.environ.get('PORT', 4000))

# Frontend: env var > auto-detect > fallback
_FRONTEND_ENV = os.environ.get('FRONTEND_PATH')
if _FRONTEND_ENV:
    FRONTEND = Path(_FRONTEND_ENV)
else:
    # Try relative to project root first, then relative to server.py
    _candidates = [
        PROJECT / 'frontend' / 'public',
        BASE_DIR / 'frontend' / 'public',
        Path('/app/frontend/public'),
        Path('/app/eventos/frontend/public'),
    ]
    FRONTEND = next((p for p in _candidates if p.exists()), PROJECT / 'frontend' / 'public')

# Railway persistent volume mounts at /data — fallback to local for dev
_RAILWAY_DATA = Path('/data')
if _RAILWAY_DATA.exists() and os.access(str(_RAILWAY_DATA), os.W_OK):
    DATA_DIR = _RAILWAY_DATA
else:
    DATA_DIR = BASE_DIR / 'data'

DB_PATH = DATA_DIR / 'eventos.db'
DATA_DIR.mkdir(parents=True, exist_ok=True)

print(f"📁 BASE_DIR:  {BASE_DIR}")
print(f"📁 FRONTEND:  {FRONTEND} {'✅' if FRONTEND.exists() else '❌ NOT FOUND'}")
print(f"📁 DATA_DIR:  {DATA_DIR}")

import logging, traceback
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(name)s: %(message)s'
)
logger = logging.getLogger('eventos')

app = Flask(__name__, static_folder=str(FRONTEND), static_url_path='')
app.config['JSON_ENSURE_ASCII'] = False
app.config['MAX_CONTENT_LENGTH'] = 100 * 1024 * 1024  # 100 MB

@app.errorhandler(Exception)
def handle_exception(e):
    """Return JSON for all unhandled exceptions."""
    tb = traceback.format_exc()
    logger.error(f"Unhandled exception: {e}\n{tb}")
    if hasattr(e, 'code') and isinstance(e.code, int):
        # HTTP exceptions (404, 405, etc.)
        return jsonify({'error': {'code': str(e.code), 'message': str(e)}}), e.code
    return jsonify({'error': {'code': 'SERVER_ERROR', 'message': str(e), 'detail': tb.split('\n')[-2]}}), 500

@app.errorhandler(500)
def handle_500(e):
    tb = traceback.format_exc()
    logger.error(f"500 error: {e}\n{tb}")
    return jsonify({'error': {'code': 'SERVER_ERROR', 'message': str(e)}}), 500

# ─── CORS & OPTIONS ────────────────────────────────────────────
@app.after_request
def add_cors(response):
    response.headers['Access-Control-Allow-Origin'] = '*'
    response.headers['Access-Control-Allow-Headers'] = 'Content-Type, Authorization'
    response.headers['Access-Control-Allow-Methods'] = 'GET, POST, PUT, PATCH, DELETE, OPTIONS'
    return response

@app.before_request
def handle_options():
    if request.method == 'OPTIONS':
        from flask import Response
        r = Response()
        r.headers['Access-Control-Allow-Origin'] = '*'
        r.headers['Access-Control-Allow-Headers'] = 'Content-Type, Authorization'
        r.headers['Access-Control-Allow-Methods'] = 'GET, POST, PUT, PATCH, DELETE, OPTIONS'
        return r, 200

# ─── Database ──────────────────────────────────────────────────
def get_db():
    if 'db' not in g:
        conn = sqlite3.connect(str(DB_PATH))
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA foreign_keys=ON')
        g.db = conn
    return g.db

@app.teardown_appcontext
def close_db(e=None):
    db = g.pop('db', None)
    if db: db.close()

def db():
    return get_db()

def qone(sql, *args):
    return db().execute(sql, args).fetchone()

def qall(sql, *args):
    return db().execute(sql, args).fetchall()

def run(sql, *args):
    c = db().execute(sql, args)
    db().commit()
    return c

def row_to_dict(row):
    if row is None: return None
    return dict(row)

def rows_to_list(rows):
    return [dict(r) for r in rows]

# ─── DB Init ───────────────────────────────────────────────────
def init_db():
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute('PRAGMA foreign_keys=ON')
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS tenants (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, slug TEXT UNIQUE NOT NULL,
        plan TEXT DEFAULT 'starter', settings TEXT DEFAULT '{}',
        is_active INTEGER DEFAULT 1, created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id),
        email TEXT NOT NULL, password_hash TEXT NOT NULL, name TEXT NOT NULL,
        role TEXT DEFAULT 'organizer', is_active INTEGER DEFAULT 1,
        created_at TEXT DEFAULT (datetime('now')), UNIQUE(email, tenant_id)
    );
    CREATE TABLE IF NOT EXISTS events (
        id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id),
        name TEXT NOT NULL, slug TEXT UNIQUE NOT NULL, description TEXT,
        country TEXT DEFAULT 'MX', city TEXT, venue_name TEXT, venue_address TEXT,
        starts_at TEXT NOT NULL, ends_at TEXT NOT NULL, capacity INTEGER,
        timezone TEXT DEFAULT 'America/Mexico_City',
        status TEXT DEFAULT 'draft', settings TEXT DEFAULT '{}',
        created_by TEXT, created_at TEXT DEFAULT (datetime('now')),
        updated_at TEXT DEFAULT (datetime('now')), deleted_at TEXT
    );
    CREATE TABLE IF NOT EXISTS zones (
        id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events(id),
        name TEXT NOT NULL, type TEXT DEFAULT 'general', capacity INTEGER,
        color_hex TEXT DEFAULT '#6366f1', position INTEGER DEFAULT 0,
        created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS guests (
        id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events(id),
        zone_id TEXT REFERENCES zones(id), first_name TEXT NOT NULL,
        last_name TEXT, email TEXT, phone TEXT, group_name TEXT,
        guest_type TEXT DEFAULT 'general', rsvp_status TEXT DEFAULT 'pending',
        rsvp_at TEXT, dietary_notes TEXT, metadata TEXT DEFAULT '{}',
        import_batch_id TEXT, created_at TEXT DEFAULT (datetime('now')),
        updated_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS allergies (
        id TEXT PRIMARY KEY, guest_id TEXT NOT NULL REFERENCES guests(id) ON DELETE CASCADE,
        allergen_type TEXT NOT NULL, severity TEXT DEFAULT 'intolerance',
        notes TEXT, created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS qr_codes (
        id TEXT PRIMARY KEY, guest_id TEXT NOT NULL REFERENCES guests(id) ON DELETE CASCADE,
        event_id TEXT NOT NULL REFERENCES events(id), token TEXT UNIQUE NOT NULL,
        image_data TEXT, is_used INTEGER DEFAULT 0, used_at TEXT,
        expires_at TEXT, version INTEGER DEFAULT 1,
        created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS checkins (
        id TEXT PRIMARY KEY, guest_id TEXT NOT NULL REFERENCES guests(id),
        event_id TEXT NOT NULL REFERENCES events(id),
        qr_code_id TEXT REFERENCES qr_codes(id),
        checked_in_at TEXT DEFAULT (datetime('now')),
        checked_in_by TEXT, device_id TEXT, method TEXT DEFAULT 'qr'
    );
    CREATE TABLE IF NOT EXISTS raffles (
        id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events(id),
        name TEXT NOT NULL, prize_description TEXT, prize_image_url TEXT,
        require_checkin INTEGER DEFAULT 1, filter_zone_id TEXT,
        filter_guest_type TEXT, exclude_prev_winners INTEGER DEFAULT 1,
        max_winners INTEGER DEFAULT 1, status TEXT DEFAULT 'pending',
        drawn_at TEXT, display_order INTEGER DEFAULT 0,
        created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS raffle_winners (
        id TEXT PRIMARY KEY, raffle_id TEXT NOT NULL REFERENCES raffles(id),
        guest_id TEXT NOT NULL REFERENCES guests(id),
        position INTEGER DEFAULT 1, pool_size INTEGER,
        notified_at TEXT, created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS vendors (
        id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id),
        name TEXT NOT NULL, service_type TEXT NOT NULL, contact_name TEXT,
        contact_email TEXT, contact_phone TEXT, notes TEXT,
        is_active INTEGER DEFAULT 1, created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS event_vendors (
        id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events(id),
        vendor_id TEXT NOT NULL REFERENCES vendors(id), role TEXT,
        permissions TEXT DEFAULT '["schedule:read"]', notes TEXT,
        access_code TEXT UNIQUE, confirmed_at TEXT,
        created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS schedules (
        id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events(id),
        title TEXT NOT NULL, description TEXT,
        type TEXT DEFAULT 'act', starts_at TEXT NOT NULL, ends_at TEXT,
        is_public INTEGER DEFAULT 1, notify_before_min INTEGER DEFAULT 15,
        notification_sent INTEGER DEFAULT 0, notified_at TEXT,
        created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS streaming_configs (
        id TEXT PRIMARY KEY, event_id TEXT UNIQUE NOT NULL REFERENCES events(id),
        provider TEXT DEFAULT 'youtube', stream_id TEXT, embed_url TEXT,
        is_live INTEGER DEFAULT 0, recording_url TEXT, access_until TEXT,
        created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS audit_logs (
        id TEXT PRIMARY KEY, tenant_id TEXT, actor_id TEXT, action TEXT NOT NULL,
        resource_type TEXT, resource_id TEXT, metadata TEXT DEFAULT '{}',
        ip_address TEXT, created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS import_batches (
        id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events(id),
        filename TEXT, total_rows INTEGER DEFAULT 0, inserted INTEGER DEFAULT 0,
        errors INTEGER DEFAULT 0, duplicates INTEGER DEFAULT 0,
        status TEXT DEFAULT 'pending', created_by TEXT, completed_at TEXT,
        error_details TEXT, created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE UNIQUE INDEX IF NOT EXISTS idx_qr_token ON qr_codes(token);
    CREATE INDEX IF NOT EXISTS idx_guests_event ON guests(event_id);
    CREATE INDEX IF NOT EXISTS idx_checkins_event ON checkins(event_id, checked_in_at);
    CREATE INDEX IF NOT EXISTS idx_events_tenant ON events(tenant_id, status);
    CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);
    CREATE INDEX IF NOT EXISTS idx_raffles_event ON raffles(event_id);
    """)
    conn.commit()

    # Seed demo if empty
    if not conn.execute("SELECT id FROM tenants LIMIT 1").fetchone():
        tid = new_id()
        uid = new_id()
        pw  = hash_password('demo1234')
        conn.execute("INSERT INTO tenants (id,name,slug,plan) VALUES (?,?,?,?)", (tid,'Demo Org','demo','pro'))
        conn.execute("INSERT INTO users (id,tenant_id,email,password_hash,name,role) VALUES (?,?,?,?,?,?)", (uid,tid,'admin@demo.com',pw,'Admin Demo','admin'))
        conn.commit()
        print('✅ Seed demo: admin@demo.com / demo1234')

    conn.close()
    print('✅ Base de datos lista')

# ─── Utils ─────────────────────────────────────────────────────
def new_id():
    import uuid
    return str(uuid.uuid4())

def now_iso():
    return datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%S')

def slugify(text):
    s = re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')
    return f"{s}-{secrets.token_hex(3)}"

def hash_password(pw):
    salt = secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac('sha256', pw.encode(), salt.encode(), 310000)
    return f"{salt}:{h.hex()}"

def verify_password(pw, stored):
    try:
        salt, h = stored.split(':')
        h2 = hashlib.pbkdf2_hmac('sha256', pw.encode(), salt.encode(), 310000)
        return hmac.compare_digest(h.encode(), h2.hex().encode())
    except:
        return False

def sign_token(payload):
    payload['exp'] = datetime.now(timezone.utc) + timedelta(hours=8)
    payload['iat'] = datetime.now(timezone.utc)
    return pyjwt.encode(payload, SECRET, algorithm='HS256')

def verify_token(token):
    return pyjwt.decode(token, SECRET, algorithms=['HS256'])

def ok(data=None, code=200):
    if data is None: data = {'ok': True}
    return jsonify(data), code

def err(code_str, msg, status=400):
    return jsonify({'error': {'code': code_str, 'message': msg}}), status

# ─── QR Generation ─────────────────────────────────────────────
def generate_qr_image(url: str) -> str:
    """Generate a QR code as base64 PNG using only Pillow (no qrcode lib needed)."""
    # Minimal QR-like visual — in prod replace with actual qrcode library
    # We'll create a unique pattern based on the token hash
    token_hash = hashlib.sha256(url.encode()).digest()
    size = 21  # QR modules
    img_size = 300
    cell = img_size // size

    img = Image.new('RGB', (img_size, img_size), 'white')
    draw = ImageDraw.Draw(img)

    # Generate deterministic pattern from hash
    bits = []
    for byte in token_hash:
        for i in range(8):
            bits.append((byte >> i) & 1)
    bits = (bits * 10)[:size*size]

    # Draw finder patterns (corners) and data
    for row in range(size):
        for col in range(size):
            x0, y0 = col*cell, row*cell
            x1, y1 = x0+cell-1, y0+cell-1
            # Finder patterns (fixed QR corners)
            if (row < 7 and col < 7) or (row < 7 and col >= size-7) or (row >= size-7 and col < 7):
                is_dark = not (1 <= row <= 5 and 1 <= col <= 5 and not (2<=row<=4 and 2<=col<=4))
                if (row>=size-7): 
                    r2,c2 = row-(size-7), col
                    is_dark = not (1<=r2<=5 and 1<=c2<=5 and not(2<=r2<=4 and 2<=c2<=4))
                if (col>=size-7 and row<7):
                    r2,c2 = row, col-(size-7)
                    is_dark = not (1<=r2<=5 and 1<=c2<=5 and not(2<=r2<=4 and 2<=c2<=4))
                color = 'black' if bits[row*size+col] else 'white'
                # Override with finder pattern
                color = 'black'
                if 1<=row<=5 and 1<=col<=5 and not (2<=row<=4 and 2<=col<=4): color='white'
                if 2<=row<=4 and 2<=col<=4: color='black'
            else:
                color = 'black' if bits[row*size+col] else 'white'
            draw.rectangle([x0, y0, x1, y1], fill=color)

    # Border
    draw.rectangle([0,0,img_size-1,img_size-1], outline='black', width=2)

    buf = io.BytesIO()
    img.save(buf, format='PNG')
    b64 = base64.b64encode(buf.getvalue()).decode()
    return f"data:image/png;base64,{b64}"

def create_guest_qr(guest_id, event_id, event_ends_at):
    token = secrets.token_hex(32)
    url = f"{APP_URL}/acceso.html?t={token}"
    image_data = generate_qr_image(url)
    qr_id = new_id()
    run("INSERT OR REPLACE INTO qr_codes (id,guest_id,event_id,token,image_data,expires_at) VALUES (?,?,?,?,?,?)",
        qr_id, guest_id, event_id, token, image_data, event_ends_at)
    return {'id': qr_id, 'token': token, 'image_data': image_data}

# ─── Auth middleware ────────────────────────────────────────────
def require_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        auth = request.headers.get('Authorization', '')
        if not auth.startswith('Bearer '):
            return err('UNAUTHORIZED', 'Token requerido', 401)
        try:
            payload = verify_token(auth[7:])
            g.user = payload
        except pyjwt.ExpiredSignatureError:
            return err('TOKEN_EXPIRED', 'Token expirado', 401)
        except Exception:
            return err('INVALID_TOKEN', 'Token inválido', 401)
        return f(*args, **kwargs)
    return decorated

def get_event(event_id):
    """Get event belonging to current tenant."""
    return row_to_dict(qone(
        "SELECT * FROM events WHERE id=? AND tenant_id=? AND deleted_at IS NULL",
        event_id, g.user['tenant_id']
    ))


# ═══════════════════════════════════════════════════════════════
# PHOTO HELPERS
# ═══════════════════════════════════════════════════════════════
import base64 as _b64
from io import BytesIO as _BytesIO

def make_thumbnail(image_data_b64, max_size=400):
    try:
        if ',' in image_data_b64:
            _, data = image_data_b64.split(',', 1)
        else:
            data = image_data_b64
        img = Image.open(_BytesIO(_b64.b64decode(data)))
        if img.mode not in ('RGB','RGBA'): img = img.convert('RGB')
        if img.mode == 'RGBA':
            bg = Image.new('RGB', img.size, (255,255,255)); bg.paste(img, mask=img.split()[3]); img = bg
        img.thumbnail((max_size, max_size), Image.LANCZOS)
        buf = _BytesIO(); img.save(buf, format='JPEG', quality=75, optimize=True)
        return 'data:image/jpeg;base64,' + _b64.b64encode(buf.getvalue()).decode()
    except: return image_data_b64

def compress_image(image_data_b64, max_dim=1600, quality=82):
    try:
        if ',' in image_data_b64:
            _, data = image_data_b64.split(',', 1)
        else:
            data = image_data_b64
        img = Image.open(_BytesIO(_b64.b64decode(data)))
        if img.mode not in ('RGB','RGBA'): img = img.convert('RGB')
        if img.mode == 'RGBA':
            bg = Image.new('RGB', img.size, (255,255,255)); bg.paste(img, mask=img.split()[3]); img = bg
        w, h = img.size
        if max(w,h) > max_dim:
            ratio = max_dim / max(w,h); img = img.resize((int(w*ratio), int(h*ratio)), Image.LANCZOS)
        w, h = img.size
        buf = _BytesIO(); img.save(buf, format='JPEG', quality=quality, optimize=True)
        compressed = buf.getvalue()
        return 'data:image/jpeg;base64,' + _b64.b64encode(compressed).decode(), w, h, len(compressed)
    except: return image_data_b64, 0, 0, 0

def init_photos_db():
    conn = sqlite3.connect(str(DB_PATH))
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS event_photos (
        id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
        tenant_id TEXT NOT NULL, filename TEXT NOT NULL, caption TEXT,
        image_data TEXT NOT NULL, thumb_data TEXT, mime_type TEXT DEFAULT 'image/jpeg',
        file_size INTEGER DEFAULT 0, width INTEGER, height INTEGER,
        is_public INTEGER DEFAULT 1, sort_order INTEGER DEFAULT 0,
        uploaded_by TEXT, created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS photo_downloads (
        id TEXT PRIMARY KEY, photo_id TEXT NOT NULL REFERENCES event_photos(id) ON DELETE CASCADE,
        guest_id TEXT, qr_token TEXT, ip_address TEXT, created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS event_settings_ext (
        event_id TEXT PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE,
        cover_photo TEXT, gallery_title TEXT, gallery_desc TEXT,
        show_on_landing INTEGER DEFAULT 1, primary_color TEXT DEFAULT '#c9a84c',
        updated_at TEXT DEFAULT (datetime('now'))
    );
    CREATE INDEX IF NOT EXISTS idx_photos_event ON event_photos(event_id, sort_order);
    """)
    conn.commit(); conn.close()
    print('✅ Photos DB migration OK')

# ═══════════════════════════════════════════════════════════════
# BUDGET HELPERS
# ═══════════════════════════════════════════════════════════════
def init_budget_db():
    conn = sqlite3.connect(str(DB_PATH))
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS event_budgets (
        id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
        tenant_id TEXT NOT NULL, total_budget REAL NOT NULL DEFAULT 0,
        currency TEXT DEFAULT 'MXN', notes TEXT, created_by TEXT,
        created_at TEXT DEFAULT (datetime('now')), updated_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS budget_categories (
        id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
        name TEXT NOT NULL, allocated REAL NOT NULL DEFAULT 0,
        color_hex TEXT DEFAULT '#6366f1', sort_order INTEGER DEFAULT 0,
        created_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS expenses (
        id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
        tenant_id TEXT NOT NULL, category_id TEXT REFERENCES budget_categories(id),
        vendor_id TEXT REFERENCES vendors(id), event_vendor_id TEXT REFERENCES event_vendors(id),
        description TEXT NOT NULL, amount REAL NOT NULL DEFAULT 0,
        currency TEXT DEFAULT 'MXN', status TEXT DEFAULT 'pending'
            CHECK(status IN ('pending','approved','paid','cancelled')),
        payment_method TEXT, receipt_ref TEXT, notes TEXT,
        expense_date TEXT DEFAULT (datetime('now')),
        created_by TEXT, created_at TEXT DEFAULT (datetime('now')),
        updated_at TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS vendor_budgets (
        id TEXT PRIMARY KEY, event_vendor_id TEXT UNIQUE NOT NULL REFERENCES event_vendors(id) ON DELETE CASCADE,
        authorized REAL DEFAULT 0, currency TEXT DEFAULT 'MXN', notes TEXT,
        created_at TEXT DEFAULT (datetime('now')), updated_at TEXT DEFAULT (datetime('now'))
    );
    CREATE INDEX IF NOT EXISTS idx_expenses_event ON expenses(event_id, expense_date DESC);
    """)
    conn.commit(); conn.close()
    print('✅ Budget DB migration OK')

def get_budget_summary(event_id):
    budget = row_to_dict(qone("SELECT * FROM event_budgets WHERE event_id=?", event_id))
    total_budget = budget['total_budget'] if budget else 0
    total_spent = db().execute(
        "SELECT COALESCE(SUM(amount),0) as s FROM expenses WHERE event_id=? AND status != 'cancelled'",
        (event_id,)).fetchone()['s']
    total_paid = db().execute(
        "SELECT COALESCE(SUM(amount),0) as s FROM expenses WHERE event_id=? AND status='paid'",
        (event_id,)).fetchone()['s']
    total_pending = db().execute(
        "SELECT COALESCE(SUM(amount),0) as s FROM expenses WHERE event_id=? AND status='pending'",
        (event_id,)).fetchone()['s']
    categories = rows_to_list(db().execute("""
        SELECT bc.*, COALESCE(SUM(CASE WHEN e.status!='cancelled' THEN e.amount ELSE 0 END),0) as spent
        FROM budget_categories bc LEFT JOIN expenses e ON e.category_id=bc.id
        WHERE bc.event_id=? GROUP BY bc.id ORDER BY bc.sort_order
    """, (event_id,)).fetchall())
    return {
        'budget': budget, 'total_budget': total_budget, 'total_spent': total_spent,
        'total_paid': total_paid, 'total_pending': total_pending,
        'remaining': total_budget - total_spent,
        'pct_used': round(total_spent / total_budget * 100, 1) if total_budget > 0 else 0,
        'categories': categories, 'currency': budget['currency'] if budget else 'MXN',
    }

# ─── INITIALIZE DB AT MODULE LOAD ─────────────────────────────
# Runs when gunicorn imports server:app — NOT just when __main__
try:
    init_db()
except Exception as _e:
    print(f'DB init error: {_e}')

try:
    init_photos_db()
except Exception as _e:
    print(f'Photos migration: {_e}')

try:
    init_budget_db()
except Exception as _e:
    print(f'Budget migration: {_e}')


# ─── ROUTES ────────────────────────────────────────────────────

@app.route('/api/health')
def health():
    return ok({
        'ok': True, 'version': '1.0.0', 'ts': now_iso(),
        'paths': {
            'base_dir': str(BASE_DIR),
            'frontend': str(FRONTEND),
            'frontend_exists': FRONTEND.exists(),
            'data_dir': str(DATA_DIR),
            'landing_exists': (FRONTEND / 'landing.html').exists(),
            'app_exists': (FRONTEND / 'app.html').exists(),
        }
    })

@app.route('/')
def index():
    # Serve landing page as the public home
    landing = FRONTEND / 'landing.html'
    if landing.exists():
        return send_from_directory(str(FRONTEND), 'landing.html')
    return send_from_directory(str(FRONTEND), 'app.html')

@app.route('/<path:p>')
def static_files(p):
    # Never intercept /api/ routes
    if p.startswith('api/'):
        from flask import abort
        abort(404)
    full = FRONTEND / p
    if full.exists() and full.is_file():
        return send_from_directory(str(FRONTEND), p)
    # SPA fallback — only for .html-less paths
    if '.' not in p.split('/')[-1]:
        return send_from_directory(str(FRONTEND), 'app.html')
    from flask import abort
    abort(404)

# ═══════════════════════════════════════════════════════════════
# AUTH
# ═══════════════════════════════════════════════════════════════
@app.route('/api/auth/login', methods=['POST'])
def login():
    d = request.json or {}
    email = (d.get('email') or '').strip().lower()
    password = d.get('password') or ''
    if not email or not password:
        return err('MISSING_FIELDS', 'Email y contraseña requeridos')
    user = row_to_dict(qone("SELECT * FROM users WHERE email=? AND is_active=1", email))
    if not user or not verify_password(password, user['password_hash']):
        return err('INVALID_CREDENTIALS', 'Credenciales incorrectas', 401)
    tenant = row_to_dict(qone("SELECT * FROM tenants WHERE id=?", user['tenant_id']))
    token = sign_token({'id': user['id'], 'tenant_id': user['tenant_id'], 'role': user['role'], 'name': user['name'], 'email': user['email']})
    return ok({'token': token, 'user': {'id': user['id'], 'name': user['name'], 'email': user['email'], 'role': user['role'], 'tenant': tenant}})

@app.route('/api/auth/register', methods=['POST'])
def register():
    d = request.json or {}
    org_name = d.get('org_name', '').strip()
    email = d.get('email', '').strip().lower()
    password = d.get('password', '')
    name = d.get('name', '').strip()
    if not all([org_name, email, password, name]):
        return err('MISSING_FIELDS', 'Todos los campos son requeridos')
    if len(password) < 8:
        return err('WEAK_PASSWORD', 'Mínimo 8 caracteres')
    if qone("SELECT id FROM users WHERE email=?", email):
        return err('EMAIL_EXISTS', 'Email ya registrado', 409)
    tid = new_id(); uid = new_id()
    slug = slugify(org_name)
    run("INSERT INTO tenants (id,name,slug) VALUES (?,?,?)", tid, org_name, slug)
    run("INSERT INTO users (id,tenant_id,email,password_hash,name,role) VALUES (?,?,?,?,?,?)", uid, tid, email, hash_password(password), name, 'admin')
    token = sign_token({'id': uid, 'tenant_id': tid, 'role': 'admin', 'name': name, 'email': email})
    return ok({'token': token, 'user': {'id': uid, 'name': name, 'email': email, 'role': 'admin', 'tenant': {'id': tid, 'name': org_name, 'slug': slug}}}, 201)

@app.route('/api/auth/me')
@require_auth
def me():
    user = row_to_dict(qone("SELECT id,name,email,role,tenant_id,created_at FROM users WHERE id=?", g.user['id']))
    tenant = row_to_dict(qone("SELECT * FROM tenants WHERE id=?", g.user['tenant_id']))
    return ok({'user': {**user, 'tenant': tenant}})

@app.route('/api/auth/users', methods=['GET', 'POST'])
@require_auth
def auth_users():
    if request.method == 'GET':
        users = rows_to_list(qall("SELECT id,name,email,role,is_active,created_at FROM users WHERE tenant_id=?", g.user['tenant_id']))
        return ok({'users': users})
    d = request.json or {}
    name = d.get('name','').strip(); email = d.get('email','').strip().lower()
    password = d.get('password',''); role = d.get('role','organizer')
    if not all([name, email, password]):
        return err('MISSING_FIELDS', 'name, email y password requeridos')
    if qone("SELECT id FROM users WHERE email=? AND tenant_id=?", email, g.user['tenant_id']):
        return err('EMAIL_EXISTS', 'Email ya registrado', 409)
    uid = new_id()
    run("INSERT INTO users (id,tenant_id,email,password_hash,name,role) VALUES (?,?,?,?,?,?)", uid, g.user['tenant_id'], email, hash_password(password), name, role)
    return ok({'id': uid, 'name': name, 'email': email, 'role': role}, 201)

# ═══════════════════════════════════════════════════════════════
# EVENTS
# ═══════════════════════════════════════════════════════════════
@app.route('/api/events', methods=['GET', 'POST'])
@require_auth
def events_collection():
    if request.method == 'GET':
        status = request.args.get('status')
        search = request.args.get('search')
        sql = """SELECT e.*,
            (SELECT COUNT(*) FROM guests g WHERE g.event_id=e.id) as guest_count,
            (SELECT COUNT(*) FROM checkins c WHERE c.event_id=e.id) as checkin_count
            FROM events e WHERE e.tenant_id=? AND e.deleted_at IS NULL"""
        params = [g.user['tenant_id']]
        if status: sql += ' AND e.status=?'; params.append(status)
        if search: sql += ' AND e.name LIKE ?'; params.append(f'%{search}%')
        sql += ' ORDER BY e.starts_at DESC'
        return ok({'events': rows_to_list(db().execute(sql, params).fetchall())})
    d = request.json or {}
    name = d.get('name','').strip()
    if not name or not d.get('starts_at') or not d.get('ends_at'):
        return err('MISSING_FIELDS', 'name, starts_at y ends_at requeridos')
    eid = new_id()
    run("""INSERT INTO events (id,tenant_id,name,slug,description,country,city,venue_name,venue_address,starts_at,ends_at,capacity,timezone,settings,created_by)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        eid, g.user['tenant_id'], name, slugify(name), d.get('description'), d.get('country','MX'),
        d.get('city'), d.get('venue_name'), d.get('venue_address'),
        d['starts_at'], d['ends_at'], d.get('capacity'),
        d.get('timezone','America/Mexico_City'), json.dumps(d.get('settings',{})), g.user['id'])
    return ok({'event': row_to_dict(qone("SELECT * FROM events WHERE id=?", eid))}, 201)

@app.route('/api/events/<eid>', methods=['GET', 'PUT', 'DELETE'])
@require_auth
def event_item(eid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', 'Evento no encontrado', 404)
    if request.method == 'GET':
        return ok({'event': event})
    if request.method == 'DELETE':
        run("UPDATE events SET deleted_at=datetime('now') WHERE id=?", eid)
        return ok()
    d = request.json or {}
    run("""UPDATE events SET name=?,description=?,country=?,city=?,venue_name=?,venue_address=?,
           starts_at=?,ends_at=?,capacity=?,timezone=?,settings=?,updated_at=datetime('now') WHERE id=?""",
        d.get('name', event['name']), d.get('description', event['description']),
        d.get('country', event['country']), d.get('city', event['city']),
        d.get('venue_name', event['venue_name']), d.get('venue_address', event['venue_address']),
        d.get('starts_at', event['starts_at']), d.get('ends_at', event['ends_at']),
        d.get('capacity', event['capacity']), d.get('timezone', event['timezone']),
        json.dumps(d.get('settings', json.loads(event['settings'] or '{}'))), eid)
    return ok({'event': row_to_dict(qone("SELECT * FROM events WHERE id=?", eid))})

@app.route('/api/events/<eid>/status', methods=['PATCH'])
@require_auth
def update_event_status(eid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    status = (request.json or {}).get('status')
    if status not in ['draft','published','live','ended','archived']:
        return err('INVALID_STATUS', 'Status inválido')
    run("UPDATE events SET status=?, updated_at=datetime('now') WHERE id=?", status, eid)
    return ok({'event': {**event, 'status': status}})

@app.route('/api/events/<eid>/stats', methods=['GET'])
@require_auth
def event_stats(eid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    total = qone("SELECT COUNT(*) as c FROM guests WHERE event_id=?", eid)['c']
    confirmed = qone("SELECT COUNT(*) as c FROM guests WHERE event_id=? AND rsvp_status='confirmed'", eid)['c']
    checked_in = qone("SELECT COUNT(*) as c FROM checkins WHERE event_id=?", eid)['c']
    raffles_done = qone("SELECT COUNT(*) as c FROM raffles WHERE event_id=? AND status='done'", eid)['c']
    zones = rows_to_list(db().execute("""
        SELECT z.*,
          (SELECT COUNT(*) FROM guests g WHERE g.zone_id=z.id) as guest_count,
          (SELECT COUNT(*) FROM checkins c JOIN guests g ON c.guest_id=g.id WHERE g.zone_id=z.id AND c.event_id=?) as checked_in
        FROM zones z WHERE z.event_id=?""", (eid, eid)).fetchall())
    recent = rows_to_list(db().execute("""
        SELECT c.*, g.first_name, g.last_name, g.guest_type, z.name as zone_name
        FROM checkins c JOIN guests g ON c.guest_id=g.id
        LEFT JOIN zones z ON g.zone_id=z.id
        WHERE c.event_id=? ORDER BY c.checked_in_at DESC LIMIT 10""", (eid,)).fetchall())
    allergy_summary = rows_to_list(db().execute("""
        SELECT a.allergen_type, COUNT(*) as count FROM allergies a
        JOIN guests g ON a.guest_id=g.id WHERE g.event_id=?
        GROUP BY a.allergen_type ORDER BY count DESC""", (eid,)).fetchall())
    pct = round(checked_in/total*100) if total > 0 else 0
    return ok({'stats': {'total_guests': total, 'confirmed': confirmed, 'checked_in': checked_in,
                         'attendance_rate': pct, 'raffles_done': raffles_done,
                         'zones': zones, 'recent_checkins': recent, 'allergy_summary': allergy_summary}})

# ═══════════════════════════════════════════════════════════════
# GUESTS
# ═══════════════════════════════════════════════════════════════
@app.route('/api/events/<eid>/guests', methods=['GET', 'POST'])
@require_auth
def guests_collection(eid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    if request.method == 'GET':
        zone_id = request.args.get('zone_id'); guest_type = request.args.get('guest_type')
        rsvp_status = request.args.get('rsvp_status'); has_ci = request.args.get('has_checkin')
        search = request.args.get('search')
        limit = int(request.args.get('limit', 100)); offset = int(request.args.get('offset', 0))
        sql = """SELECT g.*, z.name as zone_name, z.color_hex as zone_color,
            (SELECT COUNT(*) FROM checkins c WHERE c.guest_id=g.id AND c.event_id=g.event_id) as has_checkin,
            (SELECT checked_in_at FROM checkins c WHERE c.guest_id=g.id AND c.event_id=g.event_id LIMIT 1) as checked_in_at,
            (SELECT image_data FROM qr_codes q WHERE q.guest_id=g.id AND q.event_id=g.event_id LIMIT 1) as qr_image
            FROM guests g LEFT JOIN zones z ON g.zone_id=z.id WHERE g.event_id=?"""
        params = [eid]
        if zone_id: sql += ' AND g.zone_id=?'; params.append(zone_id)
        if guest_type: sql += ' AND g.guest_type=?'; params.append(guest_type)
        if rsvp_status: sql += ' AND g.rsvp_status=?'; params.append(rsvp_status)
        if has_ci == '1': sql += ' AND (SELECT COUNT(*) FROM checkins c WHERE c.guest_id=g.id)>0'
        if has_ci == '0': sql += ' AND (SELECT COUNT(*) FROM checkins c WHERE c.guest_id=g.id)=0'
        if search: sql += ' AND (g.first_name LIKE ? OR g.last_name LIKE ? OR g.email LIKE ?)'; params += [f'%{search}%']*3
        sql += ' ORDER BY g.created_at DESC LIMIT ? OFFSET ?'; params += [limit, offset]
        guests = rows_to_list(db().execute(sql, params).fetchall())
        total = qone("SELECT COUNT(*) as c FROM guests WHERE event_id=?", eid)['c']
        return ok({'guests': guests, 'total': total})
    d = request.json or {}
    if not d.get('first_name'): return err('MISSING_FIELDS', 'first_name requerido')
    gid = new_id()
    run("""INSERT INTO guests (id,event_id,zone_id,first_name,last_name,email,phone,group_name,guest_type,dietary_notes,rsvp_status,metadata)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        gid, eid, d.get('zone_id'), d['first_name'].strip(),
        d.get('last_name','').strip() or None, d.get('email','').strip().lower() or None,
        d.get('phone','').strip() or None, d.get('group_name','').strip() or None,
        d.get('guest_type','general'), d.get('dietary_notes'), d.get('rsvp_status','pending'),
        json.dumps(d.get('metadata',{})))
    for a in (d.get('allergies') or []):
        if a.get('allergen_type'):
            run("INSERT INTO allergies (id,guest_id,allergen_type,severity) VALUES (?,?,?,?)", new_id(), gid, a['allergen_type'], a.get('severity','intolerance'))
    qr = create_guest_qr(gid, eid, event['ends_at'])
    return ok({'guest': row_to_dict(qone("SELECT * FROM guests WHERE id=?", gid)), 'qr_token': qr['token']}, 201)

@app.route('/api/events/<eid>/guests/import', methods=['POST'])
@require_auth
def import_guests(eid):
    import csv, io as sio
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    if 'file' not in request.files: return err('NO_FILE', 'Archivo CSV requerido')
    f = request.files['file']
    content = f.read().decode('utf-8-sig', errors='replace')
    bid = new_id()
    run("INSERT INTO import_batches (id,event_id,filename,status,created_by) VALUES (?,?,?,?,?)", bid, eid, f.filename, 'processing', g.user['id'])
    reader = csv.DictReader(sio.StringIO(content))
    rows = list(reader)
    inserted = errors = duplicates = 0
    for row in rows:
        try:
            email = (row.get('email') or row.get('Email') or '').strip().lower()
            if email and qone("SELECT id FROM guests WHERE email=? AND event_id=?", email, eid):
                duplicates += 1; continue
            fname = (row.get('first_name') or row.get('nombre') or row.get('name') or 'Invitado').strip()
            gid = new_id()
            run("""INSERT INTO guests (id,event_id,first_name,last_name,email,phone,group_name,guest_type,import_batch_id)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                gid, eid, fname,
                (row.get('last_name') or row.get('apellido') or '').strip() or None,
                email or None, (row.get('phone') or row.get('telefono') or '').strip() or None,
                (row.get('group') or row.get('grupo') or '').strip() or None,
                (row.get('type') or row.get('tipo') or 'general').strip(), bid)
            create_guest_qr(gid, eid, event['ends_at'])
            inserted += 1
        except:
            errors += 1
    run("UPDATE import_batches SET total_rows=?,inserted=?,errors=?,duplicates=?,status='done',completed_at=datetime('now') WHERE id=?",
        len(rows), inserted, errors, duplicates, bid)
    return ok({'batch_id': bid, 'total': len(rows), 'inserted': inserted, 'errors': errors, 'duplicates': duplicates})

@app.route('/api/events/<eid>/guests/<gid>', methods=['GET', 'PUT', 'DELETE'])
@require_auth
def guest_item(eid, gid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    guest = row_to_dict(qone("SELECT g.*, z.name as zone_name FROM guests g LEFT JOIN zones z ON g.zone_id=z.id WHERE g.id=? AND g.event_id=?", gid, eid))
    if not guest: return err('NOT_FOUND', 'Invitado no encontrado', 404)
    if request.method == 'GET':
        allergies = rows_to_list(qall("SELECT * FROM allergies WHERE guest_id=?", gid))
        qr = row_to_dict(qone("SELECT token,image_data,is_used,expires_at FROM qr_codes WHERE guest_id=? AND event_id=?", gid, eid))
        checkin = row_to_dict(qone("SELECT * FROM checkins WHERE guest_id=? AND event_id=? LIMIT 1", gid, eid))
        return ok({'guest': {**guest, 'allergies': allergies, 'qr': qr, 'checkin': checkin}})
    if request.method == 'DELETE':
        run("DELETE FROM guests WHERE id=? AND event_id=?", gid, eid)
        return ok()
    d = request.json or {}
    run("""UPDATE guests SET first_name=?,last_name=?,email=?,phone=?,group_name=?,
           guest_type=?,zone_id=?,dietary_notes=?,rsvp_status=?,updated_at=datetime('now') WHERE id=?""",
        d.get('first_name', guest['first_name']), d.get('last_name', guest['last_name']),
        d.get('email', guest['email']), d.get('phone', guest['phone']),
        d.get('group_name', guest['group_name']), d.get('guest_type', guest['guest_type']),
        d.get('zone_id', guest['zone_id']), d.get('dietary_notes', guest['dietary_notes']),
        d.get('rsvp_status', guest['rsvp_status']), gid)
    return ok({'guest': row_to_dict(qone("SELECT * FROM guests WHERE id=?", gid))})

@app.route('/api/events/<eid>/guests/<gid>/qr', methods=['GET'])
@require_auth
def get_guest_qr(eid, gid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    guest = row_to_dict(qone("SELECT * FROM guests WHERE id=? AND event_id=?", gid, eid))
    if not guest: return err('NOT_FOUND', '', 404)
    qr = row_to_dict(qone("SELECT * FROM qr_codes WHERE guest_id=? AND event_id=?", gid, eid))
    if not qr: qr = create_guest_qr(gid, eid, event['ends_at'])
    return ok({'qr': {'token': qr['token'], 'image_data': qr['image_data'], 'is_used': qr['is_used']}})

@app.route('/api/events/<eid>/guests/<gid>/qr/regenerate', methods=['POST'])
@require_auth
def regen_qr(eid, gid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    run("DELETE FROM qr_codes WHERE guest_id=? AND event_id=?", gid, eid)
    qr = create_guest_qr(gid, eid, event['ends_at'])
    return ok({'qr': {'token': qr['token'], 'image_data': qr['image_data']}})

@app.route('/api/events/<eid>/guests/<gid>/allergies', methods=['POST'])
@require_auth
def add_allergy(eid, gid):
    d = request.json or {}
    if not d.get('allergen_type'): return err('MISSING_FIELDS', 'allergen_type requerido')
    aid = new_id()
    run("INSERT INTO allergies (id,guest_id,allergen_type,severity,notes) VALUES (?,?,?,?,?)", aid, gid, d['allergen_type'], d.get('severity','intolerance'), d.get('notes'))
    return ok({'allergy': row_to_dict(qone("SELECT * FROM allergies WHERE id=?", aid))}, 201)

@app.route('/api/events/<eid>/guests/<gid>/allergies/<aid>', methods=['DELETE'])
@require_auth
def delete_allergy(eid, gid, aid):
    run("DELETE FROM allergies WHERE id=? AND guest_id=?", aid, gid)
    return ok()

# ═══════════════════════════════════════════════════════════════
# CHECK-IN
# ═══════════════════════════════════════════════════════════════
@app.route('/api/checkin/scan', methods=['POST'])
@require_auth
def checkin_scan():
    d = request.json or {}
    token = (d.get('token') or '').strip()
    if not token: return err('MISSING_TOKEN', 'Token requerido')
    qr = row_to_dict(db().execute("""
        SELECT q.*, g.first_name, g.last_name, g.guest_type, g.dietary_notes, g.zone_id,
               z.name as zone_name, z.color_hex as zone_color
        FROM qr_codes q JOIN guests g ON q.guest_id=g.id
        LEFT JOIN zones z ON g.zone_id=z.id WHERE q.token=?""", (token,)).fetchone())
    if not qr: return jsonify({'ok': False, 'reason': 'INVALID_TOKEN', 'message': 'QR no válido'}), 404
    if qr['is_used']:
        prev = row_to_dict(qone("SELECT * FROM checkins WHERE guest_id=? AND event_id=?", qr['guest_id'], qr['event_id']))
        return jsonify({'ok': False, 'reason': 'ALREADY_USED', 'message': 'QR ya utilizado', 'checked_in_at': prev and prev.get('checked_in_at')}), 409
    if qone("SELECT id FROM checkins WHERE guest_id=? AND event_id=?", qr['guest_id'], qr['event_id']):
        return jsonify({'ok': False, 'reason': 'ALREADY_CHECKED_IN', 'message': 'Ya hizo check-in'}), 409
    run("UPDATE qr_codes SET is_used=1, used_at=datetime('now') WHERE id=?", qr['id'])
    cid = new_id()
    run("INSERT INTO checkins (id,guest_id,event_id,qr_code_id,checked_in_by,device_id,method) VALUES (?,?,?,?,?,?,?)",
        cid, qr['guest_id'], qr['event_id'], qr['id'], g.user['id'], d.get('device_id'), 'qr')
    allergies = rows_to_list(qall("SELECT * FROM allergies WHERE guest_id=?", qr['guest_id']))
    return ok({'ok': True, 'message': '¡Bienvenido!', 'checkin_id': cid,
               'guest': {'id': qr['guest_id'], 'name': f"{qr['first_name']} {qr['last_name'] or ''}".strip(),
                         'guest_type': qr['guest_type'], 'zone': qr['zone_name'], 'zone_color': qr['zone_color'],
                         'dietary_notes': qr['dietary_notes'], 'allergies': allergies}})

@app.route('/api/checkin/manual', methods=['POST'])
@require_auth
def checkin_manual():
    d = request.json or {}
    guest_id = d.get('guest_id'); event_id = d.get('event_id')
    if not guest_id or not event_id: return err('MISSING_FIELDS', 'guest_id y event_id requeridos')
    guest = row_to_dict(db().execute("SELECT g.*, z.name as zone_name FROM guests g LEFT JOIN zones z ON g.zone_id=z.id WHERE g.id=? AND g.event_id=?", (guest_id, event_id)).fetchone())
    if not guest: return jsonify({'ok': False, 'reason': 'GUEST_NOT_FOUND'}), 404
    if qone("SELECT id FROM checkins WHERE guest_id=? AND event_id=?", guest_id, event_id):
        return jsonify({'ok': False, 'reason': 'ALREADY_CHECKED_IN'}), 409
    cid = new_id()
    run("INSERT INTO checkins (id,guest_id,event_id,checked_in_by,device_id,method) VALUES (?,?,?,?,?,?)", cid, guest_id, event_id, g.user['id'], d.get('device_id'), 'manual')
    return ok({'ok': True, 'checkin_id': cid, 'guest': {'id': guest['id'], 'name': f"{guest['first_name']} {guest['last_name'] or ''}".strip(), 'zone': guest['zone_name']}})

@app.route('/api/checkin/validate/<token>', methods=['GET'])
def checkin_validate(token):
    qr = row_to_dict(db().execute("""
        SELECT q.*, g.first_name, g.last_name, g.guest_type, g.dietary_notes,
               z.name as zone_name, e.name as event_name, e.venue_name, e.starts_at, e.id as event_id_val
        FROM qr_codes q JOIN guests g ON q.guest_id=g.id
        JOIN events e ON q.event_id=e.id
        LEFT JOIN zones z ON g.zone_id=z.id WHERE q.token=?""", (token,)).fetchone())
    if not qr: return jsonify({'valid': False, 'reason': 'INVALID_TOKEN'}), 404
    checkin = row_to_dict(qone("SELECT * FROM checkins WHERE guest_id=? AND event_id=?", qr['guest_id'], qr['event_id']))
    allergies = rows_to_list(qall("SELECT allergen_type FROM allergies WHERE guest_id=?", qr['guest_id']))
    return ok({'valid': True, 'is_used': bool(qr['is_used']), 'event_id': qr['event_id'],
               'guest_name': f"{qr['first_name']} {qr['last_name'] or ''}".strip(),
               'event_name': qr['event_name'], 'venue': qr['venue_name'],
               'starts_at': qr['starts_at'], 'zone': qr['zone_name'],
               'allergies': [a['allergen_type'] for a in allergies],
               'checked_in_at': checkin and checkin.get('checked_in_at')})

@app.route('/api/checkin/qr-image/<token>', methods=['GET'])
def qr_image(token):
    qr = row_to_dict(qone("SELECT image_data FROM qr_codes WHERE token=?", token))
    if not qr or not qr['image_data']: return err('NOT_FOUND', '', 404)
    return ok({'image_data': qr['image_data']})

@app.route('/api/checkin/event/<eid>', methods=['GET'])
@require_auth
def list_checkins(eid):
    limit = int(request.args.get('limit', 50)); offset = int(request.args.get('offset', 0))
    checkins = rows_to_list(db().execute("""
        SELECT c.*, g.first_name, g.last_name, g.guest_type, g.email, z.name as zone_name
        FROM checkins c JOIN guests g ON c.guest_id=g.id
        LEFT JOIN zones z ON g.zone_id=z.id WHERE c.event_id=?
        ORDER BY c.checked_in_at DESC LIMIT ? OFFSET ?""", (eid, limit, offset)).fetchall())
    total = qone("SELECT COUNT(*) as c FROM checkins WHERE event_id=?", eid)['c']
    return ok({'checkins': checkins, 'total': total})

# ═══════════════════════════════════════════════════════════════
# ZONES
# ═══════════════════════════════════════════════════════════════
@app.route('/api/events/<eid>/zones', methods=['GET', 'POST'])
@require_auth
def zones_collection(eid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    if request.method == 'GET':
        zones = rows_to_list(db().execute("""
            SELECT z.*,
              (SELECT COUNT(*) FROM guests g WHERE g.zone_id=z.id) as guest_count,
              (SELECT COUNT(*) FROM checkins c JOIN guests g ON c.guest_id=g.id WHERE g.zone_id=z.id AND c.event_id=?) as checked_in
            FROM zones z WHERE z.event_id=? ORDER BY z.position""", (eid, eid)).fetchall())
        return ok({'zones': zones})
    d = request.json or {}
    if not d.get('name'): return err('MISSING_FIELDS', 'name requerido')
    zid = new_id()
    run("INSERT INTO zones (id,event_id,name,type,capacity,color_hex,position) VALUES (?,?,?,?,?,?,?)",
        zid, eid, d['name'], d.get('type','general'), d.get('capacity'), d.get('color_hex','#6366f1'), d.get('position',0))
    return ok({'zone': row_to_dict(qone("SELECT * FROM zones WHERE id=?", zid))}, 201)

@app.route('/api/events/<eid>/zones/<zid>', methods=['PUT', 'DELETE'])
@require_auth
def zone_item(eid, zid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    if request.method == 'DELETE':
        if qone("SELECT COUNT(*) as c FROM guests WHERE zone_id=?", zid)['c'] > 0:
            return err('ZONE_HAS_GUESTS', 'La zona tiene invitados asignados', 409)
        run("DELETE FROM zones WHERE id=? AND event_id=?", zid, eid)
        return ok()
    d = request.json or {}
    run("UPDATE zones SET name=?,type=?,capacity=?,color_hex=?,position=? WHERE id=? AND event_id=?",
        d.get('name'), d.get('type','general'), d.get('capacity'), d.get('color_hex','#6366f1'), d.get('position',0), zid, eid)
    return ok({'zone': row_to_dict(qone("SELECT * FROM zones WHERE id=?", zid))})

# ═══════════════════════════════════════════════════════════════
# RAFFLES
# ═══════════════════════════════════════════════════════════════
@app.route('/api/events/<eid>/raffles', methods=['GET', 'POST'])
@require_auth
def raffles_collection(eid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    if request.method == 'GET':
        raffles = rows_to_list(db().execute("""
            SELECT r.*, (SELECT COUNT(*) FROM raffle_winners rw WHERE rw.raffle_id=r.id) as winners_count
            FROM raffles r WHERE r.event_id=? ORDER BY r.display_order, r.created_at""", (eid,)).fetchall())
        for r in raffles:
            r['winners'] = rows_to_list(db().execute("""
                SELECT rw.*, g.first_name, g.last_name, z.name as zone_name
                FROM raffle_winners rw JOIN guests g ON rw.guest_id=g.id
                LEFT JOIN zones z ON g.zone_id=z.id WHERE rw.raffle_id=? ORDER BY rw.position""", (r['id'],)).fetchall())
        return ok({'raffles': raffles})
    d = request.json or {}
    if not d.get('name'): return err('MISSING_FIELDS', 'name requerido')
    rid = new_id()
    run("""INSERT INTO raffles (id,event_id,name,prize_description,require_checkin,filter_zone_id,
           filter_guest_type,exclude_prev_winners,max_winners,display_order) VALUES (?,?,?,?,?,?,?,?,?,?)""",
        rid, eid, d['name'], d.get('prize_description'), 1 if d.get('require_checkin', True) else 0,
        d.get('filter_zone_id'), d.get('filter_guest_type'), 1 if d.get('exclude_prev_winners', True) else 0,
        d.get('max_winners', 1), d.get('display_order', 0))
    return ok({'raffle': row_to_dict(qone("SELECT * FROM raffles WHERE id=?", rid))}, 201)

@app.route('/api/events/<eid>/raffles/<rid>/eligible', methods=['GET'])
@require_auth
def raffle_eligible(eid, rid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    raffle = row_to_dict(qone("SELECT * FROM raffles WHERE id=? AND event_id=?", rid, eid))
    if not raffle: return err('NOT_FOUND', '', 404)
    pool = build_raffle_pool(raffle, eid)
    return ok({'eligible_count': len(pool), 'sample': pool[:5]})

def build_raffle_pool(raffle, eid):
    sql = """SELECT g.id, g.first_name, g.last_name, g.guest_type, z.name as zone_name
             FROM guests g LEFT JOIN zones z ON g.zone_id=z.id WHERE g.event_id=?"""
    params = [eid]
    if raffle['require_checkin']:
        sql += ' AND (SELECT COUNT(*) FROM checkins c WHERE c.guest_id=g.id AND c.event_id=g.event_id)>0'
    if raffle['filter_zone_id']:
        sql += ' AND g.zone_id=?'; params.append(raffle['filter_zone_id'])
    if raffle['filter_guest_type']:
        sql += ' AND g.guest_type=?'; params.append(raffle['filter_guest_type'])
    if raffle['exclude_prev_winners']:
        sql += ' AND g.id NOT IN (SELECT rw.guest_id FROM raffle_winners rw JOIN raffles r ON rw.raffle_id=r.id WHERE r.event_id=?)'
        params.append(eid)
    return rows_to_list(db().execute(sql, params).fetchall())

@app.route('/api/events/<eid>/raffles/<rid>/draw', methods=['POST'])
@require_auth
def draw_raffle(eid, rid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    raffle = row_to_dict(qone("SELECT * FROM raffles WHERE id=? AND event_id=?", rid, eid))
    if not raffle: return err('NOT_FOUND', '', 404)
    won_so_far = qone("SELECT COUNT(*) as c FROM raffle_winners WHERE raffle_id=?", rid)['c']
    if won_so_far >= raffle['max_winners']:
        return err('MAX_WINNERS_REACHED', 'Ya se sortearon todos los premios', 409)
    pool = build_raffle_pool(raffle, eid)
    if not pool:
        run("UPDATE raffles SET status='no_eligible' WHERE id=?", rid)
        return err('NO_ELIGIBLE_GUESTS', 'No hay invitados elegibles', 409)
    idx = int.from_bytes(secrets.token_bytes(4), 'big') % len(pool)
    winner = pool[idx]
    position = won_so_far + 1
    wid = new_id()
    run("INSERT INTO raffle_winners (id,raffle_id,guest_id,position,pool_size) VALUES (?,?,?,?,?)", wid, rid, winner['id'], position, len(pool))
    is_done = position >= raffle['max_winners']
    run("UPDATE raffles SET status=?, drawn_at=datetime('now') WHERE id=?", 'done' if is_done else 'pending', rid)
    return ok({'winner': {**winner, 'position': position, 'pool_size': len(pool)}, 'raffle_done': is_done})

# ═══════════════════════════════════════════════════════════════
# SCHEDULE
# ═══════════════════════════════════════════════════════════════
@app.route('/api/events/<eid>/schedule', methods=['GET', 'POST'])
@require_auth
def schedule_collection(eid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    if request.method == 'GET':
        return ok({'schedule': rows_to_list(qall("SELECT * FROM schedules WHERE event_id=? ORDER BY starts_at", eid))})
    d = request.json or {}
    if not d.get('title') or not d.get('starts_at'): return err('MISSING_FIELDS', 'title y starts_at requeridos')
    sid = new_id()
    run("INSERT INTO schedules (id,event_id,title,description,type,starts_at,ends_at,is_public,notify_before_min) VALUES (?,?,?,?,?,?,?,?,?)",
        sid, eid, d['title'], d.get('description'), d.get('type','act'),
        d['starts_at'], d.get('ends_at'), 1 if d.get('is_public', True) else 0, d.get('notify_before_min', 15))
    return ok({'item': row_to_dict(qone("SELECT * FROM schedules WHERE id=?", sid))}, 201)

@app.route('/api/events/<eid>/schedule/<sid>', methods=['PUT', 'DELETE'])
@require_auth
def schedule_item(eid, sid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    if request.method == 'DELETE':
        run("DELETE FROM schedules WHERE id=? AND event_id=?", sid, eid)
        return ok()
    d = request.json or {}
    run("UPDATE schedules SET title=?,description=?,type=?,starts_at=?,ends_at=?,is_public=? WHERE id=? AND event_id=?",
        d.get('title'), d.get('description'), d.get('type','act'),
        d.get('starts_at'), d.get('ends_at'), 1 if d.get('is_public', True) else 0, sid, eid)
    return ok({'item': row_to_dict(qone("SELECT * FROM schedules WHERE id=?", sid))})

# ═══════════════════════════════════════════════════════════════
# VENDORS
# ═══════════════════════════════════════════════════════════════
@app.route('/api/vendors', methods=['GET', 'POST'])
@require_auth
def vendors_collection():
    if request.method == 'GET':
        return ok({'vendors': rows_to_list(qall("SELECT * FROM vendors WHERE tenant_id=? AND is_active=1 ORDER BY name", g.user['tenant_id']))})
    d = request.json or {}
    if not d.get('name') or not d.get('service_type'): return err('MISSING_FIELDS', 'name y service_type requeridos')
    vid = new_id()
    run("INSERT INTO vendors (id,tenant_id,name,service_type,contact_name,contact_email,contact_phone,notes) VALUES (?,?,?,?,?,?,?,?)",
        vid, g.user['tenant_id'], d['name'], d['service_type'],
        d.get('contact_name'), d.get('contact_email'), d.get('contact_phone'), d.get('notes'))
    return ok({'vendor': row_to_dict(qone("SELECT * FROM vendors WHERE id=?", vid))}, 201)

@app.route('/api/vendors/<vid>', methods=['PUT', 'DELETE'])
@require_auth
def vendor_item(vid):
    vendor = row_to_dict(qone("SELECT * FROM vendors WHERE id=? AND tenant_id=?", vid, g.user['tenant_id']))
    if not vendor: return err('NOT_FOUND', '', 404)
    if request.method == 'DELETE':
        run("UPDATE vendors SET is_active=0 WHERE id=?", vid)
        return ok()
    d = request.json or {}
    run("UPDATE vendors SET name=?,service_type=?,contact_name=?,contact_email=?,contact_phone=?,notes=? WHERE id=?",
        d.get('name', vendor['name']), d.get('service_type', vendor['service_type']),
        d.get('contact_name', vendor['contact_name']), d.get('contact_email', vendor['contact_email']),
        d.get('contact_phone', vendor['contact_phone']), d.get('notes', vendor['notes']), vid)
    return ok({'vendor': row_to_dict(qone("SELECT * FROM vendors WHERE id=?", vid))})

@app.route('/api/vendors/events/<eid>/vendors', methods=['GET', 'POST'])
@require_auth
def event_vendors_collection(eid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    if request.method == 'GET':
        vendors = rows_to_list(db().execute("""
            SELECT ev.*, v.name, v.service_type, v.contact_name, v.contact_email
            FROM event_vendors ev JOIN vendors v ON ev.vendor_id=v.id WHERE ev.event_id=?""", (eid,)).fetchall())
        return ok({'vendors': vendors})
    d = request.json or {}
    vendor = row_to_dict(qone("SELECT * FROM vendors WHERE id=? AND tenant_id=?", d.get('vendor_id'), g.user['tenant_id']))
    if not vendor: return err('VENDOR_NOT_FOUND', 'Proveedor no encontrado', 404)
    access_code = secrets.token_hex(3).upper()
    evid = new_id()
    run("INSERT INTO event_vendors (id,event_id,vendor_id,role,permissions,notes,access_code) VALUES (?,?,?,?,?,?,?)",
        evid, eid, vendor['id'], d.get('role'), json.dumps(d.get('permissions',['schedule:read'])), d.get('notes'), access_code)
    ev = row_to_dict(db().execute("SELECT ev.*, v.name as vendor_name, v.service_type FROM event_vendors ev JOIN vendors v ON ev.vendor_id=v.id WHERE ev.id=?", (evid,)).fetchone())
    return ok({'event_vendor': ev, 'access_code': access_code}, 201)

# ═══════════════════════════════════════════════════════════════
# STREAMING
# ═══════════════════════════════════════════════════════════════
@app.route('/api/events/<eid>/streaming', methods=['GET', 'PUT'])
@require_auth
def event_streaming(eid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    if request.method == 'GET':
        return ok({'streaming': row_to_dict(qone("SELECT * FROM streaming_configs WHERE event_id=?", eid))})
    d = request.json or {}
    if qone("SELECT id FROM streaming_configs WHERE event_id=?", eid):
        run("UPDATE streaming_configs SET provider=?,stream_id=?,embed_url=?,is_live=?,recording_url=? WHERE event_id=?",
            d.get('provider','youtube'), d.get('stream_id'), d.get('embed_url'),
            1 if d.get('is_live') else 0, d.get('recording_url'), eid)
    else:
        run("INSERT INTO streaming_configs (id,event_id,provider,stream_id,embed_url,is_live,recording_url) VALUES (?,?,?,?,?,?,?)",
            new_id(), eid, d.get('provider','youtube'), d.get('stream_id'), d.get('embed_url'),
            1 if d.get('is_live') else 0, d.get('recording_url'))
    return ok({'streaming': row_to_dict(qone("SELECT * FROM streaming_configs WHERE event_id=?", eid))})

# ═══════════════════════════════════════════════════════════════
# PHOTOS
# ═══════════════════════════════════════════════════════════════
@app.route('/api/events/<eid>/photos', methods=['GET', 'POST'])
@require_auth
def photos_collection(eid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', 'Evento no encontrado', 404)
    if request.method == 'GET':
        photos = rows_to_list(db().execute(
            "SELECT id,filename,caption,thumb_data,mime_type,file_size,width,height,is_public,sort_order,created_at FROM event_photos WHERE event_id=? ORDER BY sort_order,created_at",
            (eid,)).fetchall())
        return ok({'photos': photos, 'total': len(photos)})
    # POST — upload
    uploaded = []
    files = request.files.getlist('photos')
    if not files or all(f.filename == '' for f in files):
        return err('NO_FILES', 'Se requieren archivos de imagen')
    caption = request.form.get('caption', '')
    for f in files:
        if not f or f.filename == '': continue
        if not f.content_type or not f.content_type.startswith('image/'): continue
        try:
            raw = f.read()
            if len(raw) > 20 * 1024 * 1024: continue
            b64 = 'data:' + f.content_type + ';base64,' + _b64.b64encode(raw).decode()
            compressed, w, h, size = compress_image(b64)
            thumb = make_thumbnail(compressed, 320)
            max_order = db().execute("SELECT COALESCE(MAX(sort_order),0) FROM event_photos WHERE event_id=?", (eid,)).fetchone()[0]
            pid = new_id()
            run("""INSERT INTO event_photos (id,event_id,tenant_id,filename,caption,image_data,thumb_data,mime_type,file_size,width,height,sort_order,uploaded_by)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                pid, eid, g.user['tenant_id'], f.filename, caption or None,
                compressed, thumb, 'image/jpeg', size, w, h, max_order+1, g.user['id'])
            uploaded.append({'id': pid, 'filename': f.filename, 'thumb': thumb, 'width': w, 'height': h})
        except Exception as ex:
            print(f'Upload error {f.filename}: {ex}')
    if not uploaded:
        return err('UPLOAD_FAILED', 'No se pudieron procesar las imágenes')
    return ok({'uploaded': uploaded, 'count': len(uploaded)}, 201)

@app.route('/api/events/<eid>/photos/stats', methods=['GET'])
@require_auth
def photo_stats(eid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    total_photos = qone("SELECT COUNT(*) as c FROM event_photos WHERE event_id=?", eid)['c']
    total_downloads = qone("SELECT COUNT(*) as c FROM photo_downloads pd JOIN event_photos p ON pd.photo_id=p.id WHERE p.event_id=?", eid)['c']
    top_photos = rows_to_list(db().execute("""
        SELECT p.id, p.filename, p.caption, p.thumb_data, COUNT(pd.id) as download_count
        FROM event_photos p LEFT JOIN photo_downloads pd ON pd.photo_id=p.id
        WHERE p.event_id=? GROUP BY p.id ORDER BY download_count DESC LIMIT 10""", (eid,)).fetchall())
    return ok({'total_photos': total_photos, 'total_downloads': total_downloads, 'top_photos': top_photos})

@app.route('/api/events/<eid>/photos/<pid>', methods=['GET', 'PUT', 'DELETE'])
@require_auth
def photo_item(eid, pid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    if request.method == 'GET':
        photo = row_to_dict(qone("SELECT * FROM event_photos WHERE id=? AND event_id=?", pid, eid))
        if not photo: return err('NOT_FOUND', '', 404)
        return ok({'photo': photo})
    if request.method == 'DELETE':
        run("DELETE FROM event_photos WHERE id=? AND event_id=?", pid, eid)
        return ok()
    d = request.json or {}
    run("UPDATE event_photos SET caption=?,is_public=?,sort_order=? WHERE id=? AND event_id=?",
        d.get('caption'), 1 if d.get('is_public', True) else 0, d.get('sort_order', 0), pid, eid)
    return ok({'photo': row_to_dict(qone("SELECT id,filename,caption,thumb_data,is_public,sort_order FROM event_photos WHERE id=?", pid))})

@app.route('/api/events/<eid>/gallery-settings', methods=['PUT'])
@require_auth
def update_gallery_settings(eid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    d = request.json or {}
    if qone("SELECT event_id FROM event_settings_ext WHERE event_id=?", eid):
        run("UPDATE event_settings_ext SET gallery_title=?,gallery_desc=?,show_on_landing=?,primary_color=?,updated_at=datetime('now') WHERE event_id=?",
            d.get('gallery_title'), d.get('gallery_desc'), 1 if d.get('show_on_landing', True) else 0, d.get('primary_color','#c9a84c'), eid)
    else:
        run("INSERT INTO event_settings_ext (event_id,gallery_title,gallery_desc,show_on_landing,primary_color) VALUES (?,?,?,?,?)",
            eid, d.get('gallery_title'), d.get('gallery_desc'), 1 if d.get('show_on_landing', True) else 0, d.get('primary_color','#c9a84c'))
    return ok({'settings': row_to_dict(qone("SELECT * FROM event_settings_ext WHERE event_id=?", eid))})

# ═══════════════════════════════════════════════════════════════
# PUBLIC ROUTES
# ═══════════════════════════════════════════════════════════════
@app.route('/api/public/events', methods=['GET'])
def public_landing_events():
    events = rows_to_list(db().execute("""
        SELECT e.id, e.name, e.slug, e.description, e.city, e.country,
               e.venue_name, e.starts_at, e.ends_at, e.status,
               se.gallery_title, se.gallery_desc, se.primary_color, se.show_on_landing,
               (SELECT COUNT(*) FROM event_photos p WHERE p.event_id=e.id AND p.is_public=1) as photo_count,
               (SELECT thumb_data FROM event_photos p WHERE p.event_id=e.id AND p.is_public=1 ORDER BY sort_order LIMIT 1) as cover_thumb
        FROM events e LEFT JOIN event_settings_ext se ON se.event_id=e.id
        WHERE e.deleted_at IS NULL AND e.status IN ('published','live','ended')
          AND (se.show_on_landing IS NULL OR se.show_on_landing=1)
        ORDER BY e.starts_at DESC""").fetchall())
    return ok({'events': events})

@app.route('/api/public/events/<eid_or_slug>', methods=['GET'])
def public_event_detail(eid_or_slug):
    event = row_to_dict(db().execute("""
        SELECT e.*, se.gallery_title, se.gallery_desc, se.primary_color, se.cover_photo,
               (SELECT COUNT(*) FROM event_photos p WHERE p.event_id=e.id AND p.is_public=1) as photo_count
        FROM events e LEFT JOIN event_settings_ext se ON se.event_id=e.id
        WHERE (e.id=? OR e.slug=?) AND e.deleted_at IS NULL AND e.status IN ('published','live','ended')
    """, (eid_or_slug, eid_or_slug)).fetchone())
    if not event: return err('NOT_FOUND', 'Evento no encontrado', 404)
    return ok({'event': event})

@app.route('/api/events/public/<eid>', methods=['GET'])
def public_event(eid):
    event = row_to_dict(db().execute("""
        SELECT id,name,slug,description,country,city,venue_name,venue_address,
               starts_at,ends_at,capacity,status,timezone
        FROM events WHERE (id=? OR slug=?) AND deleted_at IS NULL AND status IN ('published','live','ended')""",
        (eid, eid)).fetchone())
    if not event: return err('NOT_FOUND', 'Evento no disponible', 404)
    return ok({'event': event})

@app.route('/api/events/public/<eid>/register', methods=['POST'])
def public_register(eid):
    event = row_to_dict(db().execute(
        "SELECT * FROM events WHERE (id=? OR slug=?) AND deleted_at IS NULL AND status IN ('published','live','ended')",
        (eid, eid)).fetchone())
    if not event: return err('NOT_FOUND', 'Evento no disponible para registro', 404)
    d = request.json or {}
    if not d.get('first_name'): return err('MISSING_FIELDS', 'El nombre es requerido')
    email = (d.get('email') or '').strip().lower()
    if email and qone("SELECT id FROM guests WHERE email=? AND event_id=?", email, event['id']):
        return err('DUPLICATE_EMAIL', 'Ya existe un registro con este email', 409)
    if event['capacity']:
        count = qone("SELECT COUNT(*) as c FROM guests WHERE event_id=?", event['id'])['c']
        if count >= event['capacity']: return err('EVENT_FULL', 'El evento ha alcanzado su capacidad máxima', 409)
    diet_parts = []
    if d.get('diet_type'): diet_parts.append(d['diet_type'])
    if d.get('dietary_notes'): diet_parts.append(d['dietary_notes'])
    dietary = ' · '.join(diet_parts) or None
    gid = new_id()
    run("""INSERT INTO guests (id,event_id,first_name,last_name,email,phone,group_name,rsvp_status,dietary_notes,rsvp_at)
           VALUES (?,?,?,?,?,?,?,?,?,datetime('now'))""",
        gid, event['id'], d['first_name'].strip(),
        d.get('last_name','').strip() or None, email or None,
        d.get('phone','').strip() or None, d.get('group_name','').strip() or None,
        d.get('rsvp_status','confirmed'), dietary)
    for a in (d.get('allergies') or []):
        if a.get('allergen_type'):
            run("INSERT INTO allergies (id,guest_id,allergen_type,severity) VALUES (?,?,?,?)", new_id(), gid, a['allergen_type'], a.get('severity','intolerance'))
    qr = create_guest_qr(gid, event['id'], event['ends_at'])
    guest = row_to_dict(qone("SELECT id,first_name,last_name,email,rsvp_status FROM guests WHERE id=?", gid))
    return ok({'guest': guest, 'qr_token': qr['token'], 'qr_image': qr['image_data']}, 201)

@app.route('/api/events/public/<eid>/guests/<gid>/qr', methods=['GET'])
def public_guest_qr(eid, gid):
    qr = row_to_dict(qone("SELECT token,image_data,is_used FROM qr_codes WHERE guest_id=? AND event_id=?", gid, eid))
    if not qr: return err('NOT_FOUND', '', 404)
    return ok({'qr': qr})

@app.route('/api/events/public/<eid>/schedule', methods=['GET'])
def public_schedule(eid):
    event = row_to_dict(db().execute(
        "SELECT id FROM events WHERE (id=? OR slug=?) AND deleted_at IS NULL AND status IN ('published','live','ended')",
        (eid, eid)).fetchone())
    if not event: return err('NOT_FOUND', '', 404)
    items = rows_to_list(qall(
        "SELECT id,title,description,type,starts_at,ends_at,is_public FROM schedules WHERE event_id=? AND is_public=1 ORDER BY starts_at",
        event['id']))
    return ok({'schedule': items})

@app.route('/api/events/public/<eid>/streaming', methods=['GET'])
def public_streaming(eid):
    event = row_to_dict(db().execute(
        "SELECT id FROM events WHERE (id=? OR slug=?) AND deleted_at IS NULL AND status IN ('published','live','ended')",
        (eid, eid)).fetchone())
    if not event: return err('NOT_FOUND', '', 404)
    cfg = row_to_dict(qone(
        "SELECT provider,stream_id,embed_url,is_live,recording_url FROM streaming_configs WHERE event_id=?",
        event['id']))
    return ok({'streaming': cfg})

@app.route('/api/public/events/<eid>/gallery', methods=['GET'])
def public_gallery(eid):
    token = request.args.get('t', '').strip()
    event = row_to_dict(db().execute(
        "SELECT * FROM events WHERE (id=? OR slug=?) AND deleted_at IS NULL AND status IN ('published','live','ended')",
        (eid, eid)).fetchone())
    if not event: return err('NOT_FOUND', 'Evento no encontrado', 404)
    guest_id = None
    if token:
        qr = row_to_dict(qone("SELECT * FROM qr_codes WHERE token=? AND event_id=?", token, event['id']))
        if qr: guest_id = qr['guest_id']
    if not token and not guest_id:
        photos = rows_to_list(db().execute(
            "SELECT id,filename,caption,thumb_data,width,height,sort_order FROM event_photos WHERE event_id=? AND is_public=1 ORDER BY sort_order,created_at LIMIT 3",
            (event['id'],)).fetchall())
        return ok({'photos': photos, 'total_count': len(photos), 'preview_only': True, 'requires_token': True})
    photos = rows_to_list(db().execute(
        "SELECT id,filename,caption,thumb_data,width,height,sort_order,file_size FROM event_photos WHERE event_id=? AND is_public=1 ORDER BY sort_order,created_at",
        (event['id'],)).fetchall())
    return ok({'photos': photos, 'total_count': len(photos), 'preview_only': False, 'guest_id': guest_id})

@app.route('/api/public/events/<eid>/photos/<pid>/download', methods=['GET'])
def download_photo(eid, pid):
    token = request.args.get('t', '').strip()
    if not token: return err('UNAUTHORIZED', 'Se requiere token QR para descargar', 401)
    event = row_to_dict(db().execute(
        "SELECT * FROM events WHERE (id=? OR slug=?) AND deleted_at IS NULL", (eid, eid)).fetchone())
    if not event: return err('NOT_FOUND', '', 404)
    qr = row_to_dict(qone("SELECT * FROM qr_codes WHERE token=? AND event_id=?", token, event['id']))
    if not qr: return err('INVALID_TOKEN', 'Token QR no válido', 401)
    photo = row_to_dict(qone("SELECT * FROM event_photos WHERE id=? AND event_id=? AND is_public=1", pid, event['id']))
    if not photo: return err('NOT_FOUND', 'Foto no encontrada', 404)
    run("INSERT INTO photo_downloads (id,photo_id,guest_id,qr_token,ip_address) VALUES (?,?,?,?,?)",
        new_id(), pid, qr['guest_id'], token, request.remote_addr)
    return ok({'image_data': photo['image_data'], 'filename': photo['filename'], 'photo_id': pid})

@app.route('/api/public/events/<eid>/photos/download-all', methods=['GET'])
def download_all_photos(eid):
    token = request.args.get('t', '').strip()
    if not token: return err('UNAUTHORIZED', 'Se requiere token QR', 401)
    event = row_to_dict(db().execute(
        "SELECT * FROM events WHERE (id=? OR slug=?) AND deleted_at IS NULL", (eid, eid)).fetchone())
    if not event: return err('NOT_FOUND', '', 404)
    qr = row_to_dict(qone("SELECT * FROM qr_codes WHERE token=? AND event_id=?", token, event['id']))
    if not qr: return err('INVALID_TOKEN', 'Token QR no válido', 401)
    photos = rows_to_list(db().execute(
        "SELECT id,filename,caption,image_data,width,height FROM event_photos WHERE event_id=? AND is_public=1 ORDER BY sort_order,created_at",
        (event['id'],)).fetchall())
    for p in photos:
        run("INSERT INTO photo_downloads (id,photo_id,guest_id,qr_token,ip_address) VALUES (?,?,?,?,?)",
            new_id(), p['id'], qr['guest_id'], token, request.remote_addr)
    return ok({'photos': photos, 'event_name': event['name'], 'total': len(photos)})

# ═══════════════════════════════════════════════════════════════
# BUDGET & EXPENSES
# ═══════════════════════════════════════════════════════════════
@app.route('/api/events/<eid>/budget', methods=['GET', 'PUT'])
@require_auth
def event_budget(eid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    if request.method == 'GET':
        return ok({'summary': get_budget_summary(eid)})
    d = request.json or {}
    if qone("SELECT id FROM event_budgets WHERE event_id=?", eid):
        run("UPDATE event_budgets SET total_budget=?,currency=?,notes=?,updated_at=datetime('now') WHERE event_id=?",
            d.get('total_budget', 0), d.get('currency','MXN'), d.get('notes'), eid)
    else:
        run("INSERT INTO event_budgets (id,event_id,tenant_id,total_budget,currency,notes,created_by) VALUES (?,?,?,?,?,?,?)",
            new_id(), eid, g.user['tenant_id'], d.get('total_budget', 0),
            d.get('currency','MXN'), d.get('notes'), g.user['id'])
    return ok({'summary': get_budget_summary(eid)})

@app.route('/api/events/<eid>/budget/categories', methods=['POST'])
@require_auth
def create_category(eid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    d = request.json or {}
    if not d.get('name'): return err('MISSING_FIELDS', 'name requerido')
    cid = new_id()
    run("INSERT INTO budget_categories (id,event_id,name,allocated,color_hex,sort_order) VALUES (?,?,?,?,?,?)",
        cid, eid, d['name'], d.get('allocated', 0), d.get('color_hex','#6366f1'), d.get('sort_order', 0))
    return ok({'category': row_to_dict(qone("SELECT * FROM budget_categories WHERE id=?", cid))}, 201)

@app.route('/api/events/<eid>/budget/categories/<cid>', methods=['PUT', 'DELETE'])
@require_auth
def category_item(eid, cid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    if request.method == 'DELETE':
        run("DELETE FROM budget_categories WHERE id=? AND event_id=?", cid, eid)
        return ok()
    d = request.json or {}
    run("UPDATE budget_categories SET name=?,allocated=?,color_hex=?,sort_order=? WHERE id=? AND event_id=?",
        d.get('name'), d.get('allocated', 0), d.get('color_hex','#6366f1'), d.get('sort_order', 0), cid, eid)
    return ok({'category': row_to_dict(qone("SELECT * FROM budget_categories WHERE id=?", cid))})

@app.route('/api/events/<eid>/expenses', methods=['GET', 'POST'])
@require_auth
def expenses_collection(eid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    if request.method == 'GET':
        status_filter = request.args.get('status')
        vendor_filter = request.args.get('vendor_id')
        sql = """SELECT e.*, bc.name as category_name, bc.color_hex as category_color,
                 v.name as vendor_name, v.service_type as vendor_service
                 FROM expenses e
                 LEFT JOIN budget_categories bc ON e.category_id=bc.id
                 LEFT JOIN vendors v ON e.vendor_id=v.id
                 WHERE e.event_id=?"""
        params = [eid]
        if status_filter: sql += ' AND e.status=?'; params.append(status_filter)
        if vendor_filter: sql += ' AND e.vendor_id=?'; params.append(vendor_filter)
        sql += ' ORDER BY e.expense_date DESC, e.created_at DESC'
        expenses = rows_to_list(db().execute(sql, params).fetchall())
        return ok({'expenses': expenses, 'summary': get_budget_summary(eid)})
    d = request.json or {}
    if not d.get('description') or d.get('amount') is None:
        return err('MISSING_FIELDS', 'description y amount requeridos')
    xid = new_id()
    run("""INSERT INTO expenses (id,event_id,tenant_id,category_id,vendor_id,description,amount,
           currency,status,payment_method,receipt_ref,notes,expense_date,created_by)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        xid, eid, g.user['tenant_id'],
        d.get('category_id'), d.get('vendor_id'), d['description'], float(d['amount']),
        d.get('currency','MXN'), d.get('status','pending'), d.get('payment_method'),
        d.get('receipt_ref'), d.get('notes'), d.get('expense_date', now_iso()), g.user['id'])
    expense = row_to_dict(db().execute("""
        SELECT e.*, bc.name as category_name, bc.color_hex as category_color,
               v.name as vendor_name FROM expenses e
        LEFT JOIN budget_categories bc ON e.category_id=bc.id
        LEFT JOIN vendors v ON e.vendor_id=v.id WHERE e.id=?""", (xid,)).fetchone())
    return ok({'expense': expense, 'summary': get_budget_summary(eid)}, 201)

@app.route('/api/events/<eid>/expenses/<xid>', methods=['PUT', 'DELETE'])
@require_auth
def expense_item(eid, xid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    if request.method == 'DELETE':
        run("DELETE FROM expenses WHERE id=? AND event_id=?", xid, eid)
        return ok({'summary': get_budget_summary(eid)})
    d = request.json or {}
    run("""UPDATE expenses SET category_id=?,vendor_id=?,description=?,amount=?,
           currency=?,status=?,payment_method=?,receipt_ref=?,notes=?,
           expense_date=?,updated_at=datetime('now') WHERE id=? AND event_id=?""",
        d.get('category_id'), d.get('vendor_id'), d.get('description'), float(d.get('amount', 0)),
        d.get('currency','MXN'), d.get('status','pending'), d.get('payment_method'),
        d.get('receipt_ref'), d.get('notes'), d.get('expense_date', now_iso()), xid, eid)
    return ok({'expense': row_to_dict(qone("SELECT * FROM expenses WHERE id=?", xid)),
               'summary': get_budget_summary(eid)})

@app.route('/api/events/<eid>/expenses/<xid>/status', methods=['PATCH'])
@require_auth
def update_expense_status(eid, xid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    status = (request.json or {}).get('status')
    if status not in ('pending','approved','paid','cancelled'):
        return err('INVALID_STATUS', 'Status inválido')
    run("UPDATE expenses SET status=?,updated_at=datetime('now') WHERE id=? AND event_id=?", status, xid, eid)
    return ok({'summary': get_budget_summary(eid)})

@app.route('/api/events/<eid>/vendors/<evid>/budget', methods=['GET', 'PUT'])
@require_auth
def vendor_budget(eid, evid):
    event = get_event(eid)
    if not event: return err('NOT_FOUND', '', 404)
    if request.method == 'GET':
        vb = row_to_dict(qone("SELECT * FROM vendor_budgets WHERE event_vendor_id=?", evid))
        spent = db().execute(
            "SELECT COALESCE(SUM(amount),0) as s FROM expenses WHERE event_id=? AND event_vendor_id=? AND status!='cancelled'",
            (eid, evid)).fetchone()['s']
        return ok({'vendor_budget': vb, 'spent': spent, 'remaining': (vb['authorized'] if vb else 0) - spent})
    d = request.json or {}
    if qone("SELECT id FROM vendor_budgets WHERE event_vendor_id=?", evid):
        run("UPDATE vendor_budgets SET authorized=?,currency=?,notes=?,updated_at=datetime('now') WHERE event_vendor_id=?",
            float(d.get('authorized', 0)), d.get('currency','MXN'), d.get('notes'), evid)
    else:
        run("INSERT INTO vendor_budgets (id,event_vendor_id,authorized,currency,notes) VALUES (?,?,?,?,?)",
            new_id(), evid, float(d.get('authorized', 0)), d.get('currency','MXN'), d.get('notes'))
    return ok({'vendor_budget': row_to_dict(qone("SELECT * FROM vendor_budgets WHERE event_vendor_id=?", evid))})

# ═══════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════
if __name__ == '__main__':
    init_db()
    init_photos_db()
    init_budget_db()
    print(f"""
╔══════════════════════════════════════════╗
║  🚀  EventOS Backend (Python/Flask)      ║
║  http://localhost:{PORT}                    ║
║  Demo: admin@demo.com / demo1234         ║
╚══════════════════════════════════════════╝
""")
    app.run(host='0.0.0.0', port=PORT, debug=False)
