#!/usr/bin/env bash
# Deploy the latest `main` of the Sentra viewer web app (#215). Run by sentra-web-deploy.timer.
# Pull-based: the instance fetches the public repository, so GitHub holds no server credentials
# and no inbound SSH is needed. A failed build or health check returns to the previous commit.
set -euo pipefail

# One deploy at a time: the timer and a manual or setup.sh run must never overlap.
exec 9>/run/sentra-web-deploy.lock
flock -n 9 || { echo "sentra-web-deploy: another deploy is running; skipped"; exit 0; }

REPO_DIR=${REPO_DIR:-/opt/sentra}
BRANCH=${BRANCH:-main}
COMPOSE=(docker compose -f "$REPO_DIR/deploy/lightsail/docker-compose.yml")

log() { echo "sentra-web-deploy: $*"; }

healthy() {  # the running app answers and reports the expected commit
  local expected=$1
  for _ in $(seq 1 30); do
    if "${COMPOSE[@]}" exec -T web python -c "import json,sys,urllib.request; b=json.load(urllib.request.urlopen('http://localhost:8020/health', timeout=5)); sys.exit(0 if b.get('status')=='ok' and b.get('commit')=='$expected' else 1)" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  return 1
}

start() {  # build and start one commit
  local commit=$1
  git -C "$REPO_DIR" checkout --quiet --detach "$commit"
  SENTRA_WEB_COMMIT=$commit "${COMPOSE[@]}" up -d --build --remove-orphans
}

git -C "$REPO_DIR" fetch --quiet origin "$BRANCH"
current=$(git -C "$REPO_DIR" rev-parse HEAD)
target=$(git -C "$REPO_DIR" rev-parse "origin/$BRANCH")
running=$("${COMPOSE[@]}" ps --status running --services 2>/dev/null | grep -c '^web$' || true)

if [ "$current" = "$target" ] && [ "$running" = "1" ] && [ "${1:-}" != "--force" ]; then
  exit 0  # nothing new
fi

log "deploying $target (was $current)"
if start "$target" && healthy "$target"; then
  log "deployed $target"
  docker image prune --force --filter "until=168h" >/dev/null 2>&1 || true
  exit 0
fi

log "deploy of $target failed; returning to $current"
if start "$current" && healthy "$current"; then
  log "rolled back to $current"
else
  log "rollback to $current also failed; check 'docker compose logs' on the instance"
fi
exit 1
