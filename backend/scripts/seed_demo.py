"""Crea una organización y usuario demo. SOLO para desarrollo / emulador.

    FIRESTORE_EMULATOR_HOST=localhost:8081 python -m scripts.seed_demo

El backend original sembraba admin@demo.com/demo1234 en CADA arranque,
también en producción (credencial pública = cuenta comprometida).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eventos import create_app  # noqa: E402
from eventos.clients import fs  # noqa: E402
from eventos.security import hash_password  # noqa: E402
from eventos.utils import new_id, now_iso  # noqa: E402

EMAIL, PASSWORD = 'admin@demo.com', 'demo1234'


def main():
    app = create_app()
    if app.config['APP'].is_production and os.environ.get('FORCE_SEED') != '1':
        sys.exit('Negado: no se siembran credenciales demo en producción.')
    with app.app_context():
        client = fs()
        if client.collection('user_emails').document(EMAIL).get().exists:
            print('Demo ya existe:', EMAIL)
            return
        tid, uid = new_id(), new_id()
        b = client.batch()
        b.set(client.collection('tenants').document(tid), {'name': 'Demo Org', 'slug': 'demo', 'plan': 'pro',
                                                           'settings': '{}', 'is_active': 1, 'created_at': now_iso()})
        b.create(client.collection('user_emails').document(EMAIL), {'user_id': uid, 'tenant_id': tid})
        b.set(client.collection('users').document(uid), {'tenant_id': tid, 'email': EMAIL,
                                                         'password_hash': hash_password(PASSWORD), 'name': 'Admin Demo',
                                                         'role': 'admin', 'is_active': 1, 'created_at': now_iso()})
        b.commit()
        print(f'✅ Demo creado: {EMAIL} / {PASSWORD}')


if __name__ == '__main__':
    main()
