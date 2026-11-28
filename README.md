# EventOS — Plataforma de gestión de eventos sociales

Corre 100 % en **Google Cloud + Firebase**:

| Capa | Servicio |
|---|---|
| Frontend (HTML/JS estático) | **Firebase Hosting** (CDN global, HTTPS) |
| API REST (Python/Flask) | **Cloud Run** (contenedor, escala a cero) |
| Base de datos | **Cloud Firestore** (modo nativo) |
| Fotos | **Cloud Storage** (bucket privado) |
| Secretos | **Secret Manager** (`JWT_SECRET`) |
| CI/CD | **Cloud Build** (deploy) + GitHub Actions (pruebas) |

Firebase Hosting enruta `/api/**` a Cloud Run, así que el frontend y la API
comparten dominio y el frontend no necesitó cambios. Detalle de diseño,
modelo de datos y decisiones: [`docs/ARQUITECTURA.md`](docs/ARQUITECTURA.md).

```
eventos/
├── backend/                  API (Cloud Run)
│   ├── eventos/              paquete de la app
│   │   ├── api/              un módulo por recurso (auth, events, guests, checkin, ...)
│   │   ├── config.py         configuración por variables de entorno
│   │   ├── db.py             acceso a Firestore + modelo de datos
│   │   ├── services.py       lógica de dominio compartida
│   │   ├── security.py       JWT, contraseñas, roles
│   │   ├── media.py          procesamiento de fotos + Cloud Storage + URLs firmadas
│   │   └── qr.py             QR reales (segno)
│   ├── scripts/              seed_demo.py, migrate_sqlite.py
│   ├── tests/                pruebas contra el emulador de Firestore
│   ├── Dockerfile
│   └── main.py
├── frontend/public/          páginas (Firebase Hosting)
├── infra/bootstrap.sh        preparación del proyecto GCP (una vez)
├── cloudbuild.yaml           pipeline de despliegue
├── firebase.json             Hosting + rewrites + reglas
├── firestore.rules / storage.rules / firestore.indexes.json
└── docs/ARQUITECTURA.md
```

---

## Desarrollo local

Requisitos: Python 3.12+, Node 18+ y Java 11+ (para el emulador de Firestore).

```bash
cd backend
pip install -r requirements-dev.txt
```

```bash
npx firebase-tools emulators:start --only firestore --project demo-eventos
```

En otra terminal:

```bash
cd backend
export FIRESTORE_EMULATOR_HOST=127.0.0.1:8085 GOOGLE_CLOUD_PROJECT=demo-eventos
python -m scripts.seed_demo
python main.py
```

Abrir http://localhost:8080 — demo: `admin@demo.com` / `demo1234` (sólo existe en local;
el seed se niega a correr en producción).

### Pruebas

Corren contra el emulador real (transacciones, agregaciones y concurrencia reales, sin mocks):

```bash
cd backend && npx firebase-tools emulators:exec --only firestore --project demo-eventos "python -m pytest -q"
```

---

## Despliegue en Google Cloud

1. **Preparar el proyecto (una vez).** Crea Firestore, bucket privado, Artifact Registry,
   cuenta de servicio con mínimo privilegio, secreto JWT y permisos de Cloud Build:

   ```bash
   PROJECT_ID=mi-proyecto REGION=us-central1 FIRESTORE_LOCATION=us-central1 bash infra/bootstrap.sh
   ```

   > ⚠️ La ubicación de Firestore **no se puede cambiar** después. Decidir antes de correrlo.

2. **Vincular Firebase** y poner el ID del proyecto en `.firebaserc`:

   ```bash
   npx firebase-tools projects:addfirebase mi-proyecto
   ```

3. **Desplegar** (API + Hosting + reglas + índices):

   ```bash
   gcloud builds submit --config cloudbuild.yaml --substitutions=_APP_URL=https://mi-proyecto.web.app
   ```

   Para despliegue automático, crear un *trigger* de Cloud Build sobre la rama principal.

4. **Día del evento:** subir instancias mínimas para que el check-in no sufra arranques en frío:

   ```bash
   gcloud run services update eventos-api --region us-central1 --min-instances 1
   ```

### Variables de entorno (Cloud Run)

| Variable | Producción | Descripción |
|---|---|---|
| `APP_ENV` | `production` | Activa validaciones estrictas |
| `JWT_SECRET` | Secret Manager | ≥ 32 caracteres; la app no arranca sin él |
| `GOOGLE_CLOUD_PROJECT` | id del proyecto | |
| `MEDIA_BACKEND` / `MEDIA_BUCKET` | `gcs` / `<proyecto>-eventos-media` | Fotos |
| `APP_URL` | `https://<dominio>` | URL codificada en los QR |
| `CORS_ORIGINS` | (vacío) | Sólo si otro dominio consume la API |

---

## Migración desde la v1 (Railway + SQLite)

`scripts/migrate_sqlite.py` copia todo a Firestore/Storage preservando IDs, contraseñas
(los usuarios entran con la misma) y tokens QR (los enlaces ya enviados siguen sirviendo).

1. Congelar escrituras en Railway y descargar `eventos.db` del volumen `/data`.
2. Ensayo: `python -m scripts.migrate_sqlite eventos.db --dry-run`
3. Migrar (con las variables de producción): `python -m scripts.migrate_sqlite eventos.db`
4. Verificar en la app y luego apuntar el dominio a Firebase Hosting.

El script se niega a correr dos veces sin `--force` (re-ejecutarlo tras el corte pisaría datos nuevos).

---

## API

Mismo contrato REST de la v1 (rutas, métodos y forma de las respuestas), para que el
frontend funcione sin cambios. Diferencias intencionales:

- `thumb_data` / `image_data` de fotos son **URLs** (antes base64 incrustado).
- Errores de check-in incluyen `error.code` además de `reason`.
- `POST /api/auth/users` requiere rol `admin`; roles válidos: `admin`, `organizer`, `staff`.
- `/api/health` ya no expone rutas internas del servidor.
