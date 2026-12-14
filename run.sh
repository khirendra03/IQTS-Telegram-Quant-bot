#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if [[ -f ".venv/bin/activate" ]]; then
  # shellcheck disable=SC1091
  source .venv/bin/activate
fi

WAKE_LOCKED=false
cleanup() {
  if [[ "$WAKE_LOCKED" == true ]] && command -v termux-wake-unlock >/dev/null 2>&1; then
    termux-wake-unlock || true
  fi
}
trap cleanup EXIT INT TERM

if command -v termux-wake-lock >/dev/null 2>&1; then
  termux-wake-lock || true
  WAKE_LOCKED=true
  echo "[+] Termux wake-lock acquired."
fi

echo "[+] Starting IQTS Telegram Quant Assistant v0.2.1..."
exec python3 main.py
