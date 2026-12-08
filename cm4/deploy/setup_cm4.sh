#!/usr/bin/env bash
set -euo pipefail

REMOTE_PATH="${1:-/opt/tiltie}"
DEPLOY_USER="${2:-$SUDO_USER}"

if [ -z "$DEPLOY_USER" ] || [ "$DEPLOY_USER" = "root" ]; then
    echo "Usage: sudo setup_cm4.sh /opt/tiltie <ssh-user>" >&2
    exit 1
fi

apt-get update
apt-get install -y python3 python3-venv python3-pip python3-smbus i2c-tools \
    libcap2-bin libgpiod3 libportaudio2 portaudio19-dev

install -d -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$REMOTE_PATH"
tar -xzf /tmp/tiltie-deploy.tar.gz -C "$REMOTE_PATH"
chown -R "$DEPLOY_USER":"$DEPLOY_USER" "$REMOTE_PATH"

sudo -u "$DEPLOY_USER" bash -lc "cd '$REMOTE_PATH' && python3 -m venv .venv && .venv/bin/python -m pip install --upgrade pip setuptools wheel && .venv/bin/python -m pip install -e '.[camera,gpio]'"

sudo -u "$DEPLOY_USER" bash -lc "cd '$REMOTE_PATH' && .venv/bin/python -m tiltie --help"

SERVICE=/etc/systemd/system/tiltie.service
cat > "$SERVICE" <<EOF
[Unit]
Description=Tiltie smart bin application
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$DEPLOY_USER
WorkingDirectory=$REMOTE_PATH
ExecStart=$REMOTE_PATH/.venv/bin/python -m tiltie run --config $REMOTE_PATH/config/tiltie.toml
Restart=on-failure
RestartSec=5
SupplementaryGroups=i2c,dialout,video,render
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable tiltie.service

rm -f /tmp/tiltie-deploy.tar.gz /tmp/setup_cm4.sh

echo
 echo "Tiltie deployed to $REMOTE_PATH"
 echo "Manual start: sudo systemctl start tiltie"
 echo "Logs: sudo journalctl -u tiltie -f"
 echo "Status: sudo systemctl status tiltie"
