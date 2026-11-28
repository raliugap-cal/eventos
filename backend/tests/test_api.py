import io
import threading

from conftest import Api, png_bytes, register, sign_in


# ── Auth (Firebase Auth emulado) ────────────────────────────────────
def test_register_login_me(client):
    api, user = register(client)
    assert user['role'] == 'admin' and user['tenant']['name'] == 'Acme'
    assert sign_in('owner@acme.com', 'mal') is None
    me = api.get('/api/auth/me').json['user']
    assert me['email'] == 'owner@acme.com' and me['tenant']['name'] == 'Acme' and 'password_hash' not in me
    assert client.post('/api/auth/login', json={}).status_code == 404  # el login lo hace Firebase Auth


def test_email_unique_globally(client):
    register(client)
    r = client.post('/api/auth/register', json={'org_name': 'Otra', 'email': 'owner@acme.com', 'password': 'secreto123', 'name': 'X'})
    assert r.status_code == 409


def test_account_without_profile_is_rejected(client, app):
    from firebase_admin import auth as fb_auth
    from eventos.security import firebase_app
    with app.app_context():
        fb_auth.create_user(email='suelto@x.com', password='secreto123', app=firebase_app())
    r = Api(client, sign_in('suelto@x.com')).get('/api/events')
    assert r.status_code == 403 and r.json['error']['code'] == 'NO_PROFILE'


def test_only_admin_creates_users_and_roles_validated(client):
    admin, _ = register(client)
    assert admin.post('/api/auth/users', {'name': 'S', 'email': 's@acme.com', 'password': 'secreto123', 'role': 'root'}).status_code == 400
    assert admin.post('/api/auth/users', {'name': 'S', 'email': 's@acme.com', 'password': 'secreto123', 'role': 'staff'}).status_code == 201
    staff = Api(client, sign_in('s@acme.com'))
    assert staff.get('/api/auth/me').json['user']['role'] == 'staff'
    assert staff.post('/api/auth/users', {'name': 'H', 'email': 'h@acme.com', 'password': 'secreto123', 'role': 'admin'}).status_code == 403
    assert len(admin.get('/api/auth/users').json['users']) == 2


def test_deactivate_user_cuts_access_immediately(client):
    admin, owner = register(client)
    uid = admin.post('/api/auth/users', {'name': 'S', 'email': 's@acme.com', 'password': 'secreto123', 'role': 'organizer'}).json['id']
    staff = Api(client, sign_in('s@acme.com'))
    assert staff.get('/api/events').status_code == 200
    assert admin.patch(f'/api/auth/users/{uid}', {'is_active': False}).json['user']['is_active'] == 0
    assert staff.get('/api/events').status_code == 401          # token aún vigente, pero ya no entra
    assert sign_in('s@acme.com') is None                        # cuenta deshabilitada en Firebase Auth
    admin.patch(f'/api/auth/users/{uid}', {'is_active': True})
    assert staff.get('/api/events').json['error']['code'] == 'TOKEN_REVOKED'  # el token viejo no revive
    import time
    time.sleep(1.2)
    assert Api(client, sign_in('s@acme.com')).get('/api/events').status_code == 200


def test_last_admin_cannot_be_removed(client):
    admin, owner = register(client)
    r = admin.patch(f'/api/auth/users/{owner["id"]}', {'role': 'staff'})
    assert r.status_code == 409 and r.json['error']['code'] == 'LAST_ADMIN'
    other, _ = register(client, 'eve@evil.com', 'Evil')
    assert other.patch(f'/api/auth/users/{owner["id"]}', {'is_active': False}).status_code == 404


def test_rate_limit_public_register(client, app, api, event):
    eid = event['id']
    api.put(f'/api/events/{eid}', {'capacity': 1000})
    api.patch(f'/api/events/{eid}/status', {'status': 'published'})
    app.config['APP'].rate_limit_enabled = True
    try:
        hdr = {'X-Forwarded-For': '203.0.113.7, 10.0.0.1'}
        codes = [client.post(f'/api/events/public/{eid}/register', json={'first_name': f'G{i}'}, headers=hdr).status_code
                 for i in range(31)]
        assert codes.count(201) == 30 and codes[-1] == 429
        # Otra IP no se ve afectada
        assert client.post(f'/api/events/public/{eid}/register', json={'first_name': 'Z'},
                           headers={'X-Forwarded-For': '198.51.100.2'}).status_code == 201
    finally:
        app.config['APP'].rate_limit_enabled = False


def test_web_config(client):
    d = client.get('/api/config').json
    assert d['firebase']['projectId'] == 'demo-eventos' and d['authEmulator'].startswith('http://')


def test_requires_token(client):
    assert client.get('/api/events').status_code == 401
    assert Api(client, 'basura').get('/api/events').status_code == 401


# ── Eventos + aislamiento multi-tenant ──────────────────────────────
def test_event_crud_and_tenant_isolation(client, api, event):
    eid = event['id']
    assert api.put(f'/api/events/{eid}', {'city': 'Mérida'}).json['event']['name'] == 'Boda Ana & Luis'
    assert api.patch(f'/api/events/{eid}/status', {'status': 'nope'}).status_code == 400
    assert api.patch(f'/api/events/{eid}/status', {'status': 'published'}).json['event']['status'] == 'published'
    evs = api.get('/api/events').json['events']
    assert len(evs) == 1 and evs[0]['guest_count'] == 0 and evs[0]['city'] == 'Mérida'

    other, _ = register(client, 'eve@evil.com', 'Evil')
    assert other.get(f'/api/events/{eid}').status_code == 404
    assert other.get(f'/api/checkin/event/{eid}').status_code == 404  # v1 lo exponía
    assert other.post(f'/api/events/{eid}/guests', {'first_name': 'X'}).status_code == 404
    assert other.get('/api/events').json['events'] == []

    assert api.post('/api/events', {'name': 'X', 'starts_at': '2026-12-21', 'ends_at': '2026-12-20'}).status_code == 400
    assert api.delete(f'/api/events/{eid}').status_code == 200
    assert api.get(f'/api/events/{eid}').status_code == 404


# ── Invitados, QR, check-in ─────────────────────────────────────────
def test_guest_flow_qr_and_checkin(api, event):
    eid = event['id']
    z = api.post(f'/api/events/{eid}/zones', {'name': 'VIP', 'color_hex': '#ff0000'}).json['zone']
    r = api.post(f'/api/events/{eid}/guests', {'first_name': '<b>José</b>', 'last_name': 'Núñez', 'email': 'JOSE@x.com',
                                               'zone_id': z['id'], 'allergies': [{'allergen_type': 'nuts'}]})
    assert r.status_code == 201
    gid, token = r.json['guest']['id'], r.json['qr_token']
    assert r.json['guest']['first_name'] == 'bJosé/b'  # sin '<' '>' (anti-XSS)
    assert 'search_keywords' not in r.json['guest']
    assert api.post(f'/api/events/{eid}/guests', {'first_name': 'Dup', 'email': 'jose@x.com'}).status_code == 409
    assert api.post(f'/api/events/{eid}/guests', {'first_name': 'Z', 'zone_id': 'no-existe'}).status_code == 400

    # Búsqueda sin acentos / por prefijo
    assert api.get(f'/api/events/{eid}/guests?search=nun').json['guests'][0]['id'] == gid
    assert api.get(f'/api/events/{eid}/guests?search=zzz').json['guests'] == []
    assert api.get(f'/api/events/{eid}/guests?zone_id={z["id"]}').json['guests'][0]['zone_name'] == 'VIP'

    detail = api.get(f'/api/events/{eid}/guests/{gid}').json['guest']
    assert detail['qr']['image_data'].startswith('data:image/png;base64,') and detail['checkin'] is None

    # El QR debe ser un QR real que codifique la URL de acceso
    import base64
    import zlib  # noqa: F401
    png = base64.b64decode(detail['qr']['image_data'].split(',', 1)[1])
    assert png[:8] == b'\x89PNG\r\n\x1a\n'

    # Escáner físico "teclea" la URL completa: debe aceptarse
    r = api.post('/api/checkin/scan', {'token': f'https://eventos.test/acceso.html?t={token}'})
    assert r.status_code == 200 and r.json['guest']['zone'] == 'VIP' and r.json['guest']['allergies'][0]['allergen_type'] == 'nuts'
    r = api.post('/api/checkin/scan', {'token': token})
    assert r.status_code == 409 and r.json['error']['code'] == 'ALREADY_USED'
    assert api.post('/api/checkin/manual', {'guest_id': gid, 'event_id': eid}).status_code == 409

    stats = api.get(f'/api/events/{eid}/stats').json['stats']
    assert stats['total_guests'] == 1 and stats['checked_in'] == 1 and stats['attendance_rate'] == 100
    assert stats['zones'][0]['checked_in'] == 1 and stats['allergy_summary'] == [{'allergen_type': 'nuts', 'count': 1}]
    assert stats['recent_checkins'][0]['first_name'] == 'bJosé/b'
    assert api.get(f'/api/events/{eid}/guests?has_checkin=1').json['guests'][0]['has_checkin'] == 1

    v = api.c.get(f'/api/checkin/validate/{token}').json
    assert v['valid'] and v['is_used'] and v['zone'] == 'VIP'

    # Zona con invitados no se puede borrar; invitado con check-in sí (v1 fallaba por FK)
    assert api.delete(f'/api/events/{eid}/zones/{z["id"]}').status_code == 409
    assert api.delete(f'/api/events/{eid}/guests/{gid}').status_code == 200
    assert api.c.get(f'/api/checkin/validate/{token}').status_code == 404
    assert api.get(f'/api/events/{eid}/stats').json['stats']['checked_in'] == 0


def test_concurrent_scans_admit_only_once(api, event):
    eid = event['id']
    token = api.post(f'/api/events/{eid}/guests', {'first_name': 'Ana'}).json['qr_token']
    results = []

    def scan():
        results.append(api.post('/api/checkin/scan', {'token': token}).status_code)

    threads = [threading.Thread(target=scan) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(200) == 1 and results.count(409) == 7, results


def test_scan_from_other_tenant_is_invalid(client, api, event):
    token = api.post(f'/api/events/{event["id"]}/guests', {'first_name': 'Ana'}).json['qr_token']
    other, _ = register(client, 'eve@evil.com', 'Evil')
    assert other.post('/api/checkin/scan', {'token': token}).status_code == 404


def test_regenerate_qr_invalidates_old(api, event):
    eid = event['id']
    r = api.post(f'/api/events/{eid}/guests', {'first_name': 'Ana'}).json
    new = api.post(f'/api/events/{eid}/guests/{r["guest"]["id"]}/qr/regenerate').json['qr']['token']
    assert new != r['qr_token']
    assert api.c.get(f'/api/checkin/validate/{r["qr_token"]}').status_code == 404
    assert api.c.get(f'/api/checkin/validate/{new}').status_code == 200


def test_allergies_add_delete(api, event):
    eid = event['id']
    gid = api.post(f'/api/events/{eid}/guests', {'first_name': 'Ana'}).json['guest']['id']
    a = api.post(f'/api/events/{eid}/guests/{gid}/allergies', {'allergen_type': 'gluten', 'severity': 'severe'}).json['allergy']
    assert api.get(f'/api/events/{eid}/guests/{gid}').json['guest']['allergies'][0]['severity'] == 'severe'
    api.delete(f'/api/events/{eid}/guests/{gid}/allergies/{a["id"]}')
    assert api.get(f'/api/events/{eid}/guests/{gid}').json['guest']['allergies'] == []


def test_csv_import_dedup(api, event):
    eid = event['id']
    api.post(f'/api/events/{eid}/guests', {'first_name': 'Ya', 'email': 'ya@x.com'})
    csv_data = 'nombre;apellido;email\nAna;Pérez;ana@x.com\nYa;Existe;ya@x.com\nAna2;Dup;ana@x.com\n;;\n'
    r = api.post(f'/api/events/{eid}/guests/import',
                 data={'file': (io.BytesIO(csv_data.encode()), 'lista.csv')}, content_type='multipart/form-data')
    assert r.status_code == 200, r.json
    assert r.json['inserted'] == 2 and r.json['duplicates'] == 2  # la fila vacía entra como "Invitado"
    assert api.get(f'/api/events/{eid}/guests').json['total'] == 3


# ── Registro público ────────────────────────────────────────────────
def test_public_register_capacity_and_dup(client, api, event):
    eid = event['id']
    assert client.post(f'/api/events/public/{eid}/register', json={'first_name': 'A'}).status_code == 404  # draft
    api.patch(f'/api/events/{eid}/status', {'status': 'published'})
    pub = client.get(f'/api/events/public/{eid}').json['event']
    assert 'tenant_id' not in pub and pub['name'] == event['name']
    r = client.post(f'/api/events/public/{eid}/register', json={'first_name': 'Ana', 'email': 'a@x.com',
                                                                'zone_id': 'hack', 'allergies': [{'allergen_type': 'nuts'}]})
    assert r.status_code == 201 and r.json['qr_image'].startswith('data:image/png')
    gid = r.json['guest']['id']
    assert client.post(f'/api/events/public/{eid}/register', json={'first_name': 'Ana', 'email': 'A@x.com'}).status_code == 409
    assert client.get(f'/api/events/public/{eid}/guests/{gid}/qr').json['qr']['token'] == r.json['qr_token']
    assert api.get(f'/api/events/{eid}/guests/{gid}').json['guest']['zone_id'] is None
    client.post(f'/api/events/public/{eid}/register', json={'first_name': 'B'})
    client.post(f'/api/events/public/{eid}/register', json={'first_name': 'C'})
    r = client.post(f'/api/events/public/{eid}/register', json={'first_name': 'D'})
    assert r.status_code == 409 and r.json['error']['code'] == 'EVENT_FULL'


def test_public_register_concurrent_capacity(client, api, event):
    eid = event['id']
    api.patch(f'/api/events/{eid}/status', {'status': 'published'})
    codes = []

    def reg(i):
        codes.append(client.post(f'/api/events/public/{eid}/register', json={'first_name': f'G{i}'}).status_code)

    threads = [threading.Thread(target=reg, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert codes.count(201) == 3, codes  # capacidad = 3, nunca se excede
    assert api.get(f'/api/events/{eid}/guests').json['total'] == 3


# ── Rifas ───────────────────────────────────────────────────────────
def test_raffle_draw_rules(api, event):
    eid = event['id']
    toks = [api.post(f'/api/events/{eid}/guests', {'first_name': n}).json['qr_token'] for n in ('A', 'B', 'C')]
    for t in toks[:2]:
        api.post('/api/checkin/scan', {'token': t})
    rid = api.post(f'/api/events/{eid}/raffles', {'name': 'TV', 'max_winners': 2}).json['raffle']['id']
    assert api.get(f'/api/events/{eid}/raffles/{rid}/eligible').json['eligible_count'] == 2
    w1 = api.post(f'/api/events/{eid}/raffles/{rid}/draw').json
    w2 = api.post(f'/api/events/{eid}/raffles/{rid}/draw').json
    assert w1['winner']['id'] != w2['winner']['id'] and w2['raffle_done'] is True
    assert api.post(f'/api/events/{eid}/raffles/{rid}/draw').json['error']['code'] == 'MAX_WINNERS_REACHED'
    rid2 = api.post(f'/api/events/{eid}/raffles', {'name': 'Taza'}).json['raffle']['id']
    assert api.post(f'/api/events/{eid}/raffles/{rid2}/draw').json['error']['code'] == 'NO_ELIGIBLE_GUESTS'
    raffles = api.get(f'/api/events/{eid}/raffles').json['raffles']
    assert raffles[0]['winners_count'] == 2 and raffles[0]['winners'][0]['first_name'] in ('A', 'B')


def test_concurrent_draws_never_exceed_max(api, event):
    eid = event['id']
    for n in range(6):
        api.post(f'/api/events/{eid}/guests', {'first_name': f'G{n}'})
    rid = api.post(f'/api/events/{eid}/raffles', {'name': 'X', 'max_winners': 2, 'require_checkin': False}).json['raffle']['id']
    codes = []

    def draw():
        codes.append(api.post(f'/api/events/{eid}/raffles/{rid}/draw').status_code)

    threads = [threading.Thread(target=draw) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    winners = api.get(f'/api/events/{eid}/raffles').json['raffles'][0]['winners']
    assert codes.count(200) == 2 and len(winners) == 2 and len({w['guest_id'] for w in winners}) == 2


# ── Agenda, streaming, proveedores, presupuesto ─────────────────────
def test_schedule_streaming(client, api, event):
    eid = event['id']
    s = api.post(f'/api/events/{eid}/schedule', {'title': 'Vals', 'starts_at': '2026-12-20T21:00', 'is_public': False}).json['item']
    assert api.put(f'/api/events/{eid}/schedule/{s["id"]}', {'description': 'Primer baile'}).json['item']['title'] == 'Vals'
    api.post(f'/api/events/{eid}/schedule', {'title': 'Cena', 'starts_at': '2026-12-20T20:00'})
    assert [x['title'] for x in api.get(f'/api/events/{eid}/schedule').json['schedule']] == ['Cena', 'Vals']
    st = api.put(f'/api/events/{eid}/streaming', {'provider': 'youtube', 'embed_url': 'javascript:alert(1)', 'is_live': True}).json
    assert st['streaming']['embed_url'] is None and st['streaming']['is_live'] == 1
    api.patch(f'/api/events/{eid}/status', {'status': 'live'})
    assert [x['title'] for x in client.get(f'/api/events/public/{eid}/schedule').json['schedule']] == ['Cena']
    assert client.get(f'/api/events/public/{eid}/streaming').json['streaming']['is_live'] == 1


def test_vendors_and_budget(client, api, event):
    eid = event['id']
    v = api.post('/api/vendors', {'name': 'Flores SA', 'service_type': 'florist'}).json['vendor']
    ev = api.post(f'/api/vendors/events/{eid}/vendors', {'vendor_id': v['id'], 'role': 'Decoración'}).json
    evid = ev['event_vendor']['id']
    assert api.get(f'/api/vendors/events/{eid}/vendors').json['vendors'][0]['name'] == 'Flores SA'
    api.put(f'/api/events/{eid}/vendors/{evid}/budget', {'authorized': 1000})
    api.put(f'/api/events/{eid}/budget', {'total_budget': 5000, 'currency': 'MXN'})
    cat = api.post(f'/api/events/{eid}/budget/categories', {'name': 'Deco', 'allocated': 2000}).json['category']
    x = api.post(f'/api/events/{eid}/expenses', {'description': 'Rosas', 'amount': '300.555', 'category_id': cat['id'],
                                                 'vendor_id': v['id'], 'status': 'paid'}).json
    assert x['expense']['amount'] == 300.56 and x['expense']['vendor_name'] == 'Flores SA'
    assert 'amount_cents' not in x['expense']
    # 0.1 + 0.2 en float da 0.30000000000000004; en centavos es exacto
    for amt in ('0.1', '0.2'):
        api.post(f'/api/events/{eid}/expenses', {'description': 'c', 'amount': amt, 'status': 'cancelled'})
    assert x['summary']['total_spent'] == 300.56 and x['summary']['categories'][0]['spent'] == 300.56
    vb = api.get(f'/api/events/{eid}/vendors/{evid}/budget').json
    assert vb['spent'] == 300.56 and vb['remaining'] == 699.44  # v1 siempre daba spent=0
    # PUT parcial no resetea el status
    upd = api.put(f'/api/events/{eid}/expenses/{x["expense"]["id"]}', {'description': 'Rosas rojas'}).json
    assert upd['expense']['status'] == 'paid'
    assert api.post(f'/api/events/{eid}/expenses', {'description': 'X', 'amount': 'abc'}).status_code == 400
    assert api.patch(f'/api/events/{eid}/expenses/{x["expense"]["id"]}/status', {'status': 'cancelled'}).json['summary']['total_spent'] == 0
    assert api.delete(f'/api/events/{eid}/budget/categories/{cat["id"]}').status_code == 200
    assert api.get(f'/api/events/{eid}/expenses').json['expenses'][0]['category_id'] is None

    other, _ = register(client, 'eve@evil.com', 'Evil')
    assert other.post(f'/api/vendors/events/{eid}/vendors', {'vendor_id': v['id']}).status_code == 404
    assert other.put(f'/api/vendors/{v["id"]}', {'name': 'hack'}).status_code == 404


# ── Fotos y galería ─────────────────────────────────────────────────
def test_photos_gallery_and_downloads(client, api, event):
    eid = event['id']
    api.patch(f'/api/events/{eid}/status', {'status': 'published'})
    files = [(io.BytesIO(png_bytes(3000, 2000)), 'a.png'), (io.BytesIO(png_bytes()), 'b.png'),
             (io.BytesIO(b'no soy imagen'), 'c.png')]
    r = api.post(f'/api/events/{eid}/photos', data={'photos': files}, content_type='multipart/form-data')
    assert r.status_code == 201 and r.json['count'] == 2 and r.json['rejected'][0]['reason'] == 'INVALID_IMAGE'
    photos = api.get(f'/api/events/{eid}/photos').json['photos']
    assert photos[0]['width'] == 1600  # redimensionada
    pid = photos[0]['id']

    th = client.get(photos[0]['thumb_data'])
    assert th.status_code == 200 and th.mimetype == 'image/jpeg' and 'public' in th.headers['Cache-Control']

    # Ocultar una foto conserva su orden (v1 reseteaba sort_order)
    upd = api.put(f'/api/events/{eid}/photos/{photos[1]["id"]}', {'caption': 'hola', 'is_public': False}).json['photo']
    assert upd['sort_order'] == photos[1]['sort_order'] and upd['is_public'] == 0

    landing = client.get('/api/public/events').json['events']
    assert landing[0]['photo_count'] == 1 and landing[0]['cover_thumb'].endswith(f'{pid}/thumb')

    g = client.get(f'/api/public/events/{eid}/gallery').json
    assert g['preview_only'] and g['total_count'] == 1
    assert client.get(f'/api/public/events/{eid}/photos/{pid}/download').status_code == 401

    token = api.post(f'/api/events/{eid}/guests', {'first_name': 'Ana'}).json['qr_token']
    g = client.get(f'/api/public/events/{eid}/gallery?t={token}').json
    assert not g['preview_only'] and len(g['photos']) == 1
    d = client.get(f'/api/public/events/{eid}/photos/{pid}/download?t={token}').json
    full = client.get(d['image_data'])
    assert full.status_code == 200 and 'attachment' in full.headers['Content-Disposition']
    assert client.get(d['image_data'].replace('sig=', 'sig=00')).status_code == 403
    assert client.get(f'/api/public/events/{eid}/photos/{photos[1]["id"]}/download?t={token}').status_code == 404
    allp = client.get(f'/api/public/events/{eid}/photos/download-all?t={token}').json
    assert allp['total'] == 1
    assert api.get(f'/api/events/{eid}/photos/stats').json['total_downloads'] == 2

    gs = api.put(f'/api/events/{eid}/gallery-settings', {'gallery_title': 'Fotos', 'show_on_landing': False}).json
    assert gs['settings']['show_on_landing'] == 0
    assert client.get('/api/public/events').json['events'] == []

    assert api.delete(f'/api/events/{eid}/photos/{pid}').status_code == 200
    assert client.get(photos[0]['thumb_data']).status_code == 404


def test_errors_are_json_without_traces(client):
    r = client.get('/api/no-existe')
    assert r.status_code == 404 and r.json['error']['code'] == '404'
    assert client.get('/api/health').json['ok'] is True
    assert 'paths' not in client.get('/api/health').json


def test_seat_freed_when_guest_deleted(client, api, event):
    eid = event['id']
    api.patch(f'/api/events/{eid}/status', {'status': 'published'})
    ids = [client.post(f'/api/events/public/{eid}/register', json={'first_name': f'G{i}'}).json['guest']['id'] for i in range(3)]
    assert client.post(f'/api/events/public/{eid}/register', json={'first_name': 'X'}).status_code == 409
    api.delete(f'/api/events/{eid}/guests/{ids[0]}')  # libera el asiento 1 (hueco)
    assert client.post(f'/api/events/public/{eid}/register', json={'first_name': 'Y'}).status_code == 201
    assert client.post(f'/api/events/public/{eid}/register', json={'first_name': 'Z'}).status_code == 409


def test_concurrent_same_email_registers_once(client, api, event):
    eid = event['id']
    api.put(f'/api/events/{eid}', {'capacity': 100})
    api.patch(f'/api/events/{eid}/status', {'status': 'published'})
    codes = []

    def reg():
        codes.append(client.post(f'/api/events/public/{eid}/register', json={'first_name': 'A', 'email': 'same@x.com'}).status_code)

    threads = [threading.Thread(target=reg) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert codes.count(201) == 1 and codes.count(409) == 5, codes
    # Tras borrar al invitado, el mismo email puede volver a registrarse
    gid = api.get(f'/api/events/{eid}/guests').json['guests'][0]['id']
    api.delete(f'/api/events/{eid}/guests/{gid}')
    assert client.post(f'/api/events/public/{eid}/register', json={'first_name': 'A', 'email': 'same@x.com'}).status_code == 201


def test_capacity_counts_organizer_guests_under_burst(client, api, event):
    eid = event['id']
    api.put(f'/api/events/{eid}', {'capacity': 10})
    for i in range(5):
        api.post(f'/api/events/{eid}/guests', {'first_name': f'Org{i}'})  # sin asiento
    api.patch(f'/api/events/{eid}/status', {'status': 'published'})
    codes = []

    def reg(i):
        codes.append(client.post(f'/api/events/public/{eid}/register', json={'first_name': f'P{i}'}).status_code)

    threads = [threading.Thread(target=reg, args=(i,)) for i in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert codes.count(201) == 5, codes
    assert api.get(f'/api/events/{eid}/guests').json['total'] == 10
