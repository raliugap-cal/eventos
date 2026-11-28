"""Entrega de imágenes desde Cloud Storage a través de la API (mismo origen).

- Miniaturas: cacheables por la CDN de Firebase Hosting (Cache-Control public),
  así la mayoría de las vistas no llegan a Cloud Run ni a Storage.
- Imagen completa: sólo con URL firmada (HMAC + expiración).
"""
from urllib.parse import quote

from flask import Blueprint, Response, request

from .. import db, media
from ..http import ApiError

bp = Blueprint('media', __name__)


def _photo(eid, pid):
    if not db.safe_id(eid) or not db.safe_id(pid):
        raise ApiError('NOT_FOUND', 'No encontrado', 404)
    p = db.get_doc(db.sub(eid, 'photos').document(pid))
    if not p:
        raise ApiError('NOT_FOUND', 'No encontrado', 404)
    return p


def _send(data: bytes | None, cache: str, filename: str | None = None):
    if data is None:
        raise ApiError('NOT_FOUND', 'No encontrado', 404)
    r = Response(data, mimetype='image/jpeg')
    r.headers['Cache-Control'] = cache
    if filename:
        safe = filename.replace('"', '').replace('\\', '')
        r.headers['Content-Disposition'] = f"attachment; filename=\"{safe}\"; filename*=UTF-8''{quote(filename)}"
    return r


@bp.get('/media/events/<eid>/photos/<pid>/thumb')
def thumb(eid, pid):
    p = _photo(eid, pid)
    return _send(media.store().get(p['thumb_path']), 'public, max-age=3600, s-maxage=86400')


@bp.get('/media/events/<eid>/photos/<pid>/full')
def full(eid, pid):
    a = request.args
    dl = a.get('dl', '')
    if not media.verify_full_sig(eid, pid, a.get('exp'), a.get('sig'), dl):
        raise ApiError('INVALID_SIGNATURE', 'Enlace inválido o expirado', 403)
    p = _photo(eid, pid)
    return _send(media.store().get(p['storage_path']), 'private, max-age=900', dl or None)
