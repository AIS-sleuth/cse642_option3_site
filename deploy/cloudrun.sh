#!/usr/bin/env bash
# Deploy Career Companion to Cloud Run, with Supabase as the database.
# Run it in Google Cloud Shell (https://shell.cloud.google.com): nothing to install on your own computer.
#
#   export PROJECT_ID=my-gcp-project      # your GCP project ID
#   export REGION=us-central1             # pick a region that supports Cloud Run domain mappings
#   ./deploy/cloudrun.sh secret           # once: stores the Supabase connection string in Secret Manager
#   ./deploy/cloudrun.sh deploy           # builds both images and deploys both services (run again to update)
#   export DOMAIN=app.example.com
#   ./deploy/cloudrun.sh domain           # maps your domain to the frontend and prints the DNS records
#
# See DEPLOY.md for the Supabase and DNS steps around this script.
set -euo pipefail

: "${PROJECT_ID:?set PROJECT_ID to your GCP project ID}"
REGION="${REGION:-us-central1}"
REPO="${REPO:-career-companion}"                       # Artifact Registry repository
BACKEND="${BACKEND_SERVICE:-career-backend}"
FRONTEND="${FRONTEND_SERVICE:-career-frontend}"
SECRET="${DB_SECRET:-career-database-url}"
IMAGES="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}"
TAG="$(git rev-parse --short HEAD 2>/dev/null || date +%s)"

cd "$(dirname "$0")/.."
gcloud config set project "$PROJECT_ID" >/dev/null

enable_apis() {
  gcloud services enable run.googleapis.com artifactregistry.googleapis.com \
    cloudbuild.googleapis.com secretmanager.googleapis.com
}

cmd_secret() {
  enable_apis
  echo "Paste the Supabase Session pooler connection string (postgresql://postgres.<ref>:<password>@...:5432/postgres)."
  echo "It is not echoed and is stored only in Secret Manager."
  read -r -s DATABASE_URL; echo
  [[ "$DATABASE_URL" == postgresql://* ]] || { echo "That does not look like a postgresql:// URL." >&2; exit 1; }
  if gcloud secrets describe "$SECRET" >/dev/null 2>&1; then
    printf '%s' "$DATABASE_URL" | gcloud secrets versions add "$SECRET" --data-file=-
  else
    printf '%s' "$DATABASE_URL" | gcloud secrets create "$SECRET" --replication-policy=automatic --data-file=-
  fi
  # Cloud Run runs as the default compute service account unless you choose another one.
  local number; number="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
  gcloud secrets add-iam-policy-binding "$SECRET" \
    --member="serviceAccount:${number}-compute@developer.gserviceaccount.com" \
    --role=roles/secretmanager.secretAccessor >/dev/null
  echo "Stored secret $SECRET."
}

build() { # build <dockerfile> <context> <image>
  local cfg; cfg="$(mktemp --suffix=.yaml)"
  cat > "$cfg" <<YAML
steps:
- name: gcr.io/cloud-builders/docker
  args: [build, -f, $1, -t, $3, .]
images: [$3]
YAML
  gcloud builds submit "$2" --region="$REGION" --config="$cfg"
  rm -f "$cfg"
}

cmd_deploy() {
  enable_apis
  gcloud artifacts repositories describe "$REPO" --location="$REGION" >/dev/null 2>&1 ||
    gcloud artifacts repositories create "$REPO" --location="$REGION" --repository-format=docker

  # Backend: built from the repository root so data/jobs is baked in.
  build backend/Dockerfile.prod . "${IMAGES}/backend:${TAG}"
  gcloud run deploy "$BACKEND" --image="${IMAGES}/backend:${TAG}" --region="$REGION" \
    --allow-unauthenticated --min-instances=0 --max-instances=2 --memory=1Gi \
    --set-secrets="DATABASE_URL=${SECRET}:latest"
  # No OPENROUTER_API_KEY on the server on purpose: the site is public, and visitors bring their own key.

  local backend_url
  backend_url="$(gcloud run services describe "$BACKEND" --region="$REGION" --format='value(status.url)')"

  # Frontend: nginx serves the React build and passes /api to the backend.
  build Dockerfile.prod frontend "${IMAGES}/frontend:${TAG}"
  gcloud run deploy "$FRONTEND" --image="${IMAGES}/frontend:${TAG}" --region="$REGION" \
    --allow-unauthenticated --min-instances=0 --max-instances=2 \
    --set-env-vars="BACKEND_URL=${backend_url}"

  echo
  echo "Backend:  ${backend_url}/api/health   (\"checkpointer\" should say postgres)"
  echo "Frontend: $(gcloud run services describe "$FRONTEND" --region="$REGION" --format='value(status.url)')/coach"
}

cmd_domain() {
  : "${DOMAIN:?set DOMAIN, e.g. app.example.com}"
  gcloud beta run domain-mappings create --service="$FRONTEND" --domain="$DOMAIN" --region="$REGION" || true
  echo "Add these records at your DNS provider (certificate issuance can take up to an hour after DNS resolves):"
  gcloud beta run domain-mappings describe --domain="$DOMAIN" --region="$REGION" \
    --format='table(status.resourceRecords[].type, status.resourceRecords[].name, status.resourceRecords[].rrdata)'
}

case "${1:-}" in
  secret) cmd_secret ;;
  deploy) cmd_deploy ;;
  domain) cmd_domain ;;
  *) sed -n '2,12p' "$0"; exit 1 ;;
esac
