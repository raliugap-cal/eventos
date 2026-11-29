"""Autenticación con Firebase Authentication + autorización por tenant y rol.

Flujo:
  1. El navegador inicia sesión con el SDK de Firebase Auth (email/contraseña).
     Firebase gestiona contraseñas, bloqueo por intentos fallidos y recuperación.
  2. Cada request lleva `Authorization: Bearer <ID token>` (expira en 1 h y el
     SDK lo renueva solo).
  3. La API verifica la firma del token con las llaves públicas de Google y
     carga el perfil users/{uid} (tenant y rol) desde Firestore.

Revocación: al desactivar un usuario o cambiar su rol se marca el perfil, se
deshabilita la cuenta en Firebase Auth y se revocan sus refresh tokens. Como
el perfil se consulta en cada request (con caché corta por instancia), el
acceso se corta en <= PROFILE_CACHE_SECONDS.
"""
import threading
import time
from functools import wraps

import firebase_admin
from firebase_admin import auth as fb_auth
from flask import current_app, g, request

from .clients import fs
from .http import ApiError

ROLES = ('admin', 'organizer', 'staff')

_app_lock = threading.Lock()
_cache: dict[str, tuple[float, dict | None]] = {}
_cache_lock = threading.Lock()


def firebase_app():
    """App de firebase-admin (una por proceso). En Cloud Run usa las credenciales
    de la cuenta de servicio; con emulador, FIREBASE_AUTH_EMULATOR_HOST."""
    with _app_lock:
        try:
            return firebase_admin.get_app('eventos')
        except ValueError:
            project = current_app.config['APP'].gcp_project
            opts = {'projectId': project} if project else None
            return firebase_admin.initialize_app(options=opts, name='eventos')


def _load_profile(uid: str) -> dict | None:
    ttl = current_app.config['APP'].profile_cache_seconds
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(uid)
        if hit and now - hit[0] < ttl:
            return hit[1]
    snap = fs().collection('users').document(uid).get()
    prof = snap.to_dict() if snap.exists else None
    with _cache_lock:
        if len(_cache) > 5000:
            _cache.clear()
        _cache[uid] = (now, prof)
    return prof


def invalidate_profile(uid: str) -> None:
    with _cache_lock:
        _cache.pop(uid, None)


def _authenticate():
    auth = request.headers.get('Authorization', '')
    if not auth.startswith('Bearer ') or len(auth) > 4096:
        raise ApiError('UNAUTHORIZED', 'Token requerido', 401)
    try:
        claims = fb_auth.verify_id_token(auth[7:], app=firebase_app(), clock_skew_seconds=10)
    except fb_auth.ExpiredIdTokenError:
        raise ApiError('TOKEN_EXPIRED', 'Sesión expirada', 401)
    except (fb_auth.InvalidIdTokenError, ValueError):
        raise ApiError('INVALID_TOKEN', 'Token inválido', 401)
    uid = claims['uid']
    prof = _load_profile(uid)
    if not prof:
        raise ApiError('NO_PROFILE', 'La cuenta no pertenece a ninguna organización', 403)
    if not prof.get('is_active'):
        raise ApiError('USER_DISABLED', 'Usuario desactivado', 401)
    # Tokens emitidos antes de una revocación (cambio de rol / reactivación) no valen.
    if claims.get('auth_time', 0) < prof.get('tokens_valid_after', 0):
        raise ApiError('TOKEN_REVOKED', 'Sesión revocada, vuelve a iniciar sesión', 401)
    g.user = {'id': uid, 'tenant_id': prof['tenant_id'], 'role': prof.get('role', 'staff'),
              'name': prof.get('name'), 'email': prof.get('email')}


def require_auth(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        _authenticate()
        return f(*args, **kwargs)
    return wrapper


def require_role(*roles):
    def deco(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            _authenticate()
            if g.user.get('role') not in roles:
                raise ApiError('FORBIDDEN', 'Permisos insuficientes', 403)
            return f(*args, **kwargs)
        return wrapper
    return deco


def tenant_id() -> str:
    return g.user['tenant_id']
