#!/usr/bin/env bash
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$SCRIPT_DIR"

if [[ -f ".venv/bin/activate" ]]; then
  # shellcheck disable=SC1091
  source .venv/bin/activate
fi

if command -v termux-wake-lock >/dev/null 2>&1; then
  termux-wake-lock || true
fi

STOP_REQUESTED=false
cleanup() {
  STOP_REQUESTED=true
  if command -v termux-wake-unlock >/dev/null 2>&1; then
    termux-wake-unlock || true
  fi
  exit 0
}
trap cleanup INT TERM

BACKOFF=5
MAX_BACKOFF=300

while true; do
  START_TS=$(date +%s)
  python3 main.py
  EXIT_CODE=$?
  END_TS=$(date +%s)
  RUNTIME=$((END_TS - START_TS))

  if [[ "$STOP_REQUESTED" == true ]]; then
    cleanup
  fi

  if [[ $RUNTIME -gt 120 ]]; then
    BACKOFF=5
  fi

  echo "[!] IQTS exited with code $EXIT_CODE after ${RUNTIME}s. Restarting in ${BACKOFF}s..."
  sleep "$BACKOFF"
  BACKOFF=$((BACKOFF * 2))
  if [[ $BACKOFF -gt $MAX_BACKOFF ]]; then
    BACKOFF=$MAX_BACKOFF
  fi
done
