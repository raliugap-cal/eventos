"""Procesamiento de fotos y almacenamiento de binarios.

Firestore NO es lugar para imágenes (límite 1 MiB/doc y se cobra por lectura
de documento completo). Los binarios van a Cloud Storage; Firestore guarda
sólo metadatos y la ruta del objeto.
"""
import io
from pathlib import Path

from flask import current_app
from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = 60_000_000  # protege contra "decompression bombs"


class ImageError(Exception):
    pass


def _open(raw: bytes) -> Image.Image:
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except (Image.DecompressionBombError, OSError, SyntaxError, ValueError) as e:
        raise ImageError(str(e)) from e
    img = ImageOps.exif_transpose(img)  # respeta la orientación de la cámara
    if img.mode in ('RGBA', 'LA', 'P'):
        img = img.convert('RGBA')
        bg = Image.new('RGB', img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        img = bg
    elif img.mode != 'RGB':
        img = img.convert('RGB')
    return img


def _jpeg(img: Image.Image, quality: int) -> bytes:
    buf = io.BytesIO()
    # Guardar sin EXIF elimina metadatos sensibles (p.ej. GPS del teléfono).
    img.save(buf, format='JPEG', quality=quality, optimize=True, progressive=True)
    return buf.getvalue()


def process_photo(raw: bytes, max_dim: int = 1600, thumb_dim: int = 400):
    """Devuelve (full_jpeg, thumb_jpeg, width, height)."""
    img = _open(raw)
    full = img.copy()
    full.thumbnail((max_dim, max_dim), Image.LANCZOS)
    thumb = img.copy()
    thumb.thumbnail((thumb_dim, thumb_dim), Image.LANCZOS)
    return _jpeg(full, 82), _jpeg(thumb, 75), full.width, full.height


# ── Backends de almacenamiento ───────────────────────────────────
class LocalStore:
    """Sólo desarrollo / pruebas."""

    def __init__(self, root: str):
        self.root = Path(root)

    def _p(self, path: str) -> Path:
        p = (self.root / path).resolve()
        if self.root.resolve() not in p.parents:
            raise ValueError('ruta inválida')
        return p

    def put(self, path: str, data: bytes, content_type: str) -> None:
        p = self._p(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def get(self, path: str) -> bytes | None:
        p = self._p(path)
        return p.read_bytes() if p.exists() else None

    def delete(self, path: str) -> None:
        p = self._p(path)
        if p.exists():
            p.unlink()


class GCSStore:
    def __init__(self, bucket: str):
        from google.cloud import storage
        self.bucket = storage.Client().bucket(bucket)

    def put(self, path: str, data: bytes, content_type: str) -> None:
        blob = self.bucket.blob(path)
        blob.cache_control = 'private, max-age=0'
        blob.upload_from_string(data, content_type=content_type)

    def get(self, path: str) -> bytes | None:
        from google.api_core.exceptions import NotFound
        try:
            return self.bucket.blob(path).download_as_bytes()
        except NotFound:
            return None

    def delete(self, path: str) -> None:
        from google.api_core.exceptions import NotFound
        try:
            self.bucket.blob(path).delete()
        except NotFound:
            pass


def store():
    ext = current_app.extensions
    if 'eventos_media' not in ext:
        cfg = current_app.config['APP']
        ext['eventos_media'] = GCSStore(cfg.media_bucket) if cfg.media_backend == 'gcs' else LocalStore(cfg.media_local_dir)
    return ext['eventos_media']


def photo_paths(tenant_id: str, event_id: str, photo_id: str):
    base = f'tenants/{tenant_id}/events/{event_id}/photos/{photo_id}'
    return f'{base}/full.jpg', f'{base}/thumb.jpg'


def thumb_url(event_id: str, photo_id: str) -> str:
    """URL relativa (mismo origen) — funciona como <img src> en el frontend.
    El id de foto (UUID4, 122 bits aleatorios) actúa como capacidad."""
    return f'/api/media/events/{event_id}/photos/{photo_id}/thumb'


# ── URLs firmadas para la imagen completa ────────────────────────
# HMAC con llave derivada del secreto de la app. Permite que <a download>
# y <img> funcionen (mismo origen, sin cabecera Authorization) sin exponer
# la imagen completa de forma permanente.
import hashlib as _hashlib
import hmac as _hmac
import time as _time
from urllib.parse import quote as _quote


def _media_key() -> bytes:
    secret = current_app.config['APP'].signing_secret.encode()
    return _hmac.new(secret, b'eventos-media-v1', _hashlib.sha256).digest()


def _sig(event_id: str, photo_id: str, exp: int, dl: str) -> str:
    msg = f'{event_id}:{photo_id}:{exp}:{dl}'.encode()
    return _hmac.new(_media_key(), msg, _hashlib.sha256).hexdigest()[:32]


def signed_full_url(event_id: str, photo_id: str, filename: str | None = None, ttl: int = 900) -> str:
    exp = int(_time.time()) + ttl
    dl = filename or ''
    url = f'/api/media/events/{event_id}/photos/{photo_id}/full?exp={exp}&sig={_sig(event_id, photo_id, exp, dl)}'
    if dl:
        url += f'&dl={_quote(dl)}'
    return url


def verify_full_sig(event_id: str, photo_id: str, exp: str, sig: str, dl: str) -> bool:
    try:
        exp_i = int(exp)
    except (TypeError, ValueError):
        return False
    if exp_i < _time.time():
        return False
    return _hmac.compare_digest(_sig(event_id, photo_id, exp_i, dl or ''), sig or '')
