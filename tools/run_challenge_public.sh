#!/usr/bin/env bash
# Start the sign-challenge simulator and expose only the API through a tunnel.
#
# Share the GitHub Pages link this script prints. The page, music, and pictures
# load from Pages; the tunnel carries health checks and JPEG frames. Opening
# the bare trycloudflare host also works, but it pushes the whole site through
# the tunnel and is what makes the demo stall.
#
# A named tunnel is used when both of these are set:
#   CLOUDFLARE_TUNNEL_TOKEN   token from `cloudflared tunnel`
#   TRAFFIC_BENCH_PUBLIC_URL  https://host the token serves
#
# Usage:
#   bash tools/run_challenge_public.sh [--port 8766] [extra challenge.py args]
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

PORT=8766
EXTRA_ARGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --port) PORT="${2:?}"; shift 2 ;;
    *) EXTRA_ARGS+=("$1"); shift ;;
  esac
done

CLOUDFLARED_BIN="${CLOUDFLARED_BIN:-$(command -v cloudflared || echo "$REPO_ROOT/.tools/cloudflared")}"
if [[ ! -x "$CLOUDFLARED_BIN" ]]; then
  mkdir -p "$(dirname "$CLOUDFLARED_BIN")"
  curl -fsSL \
    "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64" \
    -o "$CLOUDFLARED_BIN"
  chmod +x "$CLOUDFLARED_BIN"
fi

export PYTHONPATH="$REPO_ROOT/third_party/metadrive:$REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}"
export SDL_VIDEODRIVER="${SDL_VIDEODRIVER:-dummy}"
export SDL_AUDIODRIVER="${SDL_AUDIODRIVER:-dummy}"
export PULSE_SERVER="${PULSE_SERVER:-none}"

LOG_DIR="$REPO_ROOT/challenge/results/logs"
mkdir -p "$LOG_DIR"
SERVER_LOG="$LOG_DIR/server.log"
TUNNEL_LOG="$LOG_DIR/tunnel.log"
URL_FILE="$LOG_DIR/public_url.txt"
rm -f "$URL_FILE" "$TUNNEL_LOG"

cleanup() {
  [[ -n "${TUNNEL_PID:-}" ]] && kill "$TUNNEL_PID" 2>/dev/null || true
  [[ -n "${SERVER_PID:-}" ]] && kill "$SERVER_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "[challenge] starting server on 0.0.0.0:${PORT}"
# Sharp frames again: 720px matches the phone canvas, JPEG 80 keeps the road
# lines. The server still sends only the newest frame, so a slow link drops
# pictures instead of freezing the pedals. Extra args still win.
python -u -m traffic_bench.demo.challenge \
  --host 0.0.0.0 \
  --port "$PORT" \
  --max-sessions "${TRAFFIC_BENCH_CHALLENGE_MAX_SESSIONS:-4}" \
  --fps "${TRAFFIC_BENCH_CHALLENGE_FPS:-8}" \
  --frame-px "${TRAFFIC_BENCH_CHALLENGE_FRAME_PX:-720}" \
  --jpeg-quality "${TRAFFIC_BENCH_CHALLENGE_JPEG_QUALITY:-80}" \
  --allowed-origin https://emb-ai.github.io \
  "${EXTRA_ARGS[@]}" \
  >>"$SERVER_LOG" 2>&1 &
SERVER_PID=$!

for _ in $(seq 1 60); do
  curl -sf "http://127.0.0.1:${PORT}/api/health" >/dev/null && break
  kill -0 "$SERVER_PID" 2>/dev/null || { echo "[challenge] server exited; see $SERVER_LOG" >&2; exit 1; }
  sleep 1
done
curl -sf "http://127.0.0.1:${PORT}/api/health" >/dev/null || {
  echo "[challenge] server did not become healthy; see $SERVER_LOG" >&2
  exit 1
}

PUBLIC_URL=""
if [[ -n "${CLOUDFLARE_TUNNEL_TOKEN:-}" ]]; then
  PUBLIC_URL="${TRAFFIC_BENCH_PUBLIC_URL:-}"
  PUBLIC_URL="${PUBLIC_URL%/}"
  if [[ -z "$PUBLIC_URL" ]]; then
    echo "[challenge] set TRAFFIC_BENCH_PUBLIC_URL to the hostname of the named tunnel" >&2
    exit 1
  fi
  "$CLOUDFLARED_BIN" tunnel run --token "$CLOUDFLARE_TUNNEL_TOKEN" --no-autoupdate \
    >"$TUNNEL_LOG" 2>&1 &
  TUNNEL_PID=$!
  for _ in $(seq 1 60); do
    curl -sf "${PUBLIC_URL}/api/health" >/dev/null && break
    kill -0 "$TUNNEL_PID" 2>/dev/null || { echo "[challenge] cloudflared exited; see $TUNNEL_LOG" >&2; exit 1; }
    sleep 1
  done
else
  "$CLOUDFLARED_BIN" tunnel --url "http://127.0.0.1:${PORT}" --no-autoupdate \
    >"$TUNNEL_LOG" 2>&1 &
  TUNNEL_PID=$!
  for _ in $(seq 1 60); do
    PUBLIC_URL="$(grep -Eo 'https://[a-zA-Z0-9-]+\.trycloudflare\.com' "$TUNNEL_LOG" | tail -n 1 || true)"
    [[ -n "$PUBLIC_URL" ]] && break
    kill -0 "$TUNNEL_PID" 2>/dev/null || { echo "[challenge] cloudflared exited; see $TUNNEL_LOG" >&2; exit 1; }
    sleep 1
  done
fi
[[ -n "$PUBLIC_URL" ]] || { echo "[challenge] no tunnel URL; see $TUNNEL_LOG" >&2; exit 1; }

PAGES_BASE="https://emb-ai.github.io/traffic-sign-bench/challenge/"
PLAY_URL="${PAGES_BASE}?api=${PUBLIC_URL}"
RESULTS_URL="${PAGES_BASE}results.html?api=${PUBLIC_URL}"
printf '%s\n' "$PLAY_URL" >"$URL_FILE"

cat <<EOF

============================================================
Sign challenge is up.

  Share this (page on GitHub, simulator here):
    Play:         ${PLAY_URL}
    Leaderboard:  ${RESULTS_URL}

  Local:          http://127.0.0.1:${PORT}/
  Backend only:   ${PUBLIC_URL}/
                  Do not send the backend host as the page link.
                  It also serves the site, and that is what stalls.

Results: $REPO_ROOT/challenge/results/results.jsonl
Logs:    $SERVER_LOG
         $TUNNEL_LOG
============================================================

EOF

wait
