from flask import Blueprint

from .. import db
from ..http import ApiError, as_opt_int, body, clean, clean_color, ok
from ..security import require_auth
from ..utils import new_id, now_iso

bp = Blueprint('zones', __name__)


@bp.get('/events/<eid>/zones')
@require_auth
def list_zones(eid):
    db.tenant_event(eid)
    zones = sorted(db.list_docs(db.sub(eid, 'zones')), key=lambda z: (z.get('position') or 0, z.get('created_at') or ''))
    guests = db.sub(eid, 'guests')
    counts = db.parallel([
        f for z in zones for f in (
            lambda zid=z['id']: db.count(guests.where(filter=db.where('zone_id', '==', zid))),
            lambda zid=z['id']: db.count(guests.where(filter=db.where('zone_id', '==', zid))
                                          .where(filter=db.where('checked_in', '==', True))),
        )
    ])
    for i, z in enumerate(zones):
        z['guest_count'], z['checked_in'] = counts[2 * i], counts[2 * i + 1]
        z['event_id'] = eid
    return ok({'zones': zones})


def _zone_fields(d, current=None):
    current = current or {}
    name = clean(d.get('name'), 100) if 'name' in d else current.get('name')
    if not name:
        raise ApiError('MISSING_FIELDS', 'name requerido')
    return {
        'name': name,
        'type': clean(d.get('type'), 30) or 'general' if 'type' in d else current.get('type', 'general'),
        'capacity': as_opt_int(d.get('capacity'), 'capacity', 0) if 'capacity' in d else current.get('capacity'),
        'color_hex': clean_color(d.get('color_hex')) if 'color_hex' in d else current.get('color_hex', '#6366f1'),
        'position': (as_opt_int(d.get('position'), 'position') or 0) if 'position' in d else current.get('position', 0),
    }


@bp.post('/events/<eid>/zones')
@require_auth
def create_zone(eid):
    db.tenant_event(eid)
    zone = {**_zone_fields(body()), 'created_at': now_iso()}
    zid = new_id()
    db.sub(eid, 'zones').document(zid).set(zone)
    return ok({'zone': {'id': zid, 'event_id': eid, **zone}}, 201)


@bp.put('/events/<eid>/zones/<zid>')
@require_auth
def update_zone(eid, zid):
    db.tenant_event(eid)
    ref = db.doc_in(db.sub(eid, 'zones'), zid)
    cur = db.get_doc(ref)
    if not cur:
        raise ApiError('NOT_FOUND', 'Zona no encontrada', 404)
    upd = _zone_fields(body(), cur)  # actualización parcial (el original ponía NULL lo omitido)
    ref.update(upd)
    return ok({'zone': {**cur, **upd, 'event_id': eid}})


@bp.delete('/events/<eid>/zones/<zid>')
@require_auth
def delete_zone(eid, zid):
    db.tenant_event(eid)
    ref = db.doc_in(db.sub(eid, 'zones'), zid)
    if db.count(db.sub(eid, 'guests').where(filter=db.where('zone_id', '==', zid))):
        raise ApiError('ZONE_HAS_GUESTS', 'La zona tiene invitados asignados', 409)
    ref.delete()
    return ok()
