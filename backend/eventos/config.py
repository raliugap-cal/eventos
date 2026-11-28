"""Configuración centralizada, leída de variables de entorno.

En Cloud Run los secretos (JWT_SECRET) se inyectan desde Secret Manager
como variables de entorno; nunca deben ir en el código ni en el repo.
"""
import os
from dataclasses import dataclass, field
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parent.parent
_REPO_DIR = _BACKEND_DIR.parent

# Valor inseguro sólo aceptado fuera de producción.
_DEV_SECRET = 'dev-only-insecure-secret-change-me-0123456789'


def _bool(name: str, default: bool = False) -> bool:
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in ('1', 'true', 'yes', 'on')


@dataclass
class Config:
    env: str = field(default_factory=lambda: os.environ.get('APP_ENV', 'development'))
    port: int = field(default_factory=lambda: int(os.environ.get('PORT', '8080')))
    jwt_secret: str = field(default_factory=lambda: os.environ.get('JWT_SECRET', ''))
    jwt_ttl_hours: int = field(default_factory=lambda: int(os.environ.get('JWT_TTL_HOURS', '8')))
    app_url: str = field(default_factory=lambda: os.environ.get('APP_URL', 'http://localhost:8080').rstrip('/'))
    gcp_project: str = field(default_factory=lambda: os.environ.get('GOOGLE_CLOUD_PROJECT', ''))
    firestore_database: str = field(default_factory=lambda: os.environ.get('FIRESTORE_DATABASE', '(default)'))
    # Media: 'gcs' en producción, 'local' para desarrollo / pruebas.
    media_backend: str = field(default_factory=lambda: os.environ.get('MEDIA_BACKEND', 'local'))
    media_bucket: str = field(default_factory=lambda: os.environ.get('MEDIA_BUCKET', ''))
    media_local_dir: str = field(default_factory=lambda: os.environ.get('MEDIA_LOCAL_DIR', str(_BACKEND_DIR / '.media')))
    # Orígenes permitidos para CORS (separados por coma). Vacío = sólo mismo origen.
    cors_origins: list = field(default_factory=lambda: [o.strip() for o in os.environ.get('CORS_ORIGINS', '').split(',') if o.strip()])
    # Servir el frontend desde Flask (dev). En producción lo sirve Firebase Hosting.
    serve_frontend: bool = field(default_factory=lambda: _bool('SERVE_FRONTEND', True))
    frontend_dir: str = field(default_factory=lambda: os.environ.get('FRONTEND_PATH', str(_REPO_DIR / 'frontend' / 'public')))
    # Límite por request: Cloud Run admite 32 MiB en HTTP/1.
    max_upload_mb: int = field(default_factory=lambda: int(os.environ.get('MAX_UPLOAD_MB', '30')))
    max_photo_mb: int = field(default_factory=lambda: int(os.environ.get('MAX_PHOTO_MB', '20')))

    @property
    def is_production(self) -> bool:
        return self.env == 'production'

    def validate(self) -> None:
        if self.is_production:
            if not self.jwt_secret or len(self.jwt_secret) < 32:
                raise RuntimeError('JWT_SECRET (>=32 caracteres) es obligatorio en producción')
            if self.media_backend != 'gcs' or not self.media_bucket:
                raise RuntimeError('En producción MEDIA_BACKEND=gcs y MEDIA_BUCKET son obligatorios')
        elif not self.jwt_secret:
            self.jwt_secret = _DEV_SECRET


def load_config() -> Config:
    cfg = Config()
    cfg.validate()
    return cfg
