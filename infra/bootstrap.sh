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
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
CB_SA="${PROJECT_NUMBER}@cloudbuild.gserviceaccount.com"

echo "▶ Habilitando APIs"
gcloud services enable run.googleapis.com firestore.googleapis.com storage.googleapis.com \
  artifactregistry.googleapis.com cloudbuild.googleapis.com secretmanager.googleapis.com \
  firebase.googleapis.com firebasehosting.googleapis.com firebaserules.googleapis.com

echo "▶ Firestore (modo nativo) en ${FIRESTORE_LOCATION}"
gcloud firestore databases describe --database='(default)' >/dev/null 2>&1 || \
  gcloud firestore databases create --database='(default)' --location="$FIRESTORE_LOCATION" --type=firestore-native
# Recuperación ante borrados accidentales (7 días de historial) + backups diarios
gcloud firestore databases update --database='(default)' --enable-pitr || true
gcloud firestore backups schedules create --database='(default)' --recurrence=daily --retention=14d 2>/dev/null || true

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
gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${SA}" \
  --role=roles/datastore.user --condition=None >/dev/null
gcloud storage buckets add-iam-policy-binding "gs://${BUCKET}" --member="serviceAccount:${SA}" \
  --role=roles/storage.objectAdmin >/dev/null

echo "▶ Secreto JWT"
if ! gcloud secrets describe eventos-jwt-secret >/dev/null 2>&1; then
  openssl rand -hex 48 | gcloud secrets create eventos-jwt-secret --data-file=- --replication-policy=automatic
fi
gcloud secrets add-iam-policy-binding eventos-jwt-secret --member="serviceAccount:${SA}" \
  --role=roles/secretmanager.secretAccessor >/dev/null

echo "▶ Permisos de Cloud Build para desplegar"
for ROLE in roles/run.admin roles/artifactregistry.writer roles/firebasehosting.admin \
            roles/firebaserules.admin roles/datastore.indexAdmin roles/firebase.viewer; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${CB_SA}" \
    --role="$ROLE" --condition=None >/dev/null
done
gcloud iam service-accounts add-iam-policy-binding "$SA" --member="serviceAccount:${CB_SA}" \
  --role=roles/iam.serviceAccountUser >/dev/null

cat <<MSG

✅ Proyecto listo.
Siguientes pasos:
  1) Vincular Firebase al proyecto (una vez):  npx firebase-tools projects:addfirebase ${PROJECT_ID}
  2) Poner el ID en .firebaserc
  3) Desplegar:  gcloud builds submit --config cloudbuild.yaml --substitutions=_APP_URL=https://${PROJECT_ID}.web.app
MSG
