#!/usr/bin/env bash
# Run the mobile sign challenge in a detached tmux session.
#
# Usage:
#   bash tools/run_challenge_tmux.sh
#   tmux attach -t traffic-challenge
#   tmux kill-session -t traffic-challenge
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SESSION="${TRAFFIC_BENCH_CHALLENGE_TMUX_SESSION:-traffic-challenge}"
PORT="${TRAFFIC_BENCH_CHALLENGE_PORT:-8766}"
# Physical GPU 0 is broken on this host — never leave CUDA unset / pinned to 0.
GPU="${TRAFFIC_BENCH_CHALLENGE_GPU:-1}"
PY_BIN="${TRAFFIC_BENCH_DEMO_PYTHON:-/home/jovyan/.mlspace/envs/zinkovich-plant2/bin}"
URL_FILE="$REPO_ROOT/challenge/results/logs/public_url.txt"

if [[ "$GPU" == "0" ]]; then
  echo "GPU 0 is not allowed on this host" >&2
  exit 1
fi

if tmux has-session -t "$SESSION" 2>/dev/null; then
  echo "[challenge-tmux] session '$SESSION' already exists"
  [[ -f "$URL_FILE" ]] && echo "  url: $(cat "$URL_FILE")"
  exit 0
fi

CMD=$(cat <<EOF
cd "$REPO_ROOT"
export PATH="$PY_BIN:\$PATH"
export CUDA_DEVICE_ORDER=PCI_BUS_ID
export CUDA_VISIBLE_DEVICES=$GPU
export DISPLAY=:2
bash tools/run_challenge_public.sh --port $PORT
EOF
)

tmux new-session -d -s "$SESSION" bash -lc "$CMD"
echo "[challenge-tmux] started session '$SESSION'"
echo "  attach: tmux attach -t $SESSION"
echo "  url:    cat $URL_FILE"
