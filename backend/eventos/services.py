"""Lógica de dominio compartida entre módulos de la API."""
from . import db
from .http import ApiError, clean, clean_email
from .qr import new_token
from .utils import new_id, now_iso, search_keywords

RSVP_STATUSES = ('pending', 'confirmed', 'declined', 'waitlist')
INTERNAL_GUEST_FIELDS = ('search_keywords', 'has_allergies', 'allergen_types', 'checked_in', 'tenant_id',
                         'seat', 'public_email_lock')


def parse_allergies(items) -> list:
    out = []
    for a in (items or [])[:30]:
        if not isinstance(a, dict):
            continue
        t = clean(a.get('allergen_type'), 60)
        if t:
            out.append({'id': new_id(), 'allergen_type': t,
                        'severity': clean(a.get('severity'), 30) or 'intolerance',
                        'notes': clean(a.get('notes'), 500), 'created_at': now_iso()})
    return out


def allergy_index(allergies: list) -> dict:
    types = sorted({a['allergen_type'] for a in allergies})
    return {'has_allergies': bool(types), 'allergen_types': types}


def guest_search_fields(g: dict) -> dict:
    return {'search_keywords': search_keywords(g.get('first_name'), g.get('last_name'), g.get('email'))}


def validate_zone(eid: str, zone_id):
    if not zone_id:
        return None
    if not db.safe_id(zone_id) or not db.sub(eid, 'zones').document(zone_id).get().exists:
        raise ApiError('INVALID_ZONE', 'La zona no pertenece al evento')
    return zone_id


def build_guest(d: dict, *, zone_id=None, rsvp_default='pending', import_batch_id=None) -> dict:
    first = clean(d.get('first_name'), 100)
    if not first:
        raise ApiError('MISSING_FIELDS', 'first_name requerido')
    rsvp = d.get('rsvp_status') if d.get('rsvp_status') in RSVP_STATUSES else rsvp_default
    allergies = parse_allergies(d.get('allergies'))
    now = now_iso()
    g = {
        'zone_id': zone_id, 'first_name': first,
        'last_name': clean(d.get('last_name'), 100), 'email': clean_email(d.get('email')),
        'phone': clean(d.get('phone'), 40), 'group_name': clean(d.get('group_name'), 120),
        'guest_type': clean(d.get('guest_type'), 30) or 'general', 'rsvp_status': rsvp,
        'rsvp_at': now if rsvp != 'pending' else None,
        'dietary_notes': clean(d.get('dietary_notes'), 1000),
        'metadata': d.get('metadata') if isinstance(d.get('metadata'), dict) else {},
        'import_batch_id': import_batch_id, 'created_at': now, 'updated_at': now,
        'allergies': allergies, 'checked_in': False, 'checked_in_at': None,
        'seat': None,  # explícito: permite contar invitados sin asiento (ver registro público)
    }
    g.update(allergy_index(allergies))
    g.update(guest_search_fields(g))
    return g


def qr_doc(gid: str, eid: str, tid: str, expires_at) -> tuple[str, dict]:
    token = new_token()
    return token, {'guest_id': gid, 'event_id': eid, 'tenant_id': tid, 'is_used': 0,
                   'used_at': None, 'expires_at': expires_at, 'version': 1, 'created_at': now_iso()}


def write_new_guest(writer, eid: str, ev: dict, gid: str, guest: dict) -> str:
    """Escribe invitado + token QR con el mismo writer (batch o transacción)."""
    token, qr = qr_doc(gid, eid, ev['tenant_id'], ev.get('ends_at'))
    guest['qr_token'] = token
    writer.set(db.sub(eid, 'guests').document(gid), guest)
    writer.set(db.col('qr_tokens').document(token), qr)
    return token


def serialize_guest(g: dict, zones: dict | None = None) -> dict:
    out = db.without(g, *INTERNAL_GUEST_FIELDS)
    if zones is not None:
        z = zones.get(g.get('zone_id')) or {}
        out['zone_name'] = z.get('name')
        out['zone_color'] = z.get('color_hex')
    return out
