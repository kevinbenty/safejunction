"""Store-and-forward uplink.

Every message goes into a small SQLite outbox first, so nothing is lost while
the 4G link is down. A sender drains the outbox in order and deletes a row only
after the broker acknowledges it (MQTT QoS 1).

Topics (prefix defaults to "sj"):
  sj/<device>/events   binary: concatenated 24-byte records
  sj/<device>/counts   JSON: road users seen per class in a period (exposure)
  sj/<device>/health   JSON: heartbeat
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
import threading

log = logging.getLogger("sj.uplink")


class Outbox:
    def __init__(self, path: str, max_rows: int = 2_000_000):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS outbox (id INTEGER PRIMARY KEY, topic TEXT, payload BLOB)")
        self.db.commit()
        self.max_rows = max_rows
        self.lock = threading.Lock()

    def put(self, topic: str, payload: bytes) -> None:
        with self.lock:
            self.db.execute("INSERT INTO outbox (topic, payload) VALUES (?, ?)", (topic, payload))
            n = self.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]
            if n > self.max_rows:           # months offline: drop oldest health first, then oldest
                self.db.execute("DELETE FROM outbox WHERE id IN (SELECT id FROM outbox "
                                "ORDER BY topic LIKE '%/health' DESC, id LIMIT ?)", (n - self.max_rows,))
            self.db.commit()

    def peek(self, limit: int):
        with self.lock:
            return self.db.execute("SELECT id, topic, payload FROM outbox ORDER BY id LIMIT ?",
                                   (limit,)).fetchall()

    def delete(self, ids) -> None:
        if not ids:
            return
        with self.lock:
            self.db.executemany("DELETE FROM outbox WHERE id = ?", [(i,) for i in ids])
            self.db.commit()

    def __len__(self):
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]


class Uplink:
    def __init__(self, cfg: dict, device_id: int):
        u = cfg["uplink"]
        self.kind = u["type"]
        self.prefix = f"{u.get('topic_prefix', 'sj')}/{device_id}"
        self.batch = int(u.get("batch", 40))
        self.outbox = Outbox(u.get("outbox_db", "outbox.sqlite"))
        self.client = None
        self._inflight: dict[int, list[int]] = {}
        self._inflight_lock = threading.Lock()
        if self.kind == "mqtt":
            self._connect_mqtt(u, device_id)
        elif self.kind == "file":
            self.path = u.get("path", "outbox.bin")
        elif self.kind != "stdout":
            raise ValueError(f"unknown uplink type {self.kind!r}")

    # ---- MQTT ----
    def _connect_mqtt(self, u, device_id):
        import paho.mqtt.client as mqtt
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"sj-edge-{device_id}",
                                  clean_session=False)
        if u.get("username"):
            self.client.username_pw_set(u["username"], os.environ.get(u.get("password_env", ""), ""))
        if u.get("tls"):
            self.client.tls_set(ca_certs=u.get("ca_certs"))
        self.client.will_set(f"{self.prefix}/health", json.dumps({"status": "offline"}), qos=1, retain=True)
        self.client.on_publish = self._on_publish
        self.client.reconnect_delay_set(1, 120)
        self.client.connect_async(u["host"], int(u["port"]), keepalive=60)
        self.client.loop_start()

    def _on_publish(self, client, userdata, mid, reason_code=None, properties=None):
        with self._inflight_lock:
            ids = self._inflight.pop(mid, [])
        self.outbox.delete(ids)

    # ---- public API ----
    def events(self, records: list[bytes]) -> None:
        if records:
            self.outbox.put(f"{self.prefix}/events", b"".join(records))

    def json(self, kind: str, obj: dict) -> None:
        self.outbox.put(f"{self.prefix}/{kind}", json.dumps(obj, separators=(",", ":")).encode())

    def pump(self) -> int:
        """Send what is queued. Returns rows handed to the transport."""
        if self.kind == "mqtt":
            if not self.client.is_connected():
                return 0
            with self._inflight_lock:
                busy = {i for ids in self._inflight.values() for i in ids}
                if len(busy) > self.batch * 4:
                    return 0
            rows = [r for r in self.outbox.peek(self.batch * 5) if r[0] not in busy][: self.batch]
            for rid, topic, payload in rows:
                info = self.client.publish(topic, payload, qos=1)
                with self._inflight_lock:
                    self._inflight[info.mid] = [rid]
            return len(rows)
        rows = self.outbox.peek(10_000)
        if self.kind == "file":
            with open(self.path, "ab") as f:
                for _, topic, payload in rows:
                    t = topic.encode()
                    f.write(len(t).to_bytes(2, "little") + t + len(payload).to_bytes(4, "little") + payload)
        else:
            for _, topic, payload in rows:
                body = payload.hex() if topic.endswith("/events") else payload.decode()
                print(f"{topic} {body}", file=sys.stdout, flush=True)
        self.outbox.delete([r[0] for r in rows])
        return len(rows)

    def close(self):
        self.pump()
        if self.client is not None:
            self.client.loop_stop()
            self.client.disconnect()


def read_file_uplink(path: str):
    """Yield (topic, payload) from a file written by the 'file' uplink."""
    with open(path, "rb") as f:
        data = f.read()
    i = 0
    while i < len(data):
        n = int.from_bytes(data[i:i + 2], "little")
        topic = data[i + 2:i + 2 + n].decode()
        i += 2 + n
        m = int.from_bytes(data[i:i + 4], "little")
        yield topic, data[i + 4:i + 4 + m]
        i += 4 + m
