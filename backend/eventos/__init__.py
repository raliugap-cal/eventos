"""EventOS API — Flask sobre Cloud Run + Firestore + Cloud Storage."""
import json
import logging
import sys
from pathlib import Path

from flask import Flask, abort, request, send_from_directory
from werkzeug.exceptions import HTTPException

from .config import Config, load_config
from .http import ApiError, err

__version__ = '2.0.0'


class _CloudLoggingFormatter(logging.Formatter):
    """Una línea JSON por log: Cloud Logging la interpreta (severity, message)."""

    def format(self, record):
        entry = {'severity': record.levelname, 'message': record.getMessage(), 'logger': record.name}
        if record.exc_info:
            entry['stack_trace'] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False)


def _setup_logging(cfg: Config):
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_CloudLoggingFormatter() if cfg.is_production else
                         logging.Formatter('%(asctime)s %(levelname)s %(name)s: %(message)s'))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)


def create_app(cfg: Config | None = None) -> Flask:
    cfg = cfg or load_config()
    _setup_logging(cfg)
    log = logging.getLogger('eventos')

    app = Flask(__name__, static_folder=None)
    app.config['APP'] = cfg
    app.config['JSON_AS_ASCII'] = False
    app.json.ensure_ascii = False
    app.config['MAX_CONTENT_LENGTH'] = cfg.max_upload_mb * 1024 * 1024

    from .api import register_blueprints
    register_blueprints(app)

    # ── Errores: siempre JSON, sin filtrar trazas al cliente ──────
    @app.errorhandler(ApiError)
    def _api_error(e: ApiError):
        payload = {'error': {'code': e.code, 'message': e.message}}
        payload.update(e.extra)
        from flask import jsonify
        return jsonify(payload), e.status

    @app.errorhandler(HTTPException)
    def _http_error(e: HTTPException):
        if e.code == 413:
            return err('PAYLOAD_TOO_LARGE', f'La solicitud excede {cfg.max_upload_mb} MB', 413)
        return err(str(e.code), e.description or e.name, e.code)

    @app.errorhandler(Exception)
    def _unhandled(e: Exception):
        log.exception('Unhandled exception on %s %s', request.method, request.path)
        return err('SERVER_ERROR', 'Error interno del servidor', 500)

    # ── Cabeceras ────────────────────────────────────────────────
    @app.after_request
    def _headers(resp):
        resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
        resp.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
        if request.path.startswith('/api/'):
            # Nunca dejar que la CDN de Firebase Hosting cachee respuestas
            # autenticadas; los endpoints públicos lo sobreescriben a propósito.
            resp.headers.setdefault('Cache-Control', 'private, no-store')
            origin = request.headers.get('Origin')
            if origin and origin in cfg.cors_origins:
                resp.headers['Access-Control-Allow-Origin'] = origin
                resp.headers['Vary'] = 'Origin'
                resp.headers['Access-Control-Allow-Headers'] = 'Content-Type, Authorization'
                resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, PUT, PATCH, DELETE, OPTIONS'
        return resp

    @app.before_request
    def _preflight():
        if request.method == 'OPTIONS' and request.path.startswith('/api/'):
            return app.make_default_options_response()

    # ── Frontend (sólo desarrollo; en producción lo sirve Firebase Hosting) ──
    if cfg.serve_frontend:
        front = Path(cfg.frontend_dir)

        @app.route('/')
        def _index():
            name = 'landing.html' if (front / 'landing.html').exists() else 'app.html'
            return send_from_directory(front, name)

        @app.route('/<path:p>')
        def _static(p):
            if p.startswith('api/'):
                abort(404)
            if (front / p).is_file():
                return send_from_directory(front, p)
            if '.' not in p.rsplit('/', 1)[-1]:
                return send_from_directory(front, 'app.html')
            abort(404)

    log.info('EventOS %s iniciado (env=%s, media=%s)', __version__, cfg.env, cfg.media_backend)
    return app
