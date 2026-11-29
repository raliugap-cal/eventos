"""Respuestas JSON, errores de API y validación de entrada."""
import re

from flask import jsonify, request


class ApiError(Exception):
    def __init__(self, code: str, message: str = '', status: int = 400, extra: dict | None = None):
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.status = status
        self.extra = extra or {}


def ok(data=None, status: int = 200):
    if data is None:
        data = {'ok': True}
    return jsonify(data), status


def err(code: str, message: str = '', status: int = 400):
    return jsonify({'error': {'code': code, 'message': message or code}}), status


def body() -> dict:
    d = request.get_json(silent=True)
    return d if isinstance(d, dict) else {}


# ── Saneamiento ──────────────────────────────────────────────────
# El frontend inserta muchos campos con innerHTML sin escapar. Como defensa
# en profundidad contra XSS almacenado (p.ej. un invitado que se registra con
# nombre "<img onerror=...>") se eliminan '<' y '>' y caracteres de control
# de TODO texto libre que entra al sistema.
_CTRL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')


def clean(value, max_len: int = 500):
    if value is None:
        return None
    if not isinstance(value, str):
        value = str(value)
    value = _CTRL.sub('', value).replace('<', '').replace('>', '').strip()
    if not value:
        return None
    return value[:max_len]


def clean_email(value):
    v = clean(value, 254)
    return v.lower() if v else None


_HEX = re.compile(r'^#[0-9a-fA-F]{6}$')


def clean_color(value, default='#6366f1'):
    return value if isinstance(value, str) and _HEX.match(value) else default


def as_int01(value, default: int = 0) -> int:
    """Booleano como 0/1 (contrato que espera el frontend)."""
    if value is None:
        return default
    if isinstance(value, str):
        return 1 if value.strip().lower() in ('1', 'true', 'yes', 'on') else 0
    return 1 if value else 0


def as_number(value, default=0.0, field='amount'):
    if value is None or value == '':
        return default
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise ApiError('INVALID_NUMBER', f'{field} debe ser numérico')
    if n != n or n in (float('inf'), float('-inf')):
        raise ApiError('INVALID_NUMBER', f'{field} debe ser numérico')
    return n


def to_cents(value, field='amount', default=0) -> int:
    """Monto -> centavos enteros con Decimal (sin errores de punto flotante)."""
    from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
    if value is None or value == '':
        return default
    try:
        d = Decimal(str(value).strip().replace(',', ''))
    except (InvalidOperation, ValueError):
        raise ApiError('INVALID_NUMBER', f'{field} debe ser numérico')
    if not d.is_finite() or abs(d) > Decimal('1e12'):
        raise ApiError('INVALID_NUMBER', f'{field} fuera de rango')
    return int((d * 100).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def from_cents(cents) -> float:
    return round((cents or 0) / 100, 2)


def as_opt_int(value, field='value', minimum=None):
    if value is None or value == '':
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ApiError('INVALID_NUMBER', f'{field} debe ser entero')
    if minimum is not None and n < minimum:
        raise ApiError('INVALID_NUMBER', f'{field} debe ser >= {minimum}')
    return n


def arg_int(name: str, default: int, minimum: int = 0, maximum: int = 10000) -> int:
    try:
        n = int(request.args.get(name, default))
    except (TypeError, ValueError):
        n = default
    return max(minimum, min(maximum, n))


def choice(value, allowed, default):
    return value if value in allowed else default
