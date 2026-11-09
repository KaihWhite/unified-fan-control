#!/usr/bin/env bash
set -euo pipefail

VENV=/opt/nvidia-fan-control/venv
BIN=/usr/local/bin
LIBEXEC=/usr/local/libexec/nvidia-fan-control-failsafe
ETC=/etc/nvidia-fan-control.toml
UNIT=/etc/systemd/system/nvidia-fan-control.service
STATE_DIR=/var/lib/nvidia-fan-control
GROUP=nvidia-fan-control

if [[ $EUID -ne 0 ]]; then
    echo "error: uninstall.sh must be run as root (use sudo)" >&2
    exit 1
fi

systemctl disable --now nvidia-fan-control.service 2>/dev/null || true

# Run failsafe one last time to put fans back on BIOS/driver control.
if [[ -x "$LIBEXEC" ]]; then
    "$LIBEXEC" || true
fi

rm -f "$BIN/nvidia-fan-control" "$BIN/nvfanctl"
rm -f "$LIBEXEC"
rm -f "$UNIT"
rm -rf "$VENV"
rm -rf "$(dirname "$VENV")"

systemctl daemon-reload

read -r -p "Remove $ETC (your tuned config)? [y/N] " ans
[[ "${ans:-N}" =~ ^[Yy]$ ]] && rm -f "$ETC"

read -r -p "Remove $STATE_DIR (saved mode + native fan modes)? [y/N] " ans
[[ "${ans:-N}" =~ ^[Yy]$ ]] && rm -rf "$STATE_DIR"

if getent group "$GROUP" >/dev/null; then
    read -r -p "Remove group '$GROUP'? [y/N] " ans
    [[ "${ans:-N}" =~ ^[Yy]$ ]] && groupdel "$GROUP"
fi

echo "Uninstall complete."
