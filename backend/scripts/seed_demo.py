"""Crea una organización y usuario demo. SOLO para desarrollo con emuladores.

    export FIRESTORE_EMULATOR_HOST=127.0.0.1:8085 FIREBASE_AUTH_EMULATOR_HOST=127.0.0.1:9099
    python -m scripts.seed_demo
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from firebase_admin import auth as fb_auth  # noqa: E402

from eventos import create_app  # noqa: E402
from eventos.clients import fs  # noqa: E402
from eventos.security import firebase_app  # noqa: E402
from eventos.utils import new_id, now_iso  # noqa: E402

EMAIL, PASSWORD = 'admin@demo.com', 'demo1234'


def main():
    app = create_app()
    cfg = app.config['APP']
    if cfg.is_production or not cfg.auth_emulator_host:
        sys.exit('Negado: el seed demo sólo corre contra los emuladores (FIREBASE_AUTH_EMULATOR_HOST).')
    with app.app_context():
        try:
            fb_auth.get_user_by_email(EMAIL, app=firebase_app())
            print('Demo ya existe:', EMAIL)
            return
        except fb_auth.UserNotFoundError:
            pass
        uid = fb_auth.create_user(email=EMAIL, password=PASSWORD, display_name='Admin Demo', app=firebase_app()).uid
        tid = new_id()
        client = fs()
        b = client.batch()
        b.set(client.collection('tenants').document(tid), {'name': 'Demo Org', 'slug': 'demo', 'plan': 'pro',
                                                           'settings': '{}', 'is_active': 1, 'created_at': now_iso()})
        b.set(client.collection('users').document(uid), {'tenant_id': tid, 'email': EMAIL, 'name': 'Admin Demo',
                                                         'role': 'admin', 'is_active': 1, 'created_at': now_iso()})
        b.commit()
        print(f'✅ Demo creado: {EMAIL} / {PASSWORD}')


if __name__ == '__main__':
    main()
