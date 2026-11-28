"""Entrypoint.

Producción (Cloud Run):  gunicorn main:app   (ver Dockerfile)
Desarrollo local:        python main.py      (requiere FIRESTORE_EMULATOR_HOST o credenciales)
"""
from eventos import create_app

app = create_app()

if __name__ == '__main__':
    cfg = app.config['APP']
    app.run(host='0.0.0.0', port=cfg.port, debug=not cfg.is_production)
