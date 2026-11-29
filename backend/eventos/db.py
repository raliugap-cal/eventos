"""Acceso a Firestore: referencias, helpers y modelo de datos.

Modelo (ver docs/ARQUITECTURA.md para el detalle):

  tenants/{tenantId}
  users/{userId}                     tenant_id, email, password_hash, role...
  user_emails/{email}                índice de unicidad global de email
  vendors/{vendorId}                 tenant_id, ...
  qr_tokens/{token}                  guest_id, event_id, tenant_id, is_used...
  events/{eventId}                   tenant_id, status, deleted_at...
    guests/{guestId}                 allergies[] embebidas, qr_token, checked_in
    checkins/{guestId}               doc id = guest id -> check-in único garantizado
    zones/{zoneId}
    raffles/{raffleId}               winners[] embebidos (registro inmutable)
    schedule/{itemId}
    vendors/{eventVendorId}          budget{} embebido
    budget_categories/{categoryId}
    expenses/{expenseId}
    photos/{photoId}                 metadatos; binarios en Cloud Storage
    import_batches/{batchId}
    config/streaming | config/gallery | config/budget
"""
import re
from concurrent.futures import ThreadPoolExecutor

from flask import current_app, g
from google.cloud import firestore

from .clients import fs
from .http import ApiError

PUBLIC_STATUSES = ['published', 'live', 'ended']
EVENT_STATUSES = ['draft', 'published', 'live', 'ended', 'archived']
BATCH_LIMIT = 450  # Firestore admite 500 operaciones por batch; dejamos margen

_pool = ThreadPoolExecutor(max_workers=16)
_SAFE_ID = re.compile(r'^[A-Za-z0-9_\-]{1,128}$')


def safe_id(value) -> bool:
    """IDs de documento válidos (evita '/', '..', '__x__' en rutas de Firestore)."""
    return isinstance(value, str) and bool(_SAFE_ID.match(value)) and not value.startswith('__')


def safe_id_email(email) -> bool:
    return (isinstance(email, str) and 3 <= len(email) <= 254 and '/' not in email
            and not email.startswith('__') and email not in ('.', '..'))


def doc_in(collection_ref, doc_id):
    """Referencia segura a un documento a partir de un id que viene del cliente."""
    if not safe_id(doc_id):
        raise ApiError('NOT_FOUND', 'Recurso no encontrado', 404)
    return collection_ref.document(doc_id)


def col(name: str):
    return fs().collection(name)


def event_ref(eid: str):
    return fs().collection('events').document(eid)


def sub(eid: str, name: str):
    return event_ref(eid).collection(name)


def snap_dict(snap):
    if snap is None or not snap.exists:
        return None
    d = snap.to_dict() or {}
    d['id'] = snap.id
    return d


def get_doc(ref):
    return snap_dict(ref.get())


def list_docs(query):
    return [snap_dict(s) for s in query.stream()]


def count(query) -> int:
    res = query.count(alias='c').get()
    return int(res[0][0].value) if res else 0


def parallel(fns):
    """Ejecuta llamadas de E/S (consultas Firestore) en paralelo."""
    app = current_app._get_current_object()

    def run(f):
        with app.app_context():
            return f()
    return list(_pool.map(run, fns))


def get_many(refs):
    refs = list(refs)
    if not refs:
        return {}
    return {s.id: snap_dict(s) for s in fs().get_all(refs) if s.exists}


# ── Eventos ───────────────────────────────────────────────────────
def tenant_event(eid: str) -> dict:
    """Evento del tenant autenticado o 404 (aislamiento multi-tenant)."""
    if not safe_id(eid):
        raise ApiError('NOT_FOUND', 'Evento no encontrado', 404)
    ev = get_doc(event_ref(eid))
    if not ev or ev.get('deleted_at') or ev.get('tenant_id') != g.user['tenant_id']:
        raise ApiError('NOT_FOUND', 'Evento no encontrado', 404)
    return ev


def public_event(id_or_slug: str, require_public: bool = True) -> dict | None:
    if not safe_id(id_or_slug):
        return None
    ev = get_doc(event_ref(id_or_slug))
    if not ev:
        found = list_docs(col('events').where(filter=firestore.FieldFilter('slug', '==', id_or_slug)).limit(1))
        ev = found[0] if found else None
    if not ev or ev.get('deleted_at'):
        return None
    if require_public and ev.get('status') not in PUBLIC_STATUSES:
        return None
    return ev


def zones_map(eid: str) -> dict:
    return {z['id']: z for z in list_docs(sub(eid, 'zones'))}


def where(field, op, value):
    return firestore.FieldFilter(field, op, value)


def commit_in_chunks(ops):
    """ops: lista de callables(batch). Se agrupan en batches de BATCH_LIMIT."""
    client = fs()
    for i in range(0, len(ops), BATCH_LIMIT):
        batch = client.batch()
        for op in ops[i:i + BATCH_LIMIT]:
            op(batch)
        batch.commit()


def without(d: dict | None, *keys):
    if d is None:
        return None
    return {k: v for k, v in d.items() if k not in keys}


Increment = firestore.Increment
ArrayUnion = firestore.ArrayUnion
DELETE_FIELD = firestore.DELETE_FIELD
