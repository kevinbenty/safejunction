#!/usr/bin/env bash
# Install SafeJunction on a Raspberry Pi 5 with the Hailo-8L AI Kit / AI HAT+.
# Run as root on Raspberry Pi OS (64-bit, Bookworm or later):  sudo ./install.sh
set -euo pipefail

SRC="$(cd "$(dirname "$0")/.." && pwd)"

echo "== system packages"
apt-get update
# hailo-all installs the HailoRT driver, firmware and the hailo_platform Python package
apt-get install -y hailo-all python3-venv python3-opencv sqlite3

echo "== user and folders"
id safejunction >/dev/null 2>&1 || useradd --system --home /var/lib/safejunction --groups video safejunction
install -d -o safejunction -g safejunction /var/lib/safejunction
install -d -m 750 /etc/safejunction /opt/safejunction/models

echo "== python environment"
# --system-site-packages exposes the apt-installed hailo_platform and OpenCV
python3 -m venv --system-site-packages /opt/safejunction/venv
/opt/safejunction/venv/bin/pip install --upgrade pip
/opt/safejunction/venv/bin/pip install "$SRC"

echo "== config"
[ -f /etc/safejunction/config.yaml ] || install -m 640 "$SRC/deploy/config.example.yaml" /etc/safejunction/config.yaml
[ -f /etc/safejunction/env ] || { echo "SJ_MQTT_PASSWORD=change-me" > /etc/safejunction/env; chmod 600 /etc/safejunction/env; }

echo "== service"
install -m 644 "$SRC/deploy/safejunction-edge.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable safejunction-edge

cat <<'EOF'

Installed. Before starting:
  1. Copy the compiled model (.hef) to /opt/safejunction/models/ and set detector.model.
  2. Calibrate:  /opt/safejunction/venv/bin/python <repo>/edge/tools/calibrate.py \
                   --source 0 --points points.csv --config /etc/safejunction/config.yaml
  3. Set device_id, the MQTT host and the password in /etc/safejunction/env.
  4. sudo systemctl start safejunction-edge && journalctl -u safejunction-edge -f
EOF
