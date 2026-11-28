from flask import Blueprint

from .. import db
from ..http import ApiError, as_int01, as_opt_int, body, clean, ok
from ..security import require_auth
from ..utils import new_id, now_iso

bp = Blueprint('schedule', __name__)


def _fields(d, cur=None):
    cur = cur or {}
    title = clean(d.get('title'), 200) if 'title' in d else cur.get('title')
    starts = d.get('starts_at') if 'starts_at' in d else cur.get('starts_at')
    if not title or not starts or not isinstance(starts, str):
        raise ApiError('MISSING_FIELDS', 'title y starts_at requeridos')
    ends = d.get('ends_at') if 'ends_at' in d else cur.get('ends_at')
    return {
        'title': title, 'starts_at': starts[:40], 'ends_at': ends[:40] if isinstance(ends, str) and ends else None,
        'description': clean(d.get('description'), 2000) if 'description' in d else cur.get('description'),
        'type': (clean(d.get('type'), 30) or 'act') if 'type' in d else cur.get('type', 'act'),
        'is_public': as_int01(d.get('is_public'), 1) if 'is_public' in d else cur.get('is_public', 1),
        'notify_before_min': (as_opt_int(d.get('notify_before_min'), 'notify_before_min', 0) or 15)
        if 'notify_before_min' in d else cur.get('notify_before_min', 15),
    }


def _sorted(items):
    return sorted(items, key=lambda s: s.get('starts_at') or '')


@bp.get('/events/<eid>/schedule')
@require_auth
def list_schedule(eid):
    db.tenant_event(eid)
    return ok({'schedule': _sorted(db.list_docs(db.sub(eid, 'schedule')))})


@bp.post('/events/<eid>/schedule')
@require_auth
def create_item(eid):
    db.tenant_event(eid)
    item = {**_fields(body()), 'event_id': eid, 'notification_sent': 0, 'notified_at': None, 'created_at': now_iso()}
    sid = new_id()
    db.sub(eid, 'schedule').document(sid).set(item)
    return ok({'item': {'id': sid, **item}}, 201)


@bp.put('/events/<eid>/schedule/<sid>')
@require_auth
def update_item(eid, sid):
    db.tenant_event(eid)
    ref = db.doc_in(db.sub(eid, 'schedule'), sid)
    cur = db.get_doc(ref)
    if not cur:
        raise ApiError('NOT_FOUND', 'Elemento no encontrado', 404)
    upd = _fields(body(), cur)
    ref.update(upd)
    return ok({'item': {**cur, **upd}})


@bp.delete('/events/<eid>/schedule/<sid>')
@require_auth
def delete_item(eid, sid):
    db.tenant_event(eid)
    db.doc_in(db.sub(eid, 'schedule'), sid).delete()
    return ok()
