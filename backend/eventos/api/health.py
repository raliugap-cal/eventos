from flask import Blueprint

from .. import __version__
from ..http import ok
from ..utils import now_iso

bp = Blueprint('health', __name__)


@bp.get('/health')
def health():
    # No expone rutas internas ni configuración (el original filtraba paths del servidor).
    return ok({'ok': True, 'version': __version__, 'ts': now_iso()})
