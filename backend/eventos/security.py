"""Autenticación (JWT propio + PBKDF2) y autorización por rol/tenant."""
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from functools import wraps

import jwt as pyjwt
from flask import current_app, g, request

from .http import ApiError

PBKDF2_ITERATIONS = 310_000
ROLES = ('admin', 'organizer', 'staff')


def hash_password(pw: str) -> str:
    salt = secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac('sha256', pw.encode(), salt.encode(), PBKDF2_ITERATIONS)
    return f'{salt}:{h.hex()}'


def verify_password(pw: str, stored: str) -> bool:
    try:
        salt, h = stored.split(':', 1)
    except (AttributeError, ValueError):
        return False
    h2 = hashlib.pbkdf2_hmac('sha256', pw.encode(), salt.encode(), PBKDF2_ITERATIONS)
    return hmac.compare_digest(h, h2.hex())


def sign_token(user: dict) -> str:
    cfg = current_app.config['APP']
    now = datetime.now(timezone.utc)
    payload = {
        'id': user['id'], 'tenant_id': user['tenant_id'], 'role': user['role'],
        'name': user['name'], 'email': user['email'],
        'iat': now, 'exp': now + timedelta(hours=cfg.jwt_ttl_hours),
    }
    return pyjwt.encode(payload, cfg.jwt_secret, algorithm='HS256')


def _decode(token: str) -> dict:
    cfg = current_app.config['APP']
    return pyjwt.decode(token, cfg.jwt_secret, algorithms=['HS256'],
                        options={'require': ['exp', 'iat', 'id', 'tenant_id']})


def require_auth(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        auth = request.headers.get('Authorization', '')
        if not auth.startswith('Bearer '):
            raise ApiError('UNAUTHORIZED', 'Token requerido', 401)
        try:
            g.user = _decode(auth[7:])
        except pyjwt.ExpiredSignatureError:
            raise ApiError('TOKEN_EXPIRED', 'Token expirado', 401)
        except pyjwt.PyJWTError:
            raise ApiError('INVALID_TOKEN', 'Token inválido', 401)
        return f(*args, **kwargs)
    return wrapper


def require_role(*roles):
    def deco(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if g.user.get('role') not in roles:
                raise ApiError('FORBIDDEN', 'Permisos insuficientes', 403)
            return f(*args, **kwargs)
        return require_auth(wrapper)
    return deco


def tenant_id() -> str:
    return g.user['tenant_id']
