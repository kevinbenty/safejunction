"""SafeJunction edge app: camera -> detect -> track -> conflicts -> 24-byte events -> uplink.

Run:  python -m safejunction_edge.main --config /etc/safejunction/config.yaml

Privacy: frames exist only inside the loop below and are overwritten by the
next frame. Nothing in this package writes images to disk or to the network.
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import time
from collections import Counter

from . import classes as C
from . import config as config_mod
from .conflicts import ConflictDetector
from .events import encode
from .geometry import footpoint, to_ground
from .tracker import Detection, Tracker
from .uplink import Uplink

log = logging.getLogger("sj.edge")


def sd_notify(msg: str) -> None:
    """Tell systemd we are alive (WatchdogSec in the unit). No-op elsewhere."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr or not hasattr(socket, "AF_UNIX"):
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.connect(addr)
        s.sendall(msg.encode())


def cpu_temp() -> float | None:
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            return int(f.read()) / 1000.0
    except OSError:
        return None


class Pipeline:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.device_id = int(cfg["device_id"])
        self.tracker = Tracker(**cfg["tracker"])
        self.conflicts = ConflictDetector(config_mod.conflict_config(cfg))
        self.uplink = Uplink(cfg, self.device_id)
        self.seq = 0
        self.stats = Counter()
        self.counts_start = None
        self.counts_base = Counter()

    def frame(self, dets: list[Detection], t: float, wall_ts: float) -> list:
        tracks = self.tracker.update(dets, t)
        events = self.conflicts.step(tracks, t, wall_ts)
        recs = []
        for ev in events:
            recs.append(encode(ev, self.device_id, self.seq))
            self.seq = (self.seq + 1) & 0xFFFF
            self.stats["events"] += 1
            self.stats["severe"] += ev.severity == 2
        self.uplink.events(recs)
        self._maybe_counts(wall_ts)
        self.stats["frames"] += 1
        return events

    def _maybe_counts(self, wall_ts: float, force=False) -> None:
        period = self.cfg["counts_period_s"]
        if self.counts_start is None:
            self.counts_start = wall_ts - (wall_ts % period)
            return
        if force or wall_ts >= self.counts_start + period:
            seen = self.tracker.users_seen
            delta = {C.name(k): seen[k] - self.counts_base[k] for k in seen if seen[k] - self.counts_base[k]}
            self.uplink.json("counts", {"device": self.device_id, "start": int(self.counts_start),
                                        "end": int(min(wall_ts, self.counts_start + period)),
                                        "users": delta})
            self.counts_base = Counter(seen)
            self.counts_start += period
            if wall_ts >= self.counts_start + period:          # after a long gap, jump ahead
                self.counts_start = wall_ts - (wall_ts % period)

    def heartbeat(self, wall_ts: float, fps: float) -> None:
        self.uplink.json("health", {"device": self.device_id, "ts": int(wall_ts), "status": "online",
                                    "fps": round(fps, 1), "cpu_temp": cpu_temp(),
                                    "queue": len(self.uplink.outbox), "events": self.stats["events"],
                                    "tracks": len(self.tracker.tracks)})

    def close(self, wall_ts: float) -> None:
        for ev in self.conflicts.flush(wall_ts):
            self.uplink.events([encode(ev, self.device_id, self.seq)])
            self.seq = (self.seq + 1) & 0xFFFF
        self._maybe_counts(wall_ts, force=True)
        self.uplink.close()


def run(cfg: dict, max_seconds: float | None = None, seed: int = 0) -> Pipeline:
    pipe = Pipeline(cfg)
    stop = {"flag": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(flag=True))
    src_type = cfg["source"]["type"]
    detector = None
    last_beat = last_pump = 0.0
    frames_since, t_since = 0, time.monotonic()
    wall_ts = time.time()
    sd_notify("READY=1")
    try:
        if src_type == "synthetic":
            from .synthetic import SyntheticScene
            start = cfg["source"].get("start_ts", time.time())
            knobs = {k: v for k, v in cfg["source"].items()
                     if k in ("rate_veh", "rate_ped", "p_no_yield", "noise", "miss")}
            frames = ((t, start + t, dets) for t, dets in SyntheticScene(seed=seed, **knobs))
        else:
            from . import detectors
            from .sources import VideoSource
            s = cfg["source"]
            src = VideoSource(s["uri"], s.get("fps", 10), s.get("width"), s.get("height"), s.get("start_ts"))
            detector = detectors.build(cfg)
            H = cfg["homography"]

            def gen():
                for t, wts, frame in src:
                    raw = detector.detect(frame)
                    del frame
                    if not raw:
                        yield t, wts, []
                        continue
                    pts = to_ground(H, [footpoint(b) for b, _, _ in raw])
                    yield t, wts, [Detection(float(x), float(y), c, sc)
                                   for (x, y), (_, c, sc) in zip(pts, raw)]
            frames = gen()

        t0 = None
        for t, wall_ts, dets in frames:
            if t0 is None:
                t0 = t
            pipe.frame(dets, t, wall_ts)
            frames_since += 1
            now = time.monotonic()
            if wall_ts - last_pump >= 1.0:
                pipe.uplink.pump()
                last_pump = wall_ts
            if wall_ts - last_beat >= cfg["heartbeat_s"]:
                fps = frames_since / max(now - t_since, 1e-6)
                pipe.heartbeat(wall_ts, fps)
                sd_notify("WATCHDOG=1")
                last_beat, frames_since, t_since = wall_ts, 0, now
            if stop["flag"] or (max_seconds is not None and t - t0 >= max_seconds):
                break
    finally:
        pipe.close(wall_ts)
        if detector is not None:
            detector.close()
    return pipe


def main(argv=None):
    ap = argparse.ArgumentParser(description="SafeJunction edge app")
    ap.add_argument("--config", required=True)
    ap.add_argument("--seconds", type=float, default=None, help="stop after this much video/sim time")
    ap.add_argument("--seed", type=int, default=0, help="seed for the synthetic source")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = config_mod.load(a.config)
    pipe = run(cfg, a.seconds, a.seed)
    log.info("done: %d frames, %d events (%d severe), users %s", pipe.stats["frames"],
             pipe.stats["events"], pipe.stats["severe"],
             {C.name(k): v for k, v in pipe.tracker.users_seen.items()})


if __name__ == "__main__":
    main()
