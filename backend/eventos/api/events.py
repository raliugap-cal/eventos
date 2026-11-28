import json
from collections import Counter

from flask import Blueprint, g, request

from .. import db
from ..http import ApiError, as_opt_int, body, clean, ok
from ..security import require_auth, tenant_id
from ..utils import new_id, now_iso, slugify

bp = Blueprint('events', __name__)

_EVENT_TEXT = {'description': 5000, 'country': 2, 'city': 120, 'venue_name': 200,
               'venue_address': 300, 'timezone': 64}


def _settings_str(value, fallback='{}'):
    """`settings` se conserva como string JSON (contrato de la API v1)."""
    if value is None:
        return fallback
    if isinstance(value, str):
        try:
            json.loads(value)
            return value
        except ValueError:
            raise ApiError('INVALID_SETTINGS', 'settings debe ser JSON')
    return json.dumps(value, ensure_ascii=False)


def _check_dates(starts, ends):
    if not isinstance(starts, str) or not isinstance(ends, str) or len(starts) > 40 or len(ends) > 40:
        raise ApiError('INVALID_DATES', 'Fechas inválidas')
    if ends < starts:
        raise ApiError('INVALID_DATES', 'La fecha de fin debe ser posterior al inicio')


@bp.route('/events', methods=['GET'])
@require_auth
def list_events():
    status = request.args.get('status')
    search = (request.args.get('search') or '').strip().lower()
    events = db.list_docs(db.col('events').where(filter=db.where('tenant_id', '==', tenant_id())))
    events = [e for e in events if not e.get('deleted_at')]
    if status:
        events = [e for e in events if e.get('status') == status]
    if search:
        events = [e for e in events if search in (e.get('name') or '').lower()]
    events.sort(key=lambda e: e.get('starts_at') or '', reverse=True)

    # Conteos en paralelo con agregaciones (1 lectura por cada 1000 entradas de índice).
    counts = db.parallel([
        (lambda eid=e['id'], c=c: db.count(db.sub(eid, c)))
        for e in events for c in ('guests', 'checkins')
    ])
    for i, e in enumerate(events):
        e['guest_count'], e['checkin_count'] = counts[2 * i], counts[2 * i + 1]
    return ok({'events': events})


@bp.route('/events', methods=['POST'])
@require_auth
def create_event():
    d = body()
    name = clean(d.get('name'), 200)
    if not name or not d.get('starts_at') or not d.get('ends_at'):
        raise ApiError('MISSING_FIELDS', 'name, starts_at y ends_at requeridos')
    _check_dates(d['starts_at'], d['ends_at'])
    eid = new_id()
    now = now_iso()
    ev = {
        'tenant_id': tenant_id(), 'name': name, 'slug': slugify(name),
        'description': clean(d.get('description'), 5000), 'country': clean(d.get('country'), 2) or 'MX',
        'city': clean(d.get('city'), 120), 'venue_name': clean(d.get('venue_name'), 200),
        'venue_address': clean(d.get('venue_address'), 300),
        'starts_at': d['starts_at'], 'ends_at': d['ends_at'],
        'capacity': as_opt_int(d.get('capacity'), 'capacity', 0),
        'timezone': clean(d.get('timezone'), 64) or 'America/Mexico_City',
        'status': 'draft', 'settings': _settings_str(d.get('settings')),
        'created_by': g.user['id'], 'created_at': now, 'updated_at': now, 'deleted_at': None,
    }
    db.event_ref(eid).set(ev)
    return ok({'event': {'id': eid, **ev}}, 201)


@bp.route('/events/<eid>', methods=['GET'])
@require_auth
def get_event(eid):
    return ok({'event': db.tenant_event(eid)})


@bp.route('/events/<eid>', methods=['PUT'])
@require_auth
def update_event(eid):
    ev = db.tenant_event(eid)
    d = body()
    upd = {}
    if 'name' in d:
        name = clean(d.get('name'), 200)
        if not name:
            raise ApiError('MISSING_FIELDS', 'name requerido')
        upd['name'] = name
    for f, n in _EVENT_TEXT.items():
        if f in d:
            upd[f] = clean(d.get(f), n)
    for f in ('starts_at', 'ends_at'):
        if f in d and d[f]:
            upd[f] = d[f]
    _check_dates(upd.get('starts_at', ev.get('starts_at')), upd.get('ends_at', ev.get('ends_at')))
    if 'capacity' in d:
        upd['capacity'] = as_opt_int(d.get('capacity'), 'capacity', 0)
    if 'settings' in d:
        upd['settings'] = _settings_str(d.get('settings'), ev.get('settings') or '{}')
    upd['updated_at'] = now_iso()
    db.event_ref(eid).update(upd)
    return ok({'event': {**ev, **upd}})


@bp.route('/events/<eid>', methods=['DELETE'])
@require_auth
def delete_event(eid):
    db.tenant_event(eid)
    db.event_ref(eid).update({'deleted_at': now_iso()})  # borrado lógico
    return ok()


@bp.route('/events/<eid>/status', methods=['PATCH'])
@require_auth
def update_status(eid):
    ev = db.tenant_event(eid)
    status = body().get('status')
    if status not in db.EVENT_STATUSES:
        raise ApiError('INVALID_STATUS', 'Status inválido')
    now = now_iso()
    db.event_ref(eid).update({'status': status, 'updated_at': now})
    return ok({'event': {**ev, 'status': status, 'updated_at': now}})


@bp.route('/events/<eid>/stats', methods=['GET'])
@require_auth
def event_stats(eid):
    db.tenant_event(eid)
    guests = db.sub(eid, 'guests')
    zones = sorted(db.list_docs(db.sub(eid, 'zones')), key=lambda z: z.get('position') or 0)

    base = [
        lambda: db.count(guests),
        lambda: db.count(guests.where(filter=db.where('rsvp_status', '==', 'confirmed'))),
        lambda: db.count(db.sub(eid, 'checkins')),
        lambda: db.count(db.sub(eid, 'raffles').where(filter=db.where('status', '==', 'done'))),
        lambda: db.list_docs(db.sub(eid, 'checkins').order_by('checked_in_at', direction='DESCENDING').limit(10)),
        lambda: db.list_docs(guests.where(filter=db.where('has_allergies', '==', True)).select(['allergen_types'])),
    ]
    per_zone = []
    for z in zones:
        zq = guests.where(filter=db.where('zone_id', '==', z['id']))
        per_zone += [lambda zq=zq: db.count(zq),
                     lambda zq=zq: db.count(zq.where(filter=db.where('checked_in', '==', True)))]
    res = db.parallel(base + per_zone)
    total, confirmed, checked_in, raffles_done, recent, allergic = res[:6]
    for i, z in enumerate(zones):
        z['guest_count'], z['checked_in'] = res[6 + 2 * i], res[7 + 2 * i]

    recent = enrich_checkins(eid, recent, {z['id']: z for z in zones})
    allergy = Counter(t for g in allergic for t in (g.get('allergen_types') or []))
    allergy_summary = [{'allergen_type': k, 'count': v} for k, v in allergy.most_common()]
    return ok({'stats': {
        'total_guests': total, 'confirmed': confirmed, 'checked_in': checked_in,
        'attendance_rate': round(checked_in / total * 100) if total else 0,
        'raffles_done': raffles_done, 'zones': zones,
        'recent_checkins': recent, 'allergy_summary': allergy_summary,
    }})


def enrich_checkins(eid, checkins, zones):
    """Une check-ins con datos actuales del invitado (lectura batch, sin N+1)."""
    guests = db.get_many(db.sub(eid, 'guests').document(c['guest_id']) for c in checkins)
    out = []
    for c in checkins:
        gst = guests.get(c['guest_id']) or {}
        zone = zones.get(gst.get('zone_id')) or {}
        out.append({
            'id': c.get('checkin_id', c['id']), 'guest_id': c['guest_id'], 'event_id': eid,
            'qr_code_id': c.get('qr_token'), 'checked_in_at': c.get('checked_in_at'),
            'checked_in_by': c.get('checked_in_by'), 'device_id': c.get('device_id'),
            'method': c.get('method'),
            'first_name': gst.get('first_name', c.get('first_name')),
            'last_name': gst.get('last_name', c.get('last_name')),
            'guest_type': gst.get('guest_type'), 'email': gst.get('email'),
            'zone_name': zone.get('name'),
        })
    return out
