"""Load and validate the per-box YAML config (see deploy/config.example.yaml)."""
from __future__ import annotations

import copy
from pathlib import Path

import numpy as np
import yaml

from .conflicts import ConflictConfig

DEFAULTS = {
    "device_id": 1,
    "source": {"type": "camera", "uri": 0, "fps": 10, "width": 1280, "height": 720},
    "detector": {"type": "ultralytics", "model": "yolov8n.pt", "conf": 0.15, "imgsz": 640,
                 "class_map": None},
    "homography": None,
    "tracker": {"meas_sigma": 0.35, "gate_m": 3.0, "high_score": 0.5, "low_score": 0.15,
                "confirm_hits": 3, "max_misses": 10},
    "conflicts": {},
    "uplink": {"type": "file", "path": "outbox.bin", "host": "localhost", "port": 1883,
               "tls": False, "username": None, "password_env": "SJ_MQTT_PASSWORD",
               "topic_prefix": "sj", "outbox_db": "outbox.sqlite", "batch": 40},
    "heartbeat_s": 60,
    "counts_period_s": 3600,
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    cfg = _merge(DEFAULTS, raw)
    if not 0 < int(cfg["device_id"]) < 65536:
        raise ValueError("device_id must be 1-65535 (it is 2 bytes in the event record)")
    if cfg["source"]["type"] != "synthetic":
        H = cfg.get("homography")
        if H is None:
            raise ValueError("homography missing: run tools/calibrate.py for this camera first")
        H = np.asarray(H, dtype=float)
        if H.shape != (3, 3):
            raise ValueError("homography must be 3x3")
        cfg["homography"] = H
    if cfg["detector"].get("class_map"):
        cfg["detector"]["class_map"] = {int(k): int(v) for k, v in cfg["detector"]["class_map"].items()}
    return cfg


def conflict_config(cfg: dict) -> ConflictConfig:
    c = cfg.get("conflicts") or {}
    known = ConflictConfig.__dataclass_fields__.keys()
    bad = set(c) - set(known)
    if bad:
        raise ValueError(f"unknown conflicts settings: {sorted(bad)}")
    return ConflictConfig(**c)
