"""Ingest service: MQTT (or a replay file) -> database.

Run:  python -m sj_server.ingest --mqtt-host localhost
      python -m sj_server.ingest --replay outbox.bin     (file written by the edge 'file' uplink)

Delivery is at-least-once, so duplicates are expected and dropped by the
UNIQUE (device_id, ts, seq) constraint. Gaps in seq are counted per device as
lost records, which is the health signal for a flaky link.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import time

from safejunction_edge.events import SIZE, decode

from .db import Database

log = logging.getLogger("sj.ingest")


class Ingest:
    def __init__(self, db: Database):
        self.db = db

    def junction_of(self, device_id: int) -> str | None:
        # Looked up per message (cheap at city scale) so a device registered or
        # moved through the API takes effect at once in this separate process.
        row = self.db.one("SELECT junction_id FROM devices WHERE device_id = ?", (device_id,))
        if row is None:
            log.warning("unknown device %d: storing its data without a junction", device_id)
            self.db.execute("INSERT INTO devices (device_id) VALUES (?) ON CONFLICT DO NOTHING",
                            (device_id,))
            return None
        return row["junction_id"]

    def handle(self, topic: str, payload: bytes) -> int:
        parts = topic.split("/")
        if len(parts) != 3 or not parts[1].isdigit():
            log.warning("ignoring topic %s", topic)
            return 0
        device_id, kind = int(parts[1]), parts[2]
        junction = self.junction_of(device_id)
        now = int(time.time())
        if kind == "events":
            return self._events(device_id, junction, payload, now)
        try:
            obj = json.loads(payload)
        except ValueError:
            log.warning("bad JSON on %s", topic)
            return 0
        if kind == "counts":
            rows = [(device_id, junction, int(obj["start"]), int(obj["end"]), cls, int(n))
                    for cls, n in obj.get("users", {}).items()]
            self.db.execute("INSERT INTO counts (device_id, junction_id, start_ts, end_ts, cls, n) "
                            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING", rows, many=True)
            return len(rows)
        if kind == "health":
            self.db.execute("UPDATE devices SET last_seen = ?, last_health = ? WHERE device_id = ?",
                            (now, json.dumps(obj), device_id))
            return 1
        log.warning("ignoring topic %s", topic)
        return 0

    def _events(self, device_id, junction, payload, now) -> int:
        rows, bad = [], 0
        dev = self.db.one("SELECT last_seq FROM devices WHERE device_id = ?", (device_id,))
        last_seq = dev["last_seq"] if dev else None
        lost = 0
        for i in range(0, len(payload) - len(payload) % SIZE, SIZE):
            try:
                rec = decode(payload[i:i + SIZE])
            except ValueError:
                bad += 1
                continue
            if rec.device_id != device_id:
                bad += 1
                continue
            if last_seq is not None:
                gap = (rec.seq - last_seq - 1) & 0xFFFF
                if 0 < gap < 1000:          # a large jump is a reboot or a resend, not loss
                    lost += gap
            last_seq = rec.seq
            e = rec.event
            rows.append((device_id, junction, rec.seq, e.ts, e.kind, e.severity, int(e.vru),
                         e.cls_a, e.cls_b, e.value, e.speed_a, e.speed_b, e.x, e.y, e.angle))
        bad += 1 if len(payload) % SIZE else 0
        if rows:
            self.db.execute(
                "INSERT INTO events (device_id, junction_id, seq, ts, kind, severity, vru, cls_a, cls_b, "
                "value, speed_a, speed_b, x, y, angle) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT DO NOTHING", rows, many=True)
        self.db.execute("UPDATE devices SET last_seen = ?, last_seq = ?, lost_records = lost_records + ?, "
                        "bad_records = bad_records + ? WHERE device_id = ?",
                        (now, last_seq, lost, bad, device_id))
        if bad:
            log.warning("device %d: %d bad records", device_id, bad)
        return len(rows)


def run_mqtt(ing: Ingest, host: str, port: int, username=None, password=None, tls=False, prefix="sj"):
    import paho.mqtt.client as mqtt

    def on_connect(client, userdata, flags, reason_code, properties=None):
        log.info("connected to %s:%d (%s)", host, port, reason_code)
        client.subscribe(f"{prefix}/+/+", qos=1)

    def on_message(client, userdata, msg):
        try:
            ing.handle(msg.topic, msg.payload)
        except Exception:
            log.exception("failed to ingest message on %s", msg.topic)

    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="sj-ingest", clean_session=False)
    if username:
        c.username_pw_set(username, password)
    if tls:
        c.tls_set()
    c.on_connect = on_connect
    c.on_message = on_message
    c.reconnect_delay_set(1, 60)
    # keep retrying if the broker is not up yet (e.g. both containers just started)
    c.connect_async(host, port, keepalive=60)
    c.loop_forever(retry_first_connection=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description="SafeJunction ingest")
    ap.add_argument("--db", default=None, help="database URL (default: $SJ_DATABASE_URL)")
    ap.add_argument("--replay", help="file written by the edge 'file' uplink")
    ap.add_argument("--mqtt-host", default=os.environ.get("SJ_MQTT_HOST", "localhost"))
    ap.add_argument("--mqtt-port", type=int, default=int(os.environ.get("SJ_MQTT_PORT", 1883)))
    ap.add_argument("--mqtt-user", default=os.environ.get("SJ_MQTT_USER"))
    ap.add_argument("--mqtt-tls", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ing = Ingest(Database(a.db))
    if a.replay:
        from safejunction_edge.uplink import read_file_uplink
        n = sum(ing.handle(t, p) for t, p in read_file_uplink(a.replay))
        log.info("replayed %s: %d rows", a.replay, n)
    else:
        run_mqtt(ing, a.mqtt_host, a.mqtt_port, a.mqtt_user, os.environ.get("SJ_MQTT_PASSWORD"), a.mqtt_tls)


if __name__ == "__main__":
    main()
