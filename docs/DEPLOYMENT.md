# Deploying a pilot

## Server (once)

1. A Linux VM with Docker (2 vCPU, 4 GB RAM and 100 GB disk is plenty for 50 boxes).
2. `cd server && cp .env.example .env` and set strong values.
3. TLS for MQTT: put `ca.crt`, `server.crt` and `server.key` in `server/certs/`
   (a private CA is fine; every box gets `ca.crt`).
4. MQTT users. Each box logs in with its device id as the username:
   ```bash
   docker run --rm -v "$PWD/mosquitto:/m" eclipse-mosquitto:2 mosquitto_passwd -c -b /m/passwd ingest "$SJ_MQTT_PASSWORD"
   docker run --rm -v "$PWD/mosquitto:/m" eclipse-mosquitto:2 mosquitto_passwd -b /m/passwd 101 '<box-101 password>'
   ```
5. `docker compose up -d --build`, then put a TLS reverse proxy in front of port 8000.
   The broker copies `passwd`, `acl` and the keys into a private folder at start-up,
   so the mounted files can keep their host permissions.
6. Register each junction and box:
   ```bash
   curl -H "Authorization: Bearer $SJ_API_TOKEN" -H 'Content-Type: application/json' \
        -d '{"id":"KOCHI-001","name":"<junction name>","city":"Kochi","lat":9.97,"lon":76.28,"tz_offset_min":330}' \
        https://<server>/api/junctions
   curl -H "Authorization: Bearer $SJ_API_TOKEN" -H 'Content-Type: application/json' \
        -d '{"device_id":101,"junction_id":"KOCHI-001"}' https://<server>/api/devices
   ```

## Each box

Hardware: Raspberry Pi 5 (8 GB), Hailo-8L AI Kit, IP66 enclosure, camera
(the Pi Camera Module 3 Wide, or an RTSP IP camera), 4G router or HAT, and
mains or 100 W solar power with a 40 Ah LiFePO4 battery.

1. Flash Raspberry Pi OS 64-bit and enable SSH with keys only.
2. Copy this repository and run `sudo edge/deploy/install.sh`.
3. Copy the compiled `.hef` model to `/opt/safejunction/models/`.
4. Set `device_id`, the MQTT host, `username` (= device id) and `ca_certs` in
   `/etc/safejunction/config.yaml`, and the password in `/etc/safejunction/env`.
5. Mount the camera at 6 m or higher on a pole, covering all approaches if possible.
6. **Calibrate on site** (about 30 minutes):
   * mark 5–8 points on the road and measure them in metres from the junction centre;
   * write `points.csv` (see `deploy/points.example.csv`);
   * run `tools/calibrate.py --source 0 --points points.csv --config /etc/safejunction/config.yaml`
     with a screen attached, click the points, then draw the analysis zone;
   * the RMS error must be under 0.3 m.
7. `sudo systemctl start safejunction-edge`, then check the box shows as online
   in the dashboard within a minute.

## Operations

* **Health**: the dashboard lists every box with last seen time, outbox queue,
  lost records and CPU temperature. A box that is offline for more than
  5 minutes shows red.
* **Updates**: `git pull && /opt/safejunction/venv/bin/pip install ./edge && systemctl restart safejunction-edge`,
  run over SSH (or with Ansible for many boxes).
* **Maintenance**: clean the lens every 3 months and re-check calibration once a
  year or after any pole work (a moved camera gives wrong speeds).
* **Interventions**: record every change at a junction (`POST /api/interventions`)
  on the day it is made, so before/after comparisons use the right date.
