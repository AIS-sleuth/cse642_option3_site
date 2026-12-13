#!/usr/bin/env bash
# Deploy Career Companion to Cloud Run, with Supabase as the database.
# Run it in Google Cloud Shell (https://shell.cloud.google.com): nothing to install on your own computer.
#
# PROJECT_ID and REGION come from deploy/project.env (or export them to override).
#   ./deploy/cloudrun.sh setup            # first time: secret + migrate + deploy, in one go
#   ./deploy/cloudrun.sh deploy           # after a git pull: rebuild and redeploy both services
#   ./deploy/cloudrun.sh status           # print the URLs and check /api/health
#   ./deploy/cloudrun.sh logs             # the backend's recent log lines
#   DOMAIN=app.example.com ./deploy/cloudrun.sh domain   # map your domain, print the DNS records
#   ./deploy/cloudrun.sh auth             # turn on sign-in (Google Identity Platform); "auth off" turns it off
#   ./deploy/cloudrun.sh down             # delete both services (Supabase and the secret stay)
#
# Single steps: secret (store the Supabase connection string), migrate (create the tables in Supabase).
# See DEPLOY.md for the Supabase and DNS steps around this script.
set -euo pipefail

# This project's settings (deploy/project.env); a value you export first wins.
ENV_FILE="$(dirname "$0")/project.env"
if [[ -f "$ENV_FILE" ]]; then
  file_project="$(sed -n 's/^PROJECT_ID=\([^ #]*\).*/\1/p' "$ENV_FILE")"
  file_region="$(sed -n 's/^REGION=\([^ #]*\).*/\1/p' "$ENV_FILE")"
  PROJECT_ID="${PROJECT_ID:-$file_project}"
  REGION="${REGION:-$file_region}"
fi

: "${PROJECT_ID:?set PROJECT_ID to your GCP project ID, e.g. export PROJECT_ID=my-project}"
REGION="${REGION:-us-central1}"
REPO="${REPO:-career-companion}"                       # Artifact Registry repository
BACKEND="${BACKEND_SERVICE:-career-backend}"
FRONTEND="${FRONTEND_SERVICE:-career-frontend}"
SECRET="${DB_SECRET:-career-database-url}"
IMAGES="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}"
TAG="$(git rev-parse --short HEAD 2>/dev/null || date +%s)"
TIMEOUT=600   # seconds; a long coaching reply from a large model can take a few minutes

cd "$(dirname "$0")/.."
if ! gcloud projects describe "$PROJECT_ID" >/dev/null 2>&1; then
  echo "Project '$PROJECT_ID' was not found for $(gcloud config get-value account 2>/dev/null)." >&2
  echo "Set PROJECT_ID to the project ID (not the name) of one of these:" >&2
  gcloud projects list --format='table(projectId, name)' >&2
  exit 1
fi
gcloud config set project "$PROJECT_ID" >/dev/null 2>&1

enable_apis() {
  gcloud services enable run.googleapis.com artifactregistry.googleapis.com \
    cloudbuild.googleapis.com secretmanager.googleapis.com
}

# Cloud Build and Cloud Run both run as the project's default compute service account.
compute_sa() {
  echo "$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')-compute@developer.gserviceaccount.com"
}

# New projects no longer give that account broad rights, so Cloud Build can't read the uploaded
# source or push images until it has the Cloud Build role. Safe to run every time.
grant_build_role() {
  local sa; sa="$(compute_sa)"
  if gcloud projects get-iam-policy "$PROJECT_ID" --flatten='bindings[].members' \
      --filter="bindings.role=roles/cloudbuild.builds.builder AND bindings.members=serviceAccount:${sa}" \
      --format='value(bindings.role)' | grep -q .; then
    return
  fi
  echo "Giving $sa the Cloud Build role (once per project)..."
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:${sa}" --role=roles/cloudbuild.builds.builder --condition=None >/dev/null
  echo "Waiting 60 seconds for the new permission to take effect..."
  sleep 60
}

have_secret() { gcloud secrets describe "$SECRET" >/dev/null 2>&1; }

service_url() { gcloud run services describe "$1" --region="$REGION" --format='value(status.url)' 2>/dev/null || true; }

cmd_secret() {
  enable_apis
  echo "Paste the Supabase Session pooler connection string (postgresql://postgres.<ref>:<password>@...pooler.supabase.com:5432/postgres)."
  echo "It is not shown on screen and is stored only in Secret Manager."
  read -r -s DATABASE_URL; echo
  [[ "$DATABASE_URL" == postgresql://* || "$DATABASE_URL" == postgres://* ]] ||
    { echo "That does not look like a postgresql:// URL." >&2; exit 1; }
  if [[ "$DATABASE_URL" == *"[YOUR-PASSWORD]"* ]]; then
    echo "Put your database password in place of [YOUR-PASSWORD] first." >&2; exit 1
  fi
  if [[ "$DATABASE_URL" == *":6543/"* ]]; then
    echo "Warning: port 6543 is the Transaction pooler. Use the Session pooler (port 5432) instead." >&2
  fi
  if have_secret; then
    printf '%s' "$DATABASE_URL" | gcloud secrets versions add "$SECRET" --data-file=-
  else
    printf '%s' "$DATABASE_URL" | gcloud secrets create "$SECRET" --replication-policy=automatic --data-file=-
  fi
  # Cloud Run runs as the default compute service account unless you choose another one.
  gcloud secrets add-iam-policy-binding "$SECRET" \
    --member="serviceAccount:$(compute_sa)" \
    --role=roles/secretmanager.secretAccessor >/dev/null
  echo "Stored secret $SECRET."
}

psql_run() { # psql_run <database url> [psql args...]: Cloud Shell has psql; fall back to Docker if not
  local url="$1"; shift
  if command -v psql >/dev/null 2>&1; then
    psql "$url" -v ON_ERROR_STOP=1 -q "$@"
  else
    docker run --rm -i postgres:16-alpine psql "$url" -v ON_ERROR_STOP=1 -q "$@"
  fi
}

cmd_migrate() {
  have_secret || { echo "No secret yet: run ./deploy/cloudrun.sh secret first." >&2; exit 1; }
  local url; url="$(gcloud secrets versions access latest --secret="$SECRET")"
  # The migrations are not safe to run twice (the last one moves tables between schemas), so skip
  # them when the tables are already in place.
  if [[ "$(psql_run "$url" -tA -c "select to_regclass('cse642.job_postings') is not null")" == "t" ]]; then
    echo "Supabase already has the cse642 tables: nothing to migrate."
    return
  fi
  for f in supabase/migrations/*.sql; do
    echo "Applying $f"
    psql_run "$url" < "$f"
  done
  echo "Supabase is set up: tables messages and job_postings in schema cse642."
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
  have_secret || { echo "No secret yet: run ./deploy/cloudrun.sh setup (or secret) first." >&2; exit 1; }
  enable_apis
  grant_build_role
  gcloud artifacts repositories describe "$REPO" --location="$REGION" >/dev/null 2>&1 ||
    gcloud artifacts repositories create "$REPO" --location="$REGION" --repository-format=docker

  # Backend: built from the repository root so data/jobs is baked in.
  build backend/Dockerfile.prod . "${IMAGES}/backend:${TAG}"
  gcloud run deploy "$BACKEND" --image="${IMAGES}/backend:${TAG}" --region="$REGION" \
    --allow-unauthenticated --min-instances=0 --max-instances=2 --memory=1Gi --timeout="$TIMEOUT" \
    --set-secrets="DATABASE_URL=${SECRET}:latest"
  # No OpenRouter or Anthropic key on the server on purpose: the site is public, and each visitor
  # types their own key in /coach (kept in their browser tab's sessionStorage).

  local backend_url; backend_url="$(service_url "$BACKEND")"

  # Frontend: nginx serves the React build and passes /api to the backend.
  build Dockerfile.prod frontend "${IMAGES}/frontend:${TAG}"
  gcloud run deploy "$FRONTEND" --image="${IMAGES}/frontend:${TAG}" --region="$REGION" \
    --allow-unauthenticated --min-instances=0 --max-instances=2 --timeout="$TIMEOUT" \
    --set-env-vars="BACKEND_URL=${backend_url}"

  echo
  cmd_status
}

cmd_status() {
  local backend_url frontend_url
  backend_url="$(service_url "$BACKEND")"; frontend_url="$(service_url "$FRONTEND")"
  [[ -n "$backend_url" ]] || { echo "Not deployed yet in $REGION: run ./deploy/cloudrun.sh setup." >&2; exit 1; }
  echo "Backend health: ${backend_url}/api/health"
  curl -fsS --max-time 60 "${backend_url}/api/health" && echo || echo "(no answer yet: try again in a minute, or run logs)"
  echo "  You want \"db\": true and \"checkpointer\": \"postgres\". \"memory\" means the Supabase string is wrong."
  echo "Site:           ${frontend_url}/coach"
  if [[ -n "${DOMAIN:-}" ]]; then echo "Your domain:    https://${DOMAIN}/coach"; fi
}

cmd_logs() {
  gcloud logging read \
    "resource.type=cloud_run_revision AND resource.labels.service_name=${BACKEND}" \
    --limit="${LINES:-50}" --freshness=1d --format='value(timestamp, textPayload)' | tac
}

cmd_domain() {
  : "${DOMAIN:?set DOMAIN, e.g. DOMAIN=app.example.com ./deploy/cloudrun.sh domain}"
  gcloud beta run domain-mappings create --service="$FRONTEND" --domain="$DOMAIN" --region="$REGION" || true
  echo "Add these records at your DNS provider (certificate issuance can take up to an hour after DNS resolves):"
  gcloud beta run domain-mappings describe --domain="$DOMAIN" --region="$REGION" \
    --format='table(status.resourceRecords[].type, status.resourceRecords[].name, status.resourceRecords[].rrdata)'
}

# Sign-in with Google Identity Platform. The providers (Google, Email/Password) and the authorized
# domains are set in the console (DEPLOY.md, "Sign-in"); this turns it on for the backend.
# The web API key is asked for here and kept only in the Cloud Run setting, not in the repository:
# it is not a secret (every visitor's browser gets it), but GitHub's secret scanning flags Google keys.
# current_env NAME < service.json: the backend's current value of an env var (empty if unset).
current_env() {
  python3 -c 'import json, sys
d = json.load(sys.stdin)
env = (((d.get("spec") or {}).get("template") or {}).get("spec") or {}).get("containers", [{}])[0].get("env", [])
print(next((e.get("value", "") for e in env if e.get("name") == sys.argv[1]), ""))' "$1"
}

cmd_auth() {
  if [[ "${2:-}" == "off" ]]; then
    gcloud run services update "$BACKEND" --region="$REGION" \
      --remove-env-vars=AUTH_PROJECT_ID,AUTH_API_KEY,AUTH_DOMAIN,ADMIN_EMAILS,AUTH_PROVIDERS
    echo "Sign-in is off: /coach opens without an account again (one shared owner)."
    return
  fi
  [[ -n "$(service_url "$BACKEND")" ]] || { echo "Deploy first: ./deploy/cloudrun.sh setup" >&2; exit 1; }
  gcloud services enable identitytoolkit.googleapis.com
  local current key domain admins new_admins
  current="$(gcloud run services describe "$BACKEND" --region="$REGION" --format=json 2>/dev/null || echo '{}')"
  key="${AUTH_API_KEY:-}"
  if [[ -z "$key" ]]; then
    echo "Paste the apiKey from Identity Platform > Providers > Application setup details"
    read -r -p "(starts with AIza; Enter keeps the current one): " key
  fi
  if [[ -z "$key" ]]; then
    key="$(current_env AUTH_API_KEY <<<"$current")"
  fi
  [[ "$key" == AIza* ]] || { echo "That does not look like a Google API key (AIza...). Nothing changed." >&2; exit 1; }
  domain="${AUTH_DOMAIN:-${PROJECT_ID}.firebaseapp.com}"
  admins="${ADMIN_EMAILS:-}"
  # Sign-in methods the page offers: google (default) or google,password (also turn on Email/Password in the console).
  local providers="${AUTH_PROVIDERS:-google}"
  if [[ -z "$admins" ]]; then
    admins="$(current_env ADMIN_EMAILS <<<"$current")"
    read -r -p "Admin email(s), comma-separated, can see the accounts list [${admins:-none}] (Enter keeps it): " new_admins
    admins="${new_admins:-$admins}"
  fi
  # ^|^ makes | the separator, so the commas in ADMIN_EMAILS stay inside the value.
  gcloud run services update "$BACKEND" --region="$REGION" \
    --update-env-vars="^|^AUTH_PROJECT_ID=${PROJECT_ID}|AUTH_API_KEY=${key}|AUTH_DOMAIN=${domain}|ADMIN_EMAILS=${admins}|AUTH_PROVIDERS=${providers}"
  echo
  echo "Sign-in is on. Check: $(service_url "$BACKEND")/api/auth/config should say \"enabled\": true."
  echo "Open $(service_url "$FRONTEND")/coach: you should see the sign-in screen."
  echo "Every authorized domain must be listed in Identity Platform > Settings > Security > Authorized domains."
}

cmd_setup() {
  if have_secret; then
    echo "Secret $SECRET already exists (run ./deploy/cloudrun.sh secret to replace it)."
  else
    cmd_secret
  fi
  cmd_migrate
  cmd_deploy
}

cmd_down() {
  read -r -p "Delete Cloud Run services $FRONTEND and $BACKEND in $REGION? Supabase data and the secret stay. [y/N] " ok
  [[ "$ok" == [yY]* ]] || { echo "Nothing deleted."; return; }
  gcloud run services delete "$FRONTEND" --region="$REGION" --quiet || true
  gcloud run services delete "$BACKEND" --region="$REGION" --quiet || true
  echo "Deleted. Run ./deploy/cloudrun.sh deploy to bring the site back."
}

case "${1:-}" in
  setup)   cmd_setup ;;
  secret)  cmd_secret ;;
  migrate) cmd_migrate ;;
  deploy)  cmd_deploy ;;
  status)  cmd_status ;;
  logs)    cmd_logs ;;
  domain)  cmd_domain ;;
  auth)    cmd_auth "$@" ;;
  down)    cmd_down ;;
  *) sed -n '2,15p' "$0"; exit 1 ;;
esac
