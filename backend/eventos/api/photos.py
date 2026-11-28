import logging

from flask import Blueprint, g, request

from .. import db, media
from ..http import ApiError, as_int01, as_opt_int, body, clean, clean_color, ok
from ..security import require_auth, tenant_id
from ..utils import new_id, now_iso

bp = Blueprint('photos', __name__)
log = logging.getLogger('eventos.photos')

_LIST_FIELDS = ('filename', 'caption', 'mime_type', 'file_size', 'width', 'height', 'is_public',
                'sort_order', 'created_at', 'download_count')


def serialize_photo(eid, p, full=False):
    out = {k: p.get(k) for k in _LIST_FIELDS}
    out['id'] = p['id']
    out['thumb_data'] = media.thumb_url(eid, p['id'])  # URL (antes: base64 incrustado)
    if full:
        out['image_data'] = media.signed_full_url(eid, p['id'])
        out['event_id'] = eid
    return out


def _photos(eid):
    ps = db.list_docs(db.sub(eid, 'photos'))
    ps.sort(key=lambda p: (p.get('sort_order') or 0, p.get('created_at') or ''))
    return ps


@bp.get('/events/<eid>/photos')
@require_auth
def list_photos(eid):
    db.tenant_event(eid)
    photos = [serialize_photo(eid, p) for p in _photos(eid)]
    return ok({'photos': photos, 'total': len(photos)})


@bp.post('/events/<eid>/photos')
@require_auth
def upload_photos(eid):
    db.tenant_event(eid)
    files = [f for f in request.files.getlist('photos') if f and f.filename]
    if not files:
        raise ApiError('NO_FILES', 'Se requieren archivos de imagen')
    caption = clean(request.form.get('caption'), 500)
    max_bytes = _max_photo_bytes()
    last = db.list_docs(db.sub(eid, 'photos').order_by('sort_order', direction='DESCENDING').limit(1))
    order = (last[0].get('sort_order') or 0) if last else 0
    store = media.store()
    uploaded, rejected = [], []
    for f in files:
        name = clean(f.filename, 200) or 'foto.jpg'
        if not (f.mimetype or '').startswith('image/'):
            rejected.append({'filename': name, 'reason': 'NOT_IMAGE'})
            continue
        raw = f.read(max_bytes + 1)
        if len(raw) > max_bytes:
            rejected.append({'filename': name, 'reason': 'TOO_LARGE'})
            continue
        try:
            full, thumb, w, h = media.process_photo(raw)
        except media.ImageError:
            rejected.append({'filename': name, 'reason': 'INVALID_IMAGE'})
            continue
        pid = new_id()
        full_path, thumb_path = media.photo_paths(tenant_id(), eid, pid)
        store.put(full_path, full, 'image/jpeg')
        store.put(thumb_path, thumb, 'image/jpeg')
        order += 1
        doc = {'tenant_id': tenant_id(), 'filename': name, 'caption': caption, 'storage_path': full_path,
               'thumb_path': thumb_path, 'mime_type': 'image/jpeg', 'file_size': len(full), 'width': w,
               'height': h, 'is_public': 1, 'sort_order': order, 'download_count': 0,
               'uploaded_by': g.user['id'], 'created_at': now_iso()}
        db.sub(eid, 'photos').document(pid).set(doc)
        uploaded.append({'id': pid, 'filename': name, 'thumb': media.thumb_url(eid, pid), 'width': w, 'height': h})
    if not uploaded:
        raise ApiError('UPLOAD_FAILED', 'No se pudieron procesar las imágenes')
    return ok({'uploaded': uploaded, 'count': len(uploaded), 'rejected': rejected}, 201)


def _max_photo_bytes():
    from flask import current_app
    return current_app.config['APP'].max_photo_mb * 1024 * 1024


@bp.get('/events/<eid>/photos/stats')
@require_auth
def photo_stats(eid):
    db.tenant_event(eid)
    photos = _photos(eid)
    top = sorted(photos, key=lambda p: p.get('download_count') or 0, reverse=True)[:10]
    return ok({'total_photos': len(photos),
               'total_downloads': sum(p.get('download_count') or 0 for p in photos),
               'top_photos': [{'id': p['id'], 'filename': p.get('filename'), 'caption': p.get('caption'),
                               'thumb_data': media.thumb_url(eid, p['id']),
                               'download_count': p.get('download_count') or 0} for p in top]})


def _photo_or_404(eid, pid):
    ref = db.doc_in(db.sub(eid, 'photos'), pid)
    p = db.get_doc(ref)
    if not p:
        raise ApiError('NOT_FOUND', 'Foto no encontrada', 404)
    return ref, p


@bp.get('/events/<eid>/photos/<pid>')
@require_auth
def get_photo(eid, pid):
    db.tenant_event(eid)
    _, p = _photo_or_404(eid, pid)
    return ok({'photo': serialize_photo(eid, p, full=True)})


@bp.put('/events/<eid>/photos/<pid>')
@require_auth
def update_photo(eid, pid):
    db.tenant_event(eid)
    ref, p = _photo_or_404(eid, pid)
    d = body()
    upd = {}
    if 'caption' in d:
        upd['caption'] = clean(d.get('caption'), 500)
    if 'is_public' in d:
        upd['is_public'] = as_int01(d.get('is_public'), 1)
    if 'sort_order' in d:  # el original reseteaba sort_order a 0 si no venía
        upd['sort_order'] = as_opt_int(d.get('sort_order'), 'sort_order') or 0
    if upd:
        ref.update(upd)
    return ok({'photo': serialize_photo(eid, {**p, **upd})})


@bp.delete('/events/<eid>/photos/<pid>')
@require_auth
def delete_photo(eid, pid):
    db.tenant_event(eid)
    ref, p = _photo_or_404(eid, pid)
    ref.delete()
    store = media.store()
    for path in (p.get('storage_path'), p.get('thumb_path')):
        if path:
            try:
                store.delete(path)
            except Exception:  # el doc ya no existe; un objeto huérfano no rompe nada
                log.exception('No se pudo borrar %s', path)
    return ok()


@bp.put('/events/<eid>/gallery-settings')
@require_auth
def gallery_settings(eid):
    db.tenant_event(eid)
    d = body()
    ref = db.sub(eid, 'config').document('gallery')
    cur = db.get_doc(ref) or {}
    s = {'cover_photo': cur.get('cover_photo'), 'gallery_title': clean(d.get('gallery_title'), 200),
         'gallery_desc': clean(d.get('gallery_desc'), 2000),
         'show_on_landing': as_int01(d.get('show_on_landing'), 1),
         'primary_color': clean_color(d.get('primary_color'), '#c9a84c'), 'updated_at': now_iso()}
    ref.set(s)
    # Copia desnormalizada en el evento para que la landing pública no lea N docs.
    db.event_ref(eid).update({'show_on_landing': s['show_on_landing']})
    return ok({'settings': {'event_id': eid, **s}})

