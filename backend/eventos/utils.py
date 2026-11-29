import re
import secrets
import unicodedata
import uuid
from datetime import datetime, timezone


def new_id() -> str:
    return str(uuid.uuid4())


def now_iso() -> str:
    """UTC en ISO-8601 con 'Z' (el original guardaba sin zona y el navegador
    lo interpretaba como hora local, desfasando las horas mostradas)."""
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def strip_accents(text: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFD', text) if unicodedata.category(c) != 'Mn')


def slugify(text: str) -> str:
    s = re.sub(r'[^a-z0-9]+', '-', strip_accents(text or '').lower()).strip('-')[:60] or 'evento'
    return f'{s}-{secrets.token_hex(3)}'


def normalize_term(text: str) -> str:
    return strip_accents((text or '').lower()).strip()


def search_keywords(*values) -> list:
    """Prefijos (2..20 chars) de cada palabra, sin acentos, para búsqueda con
    `array_contains` en Firestore (que no soporta LIKE)."""
    out = set()
    for v in values:
        if not v:
            continue
        norm = normalize_term(str(v))
        # Palabras separadas por espacios Y por puntuación: "D'Angelo" se
        # encuentra buscando "d'angelo", "angelo" o "dan…".
        words = set(re.split(r'[\s@._\-]+', norm)) | set(re.split(r'[^0-9a-z]+', norm))
        for word in words:
            word = word[:20]
            for i in range(2, len(word) + 1):
                out.add(word[:i])
        full = normalize_term(str(v))[:40]
        if len(full) >= 2:
            out.add(full)
    return sorted(out)[:200]


def full_name(d: dict) -> str:
    return f"{d.get('first_name') or ''} {d.get('last_name') or ''}".strip()
