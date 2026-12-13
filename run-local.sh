#!/usr/bin/env bash
# Run Career Companion on this computer with Docker (macOS / Linux / Git Bash).
#   ./run-local.sh            dev version  -> http://localhost:5173/coach
#   ./run-local.sh prod       production   -> http://localhost:8080/coach (the same images Cloud Run runs)
#   ./run-local.sh stop       stop everything, keep your data
#   ./run-local.sh clean      stop everything and remove this project's Docker images (keeps your data)
#   ./run-local.sh reset      stop everything and DELETE the local databases
#   ./run-local.sh test       run the backend tests in a container
# Windows PowerShell: use .\run-local.ps1 instead.
set -euo pipefail
cd "$(dirname "$0")"
MODE="${1:-dev}"
PROD=(-f docker-compose.prod.yml)

need_docker() {
  command -v docker >/dev/null || { echo "Install Docker Desktop: https://www.docker.com/products/docker-desktop/" >&2; exit 1; }
  docker info >/dev/null 2>&1 || { echo "Docker is not running. Start Docker Desktop and try again." >&2; exit 1; }
}
port_holders() { docker ps --format '{{.ID}} {{.Names}} {{.Ports}}' | grep -E ":$1->" || true; }
port_free() { ! (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }
# Pick free ports. Another copy of this app (for example the class repo) often holds 5433/8000/5173.
free_port() { # VAR default
  local p="${!1:-$2}" start
  start="$p"
  while ! port_free "$p"; do p=$((p+1)); done
  [ "$p" = "$start" ] || echo "Port $start is busy ($(port_holders "$start" | awk '{print $2}' | xargs)), using $p for $1."
  export "$1=$p"
}
key_note() { echo "OpenRouter API key: the coach asks for it in the browser and keeps it in that tab's memory only. No key is saved on disk. No key? Choose 'Offline demo'."; }
wait_and_open() { # health_url app_url
  echo "Waiting for the app (the first build takes a few minutes)..."
  for _ in $(seq 120); do
    if body="$(curl -fsS --max-time 3 "$1" 2>/dev/null)"; then
      echo "Ready: $body"; echo "Open $2"
      (command -v open >/dev/null && open "$2") || (command -v xdg-open >/dev/null && xdg-open "$2") || true
      return
    fi
    sleep 5
  done
  echo "No answer from $1 after 10 minutes. Check the logs below." >&2
}

case "$MODE" in
  dev)
    need_docker; docker compose "${PROD[@]}" down 2>/dev/null || true; docker compose down 2>/dev/null || true
    key_note
    free_port DB_PORT 5433; free_port BACKEND_PORT 8000; free_port FRONTEND_PORT 5173
    docker compose up --build -d
    fe="${FRONTEND_PORT:-5173}"; wait_and_open "http://localhost:$fe/api/health" "http://localhost:$fe/coach"
    docker compose logs -f ;;
  prod)
    need_docker; docker compose down 2>/dev/null || true; docker compose "${PROD[@]}" down 2>/dev/null || true
    key_note
    free_port PROD_PORT 8080
    docker compose "${PROD[@]}" up --build -d
    p="${PROD_PORT:-8080}"; wait_and_open "http://localhost:$p/api/health" "http://localhost:$p/coach"
    docker compose "${PROD[@]}" logs -f ;;
  stop) docker compose down; docker compose "${PROD[@]}" down; echo "Stopped. Your data is kept." ;;
  clean)
    need_docker
    docker compose down --rmi local --remove-orphans
    docker compose "${PROD[@]}" down --rmi local --remove-orphans
    done_projects=" "
    for port in 5433 8000 5173 8080; do
      for id in $(port_holders "$port" | awk '{print $1}'); do
        proj="$(docker inspect --format '{{ index .Config.Labels "com.docker.compose.project" }}' "$id")"
        if [ -n "$proj" ]; then
          case "$done_projects" in *" $proj "*) continue ;; esac
          echo "Stopping project '$proj' (it was using port $port)"
          docker stop $(docker ps -q --filter "label=com.docker.compose.project=$proj") >/dev/null
          done_projects="$done_projects$proj "
        else
          echo "Stopping container $id (it was using port $port)"; docker stop "$id" >/dev/null
        fi
      done
    done
    echo "Stopped and removed this project's images. Your data is kept (use 'reset' to delete it)." ;;
  reset)
    read -r -p "This deletes the local databases. Type yes to continue: " a
    [ "$a" = yes ] || { echo Cancelled.; exit 0; }
    docker compose down -v; docker compose "${PROD[@]}" down -v ;;
  test)
    need_docker
    docker run --rm -e UV_PROJECT_ENVIRONMENT=/tmp/venv -e JOBS_DIR=/data/jobs -v "$PWD/backend:/src" -v "$PWD/data:/data:ro" -w /src python:3.12-slim sh -c "pip install -q uv && uv sync --frozen -q && uv run pytest -q" ;;
  *) sed -n '2,9p' "$0"; exit 1 ;;
esac
