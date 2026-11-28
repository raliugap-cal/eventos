"""Rutas públicas (sin login): landing, página del evento, registro de
invitados y galería protegida por el token QR del invitado."""
import secrets

from flask import Blueprint, request
from google.api_core.exceptions import AlreadyExists, Conflict

from .. import db, media, ratelimit, services
from ..clients import fs
from ..http import ApiError, body, clean, ok
from ..qr import extract_token, qr_data_uri
from ..utils import new_id, now_iso

bp = Blueprint('public', __name__)

PUBLIC_EVENT_FIELDS = ('id', 'name', 'slug', 'description', 'country', 'city', 'venue_name', 'venue_address',
                       'starts_at', 'ends_at', 'capacity', 'status', 'timezone')


def _public_fields(ev):
    # El original devolvía TODAS las columnas (tenant_id, created_by, settings...).
    return {k: ev.get(k) for k in PUBLIC_EVENT_FIELDS}


def _cached(resp, seconds=60):
    """Permite que la CDN de Firebase Hosting cachee la respuesta (ahorra lecturas)."""
    r, status = resp
    r.headers['Cache-Control'] = f'public, max-age={seconds}, s-maxage={seconds * 2}'
    return r, status


def _public_photos_q(eid):
    return db.sub(eid, 'photos').where(filter=db.where('is_public', '==', 1))


def _require_event(id_or_slug, require_public=True):
    ev = db.public_event(id_or_slug, require_public)
    if not ev:
        raise ApiError('NOT_FOUND', 'Evento no disponible', 404)
    return ev


@bp.get('/public/events')
def landing_events():
    events = db.list_docs(db.col('events').where(filter=db.where('status', 'in', db.PUBLIC_STATUSES)))
    events = [e for e in events if not e.get('deleted_at') and e.get('show_on_landing', 1)]
    events.sort(key=lambda e: e.get('starts_at') or '', reverse=True)
    events = events[:100]
    galleries = dict(zip([e['id'] for e in events], db.parallel([
        (lambda eid=e['id']: db.get_doc(db.sub(eid, 'config').document('gallery'))) for e in events])))
    stats = db.parallel([
        f for e in events for f in (
            lambda eid=e['id']: db.count(_public_photos_q(eid)),
            lambda eid=e['id']: db.list_docs(_public_photos_q(eid).order_by('sort_order').limit(1).select([])),
        )
    ])
    out = []
    for i, e in enumerate(events):
        gal = galleries.get(e['id']) or {}
        cover = stats[2 * i + 1]
        out.append({**{k: e.get(k) for k in ('id', 'name', 'slug', 'description', 'city', 'country',
                                              'venue_name', 'starts_at', 'ends_at', 'status')},
                    'gallery_title': gal.get('gallery_title'), 'gallery_desc': gal.get('gallery_desc'),
                    'primary_color': gal.get('primary_color'), 'show_on_landing': e.get('show_on_landing', 1),
                    'photo_count': stats[2 * i],
                    'cover_thumb': media.thumb_url(e['id'], cover[0]['id']) if cover else None})
    return _cached(ok({'events': out}))


@bp.get('/public/events/<id_or_slug>')
def event_detail(id_or_slug):
    ev = _require_event(id_or_slug)
    gal = db.get_doc(db.sub(ev['id'], 'config').document('gallery')) or {}
    return _cached(ok({'event': {**_public_fields(ev), 'gallery_title': gal.get('gallery_title'),
                                 'gallery_desc': gal.get('gallery_desc'), 'primary_color': gal.get('primary_color'),
                                 'cover_photo': gal.get('cover_photo'),
                                 'photo_count': db.count(_public_photos_q(ev['id']))}}), 30)


@bp.get('/events/public/<eid>')
def event_basic(eid):
    return _cached(ok({'event': _public_fields(_require_event(eid))}), 30)


_MAX_SEAT_ATTEMPTS = 300


def _register_lock_free(ev, gid, guest) -> str:
    """Registro con capacidad y email únicos SIN transacciones ni locks.

    - Capacidad: cada registro público ocupa un "asiento" events/{e}/seats/{n}
      (n = 1..capacity) creado con `create()`, que falla si ya existe. El asiento
      va en el MISMO batch que el invitado: o se escribe todo o nada. Por tanto
      nunca hay más asientos que la capacidad, aunque lleguen cientos a la vez.
    - Email: lock events/{e}/public_emails/{email} con `create()` en el batch.

    Por qué no una transacción: con registros simultáneos, la lectura+escritura
    del mismo documento provocó deadlocks (20 s de espera y rechazos masivos)
    en las pruebas. `create()` resuelve el conflicto al instante.
    """
    eid = ev['id']
    guests = db.sub(eid, 'guests')
    email = guest['email']
    # Duplicado contra cualquier invitado existente (también los del organizador).
    if email and db.count(guests.where(filter=db.where('email', '==', email))):
        raise ApiError('DUPLICATE_EMAIL', 'Ya existe un registro con este email', 409)
    lock_ref = db.sub(eid, 'public_emails').document(email) if email and db.safe_id_email(email) else None

    capacity = int(ev.get('capacity') or 0)
    seats = db.sub(eid, 'seats')

    def candidates():
        if not capacity:
            yield None
            return
        total = db.count(guests)
        if total >= capacity:
            return
        # Invitados sin asiento (creados por el organizador o importados) también
        # consumen cupo: los asientos válidos son 1..(capacidad - sin_asiento).
        seatless = db.count(guests.where(filter=db.where('seat', '==', None)))
        limit = capacity - seatless
        seated = total - seatless
        linear = list(range(seated + 1, limit + 1))
        head = linear[:20]
        secrets.SystemRandom().shuffle(head)  # dispersa colisiones en ráfagas
        tried = set()
        for n in head + linear[20:]:
            tried.add(n)
            yield n
        taken = {s.id for s in seats.select([]).stream()}  # huecos por invitados borrados
        for n in range(1, limit + 1):
            if n not in tried and str(n) not in taken:
                yield n

    for attempt, seat in enumerate(candidates()):
        if attempt >= _MAX_SEAT_ATTEMPTS:
            raise ApiError('BUSY', 'Mucha demanda en este momento, intenta de nuevo', 409)
        g = dict(guest)
        batch = fs().batch()
        if lock_ref is not None:
            batch.create(lock_ref, {'guest_id': gid, 'created_at': now_iso()})
            g['public_email_lock'] = email
        if seat is not None:
            batch.create(seats.document(str(seat)), {'guest_id': gid, 'created_at': now_iso()})
            g['seat'] = seat
        token = services.write_new_guest(batch, eid, ev, gid, g)
        try:
            batch.commit()
            guest.update(g)
            return token
        except (AlreadyExists, Conflict):
            if lock_ref is not None and lock_ref.get().exists:
                raise ApiError('DUPLICATE_EMAIL', 'Ya existe un registro con este email', 409)
            if seat is None:
                raise
            continue  # asiento tomado por otro registro simultáneo: probar el siguiente
    raise ApiError('EVENT_FULL', 'El evento ha alcanzado su capacidad máxima', 409)


@bp.post('/events/public/<eid>/register')
def register(eid):
    ratelimit.limit_by_ip('public_register', 30, 600)
    ev = db.public_event(eid)
    if not ev:
        raise ApiError('NOT_FOUND', 'Evento no disponible para registro', 404)
    d = body()
    diet = ' · '.join(x for x in (clean(d.get('diet_type'), 100), clean(d.get('dietary_notes'), 800)) if x) or None
    data = {**d, 'dietary_notes': diet, 'guest_type': 'general'}
    # El invitado NO elige zona, tipo, ni metadata (el original confiaba en el cliente).
    data.pop('zone_id', None)
    data.pop('metadata', None)
    guest = services.build_guest(data, rsvp_default='confirmed')
    guest['rsvp_at'] = now_iso()
    gid = new_id()
    token = _register_lock_free(ev, gid, guest)
    return ok({'guest': {'id': gid, 'first_name': guest['first_name'], 'last_name': guest['last_name'],
                         'email': guest['email'], 'rsvp_status': guest['rsvp_status']},
               'qr_token': token, 'qr_image': qr_data_uri(token)}, 201)


@bp.get('/events/public/<eid>/guests/<gid>/qr')
def guest_qr(eid, gid):
    ev = db.public_event(eid, require_public=False)
    if not ev or not db.safe_id(gid):
        raise ApiError('NOT_FOUND', 'No encontrado', 404)
    gst = db.get_doc(db.sub(ev['id'], 'guests').document(gid))
    qr = db.get_doc(db.col('qr_tokens').document(gst['qr_token'])) if gst and gst.get('qr_token') else None
    if not qr:
        raise ApiError('NOT_FOUND', 'No encontrado', 404)
    return ok({'qr': {'token': qr['id'], 'image_data': qr_data_uri(qr['id']), 'is_used': qr.get('is_used', 0)}})


@bp.get('/events/public/<eid>/schedule')
def public_schedule(eid):
    ev = _require_event(eid)
    items = [s for s in db.list_docs(db.sub(ev['id'], 'schedule')) if s.get('is_public', 1)]
    items.sort(key=lambda s: s.get('starts_at') or '')
    fields = ('id', 'title', 'description', 'type', 'starts_at', 'ends_at', 'is_public')
    return _cached(ok({'schedule': [{k: s.get(k) for k in fields} for s in items]}), 30)


@bp.get('/events/public/<eid>/streaming')
def public_streaming(eid):
    ev = _require_event(eid)
    cfg = db.get_doc(db.sub(ev['id'], 'config').document('streaming'))
    fields = ('provider', 'stream_id', 'embed_url', 'is_live', 'recording_url')
    return _cached(ok({'streaming': {k: cfg.get(k) for k in fields} if cfg else None}), 15)


def _guest_from_token(ev):
    token = extract_token(request.args.get('t', ''))
    if not token:
        return None, None
    qr = db.get_doc(db.col('qr_tokens').document(token))
    if not qr or qr.get('event_id') != ev['id']:
        return token, None
    return token, qr


@bp.get('/public/events/<eid>/gallery')
def public_gallery(eid):
    ev = _require_event(eid)
    token, qr = _guest_from_token(ev)
    q = _public_photos_q(ev['id']).order_by('sort_order')
    fields = ('filename', 'caption', 'width', 'height', 'sort_order', 'file_size')

    def ser(p):
        return {'id': p['id'], **{k: p.get(k) for k in fields}, 'thumb_data': media.thumb_url(ev['id'], p['id'])}

    if not qr:
        # Sin token válido: vista previa de 3 fotos (igual que v1), pero con el
        # total real para que la UI muestre "N fotos disponibles".
        preview = [ser(p) for p in db.list_docs(q.limit(3))]
        return ok({'photos': preview, 'total_count': db.count(_public_photos_q(ev['id'])),
                   'preview_only': True, 'requires_token': True, 'invalid_token': bool(token)})
    photos = [ser(p) for p in db.list_docs(q)]
    return ok({'photos': photos, 'total_count': len(photos), 'preview_only': False, 'guest_id': qr['guest_id']})


@bp.get('/public/events/<eid>/photos/<pid>/download')
def download_photo(eid, pid):
    if not request.args.get('t'):
        raise ApiError('UNAUTHORIZED', 'Se requiere token QR para descargar', 401)
    ev = _require_event(eid, require_public=False)
    _, qr = _guest_from_token(ev)
    if not qr:
        raise ApiError('INVALID_TOKEN', 'Token QR no válido', 401)
    ref = db.doc_in(db.sub(ev['id'], 'photos'), pid)
    p = db.get_doc(ref)
    if not p or not p.get('is_public'):
        raise ApiError('NOT_FOUND', 'Foto no encontrada', 404)
    ref.update({'download_count': db.Increment(1)})
    filename = p.get('filename') or f'{pid}.jpg'
    # image_data ahora es una URL firmada de mismo origen: <a download> sigue funcionando.
    return ok({'image_data': media.signed_full_url(ev['id'], pid, filename), 'filename': filename, 'photo_id': pid})


@bp.get('/public/events/<eid>/photos/download-all')
def download_all(eid):
    if not request.args.get('t'):
        raise ApiError('UNAUTHORIZED', 'Se requiere token QR', 401)
    ev = _require_event(eid, require_public=False)
    _, qr = _guest_from_token(ev)
    if not qr:
        raise ApiError('INVALID_TOKEN', 'Token QR no válido', 401)
    photos = db.list_docs(_public_photos_q(ev['id']).order_by('sort_order'))
    db.commit_in_chunks([lambda b, p=p: b.update(db.sub(ev['id'], 'photos').document(p['id']),
                                                 {'download_count': db.Increment(1)}) for p in photos])
    out = [{'id': p['id'], 'filename': p.get('filename'), 'caption': p.get('caption'),
            'width': p.get('width'), 'height': p.get('height'),
            'image_data': media.signed_full_url(ev['id'], p['id'], p.get('filename') or f"{p['id']}.jpg")}
           for p in photos]
    return ok({'photos': out, 'event_name': ev.get('name'), 'total': len(out)})
