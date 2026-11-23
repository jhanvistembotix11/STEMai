#!/usr/bin/env bash
# ------------------------------------------------------------------------
# STEMbotix AI — VPS deploy (no Docker).
#
# Pulls the latest code, installs deps into each service's venv, and restarts
# the two systemd units. nginx (deploy/nginx-stemai.conf) proxies
# learn.blockzieai.com -> 127.0.0.1:3000 (frontend) -> 127.0.0.1:8123 (backend).
#
# Usage (on the VPS, inside the repo):
#   deploy/deploy.sh
#
# One-time setup on a fresh VPS — see deploy/README.md.
# ------------------------------------------------------------------------
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

log() { echo -e "\n\033[1;32m==>\033[0m $*"; }
warn() { echo -e "\033[1;33mWARNING:\033[0m $*"; }
die() { echo -e "\033[1;31mERROR:\033[0m $*" >&2; exit 1; }

BACKEND_SERVICE="${BACKEND_SERVICE:-stemai-backend}"
FRONTEND_SERVICE="${FRONTEND_SERVICE:-stemai-frontend}"
BACKEND_PORT="${BACKEND_PORT:-8123}"
FRONTEND_PORT="${FRONTEND_PORT:-3000}"

command -v git    >/dev/null 2>&1 || die "git is not installed"
command -v python3 >/dev/null 2>&1 || die "python3 is not installed (3.10+ required)"

[ -f "$REPO_ROOT/.env" ] || die ".env is missing. Copy .env.example to .env and fill it in first."

# The single most common cause of "AI service is busy" in production.
# OPENROUTER_API_KEYS is the key pool; OPENROUTER_API_KEY is the old single-key
# name, still honoured so an un-migrated .env does not dead-end here.
if ! grep -qE '^OPENROUTER_API_KEYS?=.+' "$REPO_ROOT/.env"; then
  die "OPENROUTER_API_KEYS is empty in .env — every AI request would fail."
fi
if ! grep -qE '^AUTH_SECRET=.+' "$REPO_ROOT/.env"; then
  die "AUTH_SECRET is empty in .env — the backend refuses to start in production."
fi

log "Checking working tree"
[ -z "$(git status --porcelain)" ] || \
  die "Working tree has uncommitted changes. Commit/stash on your dev machine, push, then re-run here."

BRANCH="$(git rev-parse --abbrev-ref HEAD)"
log "Fetching latest '${BRANCH}' from origin"
git fetch origin "$BRANCH"

BEFORE="$(git rev-parse HEAD)"
git reset --hard "origin/${BRANCH}"
AFTER="$(git rev-parse HEAD)"
if [ "$BEFORE" = "$AFTER" ]; then
  log "Already up to date (${AFTER:0:7}). Redeploying anyway."
else
  log "Updated ${BEFORE:0:7} -> ${AFTER:0:7}   (rollback: git reset --hard $BEFORE && deploy/deploy.sh)"
fi

log "Installing backend dependencies"
[ -d STEMai-backend/venv ] || python3 -m venv STEMai-backend/venv
STEMai-backend/venv/bin/pip install --upgrade pip -q
STEMai-backend/venv/bin/pip install -q -r STEMai-backend/requirements.txt

log "Installing frontend dependencies"
[ -d STEMai-frontend/venv ] || python3 -m venv STEMai-frontend/venv
STEMai-frontend/venv/bin/pip install --upgrade pip -q
STEMai-frontend/venv/bin/pip install -q -r STEMai-frontend/requirements.txt

# The SQLite file must survive deploys; APP_DB in .env should point inside it.
mkdir -p "$REPO_ROOT/data"

# Whisper downloads its weights on first use, which would otherwise happen
# inside a user's first voice message and blow past nginx's 120s timeout.
# Do it here instead. Skipped automatically when STT is not installed.
if [ "${PRELOAD_STT:-1}" = "1" ]; then
  log "Pre-warming the speech-to-text model (first run downloads weights)"
  STEMai-backend/venv/bin/python -c "
import sys
sys.path.insert(0, 'STEMai-backend')
from app.voice_pipeline import preload_whisper
sys.exit(0 if preload_whisper() else 0)
" || warn "STT pre-warm failed; the first voice message may be slow."
fi

log "Restarting services"
sudo systemctl restart "$BACKEND_SERVICE"
sudo systemctl restart "$FRONTEND_SERVICE"

wait_for() {  # wait_for <name> <url>
  local name="$1" url="$2" attempts=30
  until curl -fsS "$url" >/dev/null 2>&1; do
    attempts=$((attempts - 1))
    if [ "$attempts" -le 0 ]; then
      echo "$name did not become healthy. Recent logs:" >&2
      journalctl -u "$3" -n 60 --no-pager >&2 || true
      die "Deploy failed health check for $name"
    fi
    sleep 2
  done
}

log "Waiting for the backend on :${BACKEND_PORT}"
wait_for backend "http://127.0.0.1:${BACKEND_PORT}/health" "$BACKEND_SERVICE"

log "Waiting for the frontend on :${FRONTEND_PORT}"
# /healthz is served by Flask itself. /api/health would proxy to the backend
# and blame the frontend for a backend outage.
wait_for frontend "http://127.0.0.1:${FRONTEND_PORT}/healthz" "$FRONTEND_SERVICE"

# The built Blockzie SPA is not in git (too large), so a fresh clone has no
# copy of it and /blockzie renders the "missing bundle" notice.
if [ ! -f "$REPO_ROOT/STEMai-frontend/static/blockzie/index.html" ]; then
  warn "Blockzie bundle missing at STEMai-frontend/static/blockzie/ — /blockzie will show the placeholder page.
         Copy it from your dev machine:
           rsync -az STEMai-frontend/static/blockzie/ USER@HOST:$REPO_ROOT/STEMai-frontend/static/blockzie/"
fi

log "Checking the AI path end to end"
SELFTEST="$(curl -fsS "http://127.0.0.1:${BACKEND_PORT}/api/llm-selftest" || echo '{"ok":false}')"
echo "$SELFTEST"
echo "$SELFTEST" | grep -q '"ok": *true' || \
  warn "The LLM self-test failed — users will see an AI error. Check the reason above,
         then: curl -s http://127.0.0.1:${BACKEND_PORT}/api/health | python3 -m json.tool
         (shows the live model pool and how many keys are still usable)."

log "Deploy complete"
