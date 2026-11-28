"""Límite de tasa para endpoints públicos (ventana fija, contador en Firestore).

Se guarda en Firestore (no en memoria) porque Cloud Run corre varias
instancias: un contador por instancia no limitaría nada.
Los documentos rate_limits/* se borran solos con la política TTL de Firestore
sobre `expire_at` (configurada en infra/bootstrap.sh).

IP del cliente: se usa la PRIMERA de X-Forwarded-For. Es falsificable (un
atacante puede evadir el límite), pero nunca agrupa a usuarios legítimos en
una misma IP, que sería lo peor (bloquear registros el día del evento).
Para protección fuerte contra abuso: Cloud Armor o Firebase App Check.
"""
import hashlib
import logging
import time
from datetime import datetime, timedelta, timezone

from flask import current_app, request
from google.cloud import firestore

from .clients import fs
from .http import ApiError

log = logging.getLogger('eventos.ratelimit')


def client_ip() -> str:
    xff = request.headers.get('X-Forwarded-For', '')
    ip = xff.split(',')[0].strip() if xff else (request.remote_addr or 'unknown')
    return ip[:64]


def check(bucket: str, key: str, limit: int, window_seconds: int) -> None:
    if not current_app.config['APP'].rate_limit_enabled:
        return
    window = int(time.time() // window_seconds)
    doc_id = hashlib.sha256(f'{bucket}:{key}:{window}'.encode()).hexdigest()[:40]
    ref = fs().collection('rate_limits').document(doc_id)
    expire = datetime.now(timezone.utc) + timedelta(seconds=window_seconds * 2)
    try:
        ref.set({'n': firestore.Increment(1), 'bucket': bucket, 'expire_at': expire}, merge=True)
        n = (ref.get().to_dict() or {}).get('n', 0)
    except Exception:  # el limitador nunca debe tumbar el endpoint
        log.exception('rate limit no disponible (%s)', bucket)
        return
    if n > limit:
        log.warning('rate limit excedido bucket=%s n=%s', bucket, n)
        raise ApiError('RATE_LIMITED', 'Demasiadas solicitudes, intenta más tarde', 429)


def limit_by_ip(bucket: str, limit: int, window_seconds: int) -> None:
    check(bucket, client_ip(), limit, window_seconds)
