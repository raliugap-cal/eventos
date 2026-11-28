"""Migra la base SQLite de la v1 (Railway) a Firestore + Cloud Storage.

Preserva: IDs, hashes de contraseña (mismo PBKDF2 => los usuarios entran con
su contraseña actual), tokens QR (los enlaces ya enviados siguen funcionando),
check-ins, ganadores de rifas y fotos (base64 -> objetos en Storage).

Uso (primero SIEMPRE en seco):
    python -m scripts.migrate_sqlite /ruta/eventos.db --dry-run
    GOOGLE_CLOUD_PROJECT=mi-proyecto MEDIA_BACKEND=gcs MEDIA_BUCKET=mi-proyecto-eventos-media \
        python -m scripts.migrate_sqlite /ruta/eventos.db

Idempotente (mismos IDs), pero se niega a correr dos veces sin --force: hacerlo
tras el corte pisaría check-ins/registros nuevos con los datos viejos.
Procedimiento: congelar escrituras en Railway -> copiar eventos.db -> migrar -> apuntar DNS.
"""
import argparse
import base64
import json
import os
import sqlite3
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eventos import create_app, media, services  # noqa: E402
from eventos.clients import fs  # noqa: E402
from eventos.utils import now_iso  # noqa: E402

BATCH = 400


def iso(v):
    """'2025-01-02 03:04:05' (UTC sin zona, formato SQLite) -> '2025-01-02T03:04:05Z'."""
    if not v or not isinstance(v, str):
        return v
    if len(v) == 19 and v[10] == ' ':
        return v.replace(' ', 'T') + 'Z'
    return v


def rows(conn, table):
    try:
        return [dict(r) for r in conn.execute(f'SELECT * FROM {table}')]  # noqa: S608 (tabla fija)
    except sqlite3.OperationalError:
        return []


def b64_bytes(data_uri):
    if not data_uri:
        return None
    data = data_uri.split(',', 1)[1] if ',' in data_uri else data_uri
    try:
        return base64.b64decode(data)
    except (ValueError, TypeError):
        return None


class Writer:
    def __init__(self, client, dry):
        self.client, self.dry, self.ops, self.count = client, dry, [], defaultdict(int)

    def set(self, ref, data, kind):
        self.count[kind] += 1
        if not self.dry:
            self.ops.append((ref, data))
            if len(self.ops) >= BATCH:
                self.flush()

    def flush(self):
        if self.dry or not self.ops:
            return
        b = self.client.batch()
        for ref, data in self.ops:
            b.set(ref, data)
        b.commit()
        self.ops = []


def migrate(path, dry, force=False):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    app = create_app()
    warnings = []
    with app.app_context():
        client = fs()
        # Re-ejecutar DESPUÉS del corte sobrescribiría datos nuevos (check-ins,
        # registros) con los viejos de SQLite. Se exige --force explícito.
        if not dry and not force and client.collection('_migrations').document('sqlite_v1').get().exists:
            sys.exit('Ya se migró antes. Re-ejecutar sobrescribe datos nuevos; usa --force sólo si es intencional.')
        w = Writer(client, dry)
        col = client.collection

        for t in rows(conn, 'tenants'):
            w.set(col('tenants').document(t['id']), {
                'name': t['name'], 'slug': t['slug'], 'plan': t.get('plan') or 'starter',
                'settings': t.get('settings') or '{}', 'is_active': t.get('is_active', 1),
                'created_at': iso(t.get('created_at'))}, 'tenants')

        seen_emails = {}
        for u in rows(conn, 'users'):
            email = (u['email'] or '').strip().lower()
            if email in seen_emails:  # v1 permitía el mismo email en dos tenants
                warnings.append(f'Email duplicado {email}: se conserva {seen_emails[email]}, se omite {u["id"]}')
                continue
            seen_emails[email] = u['id']
            w.set(col('user_emails').document(email), {'user_id': u['id'], 'tenant_id': u['tenant_id']}, 'user_emails')
            w.set(col('users').document(u['id']), {
                'tenant_id': u['tenant_id'], 'email': email, 'password_hash': u['password_hash'],
                'name': u['name'], 'role': u.get('role') or 'organizer', 'is_active': u.get('is_active', 1),
                'created_at': iso(u.get('created_at'))}, 'users')

        for v in rows(conn, 'vendors'):
            w.set(col('vendors').document(v['id']), {**{k: v.get(k) for k in (
                'tenant_id', 'name', 'service_type', 'contact_name', 'contact_email', 'contact_phone', 'notes', 'is_active')},
                'created_at': iso(v.get('created_at'))}, 'vendors')

        ext = {r['event_id']: r for r in rows(conn, 'event_settings_ext')}
        events = {e['id']: e for e in rows(conn, 'events')}
        for e in events.values():
            data = {k: e.get(k) for k in ('tenant_id', 'name', 'slug', 'description', 'country', 'city', 'venue_name',
                                          'venue_address', 'starts_at', 'ends_at', 'capacity', 'timezone', 'status',
                                          'settings', 'created_by')}
            data.update({'created_at': iso(e.get('created_at')), 'updated_at': iso(e.get('updated_at')),
                         'deleted_at': iso(e.get('deleted_at')),
                         'show_on_landing': (ext.get(e['id']) or {}).get('show_on_landing', 1)})
            w.set(col('events').document(e['id']), data, 'events')
            if e['id'] in ext:
                x = ext[e['id']]
                w.set(col('events').document(e['id']).collection('config').document('gallery'), {
                    k: x.get(k) for k in ('cover_photo', 'gallery_title', 'gallery_desc', 'show_on_landing', 'primary_color')
                } | {'updated_at': iso(x.get('updated_at'))}, 'gallery')

        def sub(eid, name):
            return col('events').document(eid).collection(name)

        for z in rows(conn, 'zones'):
            w.set(sub(z['event_id'], 'zones').document(z['id']), {
                k: z.get(k) for k in ('name', 'type', 'capacity', 'color_hex', 'position')
            } | {'created_at': iso(z.get('created_at'))}, 'zones')

        allergies = defaultdict(list)
        for a in rows(conn, 'allergies'):
            allergies[a['guest_id']].append({'id': a['id'], 'allergen_type': a['allergen_type'],
                                             'severity': a.get('severity') or 'intolerance', 'notes': a.get('notes'),
                                             'created_at': iso(a.get('created_at'))})
        qrs = defaultdict(list)
        for q in rows(conn, 'qr_codes'):
            qrs[q['guest_id']].append(q)
        checkins = {}
        for c in sorted(rows(conn, 'checkins'), key=lambda c: c.get('checked_in_at') or ''):
            checkins.setdefault((c['event_id'], c['guest_id']), c)  # el primero es el válido

        guests_by_event = defaultdict(list)
        for gst in rows(conn, 'guests'):
            if gst['event_id'] not in events:
                warnings.append(f'Invitado {gst["id"]} huérfano (evento inexistente): omitido')
                continue
            guests_by_event[gst['event_id']].append(gst)
        guest_names = {}
        for eid, glist in guests_by_event.items():
            for gst in glist:
                gid = gst['id']
                al = allergies.get(gid, [])
                ci = checkins.get((eid, gid))
                qr = sorted(qrs.get(gid, []), key=lambda q: q.get('created_at') or '')[-1:] or [None]
                qr = qr[0]
                try:
                    meta = json.loads(gst.get('metadata') or '{}')
                except ValueError:
                    meta = {}
                doc = {k: gst.get(k) for k in ('zone_id', 'first_name', 'last_name', 'email', 'phone', 'group_name',
                                               'guest_type', 'rsvp_status', 'dietary_notes', 'import_batch_id')}
                doc.update({'email': (doc['email'] or '').lower() or None, 'metadata': meta,
                            'rsvp_at': iso(gst.get('rsvp_at')), 'created_at': iso(gst.get('created_at')),
                            'updated_at': iso(gst.get('updated_at')), 'allergies': al,
                            'checked_in': bool(ci), 'checked_in_at': iso(ci['checked_in_at']) if ci else None,
                            'qr_token': qr['token'] if qr else None, 'seat': None, **services.allergy_index(al)})
                doc.update(services.guest_search_fields(doc))
                w.set(sub(eid, 'guests').document(gid), doc, 'guests')
                guest_names[gid] = doc
                if qr:
                    w.set(col('qr_tokens').document(qr['token']), {
                        'guest_id': gid, 'event_id': eid, 'tenant_id': events[eid]['tenant_id'],
                        'is_used': 1 if (qr.get('is_used') or ci) else 0, 'used_at': iso(qr.get('used_at')),
                        'expires_at': qr.get('expires_at'), 'version': qr.get('version') or 1,
                        'created_at': iso(qr.get('created_at'))}, 'qr_tokens')
                if ci:
                    w.set(sub(eid, 'checkins').document(gid), {
                        'checkin_id': ci['id'], 'guest_id': gid, 'qr_token': qr['token'] if qr else None,
                        'checked_in_at': iso(ci['checked_in_at']), 'checked_in_by': ci.get('checked_in_by'),
                        'device_id': ci.get('device_id'), 'method': ci.get('method') or 'qr',
                        'first_name': doc['first_name'], 'last_name': doc['last_name']}, 'checkins')

        zones_by_id = {z['id']: z for z in rows(conn, 'zones')}
        winners = defaultdict(list)
        for rw in rows(conn, 'raffle_winners'):
            winners[rw['raffle_id']].append(rw)
        for r in rows(conn, 'raffles'):
            eid = r['event_id']
            ws = []
            for rw in sorted(winners.get(r['id'], []), key=lambda x: x.get('position') or 0):
                gst = guest_names.get(rw['guest_id']) or {}
                ws.append({'id': rw['id'], 'raffle_id': r['id'], 'guest_id': rw['guest_id'], 'position': rw['position'],
                           'pool_size': rw.get('pool_size'), 'first_name': gst.get('first_name'),
                           'last_name': gst.get('last_name'),
                           'zone_name': (zones_by_id.get(gst.get('zone_id')) or {}).get('name'),
                           'notified_at': iso(rw.get('notified_at')), 'created_at': iso(rw.get('created_at'))})
                rref = sub(eid, 'raffles').document(r['id'])
                w.set(rref.collection('slots').document(str(rw['position'])), {'guest_id': rw['guest_id']}, 'raffle_slots')
                w.set(rref.collection('guest_wins').document(rw['guest_id']), {'position': rw['position']}, 'raffle_slots')
                w.set(sub(eid, 'raffle_winners').document(rw['guest_id']), {'raffle_id': r['id']}, 'raffle_slots')
            w.set(sub(eid, 'raffles').document(r['id']), {k: r.get(k) for k in (
                'name', 'prize_description', 'prize_image_url', 'require_checkin', 'filter_zone_id', 'filter_guest_type',
                'exclude_prev_winners', 'max_winners', 'status', 'display_order')} | {
                'event_id': eid, 'winners': ws, 'drawn_at': iso(r.get('drawn_at')), 'created_at': iso(r.get('created_at'))},
                'raffles')

        for s in rows(conn, 'schedules'):
            w.set(sub(s['event_id'], 'schedule').document(s['id']), {k: s.get(k) for k in (
                'title', 'description', 'type', 'starts_at', 'ends_at', 'is_public', 'notify_before_min',
                'notification_sent')} | {'event_id': s['event_id'], 'notified_at': iso(s.get('notified_at')),
                                         'created_at': iso(s.get('created_at'))}, 'schedule')

        for s in rows(conn, 'streaming_configs'):
            w.set(sub(s['event_id'], 'config').document('streaming'), {k: s.get(k) for k in (
                'provider', 'stream_id', 'embed_url', 'is_live', 'recording_url', 'access_until')} | {
                'created_at': iso(s.get('created_at'))}, 'streaming')

        vbudgets = {vb['event_vendor_id']: vb for vb in rows(conn, 'vendor_budgets')}
        for ev in rows(conn, 'event_vendors'):
            vb = vbudgets.get(ev['id'])
            w.set(sub(ev['event_id'], 'vendors').document(ev['id']), {k: ev.get(k) for k in (
                'vendor_id', 'role', 'permissions', 'notes', 'access_code')} | {
                'confirmed_at': iso(ev.get('confirmed_at')), 'created_at': iso(ev.get('created_at')),
                'budget': ({'authorized': vb.get('authorized') or 0, 'currency': vb.get('currency') or 'MXN',
                            'notes': vb.get('notes'), 'created_at': iso(vb.get('created_at')),
                            'updated_at': iso(vb.get('updated_at'))} if vb else None)}, 'event_vendors')

        for b in rows(conn, 'event_budgets'):
            w.set(sub(b['event_id'], 'config').document('budget'), {k: b.get(k) for k in (
                'tenant_id', 'total_budget', 'currency', 'notes', 'created_by')} | {
                'created_at': iso(b.get('created_at')), 'updated_at': iso(b.get('updated_at'))}, 'budget')
        for c in rows(conn, 'budget_categories'):
            w.set(sub(c['event_id'], 'budget_categories').document(c['id']), {k: c.get(k) for k in (
                'name', 'allocated', 'color_hex', 'sort_order')} | {'created_at': iso(c.get('created_at'))}, 'categories')
        for x in rows(conn, 'expenses'):
            w.set(sub(x['event_id'], 'expenses').document(x['id']), {k: x.get(k) for k in (
                'tenant_id', 'category_id', 'vendor_id', 'event_vendor_id', 'description', 'amount', 'currency', 'status',
                'payment_method', 'receipt_ref', 'notes', 'expense_date', 'created_by')} | {
                'created_at': iso(x.get('created_at')), 'updated_at': iso(x.get('updated_at'))}, 'expenses')

        for ib in rows(conn, 'import_batches'):
            w.set(sub(ib['event_id'], 'import_batches').document(ib['id']), {k: ib.get(k) for k in (
                'filename', 'total_rows', 'inserted', 'errors', 'duplicates', 'status', 'created_by')} | {
                'completed_at': iso(ib.get('completed_at')), 'created_at': iso(ib.get('created_at'))}, 'import_batches')

        downloads = defaultdict(int)
        for d in rows(conn, 'photo_downloads'):
            downloads[d['photo_id']] += 1
        store = None if dry else media.store()
        for p in rows(conn, 'event_photos'):
            full_b, thumb_b = b64_bytes(p.get('image_data')), b64_bytes(p.get('thumb_data'))
            if not full_b:
                warnings.append(f'Foto {p["id"]} sin datos: omitida')
                continue
            full_path, thumb_path = media.photo_paths(p['tenant_id'], p['event_id'], p['id'])
            if store:
                store.put(full_path, full_b, 'image/jpeg')
                store.put(thumb_path, thumb_b or full_b, 'image/jpeg')
            w.set(sub(p['event_id'], 'photos').document(p['id']), {k: p.get(k) for k in (
                'tenant_id', 'filename', 'caption', 'file_size', 'width', 'height', 'is_public', 'sort_order',
                'uploaded_by')} | {'storage_path': full_path, 'thumb_path': thumb_path, 'mime_type': 'image/jpeg',
                                   'download_count': downloads[p['id']], 'created_at': iso(p.get('created_at'))}, 'photos')

        w.flush()
        if not dry:
            col('_migrations').document('sqlite_v1').set({'source': os.path.basename(path), 'at': now_iso(),
                                                          'counts': dict(w.count)})
    print(('[DRY-RUN] ' if dry else '') + 'Documentos por tipo:')
    for k, v in sorted(w.count.items()):
        print(f'  {k:16} {v}')
    for msg in warnings:
        print('  ⚠', msg)
    return dict(w.count), warnings


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('sqlite_path')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--force', action='store_true', help='permitir re-ejecución (sobrescribe)')
    a = ap.parse_args()
    migrate(a.sqlite_path, a.dry_run, a.force)
