"""Las pruebas corren contra el EMULADOR de Firestore (no contra mocks), para
validar transacciones, agregaciones y consultas reales:

    cd backend && firebase emulators:exec --only firestore --project demo-eventos "pytest -q"
"""
import io
import os
import sys
import urllib.request

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PROJECT = 'demo-eventos'


@pytest.fixture(scope='session')
def app(tmp_path_factory):
    if not os.environ.get('FIRESTORE_EMULATOR_HOST'):
        pytest.skip('FIRESTORE_EMULATOR_HOST no definido: ejecutar con el emulador de Firestore')
    os.environ['GOOGLE_CLOUD_PROJECT'] = PROJECT
    os.environ['MEDIA_BACKEND'] = 'local'
    os.environ['MEDIA_LOCAL_DIR'] = str(tmp_path_factory.mktemp('media'))
    os.environ['APP_URL'] = 'https://eventos.test'
    os.environ['SERVE_FRONTEND'] = '0'
    from eventos import create_app
    return create_app()


@pytest.fixture(autouse=True)
def clean_db(app):
    host = os.environ['FIRESTORE_EMULATOR_HOST']
    req = urllib.request.Request(
        f'http://{host}/emulator/v1/projects/{PROJECT}/databases/(default)/documents', method='DELETE')
    urllib.request.urlopen(req).read()
    yield


@pytest.fixture
def client(app):
    return app.test_client()


class Api:
    def __init__(self, client, token=None):
        self.c, self.token = client, token

    def _h(self):
        return {'Authorization': f'Bearer {self.token}'} if self.token else {}

    def get(self, url, **kw):
        return self.c.get(url, headers=self._h(), **kw)

    def post(self, url, json=None, **kw):
        return self.c.post(url, json=json, headers=self._h(), **kw)

    def put(self, url, json=None):
        return self.c.put(url, json=json, headers=self._h())

    def patch(self, url, json=None):
        return self.c.patch(url, json=json, headers=self._h())

    def delete(self, url):
        return self.c.delete(url, headers=self._h())


def register(client, email='owner@acme.com', org='Acme'):
    r = client.post('/api/auth/register', json={'org_name': org, 'email': email, 'password': 'secreto123', 'name': 'Owner'})
    assert r.status_code == 201, r.json
    return Api(client, r.json['token']), r.json['user']


@pytest.fixture
def api(client):
    return register(client)[0]


@pytest.fixture
def event(api):
    r = api.post('/api/events', {'name': 'Boda Ana & Luis', 'starts_at': '2026-12-20T18:00', 'ends_at': '2026-12-21T02:00',
                                 'capacity': 3, 'venue_name': 'Hacienda'})
    assert r.status_code == 201, r.json
    return r.json['event']


def png_bytes(w=800, h=600, color=(200, 30, 30)):
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', (w, h), color).save(buf, format='PNG')
    return buf.getvalue()
