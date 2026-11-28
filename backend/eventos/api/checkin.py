"""Check-in. Garantía clave: un invitado entra UNA sola vez aunque dos
escáneres lean el mismo QR al mismo tiempo. El original hacía
"SELECT y luego INSERT" (condición de carrera). Aquí el check-in vive en
events/{eid}/checkins/{guestId} y se crea dentro de una transacción."""
from flask import Blueprint, g, jsonify
from google.api_core.exceptions import AlreadyExists, Conflict, NotFound

from .. import db
from ..clients import fs
from ..http import ApiError, arg_int, body, clean, ok
from ..qr import extract_token, qr_data_uri
from ..security import require_auth, tenant_id
from ..utils import full_name, new_id, now_iso
from .events import enrich_checkins

bp = Blueprint('checkin', __name__)


def _fail(reason, message, status, **extra):
    # Incluye 'reason' (formato v1) y 'error.code' (lo que lee el frontend).
    return jsonify({'ok': False, 'reason': reason, 'message': message,
                    'error': {'code': reason, 'message': message}, **extra}), status


def _do_checkin(eid, gid, *, qr_token=None, method='qr', device_id=None):
    """Garantía de unicidad SIN locks: `create()` del doc checkins/{guestId}
    falla si ya existe, y el batch es atómico (si falla, no se escribe nada).
    Con transacciones, 8 escaneos simultáneos agotaban reintentos (error 500)."""
    guest_ref = db.sub(eid, 'guests').document(gid)
    checkin_ref = db.sub(eid, 'checkins').document(gid)
    qr_ref = db.col('qr_tokens').document(qr_token) if qr_token else None
    guest = db.get_doc(guest_ref)
    if not guest:
        return 'GUEST_NOT_FOUND', None
    if qr_ref is not None:
        qr = db.get_doc(qr_ref)
        if not qr:
            return 'GUEST_NOT_FOUND', None
        if qr.get('is_used'):
            return 'ALREADY_USED', db.get_doc(checkin_ref)
    now = now_iso()
    cid = new_id()
    batch = fs().batch()
    batch.create(checkin_ref, {'checkin_id': cid, 'guest_id': gid, 'qr_token': qr_token,
                               'checked_in_at': now, 'checked_in_by': g.user['id'],
                               'device_id': clean(device_id, 100), 'method': method,
                               'first_name': guest.get('first_name'), 'last_name': guest.get('last_name')})
    batch.update(guest_ref, {'checked_in': True, 'checked_in_at': now})
    if qr_ref is not None:
        batch.update(qr_ref, {'is_used': 1, 'used_at': now})
    try:
        batch.commit()
    except (AlreadyExists, Conflict):
        return ('ALREADY_USED' if qr_ref is not None else 'ALREADY_CHECKED_IN'), db.get_doc(checkin_ref)
    except NotFound:  # invitado o token borrado en paralelo
        return 'GUEST_NOT_FOUND', None
    return 'OK', {'checkin_id': cid, 'guest': guest}


@bp.post('/checkin/scan')
@require_auth
def scan():
    d = body()
    token = extract_token(d.get('token') or '')
    if not token:
        return _fail('INVALID_TOKEN', 'QR no válido', 404)
    qr = db.get_doc(db.col('qr_tokens').document(token))
    # Un QR de otro tenant se reporta como inválido (no se filtra su existencia).
    if not qr or qr.get('tenant_id') != tenant_id():
        return _fail('INVALID_TOKEN', 'QR no válido', 404)
    eid, gid = qr['event_id'], qr['guest_id']
    ev = db.get_doc(db.event_ref(eid))
    if not ev or ev.get('deleted_at'):
        return _fail('INVALID_TOKEN', 'QR no válido', 404)
    status, data = _do_checkin(eid, gid, qr_token=token, method='qr', device_id=d.get('device_id'))
    if status == 'GUEST_NOT_FOUND':
        return _fail('INVALID_TOKEN', 'QR no válido', 404)
    if status == 'ALREADY_USED':
        return _fail('ALREADY_USED', 'QR ya utilizado', 409, checked_in_at=(data or {}).get('checked_in_at'))
    if status == 'ALREADY_CHECKED_IN':
        return _fail('ALREADY_CHECKED_IN', 'Ya hizo check-in', 409, checked_in_at=(data or {}).get('checked_in_at'))
    guest = data['guest']
    zone = db.get_doc(db.sub(eid, 'zones').document(guest['zone_id'])) if guest.get('zone_id') else None
    return ok({'ok': True, 'message': '¡Bienvenido!', 'checkin_id': data['checkin_id'], 'event_id': eid,
               'guest': {'id': gid, 'name': full_name(guest), 'guest_type': guest.get('guest_type'),
                         'zone': (zone or {}).get('name'), 'zone_color': (zone or {}).get('color_hex'),
                         'dietary_notes': guest.get('dietary_notes'),
                         'allergies': guest.get('allergies') or []}})


@bp.post('/checkin/manual')
@require_auth
def manual():
    d = body()
    gid, eid = d.get('guest_id'), d.get('event_id')
    if not gid or not eid:
        raise ApiError('MISSING_FIELDS', 'guest_id y event_id requeridos')
    db.tenant_event(eid)  # el original no validaba tenant
    if not db.safe_id(gid):
        return _fail('GUEST_NOT_FOUND', 'Invitado no encontrado', 404)
    status, data = _do_checkin(eid, gid, method='manual', device_id=d.get('device_id'))
    if status == 'GUEST_NOT_FOUND':
        return _fail('GUEST_NOT_FOUND', 'Invitado no encontrado', 404)
    if status in ('ALREADY_CHECKED_IN', 'ALREADY_USED'):
        return _fail('ALREADY_CHECKED_IN', 'Ya hizo check-in', 409)
    guest = data['guest']
    zone = db.get_doc(db.sub(eid, 'zones').document(guest['zone_id'])) if guest.get('zone_id') else None
    return ok({'ok': True, 'checkin_id': data['checkin_id'],
               'guest': {'id': gid, 'name': full_name(guest), 'zone': (zone or {}).get('name')}})


@bp.get('/checkin/validate/<token>')
def validate(token):
    """Público: lo usa la página del invitado (acceso.html) con su token."""
    token = extract_token(token)
    qr = db.get_doc(db.col('qr_tokens').document(token)) if token else None
    if not qr:
        return jsonify({'valid': False, 'reason': 'INVALID_TOKEN'}), 404
    eid, gid = qr['event_id'], qr['guest_id']
    ev = db.get_doc(db.event_ref(eid))
    guest = db.get_doc(db.sub(eid, 'guests').document(gid))
    if not ev or ev.get('deleted_at') or not guest:
        return jsonify({'valid': False, 'reason': 'INVALID_TOKEN'}), 404
    zone = db.get_doc(db.sub(eid, 'zones').document(guest['zone_id'])) if guest.get('zone_id') else None
    return ok({'valid': True, 'is_used': bool(qr.get('is_used')), 'event_id': eid,
               'guest_name': full_name(guest), 'event_name': ev.get('name'), 'venue': ev.get('venue_name'),
               'starts_at': ev.get('starts_at'), 'zone': (zone or {}).get('name'),
               'allergies': [a['allergen_type'] for a in guest.get('allergies') or []],
               'checked_in_at': guest.get('checked_in_at')})


@bp.get('/checkin/qr-image/<token>')
def qr_image(token):
    token = extract_token(token)
    if not token or not db.col('qr_tokens').document(token).get().exists:
        raise ApiError('NOT_FOUND', 'QR no encontrado', 404)
    return ok({'image_data': qr_data_uri(token)})


@bp.get('/checkin/event/<eid>')
@require_auth
def list_checkins(eid):
    db.tenant_event(eid)  # el original exponía check-ins de cualquier tenant
    limit, offset = arg_int('limit', 50, 1, 500), arg_int('offset', 0, 0, 10 ** 6)
    q = db.sub(eid, 'checkins').order_by('checked_in_at', direction='DESCENDING').offset(offset).limit(limit)
    rows = enrich_checkins(eid, db.list_docs(q), db.zones_map(eid))
    return ok({'checkins': rows, 'total': db.count(db.sub(eid, 'checkins'))})

