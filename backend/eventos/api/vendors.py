import json
import secrets

from flask import Blueprint

from .. import db
from ..http import ApiError, body, clean, clean_email, from_cents, ok, to_cents
from ..security import require_auth, tenant_id
from ..utils import new_id, now_iso
from .budget import vendor_spent_cents

bp = Blueprint('vendors', __name__)

_FIELDS = {'name': 150, 'service_type': 60, 'contact_name': 120, 'contact_phone': 40, 'notes': 2000}


def tenant_vendor(vid) -> dict:
    v = db.get_doc(db.doc_in(db.col('vendors'), vid)) if vid else None
    if not v or v.get('tenant_id') != tenant_id():
        raise ApiError('VENDOR_NOT_FOUND', 'Proveedor no encontrado', 404)
    return v


@bp.get('/vendors')
@require_auth
def list_vendors():
    vs = db.list_docs(db.col('vendors').where(filter=db.where('tenant_id', '==', tenant_id())))
    vs = sorted((v for v in vs if v.get('is_active', 1)), key=lambda v: (v.get('name') or '').lower())
    return ok({'vendors': vs})


@bp.post('/vendors')
@require_auth
def create_vendor():
    d = body()
    v = {f: clean(d.get(f), n) for f, n in _FIELDS.items()}
    if not v['name'] or not v['service_type']:
        raise ApiError('MISSING_FIELDS', 'name y service_type requeridos')
    v.update({'contact_email': clean_email(d.get('contact_email')), 'tenant_id': tenant_id(),
              'is_active': 1, 'created_at': now_iso()})
    vid = new_id()
    db.col('vendors').document(vid).set(v)
    return ok({'vendor': {'id': vid, **v}}, 201)


@bp.put('/vendors/<vid>')
@require_auth
def update_vendor(vid):
    cur = tenant_vendor(vid)
    d = body()
    upd = {f: clean(d.get(f), n) for f, n in _FIELDS.items() if f in d}
    if 'contact_email' in d:
        upd['contact_email'] = clean_email(d.get('contact_email'))
    if ('name' in upd and not upd['name']) or ('service_type' in upd and not upd['service_type']):
        raise ApiError('MISSING_FIELDS', 'name y service_type requeridos')
    if upd:
        db.col('vendors').document(vid).update(upd)
    return ok({'vendor': {**cur, **upd}})


@bp.delete('/vendors/<vid>')
@require_auth
def delete_vendor(vid):
    tenant_vendor(vid)
    db.col('vendors').document(vid).update({'is_active': 0})
    return ok()


@bp.get('/vendors/events/<eid>/vendors')
@require_auth
def list_event_vendors(eid):
    db.tenant_event(eid)
    evs = db.list_docs(db.sub(eid, 'vendors'))
    vendors = db.get_many(db.col('vendors').document(e['vendor_id']) for e in evs)
    out = []
    for e in evs:
        v = vendors.get(e['vendor_id']) or {}
        out.append({**db.without(e, 'budget'), 'event_id': eid, 'name': v.get('name'),
                    'service_type': v.get('service_type'), 'contact_name': v.get('contact_name'),
                    'contact_email': v.get('contact_email')})
    out.sort(key=lambda x: x.get('created_at') or '')
    return ok({'vendors': out})


@bp.post('/vendors/events/<eid>/vendors')
@require_auth
def add_event_vendor(eid):
    db.tenant_event(eid)
    d = body()
    vendor = tenant_vendor(d.get('vendor_id'))
    perms = d.get('permissions') if isinstance(d.get('permissions'), list) else ['schedule:read']
    access_code = secrets.token_hex(4).upper()
    ev = {'vendor_id': vendor['id'], 'role': clean(d.get('role'), 100),
          'permissions': json.dumps([clean(p, 50) for p in perms if clean(p, 50)]),
          'notes': clean(d.get('notes'), 2000), 'access_code': access_code,
          'confirmed_at': None, 'created_at': now_iso()}
    evid = new_id()
    db.sub(eid, 'vendors').document(evid).set(ev)
    return ok({'event_vendor': {'id': evid, 'event_id': eid, **ev, 'vendor_name': vendor['name'],
                                'service_type': vendor.get('service_type')},
               'access_code': access_code}, 201)


def _event_vendor_or_404(eid, evid):
    ref = db.doc_in(db.sub(eid, 'vendors'), evid)
    ev = db.get_doc(ref)
    if not ev:  # el original no validaba que el proveedor perteneciera al evento
        raise ApiError('NOT_FOUND', 'Proveedor no asignado a este evento', 404)
    return ref, ev


@bp.get('/events/<eid>/vendors/<evid>/budget')
@require_auth
def get_vendor_budget(eid, evid):
    db.tenant_event(eid)
    _, ev = _event_vendor_or_404(eid, evid)
    vb = ev.get('budget')
    spent_c = vendor_spent_cents(eid, ev)
    authorized_c = int((vb or {}).get('authorized_cents') or 0)
    return ok({'vendor_budget': _ser_vb(evid, vb), 'spent': from_cents(spent_c),
               'remaining': from_cents(authorized_c - spent_c)})


def _ser_vb(evid, vb):
    if not vb:
        return None
    out = db.without(vb, 'authorized_cents')
    out.update({'event_vendor_id': evid, 'authorized': from_cents(vb.get('authorized_cents'))})
    return out


@bp.put('/events/<eid>/vendors/<evid>/budget')
@require_auth
def put_vendor_budget(eid, evid):
    db.tenant_event(eid)
    ref, ev = _event_vendor_or_404(eid, evid)
    d = body()
    now = now_iso()
    vb = {'authorized_cents': to_cents(d.get('authorized'), 'authorized'),
          'currency': clean(d.get('currency'), 3) or 'MXN', 'notes': clean(d.get('notes'), 2000),
          'created_at': (ev.get('budget') or {}).get('created_at', now), 'updated_at': now}
    ref.update({'budget': vb})
    return ok({'vendor_budget': {'id': evid, **_ser_vb(evid, vb)}})
