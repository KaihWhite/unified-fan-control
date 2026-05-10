#!/usr/bin/env bash
set -euo pipefail

VENV=/opt/nvidia-fan-control/venv
BIN=/usr/local/bin
LIBEXEC=/usr/local/libexec
ETC=/etc/nvidia-fan-control.toml
UNIT=/etc/systemd/system/nvidia-fan-control.service
STATE_DIR=/var/lib/nvidia-fan-control
GROUP=nvidia-fan-control

if [[ $EUID -ne 0 ]]; then
    echo "error: install.sh must be run as root (use sudo)" >&2
    exit 1
fi

# ── Prereqs ──────────────────────────────────────────────────────────
command -v python3 >/dev/null || { echo "python3 not found"; exit 1; }
PY_OK=$(python3 -c 'import sys; print("ok" if sys.version_info >= (3, 10) else "")')
if [[ "$PY_OK" != "ok" ]]; then
    echo "error: python 3.10+ required" >&2
    exit 1
fi

# ── Create venv and install ─────────────────────────────────────────
mkdir -p "$(dirname "$VENV")"
if [[ ! -d "$VENV" ]]; then
    python3 -m venv "$VENV"
fi
"$VENV/bin/pip" install --upgrade pip >/dev/null
"$VENV/bin/pip" install . >/dev/null

# ── Symlink binaries onto PATH ──────────────────────────────────────
ln -sf "$VENV/bin/nvidia-fan-control" "$BIN/nvidia-fan-control"
ln -sf "$VENV/bin/nvfanctl" "$BIN/nvfanctl"

# ── Failsafe binary (a tiny launcher invoking the venv module) ──────
mkdir -p "$LIBEXEC"
cat > "$LIBEXEC/nvidia-fan-control-failsafe" <<EOF
#!/usr/bin/env bash
exec "$VENV/bin/python" -m nvidia_fan_control.failsafe "\$@"
EOF
chmod +x "$LIBEXEC/nvidia-fan-control-failsafe"

# ── State dir ───────────────────────────────────────────────────────
mkdir -p "$STATE_DIR"

# ── Config file (only if missing) ───────────────────────────────────
if [[ ! -f "$ETC" ]]; then
    install -m 0644 config/nvidia-fan-control.toml.example "$ETC"
    echo "Installed default config at $ETC — edit before running 'nvfanctl reload'."
else
    echo "Existing config at $ETC preserved."
fi

# ── Systemd unit ────────────────────────────────────────────────────
install -m 0644 systemd/nvidia-fan-control.service "$UNIT"

# ── Group + permissions ─────────────────────────────────────────────
INVOKING_USER="${SUDO_USER:-$USER}"

if ! getent group "$GROUP" >/dev/null; then
    groupadd --system "$GROUP"
fi
echo
read -r -p "Add user '$INVOKING_USER' to group '$GROUP' so they can run nvfanctl without sudo? [Y/n] " ans
if [[ "${ans:-Y}" =~ ^[Yy]$ ]]; then
    usermod -aG "$GROUP" "$INVOKING_USER"
    echo "Added. Log out and back in for the change to take effect."
fi

# ── Enable and start ────────────────────────────────────────────────
systemctl daemon-reload
systemctl enable --now nvidia-fan-control.service

echo
echo "Install complete."
echo "  - Config:  $ETC"
echo "  - Status:  systemctl status nvidia-fan-control"
echo "  - Logs:    journalctl -u nvidia-fan-control -f"
echo "  - Tune:    sudo \$EDITOR $ETC && nvfanctl reload"
