#!/usr/bin/env bash
# Prepara un proyecto de Google Cloud para EventOS (ejecutar UNA vez, con un
# usuario Owner). Es idempotente: se puede volver a correr sin romper nada.
#
#   PROJECT_ID=mi-proyecto REGION=us-central1 FIRESTORE_LOCATION=us-central1 bash infra/bootstrap.sh
#
# OJO: la ubicación de Firestore NO se puede cambiar después de crearla.
set -euo pipefail

: "${PROJECT_ID:?Define PROJECT_ID}"
REGION="${REGION:-us-central1}"
FIRESTORE_LOCATION="${FIRESTORE_LOCATION:-$REGION}"
BUCKET="${PROJECT_ID}-eventos-media"
SA="eventos-api@${PROJECT_ID}.iam.gserviceaccount.com"

gcloud config set project "$PROJECT_ID"

# IAM es "eventualmente consistente": una cuenta de servicio recién creada puede
# tardar hasta ~1 min en aceptar permisos ("does not exist"). Se reintenta.
retry() {
  local _try=0
  until "$@" >/dev/null 2>&1; do
    _try=$((_try + 1))
    if [ "$_try" -ge 12 ]; then
      echo "✖ Falló tras varios intentos: $*" >&2
      "$@"  # último intento mostrando el error real
      return 1
    fi
    echo "  … esperando a que IAM propague los cambios (intento $_try/12)"
    sleep 10
  done
}

echo "▶ Habilitando APIs"
gcloud services enable run.googleapis.com firestore.googleapis.com storage.googleapis.com \
  artifactregistry.googleapis.com cloudbuild.googleapis.com secretmanager.googleapis.com \
  firebase.googleapis.com firebasehosting.googleapis.com firebaserules.googleapis.com \
  identitytoolkit.googleapis.com

echo "▶ Firestore (modo nativo) en ${FIRESTORE_LOCATION}"
gcloud firestore databases describe --database='(default)' >/dev/null 2>&1 || \
  gcloud firestore databases create --database='(default)' --location="$FIRESTORE_LOCATION" --type=firestore-native
# Recuperación ante borrados accidentales (7 días de historial) + backups diarios
gcloud firestore databases update --database='(default)' --enable-pitr || true
gcloud firestore backups schedules create --database='(default)' --recurrence=daily --retention=14d 2>/dev/null || true
# Los contadores del límite de tasa se borran solos (TTL sobre expire_at)
gcloud firestore fields ttls update expire_at --collection-group=rate_limits --enable-ttl --async || true

echo "▶ Bucket de fotos (privado)"
gcloud storage buckets describe "gs://${BUCKET}" >/dev/null 2>&1 || \
  gcloud storage buckets create "gs://${BUCKET}" --location="$REGION" \
    --uniform-bucket-level-access --public-access-prevention

echo "▶ Artifact Registry"
gcloud artifacts repositories describe eventos --location="$REGION" >/dev/null 2>&1 || \
  gcloud artifacts repositories create eventos --repository-format=docker --location="$REGION"

echo "▶ Cuenta de servicio de la API (mínimo privilegio)"
gcloud iam service-accounts describe "$SA" >/dev/null 2>&1 || \
  gcloud iam service-accounts create eventos-api --display-name="EventOS API (Cloud Run)"
retry gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${SA}" \
  --role=roles/datastore.user --condition=None
retry gcloud storage buckets add-iam-policy-binding "gs://${BUCKET}" --member="serviceAccount:${SA}" \
  --role=roles/storage.objectAdmin
# Crear/deshabilitar usuarios y revocar sesiones en Firebase Authentication
retry gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${SA}" \
  --role=roles/firebaseauth.admin --condition=None

echo "▶ Secreto de firma (URLs de descarga de fotos)"
if ! gcloud secrets describe eventos-signing-secret >/dev/null 2>&1; then
  openssl rand -hex 48 | gcloud secrets create eventos-signing-secret --data-file=- --replication-policy=automatic
fi
retry gcloud secrets add-iam-policy-binding eventos-signing-secret --member="serviceAccount:${SA}" \
  --role=roles/secretmanager.secretAccessor

echo "▶ Cuenta de despliegue para Cloud Build (explícita, no depende de la cuenta por defecto)"
DEPLOYER="eventos-deployer@${PROJECT_ID}.iam.gserviceaccount.com"
gcloud iam service-accounts describe "$DEPLOYER" >/dev/null 2>&1 || \
  gcloud iam service-accounts create eventos-deployer --display-name="EventOS deploy (Cloud Build)"
for ROLE in roles/run.admin roles/artifactregistry.writer roles/firebasehosting.admin \
            roles/firebaserules.admin roles/datastore.indexAdmin roles/firebase.viewer \
            roles/logging.logWriter roles/storage.objectViewer roles/serviceusage.serviceUsageConsumer; do
  retry gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${DEPLOYER}" \
    --role="$ROLE" --condition=None
done
# Para desplegar Cloud Run "como" la cuenta de la API
retry gcloud iam service-accounts add-iam-policy-binding "$SA" --member="serviceAccount:${DEPLOYER}" \
  --role=roles/iam.serviceAccountUser
# Bucket donde `gcloud builds submit` sube el código: permiso directo sobre el
# bucket (además del de proyecto) para que Cloud Build pueda leer el código.
SRC_BUCKET="gs://${PROJECT_ID}_cloudbuild"
gcloud storage buckets describe "$SRC_BUCKET" >/dev/null 2>&1 || \
  gcloud storage buckets create "$SRC_BUCKET" --location=US --uniform-bucket-level-access
retry gcloud storage buckets add-iam-policy-binding "$SRC_BUCKET" --member="serviceAccount:${DEPLOYER}" \
  --role=roles/storage.objectViewer

echo "▶ Firebase: vincular el proyecto, registrar la app web y activar email/contraseña"
TOKEN="$(gcloud auth print-access-token)"
FB=(-H "Authorization: Bearer ${TOKEN}" -H "x-goog-user-project: ${PROJECT_ID}" -H "Content-Type: application/json")
# 1) Agregar Firebase al proyecto (si ya lo tiene, la API responde error y se ignora)
curl -s -X POST "${FB[@]}" "https://firebase.googleapis.com/v1beta1/projects/${PROJECT_ID}:addFirebase" -d '{}' >/dev/null || true
sleep 20
# 2) App web (necesaria para que el navegador tenga la configuración / apiKey del login)
if ! curl -sf "${FB[@]}" "https://firebase.googleapis.com/v1beta1/projects/${PROJECT_ID}/webApps" | grep -q '"appId"'; then
  curl -s -X POST "${FB[@]}" "https://firebase.googleapis.com/v1beta1/projects/${PROJECT_ID}/webApps" \
    -d '{"displayName":"EventOS Web"}' >/dev/null || true
fi
# 3) Login con email/contraseña
AUTH_OK=0
curl -sf -X PATCH "${FB[@]}" \
  "https://identitytoolkit.googleapis.com/admin/v2/projects/${PROJECT_ID}/config?updateMask=signIn.email" \
  -d '{"signIn":{"email":{"enabled":true,"passwordRequired":true}}}' >/dev/null && AUTH_OK=1

sed -i "s/REEMPLAZAR-ID-DE-PROYECTO/${PROJECT_ID}/" .firebaserc 2>/dev/null || true

cat <<MSG

✅ Proyecto listo.
MSG
if [ "$AUTH_OK" != 1 ]; then
  cat <<MSG
  ⚠ Revisa en https://console.firebase.google.com/project/${PROJECT_ID} :
     - Authentication → Comenzar → activar "Correo electrónico/contraseña"
     - Configuración del proyecto → Tus apps: debe existir una app web
MSG
fi
cat <<MSG
Espera ~3 minutos (Google tarda en aplicar los permisos nuevos) y luego despliega (~5-8 min):
  gcloud builds submit --config cloudbuild.yaml --substitutions=_APP_URL=https://${PROJECT_ID}.web.app

Luego abre:  https://${PROJECT_ID}.web.app
MSG
