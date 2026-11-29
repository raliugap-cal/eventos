# Events-ia — Plataforma de gestión de eventos sociales

Corre 100 % en **Google Cloud + Firebase**:

| Capa | Servicio |
|---|---|
| Frontend (HTML/JS estático) | **Firebase Hosting** (CDN global, HTTPS) |
| API REST (Python/Flask) | **Cloud Run** (contenedor, escala a cero) |
| Usuarios y contraseñas | **Firebase Authentication** |
| Base de datos | **Cloud Firestore** (modo nativo) |
| Fotos | **Cloud Storage** (bucket privado) |
| Secretos | **Secret Manager** (`SIGNING_SECRET`) |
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
│   │   ├── security.py       verificación de Firebase Auth, tenant y roles
│   │   ├── ratelimit.py      límite de tasa de endpoints públicos
│   │   ├── media.py          procesamiento de fotos + Cloud Storage + URLs firmadas
│   │   └── qr.py             QR reales (segno)
│   ├── scripts/              seed_demo.py (sólo emuladores)
│   ├── tests/                pruebas contra el emulador de Firestore
│   ├── Dockerfile
│   └── main.py
├── frontend/public/          páginas (Firebase Hosting)
│   ├── js/auth.js            sesión con Firebase Auth
│   └── vendor/firebase/      SDK de Firebase servido desde el propio dominio
├── infra/bootstrap.sh        preparación del proyecto GCP (una vez)
├── cloudbuild.yaml           pipeline de despliegue
├── firebase.json             Hosting + rewrites + reglas
├── firestore.rules / storage.rules / firestore.indexes.json
└── docs/ARQUITECTURA.md
```

---

## Desarrollo local

Requisitos: Python 3.12+, Node 18+ y Java 11+ (para los emuladores de Firebase).

```bash
cd backend
pip install -r requirements-dev.txt
```

```bash
npx firebase-tools emulators:start --only firestore,auth --project demo-eventos
```

En otra terminal:

```bash
cd backend
export FIRESTORE_EMULATOR_HOST=127.0.0.1:8085 FIREBASE_AUTH_EMULATOR_HOST=127.0.0.1:9099 GOOGLE_CLOUD_PROJECT=demo-eventos
python -m scripts.seed_demo
python main.py
```

Abrir http://localhost:8080/app.html — demo: `admin@demo.com` / `demo1234` (sólo existe en
los emuladores; el seed se niega a correr fuera de ellos).

### Pruebas

Corren contra los emuladores reales de Firestore y Auth (consultas, concurrencia y tokens
reales, sin mocks):

```bash
cd backend && npx firebase-tools emulators:exec --only firestore,auth --project demo-eventos "python -m pytest -q"
```

---

## Idiomas (español / inglés) y tema (claro / oscuro)

Todas las páginas tienen un selector **🌙/☀️** (tema) y **EN/ES** (idioma): en el panel está en
la barra lateral y en el login; en las páginas públicas es un botón flotante abajo a la derecha.
La elección se guarda en el navegador. Si el visitante no ha elegido, el idioma se toma del
navegador (español si está en español; inglés en otro caso). También se puede forzar con `?lang=en`.

- `frontend/public/css/themes.css`: paletas. Las páginas oscuras (panel, registro, acceso) tienen
  versión clara y las claras (landing, evento, galería) versión oscura, con contraste revisado.
- `frontend/public/js/i18n.js`: aplica tema e idioma y traduce la interfaz al vuelo.
- `frontend/public/js/i18n-en.js`: **diccionario español → inglés**. Al agregar texto nuevo a la
  interfaz, agrega aquí su traducción (frase exacta). Las frases con números o nombres van en
  `patterns`. Los datos capturados por usuarios (nombres, notas) nunca se traducen.

---

## Despliegue en Google Cloud

1. **Preparar el proyecto (una vez, con un usuario Owner).** Crea Firestore, bucket privado,
   Artifact Registry, cuenta de servicio con mínimo privilegio, secreto de firma, permisos de
   Cloud Build, vincula Firebase y activa el login con email/contraseña:

   ```bash
   PROJECT_ID=mi-proyecto REGION=us-central1 FIRESTORE_LOCATION=us-central1 bash infra/bootstrap.sh
   ```

   > ⚠️ La ubicación de Firestore **no se puede cambiar** después. Decidir antes de correrlo.

2. **Poner el ID del proyecto** en `.firebaserc`. Si el script avisó que no pudo activar el
   login, hacerlo en la consola de Firebase → Authentication → Email/contraseña.

3. **Desplegar** (API + Hosting + reglas + índices):

   ```bash
   gcloud builds submit --config cloudbuild.yaml --substitutions=_APP_URL=https://mi-proyecto.web.app
   ```

   Para despliegue automático, crear un *trigger* de Cloud Build sobre la rama principal.
   Luego abrir `https://mi-proyecto.web.app/app.html` → **Crear organización**.

4. **Día del evento:** subir instancias mínimas para que el check-in no sufra arranques en frío:

   ```bash
   gcloud run services update eventos-api --region us-central1 --min-instances 1
   ```

### Variables de entorno (Cloud Run)

| Variable | Producción | Descripción |
|---|---|---|
| `APP_ENV` | `production` | Activa validaciones estrictas |
| `SIGNING_SECRET` | Secret Manager | ≥ 32 caracteres; firma URLs de descarga. La app no arranca sin él |
| `GOOGLE_CLOUD_PROJECT` | id del proyecto | |
| `MEDIA_BACKEND` / `MEDIA_BUCKET` | `gcs` / `<proyecto>-eventos-media` | Fotos |
| `APP_URL` | `https://<dominio>` | URL codificada en los QR |
| `CORS_ORIGINS` | (vacío) | Sólo si otro dominio consume la API |
| `PROFILE_CACHE_SECONDS` | `30` | Máximo que tarda en aplicarse un cambio de rol/desactivación |
| `RATE_LIMIT_ENABLED` | `1` | Límite de tasa en registro público y alta de organizaciones |

> `FIREBASE_AUTH_EMULATOR_HOST` nunca debe existir en producción (el SDK aceptaría tokens sin
> firma). La app se niega a arrancar si lo detecta con `APP_ENV=production`.

---

## API

Contrato REST (rutas, métodos y forma de las respuestas) compatible con el frontend existente.
Autenticación: `Authorization: Bearer <ID token de Firebase Auth>`. Puntos a notar:

- `thumb_data` / `image_data` de fotos son **URLs** (antes base64 incrustado).
- Errores de check-in incluyen `error.code` además de `reason`.
- El login lo hace el navegador con Firebase Auth (ya no existe `POST /api/auth/login`).
- `POST /api/auth/register` crea organización + admin; después el navegador inicia sesión.
- `POST /api/auth/users` y `PATCH /api/auth/users/{uid}` (rol, nombre, activo) requieren rol
  `admin`; roles válidos: `admin`, `organizer`, `staff`. Siempre queda al menos un admin activo.
- `GET /api/config` entrega la configuración web de Firebase (respaldo de `/__/firebase/init.json`).
- Montos de presupuesto: internamente en centavos enteros; la API sigue usando decimales.
- `/api/health` ya no expone rutas internas del servidor.
