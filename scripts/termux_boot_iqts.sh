#!/data/data/com.termux/files/usr/bin/bash
# Copy to ~/.termux/boot/iqts.sh (chmod +x) to auto-start IQTS on Android boot via Termux:Boot.
termux-wake-lock || true
cd "$HOME/IQTS-Telegram-Quant-Assistant" || exit 1
nohup bash scripts/run_supervised.sh >> "$HOME/.iqts/logs/boot_supervisor.log" 2>&1 &
