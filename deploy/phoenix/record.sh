#!/usr/bin/env bash
# Record chats for the public demo, on this computer. Nothing leaves it except the usual calls to Claude.
#
#   deploy/phoenix/record.sh
#
# Opens the app at http://localhost:8002 and a Phoenix that records it at http://localhost:6006. Chat, then in Phoenix delete the chats you
# don't want. Control-C stops the app; Phoenix stays open so you can sort through them (docker stop phoenix-recorder closes it, and the
# chats are kept). Publish with setup.sh.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE/../.."
DOCKER_HOST="${DOCKER_HOST:-$(docker context inspect --format '{{.Endpoints.docker.Host}}')}"
DOCKER_CONFIG="$(mktemp -d)"   # not ~/.docker: it may name a password helper that isn't installed, and these images are public
export DOCKER_HOST DOCKER_CONFIG
IMAGE="$(sed -n 's/^FROM //p' "$HERE/Dockerfile")"   # the same Phoenix as the demo's, so the database fits

docker start phoenix-recorder >/dev/null 2>&1 || docker run -d --name phoenix-recorder -p 127.0.0.1:6006:6006 -v phoenix_recorder:/data \
  -e PHOENIX_WORKING_DIR=/data -e PHOENIX_ENABLE_AUTH=false -e PHOENIX_TELEMETRY_ENABLED=false "$IMAGE" >/dev/null
echo "Starting Phoenix..."
for _ in $(seq 60); do curl -fs -o /dev/null http://localhost:6006/healthz && break; sleep 1; done
curl -fsS -o /dev/null http://localhost:6006/healthz

echo "Chat here:            http://localhost:8002"
echo "See and delete here:  http://localhost:6006"
MT_PHOENIX_URL=http://localhost:6006 exec .venv/bin/uvicorn meetthemusic.main:app --host 127.0.0.1 --port 8002 --log-level warning
