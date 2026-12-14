#!/usr/bin/env bash
set -euo pipefail

echo "=== IQTS Telegram Quant Assistant v0.2.1 Installer ==="

IS_TERMUX=false
if [[ -n "${TERMUX_VERSION:-}" ]] || [[ "${PREFIX:-}" == *"com.termux"* ]]; then
  IS_TERMUX=true
  echo "[+] Termux environment detected."
fi

if [[ "$IS_TERMUX" == true ]]; then
  pkg update -y
  pkg install -y python git sqlite termux-api
fi

mkdir -p "$HOME/.iqts/backups" "$HOME/.iqts/logs"

if [[ ! -f ".venv/bin/activate" ]]; then
  rm -rf .venv
  if ! (python3 -m venv .venv --system-site-packages || python3 -m venv .venv); then
    rm -rf .venv
    echo "[!] venv unavailable on this Termux Python build; using Termux \$PREFIX Python directly."
  fi
fi

if [[ -f ".venv/bin/activate" ]]; then
  # shellcheck disable=SC1091
  source .venv/bin/activate
fi

if [[ "$IS_TERMUX" == false ]]; then
  python3 -m pip install --upgrade pip
fi
python3 -m pip install -r requirements.txt

if [[ ! -f ".env" ]]; then
  cp .env.example .env
  echo "[!] Created .env from .env.example — edit .env with your TELEGRAM_BOT_TOKEN and TELEGRAM_ALLOWED_USER_IDS."
fi

echo "[+] Running unit tests..."
python -m unittest discover -s tests -v

echo "=== Installation complete. Run: bash run.sh (or bash scripts/run_supervised.sh) ==="
