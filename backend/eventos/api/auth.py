"""Organizaciones, perfiles y equipo. Las credenciales viven en Firebase Auth;
Firestore guarda el perfil (tenant y rol) en users/{uid}."""
import time

from firebase_admin import auth as fb_auth
from firebase_admin.exceptions import FirebaseError
from flask import Blueprint, current_app, g

from .. import db, ratelimit
from ..clients import fs
from ..http import ApiError, as_int01, body, clean, clean_email, ok
from ..security import ROLES, firebase_app, invalidate_profile, require_auth, require_role, tenant_id
from ..utils import new_id, now_iso, slugify

bp = Blueprint('auth', __name__)

PROFILE_FIELDS = ('id', 'name', 'email', 'role', 'is_active', 'created_at')


def _validate_credentials(email, password, name):
    if not all([email, password, name]):
        raise ApiError('MISSING_FIELDS', 'Todos los campos son requeridos')
    if '@' not in email or len(email) < 5:
        raise ApiError('INVALID_EMAIL', 'Email inválido')
    if len(password) < 8:
        raise ApiError('WEAK_PASSWORD', 'Mínimo 8 caracteres')
    if len(password) > 128:
        raise ApiError('WEAK_PASSWORD', 'Contraseña demasiado larga')


def _create_auth_user(email, password, name) -> str:
    try:
        u = fb_auth.create_user(email=email, password=password, display_name=name, app=firebase_app())
    except fb_auth.EmailAlreadyExistsError:
        raise ApiError('EMAIL_EXISTS', 'Email ya registrado', 409)
    except ValueError as e:
        raise ApiError('INVALID_DATA', str(e))
    except FirebaseError as e:
        # Errores de configuración del proyecto (no del usuario): se registran
        # completos en Cloud Logging y se devuelve una causa entendible.
        detail = f'{e.code}: {e}'
        current_app.logger.error('Firebase Auth create_user falló: %s', detail)
        if 'CONFIGURATION_NOT_FOUND' in detail:
            msg = ('Firebase Authentication no está inicializado en el proyecto. En la consola de Firebase: '
                   'Authentication → Comenzar → habilitar Correo electrónico/contraseña.')
        elif e.code == 'PERMISSION_DENIED' or 'PERMISSION_DENIED' in detail:
            msg = 'La API no tiene permiso para crear usuarios (rol Firebase Authentication Admin).'
        else:
            msg = 'Firebase Authentication no está disponible en este momento.'
        raise ApiError('AUTH_UNAVAILABLE', msg, 503)
    return u.uid


def _rollback_auth_user(uid):
    try:
        fb_auth.delete_user(uid, app=firebase_app())
    except Exception:
        current_app.logger.exception('No se pudo revertir el usuario %s', uid)


def _public_profile(uid, prof, tenant=None):
    out = {k: prof.get(k) for k in PROFILE_FIELDS if k != 'id'}
    out['id'] = uid
    if tenant is not None:
        out['tenant'] = tenant
    return out


@bp.post('/auth/register')
def register():
    """Crea organización + usuario admin. Después el navegador inicia sesión
    con Firebase Auth usando el mismo email y contraseña."""
    ratelimit.limit_by_ip('register_org', 10, 3600)
    d = body()
    org_name = clean(d.get('org_name'), 120)
    email = clean_email(d.get('email'))
    password = d.get('password') or ''
    name = clean(d.get('name'), 120)
    _validate_credentials(email, password, name)
    if not org_name:
        raise ApiError('MISSING_FIELDS', 'Todos los campos son requeridos')
    uid = _create_auth_user(email, password, name)
    tid = new_id()
    now = now_iso()
    tenant = {'name': org_name, 'slug': slugify(org_name), 'plan': 'starter', 'settings': '{}',
              'is_active': 1, 'created_at': now}
    profile = {'tenant_id': tid, 'email': email, 'name': name, 'role': 'admin', 'is_active': 1, 'created_at': now}
    try:
        batch = fs().batch()
        batch.create(db.col('tenants').document(tid), tenant)
        batch.create(db.col('users').document(uid), profile)
        batch.commit()
    except Exception:
        _rollback_auth_user(uid)  # sin perfil, la cuenta de Auth quedaría huérfana
        raise
    return ok({'user': _public_profile(uid, profile, {'id': tid, **tenant})}, 201)


@bp.get('/auth/me')
@require_auth
def me():
    prof = db.get_doc(db.col('users').document(g.user['id']))
    tenant = db.get_doc(db.col('tenants').document(prof['tenant_id']))
    return ok({'user': {**_public_profile(prof['id'], prof), 'tenant_id': prof['tenant_id'], 'tenant': tenant}})


@bp.get('/auth/users')
@require_auth
def list_users():
    users = db.list_docs(db.col('users').where(filter=db.where('tenant_id', '==', tenant_id())))
    users = [_public_profile(u['id'], u) for u in users]
    users.sort(key=lambda u: u.get('created_at') or '')
    return ok({'users': users})


@bp.post('/auth/users')
@require_role('admin')
def create_user():
    d = body()
    name = clean(d.get('name'), 120)
    email = clean_email(d.get('email'))
    password = d.get('password') or ''
    role = d.get('role') or 'organizer'
    _validate_credentials(email, password, name)
    if role not in ROLES:
        raise ApiError('INVALID_ROLE', f'Rol inválido. Opciones: {", ".join(ROLES)}')
    uid = _create_auth_user(email, password, name)
    profile = {'tenant_id': tenant_id(), 'email': email, 'name': name, 'role': role, 'is_active': 1,
               'created_at': now_iso(), 'created_by': g.user['id']}
    try:
        db.col('users').document(uid).create(profile)
    except Exception:
        _rollback_auth_user(uid)
        raise
    return ok({'id': uid, 'name': name, 'email': email, 'role': role}, 201)


def _active_admins(tid) -> int:
    q = db.col('users').where(filter=db.where('tenant_id', '==', tid)) \
        .where(filter=db.where('role', '==', 'admin')).where(filter=db.where('is_active', '==', 1))
    return db.count(q)


@bp.patch('/auth/users/<uid>')
@require_role('admin')
def update_user(uid):
    """Cambia rol / nombre / activo. Desactivar corta el acceso de inmediato."""
    ref = db.doc_in(db.col('users'), uid)
    prof = db.get_doc(ref)
    if not prof or prof.get('tenant_id') != tenant_id():
        raise ApiError('NOT_FOUND', 'Usuario no encontrado', 404)
    d = body()
    upd = {}
    if 'name' in d:
        upd['name'] = clean(d.get('name'), 120) or prof.get('name')
    if 'role' in d:
        if d['role'] not in ROLES:
            raise ApiError('INVALID_ROLE', f'Rol inválido. Opciones: {", ".join(ROLES)}')
        upd['role'] = d['role']
    if 'is_active' in d:
        upd['is_active'] = as_int01(d.get('is_active'), 1)
    demoting = prof.get('role') == 'admin' and prof.get('is_active') and (
        upd.get('role', 'admin') != 'admin' or upd.get('is_active', 1) == 0)
    if demoting and _active_admins(tenant_id()) <= 1:
        raise ApiError('LAST_ADMIN', 'La organización debe conservar al menos un administrador activo', 409)
    if not upd:
        return ok({'user': _public_profile(uid, prof)})
    deactivating = upd.get('is_active') == 0 and prof.get('is_active')
    if deactivating:
        # auth_time del token tiene resolución de segundos: +1 evita que un token
        # emitido en el mismo segundo de la desactivación sobreviva.
        upd['tokens_valid_after'] = int(time.time()) + 1
    upd['updated_at'] = now_iso()
    ref.update(upd)
    invalidate_profile(uid)
    try:
        if 'is_active' in upd:
            fb_auth.update_user(uid, disabled=not upd['is_active'], app=firebase_app())
        if deactivating:
            fb_auth.revoke_refresh_tokens(uid, app=firebase_app())
        if 'name' in upd:
            fb_auth.update_user(uid, display_name=upd['name'], app=firebase_app())
    except fb_auth.UserNotFoundError:
        pass  # el perfil manda; si la cuenta de Auth no existe, no hay sesión que cortar
    return ok({'user': _public_profile(uid, {**prof, **upd})})
