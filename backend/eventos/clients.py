"""Clientes de Google Cloud (creados una vez por proceso, de forma perezosa).

En Cloud Run las credenciales vienen de la cuenta de servicio del servicio
(Application Default Credentials); no se usan archivos de llave.
Para desarrollo local con emulador basta exportar FIRESTORE_EMULATOR_HOST.
"""
from functools import lru_cache

from flask import current_app
from google.cloud import firestore


@lru_cache(maxsize=4)
def _firestore_client(project: str, database: str) -> firestore.Client:
    kwargs = {'database': database}
    if project:
        kwargs['project'] = project
    return firestore.Client(**kwargs)


def fs() -> firestore.Client:
    cfg = current_app.config['APP']
    return _firestore_client(cfg.gcp_project, cfg.firestore_database)
