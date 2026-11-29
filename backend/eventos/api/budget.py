"""Presupuesto y gastos.

Montos: se guardan como ENTEROS en centavos (*_cents) y se convierten con
Decimal; la API los expone en unidades (amount, allocated, total_budget) para
el frontend. Así las sumas nunca acumulan error de punto flotante.
"""
from flask import Blueprint, g, request

from .. import db
from ..http import ApiError, as_opt_int, body, clean, clean_color, from_cents, ok, to_cents
from ..security import require_auth, tenant_id
from ..utils import new_id, now_iso

bp = Blueprint('budget', __name__)

EXPENSE_STATUSES = ('pending', 'approved', 'paid', 'cancelled')


def _sum_cents(items) -> int:
    return sum(int(x.get('amount_cents') or 0) for x in items)


def _sum(items) -> float:
    return from_cents(_sum_cents(items))


def ser_expense(x: dict) -> dict:
    out = db.without(x, 'amount_cents')
    out['amount'] = from_cents(x.get('amount_cents'))
    return out


def ser_category(c: dict) -> dict:
    out = db.without(c, 'allocated_cents')
    out['allocated'] = from_cents(c.get('allocated_cents'))
    return out


def ser_budget(b: dict | None):
    if not b:
        return None
    out = db.without(b, 'total_budget_cents')
    out['total_budget'] = from_cents(b.get('total_budget_cents'))
    return out


def budget_summary(eid, expenses=None):
    budget = db.get_doc(db.sub(eid, 'config').document('budget'))
    if expenses is None:
        expenses = db.list_docs(db.sub(eid, 'expenses'))
    cats = sorted(db.list_docs(db.sub(eid, 'budget_categories')), key=lambda c: c.get('sort_order') or 0)
    active = [x for x in expenses if x.get('status') != 'cancelled']
    budget_c = int((budget or {}).get('total_budget_cents') or 0)
    spent_c = _sum_cents(active)
    out_cats = []
    for c in cats:
        sc = ser_category(c)
        sc['event_id'] = eid
        sc['spent'] = _sum(x for x in active if x.get('category_id') == c['id'])
        out_cats.append(sc)
    b = ser_budget(budget)
    return {
        'budget': {**b, 'event_id': eid} if b else None,
        'total_budget': from_cents(budget_c), 'total_spent': from_cents(spent_c),
        'total_paid': _sum(x for x in expenses if x.get('status') == 'paid'),
        'total_pending': _sum(x for x in expenses if x.get('status') == 'pending'),
        'remaining': from_cents(budget_c - spent_c),
        'pct_used': round(spent_c / budget_c * 100, 1) if budget_c > 0 else 0,
        'categories': out_cats, 'currency': (budget or {}).get('currency', 'MXN'),
    }


def vendor_spent_cents(eid, event_vendor: dict) -> int:
    """Suma gastos ligados por event_vendor_id o por vendor_id (el frontend
    registra con vendor_id; el original sólo miraba event_vendor_id y daba 0)."""
    expenses = db.list_docs(db.sub(eid, 'expenses'))
    return _sum_cents(x for x in expenses if x.get('status') != 'cancelled' and (
        x.get('event_vendor_id') == event_vendor['id'] or x.get('vendor_id') == event_vendor.get('vendor_id')))


@bp.get('/events/<eid>/budget')
@require_auth
def get_budget(eid):
    db.tenant_event(eid)
    return ok({'summary': budget_summary(eid)})


@bp.put('/events/<eid>/budget')
@require_auth
def put_budget(eid):
    db.tenant_event(eid)
    d = body()
    ref = db.sub(eid, 'config').document('budget')
    cur = db.get_doc(ref) or {}
    now = now_iso()
    ref.set({'tenant_id': tenant_id(), 'total_budget_cents': to_cents(d.get('total_budget'), 'total_budget'),
             'currency': clean(d.get('currency'), 3) or 'MXN', 'notes': clean(d.get('notes'), 2000),
             'created_by': cur.get('created_by', g.user['id']), 'created_at': cur.get('created_at', now),
             'updated_at': now})
    return ok({'summary': budget_summary(eid)})


def _category_fields(d, cur=None):
    cur = cur or {}
    name = clean(d.get('name'), 100) if 'name' in d else cur.get('name')
    if not name:
        raise ApiError('MISSING_FIELDS', 'name requerido')
    return {
        'name': name,
        'allocated_cents': to_cents(d.get('allocated'), 'allocated') if 'allocated' in d else cur.get('allocated_cents', 0),
        'color_hex': clean_color(d.get('color_hex')) if 'color_hex' in d else cur.get('color_hex', '#6366f1'),
        'sort_order': (as_opt_int(d.get('sort_order'), 'sort_order') or 0) if 'sort_order' in d else cur.get('sort_order', 0),
    }


@bp.post('/events/<eid>/budget/categories')
@require_auth
def create_category(eid):
    db.tenant_event(eid)
    cat = {**_category_fields(body()), 'created_at': now_iso()}
    cid = new_id()
    db.sub(eid, 'budget_categories').document(cid).set(cat)
    return ok({'category': ser_category({'id': cid, 'event_id': eid, **cat})}, 201)


@bp.put('/events/<eid>/budget/categories/<cid>')
@require_auth
def update_category(eid, cid):
    db.tenant_event(eid)
    ref = db.doc_in(db.sub(eid, 'budget_categories'), cid)
    cur = db.get_doc(ref)
    if not cur:
        raise ApiError('NOT_FOUND', 'Categoría no encontrada', 404)
    upd = _category_fields(body(), cur)
    ref.update(upd)
    return ok({'category': ser_category({**cur, **upd, 'event_id': eid})})


@bp.delete('/events/<eid>/budget/categories/<cid>')
@require_auth
def delete_category(eid, cid):
    db.tenant_event(eid)
    ref = db.doc_in(db.sub(eid, 'budget_categories'), cid)
    # El original fallaba por FK si había gastos; aquí quedan "sin categoría".
    linked = db.list_docs(db.sub(eid, 'expenses').where(filter=db.where('category_id', '==', cid)).select([]))
    ops = [lambda b, x=x: b.update(db.sub(eid, 'expenses').document(x['id']), {'category_id': None}) for x in linked]
    ops.append(lambda b: b.delete(ref))
    db.commit_in_chunks(ops)
    return ok()


def _expense_fields(eid, d, cur=None):
    cur = cur or {}
    out = {}
    desc = clean(d.get('description'), 500) if 'description' in d else cur.get('description')
    if not desc:
        raise ApiError('MISSING_FIELDS', 'description y amount requeridos')
    out['description'] = desc
    if 'amount' in d or not cur:
        if d.get('amount') is None or d.get('amount') == '':
            raise ApiError('MISSING_FIELDS', 'description y amount requeridos')
        out['amount_cents'] = to_cents(d.get('amount'))
    if 'category_id' in d:
        cid = d.get('category_id') or None
        if cid and (not db.safe_id(cid) or not db.sub(eid, 'budget_categories').document(cid).get().exists):
            raise ApiError('INVALID_CATEGORY', 'La categoría no pertenece al evento')
        out['category_id'] = cid
    if 'vendor_id' in d:
        vid = d.get('vendor_id') or None
        if vid:
            v = db.get_doc(db.doc_in(db.col('vendors'), vid))
            if not v or v.get('tenant_id') != tenant_id():
                raise ApiError('VENDOR_NOT_FOUND', 'Proveedor no encontrado', 404)
        out['vendor_id'] = vid
    if 'event_vendor_id' in d:
        evid = d.get('event_vendor_id') or None
        if evid and (not db.safe_id(evid) or not db.sub(eid, 'vendors').document(evid).get().exists):
            raise ApiError('NOT_FOUND', 'Proveedor no asignado a este evento', 404)
        out['event_vendor_id'] = evid
    if 'status' in d:
        if d['status'] not in EXPENSE_STATUSES:
            raise ApiError('INVALID_STATUS', 'Status inválido')
        out['status'] = d['status']
    for f, n in (('currency', 3), ('payment_method', 50), ('receipt_ref', 120), ('notes', 2000)):
        if f in d:
            out[f] = clean(d.get(f), n)
    if 'expense_date' in d and isinstance(d.get('expense_date'), str) and d['expense_date']:
        out['expense_date'] = d['expense_date'][:40]
    return out


def _with_joins(eid, expenses):
    cats = {c['id']: c for c in db.list_docs(db.sub(eid, 'budget_categories'))}
    vendors = db.get_many(db.col('vendors').document(x['vendor_id']) for x in expenses
                          if x.get('vendor_id') and db.safe_id(x['vendor_id']))
    for x in expenses:
        c = cats.get(x.get('category_id')) or {}
        v = vendors.get(x.get('vendor_id')) or {}
        x.update({'event_id': eid, 'category_name': c.get('name'), 'category_color': c.get('color_hex'),
                  'vendor_name': v.get('name'), 'vendor_service': v.get('service_type')})
    return [ser_expense(x) for x in expenses]


@bp.get('/events/<eid>/expenses')
@require_auth
def list_expenses(eid):
    db.tenant_event(eid)
    expenses = db.list_docs(db.sub(eid, 'expenses'))
    summary = budget_summary(eid, expenses)
    sf, vf = request.args.get('status'), request.args.get('vendor_id')
    rows = [x for x in expenses if (not sf or x.get('status') == sf) and (not vf or x.get('vendor_id') == vf)]
    rows.sort(key=lambda x: (x.get('expense_date') or '', x.get('created_at') or ''), reverse=True)
    return ok({'expenses': _with_joins(eid, rows), 'summary': summary})


@bp.post('/events/<eid>/expenses')
@require_auth
def create_expense(eid):
    db.tenant_event(eid)
    d = body()
    now = now_iso()
    x = {'category_id': None, 'vendor_id': None, 'event_vendor_id': None, 'currency': 'MXN',
         'status': 'pending', 'payment_method': None, 'receipt_ref': None, 'notes': None,
         'expense_date': now, **_expense_fields(eid, d),
         'tenant_id': tenant_id(), 'created_by': g.user['id'], 'created_at': now, 'updated_at': now}
    x['currency'] = x['currency'] or 'MXN'
    xid = new_id()
    db.sub(eid, 'expenses').document(xid).set(x)
    return ok({'expense': _with_joins(eid, [{'id': xid, **x}])[0], 'summary': budget_summary(eid)}, 201)


def _expense_or_404(eid, xid):
    ref = db.doc_in(db.sub(eid, 'expenses'), xid)
    cur = db.get_doc(ref)
    if not cur:
        raise ApiError('NOT_FOUND', 'Gasto no encontrado', 404)
    return ref, cur


@bp.put('/events/<eid>/expenses/<xid>')
@require_auth
def update_expense(eid, xid):
    db.tenant_event(eid)
    ref, cur = _expense_or_404(eid, xid)
    upd = {**_expense_fields(eid, body(), cur), 'updated_at': now_iso()}  # parcial: no resetea status
    ref.update(upd)
    return ok({'expense': ser_expense({**cur, **upd, 'event_id': eid}), 'summary': budget_summary(eid)})


@bp.delete('/events/<eid>/expenses/<xid>')
@require_auth
def delete_expense(eid, xid):
    db.tenant_event(eid)
    db.doc_in(db.sub(eid, 'expenses'), xid).delete()
    return ok({'summary': budget_summary(eid)})


@bp.patch('/events/<eid>/expenses/<xid>/status')
@require_auth
def expense_status(eid, xid):
    db.tenant_event(eid)
    ref, _ = _expense_or_404(eid, xid)
    status = body().get('status')
    if status not in EXPENSE_STATUSES:
        raise ApiError('INVALID_STATUS', 'Status inválido')
    ref.update({'status': status, 'updated_at': now_iso()})
    return ok({'summary': budget_summary(eid)})

