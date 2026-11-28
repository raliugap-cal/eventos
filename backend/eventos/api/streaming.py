from flask import Blueprint

from .. import db
from ..http import as_int01, body, clean, ok
from ..security import require_auth
from ..utils import now_iso

bp = Blueprint('streaming', __name__)

PROVIDERS = ('youtube', 'vimeo', 'custom')


def _url(v):
    v = clean(v, 1000)
    return v if v and v.startswith(('https://', 'http://')) else None


@bp.get('/events/<eid>/streaming')
@require_auth
def get_streaming(eid):
    db.tenant_event(eid)
    cfg = db.get_doc(db.sub(eid, 'config').document('streaming'))
    return ok({'streaming': {**cfg, 'event_id': eid} if cfg else None})


@bp.put('/events/<eid>/streaming')
@require_auth
def put_streaming(eid):
    db.tenant_event(eid)
    d = body()
    ref = db.sub(eid, 'config').document('streaming')
    cur = db.get_doc(ref) or {'created_at': now_iso()}
    cfg = {
        'provider': d.get('provider') if d.get('provider') in PROVIDERS else 'youtube',
        'stream_id': clean(d.get('stream_id'), 200),
        'embed_url': _url(d.get('embed_url')),  # sólo http(s): evita "javascript:" en iframes
        'is_live': as_int01(d.get('is_live'), 0),
        'recording_url': _url(d.get('recording_url')),
        'access_until': cur.get('access_until'), 'created_at': cur.get('created_at'),
    }
    ref.set(cfg)
    return ok({'streaming': {'id': 'streaming', 'event_id': eid, **cfg}})
