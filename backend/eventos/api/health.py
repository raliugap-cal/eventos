from flask import Blueprint

from .. import __version__
from ..http import ok
from ..utils import now_iso

bp = Blueprint('health', __name__)


@bp.get('/health')
def health():
    # No expone rutas internas ni configuración (el original filtraba paths del servidor).
    return ok({'ok': True, 'version': __version__, 'ts': now_iso()})


@bp.get('/config')
def web_config():
    """Configuración web de Firebase (pública por diseño: identifica el proyecto,
    no da acceso). En producción el frontend usa /__/firebase/init.json de
    Firebase Hosting; este endpoint es el respaldo y el modo desarrollo."""
    from flask import current_app
    cfg = current_app.config['APP']
    project = cfg.gcp_project
    data = {'firebase': {'apiKey': cfg.firebase_web_api_key or ('demo-api-key' if cfg.auth_emulator_host else ''),
                         'authDomain': cfg.firebase_auth_domain or (f'{project}.firebaseapp.com' if project else ''),
                         'projectId': project}}
    if cfg.auth_emulator_host and not cfg.is_production:
        data['authEmulator'] = f'http://{cfg.auth_emulator_host}'
    resp, status = ok(data)
    resp.headers['Cache-Control'] = 'public, max-age=300'
    return resp, status
