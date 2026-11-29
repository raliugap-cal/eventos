"""Rifas. El sorteo corre en una transacción: impide exceder max_winners o
repetir ganador cuando se pulsa "Sortear" dos veces o desde dos equipos."""
import secrets

from flask import Blueprint
from google.api_core.exceptions import AlreadyExists, Conflict

from .. import db
from ..clients import fs
from ..http import ApiError, as_int01, as_opt_int, body, clean, ok
from ..security import require_auth
from ..utils import new_id, now_iso

bp = Blueprint('raffles', __name__)


def _serialize(r):
    winners = sorted(r.get('winners') or [], key=lambda w: w.get('position') or 0)
    out = {**r, 'winners': winners, 'winners_count': len(winners)}
    if len(winners) >= (r.get('max_winners') or 1):
        out['status'] = 'done'
    return out


@bp.get('/events/<eid>/raffles')
@require_auth
def list_raffles(eid):
    db.tenant_event(eid)
    raffles = db.list_docs(db.sub(eid, 'raffles'))
    raffles.sort(key=lambda r: (r.get('display_order') or 0, r.get('created_at') or ''))
    return ok({'raffles': [_serialize(r) for r in raffles]})


@bp.post('/events/<eid>/raffles')
@require_auth
def create_raffle(eid):
    db.tenant_event(eid)
    d = body()
    name = clean(d.get('name'), 150)
    if not name:
        raise ApiError('MISSING_FIELDS', 'name requerido')
    zone_id = d.get('filter_zone_id') or None
    if zone_id and (not db.safe_id(zone_id) or not db.sub(eid, 'zones').document(zone_id).get().exists):
        raise ApiError('INVALID_ZONE', 'La zona no pertenece al evento')
    raffle = {
        'event_id': eid, 'name': name, 'prize_description': clean(d.get('prize_description'), 1000),
        'prize_image_url': None, 'require_checkin': as_int01(d.get('require_checkin'), 1),
        'filter_zone_id': zone_id, 'filter_guest_type': clean(d.get('filter_guest_type'), 30),
        'exclude_prev_winners': as_int01(d.get('exclude_prev_winners'), 1),
        'max_winners': max(1, min(as_opt_int(d.get('max_winners'), 'max_winners') or 1, 500)),
        'status': 'pending', 'drawn_at': None,
        'display_order': as_opt_int(d.get('display_order'), 'display_order') or 0,
        'winners': [], 'created_at': now_iso(),
    }
    rid = new_id()
    db.sub(eid, 'raffles').document(rid).set(raffle)
    return ok({'raffle': {'id': rid, **_serialize(raffle)}}, 201)


def _pool(eid, raffle):
    q = db.sub(eid, 'guests')
    if raffle.get('require_checkin'):
        q = q.where(filter=db.where('checked_in', '==', True))
    if raffle.get('filter_zone_id'):
        q = q.where(filter=db.where('zone_id', '==', raffle['filter_zone_id']))
    if raffle.get('filter_guest_type'):
        q = q.where(filter=db.where('guest_type', '==', raffle['filter_guest_type']))
    q = q.select(['first_name', 'last_name', 'guest_type', 'zone_id'])
    excluded = set()
    if raffle.get('exclude_prev_winners'):
        excluded = {s.id for s in db.sub(eid, 'raffle_winners').select([]).stream()}
    # Siempre se excluye a quien ya ganó ESTA rifa (evita doble premio).
    excluded |= {w['guest_id'] for w in (raffle.get('winners') or [])}
    zones = db.zones_map(eid)
    pool = []
    for gst in db.list_docs(q):
        if gst['id'] in excluded:
            continue
        pool.append({'id': gst['id'], 'first_name': gst.get('first_name'), 'last_name': gst.get('last_name'),
                     'guest_type': gst.get('guest_type'),
                     'zone_name': (zones.get(gst.get('zone_id')) or {}).get('name')})
    pool.sort(key=lambda x: x['id'])  # orden determinista; el azar lo pone secrets
    return pool


def _raffle_or_404(eid, rid):
    ref = db.doc_in(db.sub(eid, 'raffles'), rid)
    r = db.get_doc(ref)
    if not r:
        raise ApiError('NOT_FOUND', 'Rifa no encontrada', 404)
    return ref, r


@bp.get('/events/<eid>/raffles/<rid>/eligible')
@require_auth
def eligible(eid, rid):
    db.tenant_event(eid)
    _, raffle = _raffle_or_404(eid, rid)
    pool = _pool(eid, raffle)
    return ok({'eligible_count': len(pool), 'sample': pool[:5]})


@bp.post('/events/<eid>/raffles/<rid>/draw')
@require_auth
def draw(eid, rid):
    """Sorteo SIN transacción (lock-free), con garantías vía `create()` atómico:
      raffles/{rid}/slots/{posición}   -> nunca más de max_winners ni posiciones repetidas
      raffles/{rid}/guest_wins/{gid}   -> nadie gana dos veces la misma rifa
      raffle_winners/{gid} (create)    -> si la rifa excluye ganadores previos del evento
    Todo va en un mismo batch: o se registra el ganador completo o nada.
    Con transacciones, dos clics simultáneos en "Sortear" esperaban ~20 s y fallaban."""
    db.tenant_event(eid)
    ref, _ = _raffle_or_404(eid, rid)
    for _attempt in range(25):
        raffle = db.get_doc(ref)
        winners = raffle.get('winners') or []
        position = len(winners) + 1
        if position > raffle['max_winners']:
            raise ApiError('MAX_WINNERS_REACHED', 'Ya se sortearon todos los premios', 409)
        pool = _pool(eid, raffle)
        if not pool:
            ref.update({'status': 'no_eligible'})
            raise ApiError('NO_ELIGIBLE_GUESTS', 'No hay invitados elegibles', 409)
        w = pool[secrets.randbelow(len(pool))]
        now = now_iso()
        record = {'id': new_id(), 'raffle_id': rid, 'guest_id': w['id'], 'position': position,
                  'pool_size': len(pool), 'first_name': w['first_name'], 'last_name': w['last_name'],
                  'zone_name': w['zone_name'], 'notified_at': None, 'created_at': now}
        done = position >= raffle['max_winners']
        batch = fs().batch()
        batch.create(ref.collection('slots').document(str(position)), {'guest_id': w['id'], 'created_at': now})
        batch.create(ref.collection('guest_wins').document(w['id']), {'position': position, 'created_at': now})
        win_ref = db.sub(eid, 'raffle_winners').document(w['id'])
        win_doc = {'raffle_id': rid, 'created_at': now}
        if raffle.get('exclude_prev_winners'):
            batch.create(win_ref, win_doc)
        else:
            batch.set(win_ref, win_doc)
        upd = {'winners': db.ArrayUnion([record]), 'drawn_at': now}
        if done:
            upd['status'] = 'done'
        elif raffle.get('status') != 'pending':
            upd['status'] = 'pending'
        batch.update(ref, upd)
        try:
            batch.commit()
        except (AlreadyExists, Conflict):
            continue  # otro sorteo simultáneo tomó la posición o el ganador: reintentar
        return ok({'winner': {**w, 'position': position, 'pool_size': len(pool)}, 'raffle_done': done})
    raise ApiError('BUSY', 'Sorteo concurrente en curso, intenta de nuevo', 409)
