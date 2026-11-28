import csv
import io

from flask import Blueprint, g, request

from .. import db, services
from ..clients import fs
from ..http import ApiError, arg_int, body, clean, clean_email, ok
from ..qr import qr_data_uri
from ..security import require_auth
from ..utils import new_id, normalize_term, now_iso

bp = Blueprint('guests', __name__)

MAX_IMPORT_ROWS = 10_000


def _guest_or_404(eid, gid):
    gst = db.get_doc(db.doc_in(db.sub(eid, 'guests'), gid))
    if not gst:
        raise ApiError('NOT_FOUND', 'Invitado no encontrado', 404)
    return gst


@bp.get('/events/<eid>/guests')
@require_auth
def list_guests(eid):
    db.tenant_event(eid)
    a = request.args
    search = normalize_term(a.get('search') or '')
    if search and len(search.split()[0]) < 2:
        search = ''  # 1 carácter no filtra de forma útil; se ignora
    q = db.sub(eid, 'guests')
    filters = {k: a.get(k) for k in ('zone_id', 'guest_type', 'rsvp_status') if a.get(k)}
    if search:
        # Firestore no tiene LIKE: se busca por prefijo de palabra en un índice
        # de keywords; el resto de filtros se aplica en memoria.
        first_word = search.split()[0][:20]
        q = q.where(filter=db.where('search_keywords', 'array_contains', first_word))
    else:
        for k, v in filters.items():
            q = q.where(filter=db.where(k, '==', v))
    guests = db.list_docs(q)
    if search:
        words = search.split()
        guests = [x for x in guests
                  if all(any(k.startswith(w[:20]) for k in x.get('search_keywords', [])) for w in words)
                  and all(x.get(k) == v for k, v in filters.items())]
    has_ci = a.get('has_checkin')
    if has_ci in ('0', '1'):
        guests = [x for x in guests if bool(x.get('checked_in')) == (has_ci == '1')]
    guests.sort(key=lambda x: x.get('created_at') or '', reverse=True)
    limit, offset = arg_int('limit', 100, 1, 10000), arg_int('offset', 0, 0, 10 ** 6)
    page = guests[offset:offset + limit]
    zones = db.zones_map(eid)
    out = []
    for x in page:
        s = services.serialize_guest(x, zones)
        s['has_checkin'] = 1 if x.get('checked_in') else 0
        out.append(s)
    total = db.count(db.sub(eid, 'guests'))
    return ok({'guests': out, 'total': total})


@bp.post('/events/<eid>/guests')
@require_auth
def create_guest(eid):
    ev = db.tenant_event(eid)
    d = body()
    zone_id = services.validate_zone(eid, d.get('zone_id'))
    guest = services.build_guest(d, zone_id=zone_id)
    if guest['email'] and db.count(db.sub(eid, 'guests').where(filter=db.where('email', '==', guest['email']))):
        raise ApiError('DUPLICATE_EMAIL', 'Ya existe un invitado con este email', 409)
    gid = new_id()
    batch = fs().batch()
    token = services.write_new_guest(batch, eid, ev, gid, guest)
    batch.commit()
    return ok({'guest': services.serialize_guest({'id': gid, 'event_id': eid, **guest}), 'qr_token': token}, 201)


@bp.post('/events/<eid>/guests/import')
@require_auth
def import_guests(eid):
    ev = db.tenant_event(eid)
    f = request.files.get('file')
    if not f:
        raise ApiError('NO_FILE', 'Archivo CSV requerido')
    content = f.read().decode('utf-8-sig', errors='replace')
    try:
        dialect = csv.Sniffer().sniff(content[:4096], delimiters=',;\t')
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.DictReader(io.StringIO(content), dialect=dialect))
    if len(rows) > MAX_IMPORT_ROWS:
        raise ApiError('TOO_MANY_ROWS', f'Máximo {MAX_IMPORT_ROWS} filas por importación')

    bid = new_id()
    batch_ref = db.sub(eid, 'import_batches').document(bid)
    batch_ref.set({'filename': clean(f.filename, 200), 'status': 'processing', 'total_rows': len(rows),
                   'created_by': g.user['id'], 'created_at': now_iso()})

    # Un solo barrido de emails existentes (en vez de 1 consulta por fila).
    existing = {x.get('email') for x in db.list_docs(db.sub(eid, 'guests').select(['email'])) if x.get('email')}
    ops, errors, duplicates, inserted = [], [], 0, 0
    for n, row in enumerate(rows, start=2):  # fila 1 = encabezados
        row = {(k or '').strip().lower(): v for k, v in row.items()}
        try:
            email = clean_email(row.get('email') or row.get('correo'))
            if email and email in existing:
                duplicates += 1
                continue
            data = {
                'first_name': row.get('first_name') or row.get('nombre') or row.get('name') or 'Invitado',
                'last_name': row.get('last_name') or row.get('apellido'),
                'email': email, 'phone': row.get('phone') or row.get('telefono') or row.get('teléfono'),
                'group_name': row.get('group') or row.get('grupo'),
                'guest_type': row.get('type') or row.get('tipo'),
            }
            guest = services.build_guest(data, import_batch_id=bid)
            gid = new_id()
            token, qr = services.qr_doc(gid, eid, ev['tenant_id'], ev.get('ends_at'))
            guest['qr_token'] = token
            ops.append(lambda b, gid=gid, guest=guest: b.set(db.sub(eid, 'guests').document(gid), guest))
            ops.append(lambda b, token=token, qr=qr: b.set(db.col('qr_tokens').document(token), qr))
            if email:
                existing.add(email)
            inserted += 1
        except ApiError as e:
            errors.append({'row': n, 'error': e.message})
    db.commit_in_chunks(ops)
    batch_ref.update({'inserted': inserted, 'errors': len(errors), 'duplicates': duplicates,
                      'status': 'done', 'completed_at': now_iso(), 'error_details': errors[:100]})
    return ok({'batch_id': bid, 'total': len(rows), 'inserted': inserted,
               'errors': len(errors), 'duplicates': duplicates, 'error_details': errors[:20]})


@bp.get('/events/<eid>/guests/<gid>')
@require_auth
def get_guest(eid, gid):
    db.tenant_event(eid)
    gst = _guest_or_404(eid, gid)
    zones = db.zones_map(eid)
    qr = db.get_doc(db.col('qr_tokens').document(gst['qr_token'])) if gst.get('qr_token') else None
    checkin = db.get_doc(db.sub(eid, 'checkins').document(gid))
    out = services.serialize_guest(gst, zones)
    out['allergies'] = gst.get('allergies') or []
    out['qr'] = ({'token': qr['id'], 'image_data': qr_data_uri(qr['id']), 'is_used': qr.get('is_used', 0),
                  'expires_at': qr.get('expires_at')} if qr else None)
    out['checkin'] = ({'id': checkin.get('checkin_id'), 'guest_id': gid, 'event_id': eid,
                       'checked_in_at': checkin.get('checked_in_at'), 'checked_in_by': checkin.get('checked_in_by'),
                       'device_id': checkin.get('device_id'), 'method': checkin.get('method')} if checkin else None)
    return ok({'guest': out})


@bp.put('/events/<eid>/guests/<gid>')
@require_auth
def update_guest(eid, gid):
    db.tenant_event(eid)
    gst = _guest_or_404(eid, gid)
    d = body()
    upd = {}
    if 'first_name' in d:
        upd['first_name'] = clean(d['first_name'], 100)
        if not upd['first_name']:
            raise ApiError('MISSING_FIELDS', 'first_name requerido')
    for f, n in (('last_name', 100), ('phone', 40), ('group_name', 120), ('dietary_notes', 1000)):
        if f in d:
            upd[f] = clean(d[f], n)
    if 'guest_type' in d:
        upd['guest_type'] = clean(d['guest_type'], 30) or 'general'
    if 'email' in d:
        upd['email'] = clean_email(d['email'])
    if 'zone_id' in d:
        upd['zone_id'] = services.validate_zone(eid, d['zone_id'])
    if 'rsvp_status' in d and d['rsvp_status'] in services.RSVP_STATUSES:
        upd['rsvp_status'] = d['rsvp_status']
        if d['rsvp_status'] != gst.get('rsvp_status'):
            upd['rsvp_at'] = now_iso()
    merged = {**gst, **upd}
    upd.update(services.guest_search_fields(merged))
    upd['updated_at'] = now_iso()
    db.sub(eid, 'guests').document(gid).update(upd)
    return ok({'guest': services.serialize_guest({**gst, **upd})})


@bp.delete('/events/<eid>/guests/<gid>')
@require_auth
def delete_guest(eid, gid):
    db.tenant_event(eid)
    gst = _guest_or_404(eid, gid)
    # El original fallaba (FK) al borrar un invitado con check-in; aquí se
    # eliminan en conjunto invitado, token QR y check-in.
    batch = fs().batch()
    batch.delete(db.sub(eid, 'guests').document(gid))
    batch.delete(db.sub(eid, 'checkins').document(gid))
    if gst.get('seat'):
        batch.delete(db.sub(eid, 'seats').document(str(gst['seat'])))
    if gst.get('public_email_lock'):
        batch.delete(db.sub(eid, 'public_emails').document(gst['public_email_lock']))
    if gst.get('qr_token'):
        batch.delete(db.col('qr_tokens').document(gst['qr_token']))
    batch.commit()
    return ok()


@bp.get('/events/<eid>/guests/<gid>/qr')
@require_auth
def guest_qr(eid, gid):
    ev = db.tenant_event(eid)
    gst = _guest_or_404(eid, gid)
    qr = db.get_doc(db.col('qr_tokens').document(gst['qr_token'])) if gst.get('qr_token') else None
    if not qr:
        token = _regenerate(eid, ev, gid, gst)
        qr = {'id': token, 'is_used': 0}
    return ok({'qr': {'token': qr['id'], 'image_data': qr_data_uri(qr['id']), 'is_used': qr.get('is_used', 0)}})


def _regenerate(eid, ev, gid, gst) -> str:
    token, qr = services.qr_doc(gid, eid, ev['tenant_id'], ev.get('ends_at'))
    batch = fs().batch()
    if gst.get('qr_token'):
        batch.delete(db.col('qr_tokens').document(gst['qr_token']))
    batch.set(db.col('qr_tokens').document(token), qr)
    batch.update(db.sub(eid, 'guests').document(gid), {'qr_token': token, 'updated_at': now_iso()})
    batch.commit()
    return token


@bp.post('/events/<eid>/guests/<gid>/qr/regenerate')
@require_auth
def regenerate_qr(eid, gid):
    ev = db.tenant_event(eid)
    gst = _guest_or_404(eid, gid)
    token = _regenerate(eid, ev, gid, gst)
    return ok({'qr': {'token': token, 'image_data': qr_data_uri(token)}})


@bp.post('/events/<eid>/guests/<gid>/allergies')
@require_auth
def add_allergy(eid, gid):
    db.tenant_event(eid)  # el original no validaba evento ni tenant
    gst = _guest_or_404(eid, gid)
    new = services.parse_allergies([body()])
    if not new:
        raise ApiError('MISSING_FIELDS', 'allergen_type requerido')
    allergies = (gst.get('allergies') or []) + new
    db.sub(eid, 'guests').document(gid).update(
        {'allergies': allergies, **services.allergy_index(allergies), 'updated_at': now_iso()})
    return ok({'allergy': {**new[0], 'guest_id': gid}}, 201)


@bp.delete('/events/<eid>/guests/<gid>/allergies/<aid>')
@require_auth
def delete_allergy(eid, gid, aid):
    db.tenant_event(eid)
    gst = _guest_or_404(eid, gid)
    allergies = [x for x in (gst.get('allergies') or []) if x.get('id') != aid]
    db.sub(eid, 'guests').document(gid).update(
        {'allergies': allergies, **services.allergy_index(allergies), 'updated_at': now_iso()})
    return ok()
