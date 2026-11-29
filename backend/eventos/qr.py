"""Generación de códigos QR reales (escaneables).

El backend original dibujaba un patrón pseudo-aleatorio con Pillow que
PARECÍA un QR pero no era decodificable por ningún lector. Aquí se usa
`segno` (QR ISO/IEC 18004, puro Python, sin dependencias nativas).

Las imágenes no se almacenan: se generan al vuelo (~1 ms) a partir del token.
Así no se inflan los documentos de Firestore (límite 1 MiB por documento).
"""
import base64
import io
import re
import secrets

import segno
from flask import current_app

_TOKEN_RE = re.compile(r'(?:[?&]t=)?([0-9a-f]{64})', re.I)


def new_token() -> str:
    return secrets.token_hex(32)


def access_url(token: str) -> str:
    return f"{current_app.config['APP'].app_url}/acceso.html?t={token}"


def qr_data_uri(token: str) -> str:
    buf = io.BytesIO()
    segno.make(access_url(token), error='m').save(buf, kind='png', scale=8, border=4)
    return 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()


def extract_token(raw: str) -> str:
    """Acepta el token puro o la URL completa que contiene el QR.
    Un lector físico (pistola USB) "teclea" el contenido del QR, que es la URL
    de acceso; el original sólo aceptaba el token y fallaba con QRs reales."""
    raw = (raw or '').strip()
    m = _TOKEN_RE.search(raw)
    return m.group(1).lower() if m else ''
