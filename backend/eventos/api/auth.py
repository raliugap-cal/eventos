from flask import Blueprint, g
from google.api_core.exceptions import AlreadyExists, Conflict

from .. import db
from ..clients import fs
from ..http import ApiError, body, clean, clean_email, ok
from ..security import (ROLES, hash_password, require_auth, require_role, sign_token,
                        tenant_id, verify_password)
from ..utils import new_id, now_iso, slugify

bp = Blueprint('auth', __name__)

# Hash real con el mismo costo: igualar el tiempo de respuesta cuando el email
# no existe evita enumerar cuentas por timing.
_DUMMY_HASH = hash_password('timing-equalizer')


def _public_user(u: dict, tenant: dict | None) -> dict:
    return {'id': u['id'], 'name': u['name'], 'email': u['email'], 'role': u['role'], 'tenant': tenant}


def _create_user(batch, *, uid, tid, email, password, name, role):
    """Crea usuario + reserva de email en el MISMO batch: si el email ya existe,
    `create` falla y no se escribe nada (unicidad global atómica)."""
    batch.create(db.col('user_emails').document(email), {'user_id': uid, 'tenant_id': tid})
    batch.create(db.col('users').document(uid), {
        'tenant_id': tid, 'email': email, 'password_hash': hash_password(password),
        'name': name, 'role': role, 'is_active': 1, 'created_at': now_iso(),
    })


def _validate_new_user(email, password, name):
    if not all([email, password, name]):
        raise ApiError('MISSING_FIELDS', 'Todos los campos son requeridos')
    if '@' not in email or len(email) < 5:
        raise ApiError('INVALID_EMAIL', 'Email inválido')
    if len(password) < 8:
        raise ApiError('WEAK_PASSWORD', 'Mínimo 8 caracteres')
    if len(password) > 256:
        raise ApiError('WEAK_PASSWORD', 'Contraseña demasiado larga')


@bp.post('/auth/login')
def login():
    d = body()
    email = clean_email(d.get('email'))
    password = d.get('password') or ''
    if not email or not password:
        raise ApiError('MISSING_FIELDS', 'Email y contraseña requeridos')
    idx = db.get_doc(db.col('user_emails').document(email)) if db.safe_id_email(email) else None
    user = db.get_doc(db.col('users').document(idx['user_id'])) if idx else None
    if not user:
        verify_password(password, _DUMMY_HASH)
        raise ApiError('INVALID_CREDENTIALS', 'Credenciales incorrectas', 401)
    if not verify_password(password, user.get('password_hash', '')) or not user.get('is_active'):
        raise ApiError('INVALID_CREDENTIALS', 'Credenciales incorrectas', 401)
    tenant = db.get_doc(db.col('tenants').document(user['tenant_id']))
    if not tenant or not tenant.get('is_active', 1):
        raise ApiError('TENANT_INACTIVE', 'La organización está desactivada', 403)
    return ok({'token': sign_token(user), 'user': _public_user(user, tenant)})


@bp.post('/auth/register')
def register():
    d = body()
    org_name = clean(d.get('org_name'), 120)
    email = clean_email(d.get('email'))
    password = d.get('password') or ''
    name = clean(d.get('name'), 120)
    _validate_new_user(email, password, name)
    if not org_name:
        raise ApiError('MISSING_FIELDS', 'Todos los campos son requeridos')
    if not db.safe_id_email(email):
        raise ApiError('INVALID_EMAIL', 'Email inválido')
    tid, uid = new_id(), new_id()
    slug = slugify(org_name)
    tenant = {'name': org_name, 'slug': slug, 'plan': 'starter', 'settings': '{}',
              'is_active': 1, 'created_at': now_iso()}
    batch = fs().batch()
    batch.create(db.col('tenants').document(tid), tenant)
    _create_user(batch, uid=uid, tid=tid, email=email, password=password, name=name, role='admin')
    try:
        batch.commit()
    except (AlreadyExists, Conflict):
        raise ApiError('EMAIL_EXISTS', 'Email ya registrado', 409)
    user = {'id': uid, 'tenant_id': tid, 'role': 'admin', 'name': name, 'email': email}
    return ok({'token': sign_token(user), 'user': _public_user(user, {'id': tid, **tenant})}, 201)


@bp.get('/auth/me')
@require_auth
def me():
    user = db.get_doc(db.col('users').document(g.user['id']))
    if not user or not user.get('is_active'):
        raise ApiError('UNAUTHORIZED', 'Usuario no disponible', 401)
    tenant = db.get_doc(db.col('tenants').document(user['tenant_id']))
    return ok({'user': {**db.without(user, 'password_hash'), 'tenant': tenant}})


@bp.get('/auth/users')
@require_auth
def list_users():
    users = db.list_docs(db.col('users').where(filter=db.where('tenant_id', '==', tenant_id())))
    users = [{k: u.get(k) for k in ('id', 'name', 'email', 'role', 'is_active', 'created_at')} for u in users]
    users.sort(key=lambda u: u.get('created_at') or '')
    return ok({'users': users})


@bp.post('/auth/users')
@require_role('admin')  # el original permitía a cualquier usuario crear admins
def create_user():
    d = body()
    name = clean(d.get('name'), 120)
    email = clean_email(d.get('email'))
    password = d.get('password') or ''
    role = d.get('role') or 'organizer'
    _validate_new_user(email, password, name)
    if role not in ROLES:
        raise ApiError('INVALID_ROLE', f'Rol inválido. Opciones: {", ".join(ROLES)}')
    if not db.safe_id_email(email):
        raise ApiError('INVALID_EMAIL', 'Email inválido')
    uid = new_id()
    batch = fs().batch()
    _create_user(batch, uid=uid, tid=tenant_id(), email=email, password=password, name=name, role=role)
    try:
        batch.commit()
    except (AlreadyExists, Conflict):
        raise ApiError('EMAIL_EXISTS', 'Email ya registrado', 409)
    return ok({'id': uid, 'name': name, 'email': email, 'role': role}, 201)
