"""REST API and dashboard for city engineers.

Run:  SJ_DATABASE_URL=... SJ_API_TOKEN=... uvicorn sj_server.api:app --host 0.0.0.0 --port 8000

Every /api route needs  Authorization: Bearer <SJ_API_TOKEN>  when SJ_API_TOKEN
is set. Leave it unset only on a developer laptop.
"""
from __future__ import annotations

import logging
import math
import os
import time
from collections import Counter, defaultdict
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from safejunction_edge import classes as C

from . import stats
from .db import Database

log = logging.getLogger("sj.api")
DAY = 86400
ONLINE_WINDOW_S = 300

app = FastAPI(title="SafeJunction API", version="0.1.0")
_db: Database | None = None
STATIC = Path(__file__).parent / "static"


def db() -> Database:
    global _db
    if _db is None:
        _db = Database()
    return _db


def set_db(database: Database) -> None:
    """For tests: use this database instead of SJ_DATABASE_URL."""
    global _db
    _db = database


def auth(authorization: str | None = Header(default=None)):
    token = os.environ.get("SJ_API_TOKEN")
    if not token:
        return
    if authorization != f"Bearer {token}":
        raise HTTPException(401, "missing or wrong API token")


# ---------- models ----------
class JunctionIn(BaseModel):
    id: str = Field(min_length=1, max_length=40)
    name: str
    city: str | None = None
    lat: float | None = None
    lon: float | None = None
    tz_offset_min: int = 0


class DeviceIn(BaseModel):
    device_id: int = Field(gt=0, lt=65536)
    junction_id: str
    note: str | None = None


class InterventionIn(BaseModel):
    junction_id: str
    ts: int
    description: str


# ---------- helpers ----------
def _window(days: float, until: float | None):
    end = until if until is not None else time.time()
    return end - days * DAY, end


def _exposure(jid: str, start: float, end: float) -> int:
    row = db().one("SELECT COALESCE(SUM(n), 0) AS n FROM counts WHERE junction_id = ? "
                   "AND start_ts >= ? AND start_ts < ?", (jid, int(start), int(end)))
    return int(row["n"] or 0)


def _event_counts(jid: str, start: float, end: float) -> dict:
    row = db().one(
        "SELECT COUNT(*) AS n, COALESCE(SUM(CASE WHEN severity = 2 THEN 1 ELSE 0 END), 0) AS severe, "
        "COALESCE(SUM(vru), 0) AS vru FROM events WHERE junction_id = ? AND ts >= ? AND ts < ?",
        (jid, start, end))
    return {k: int(row[k] or 0) for k in ("n", "severe", "vru")}


def _junction_or_404(jid: str) -> dict:
    j = db().one("SELECT * FROM junctions WHERE id = ?", (jid,))
    if j is None:
        raise HTTPException(404, f"no junction {jid!r}")
    return j


def _summary(j: dict, start: float, end: float) -> dict:
    ev = _event_counts(j["id"], start, end)
    users = _exposure(j["id"], start, end)
    return {**j, "users": users, "conflicts": ev["n"], "severe": ev["severe"], "vru": ev["vru"],
            "rate": stats.rate_per_1000(ev["n"], users),
            "severe_rate": stats.rate_per_1000(ev["severe"], users),
            "vru_rate": stats.rate_per_1000(ev["vru"], users)}


# ---------- routes ----------
@app.get("/api/meta", dependencies=[Depends(auth)])
def meta():
    row = db().one("SELECT MIN(ts) AS first, MAX(ts) AS last, COUNT(*) AS n FROM events")
    return {"first_event": row["first"], "last_event": row["last"], "events": row["n"],
            "classes": C.NAMES, "now": time.time()}


@app.get("/api/junctions", dependencies=[Depends(auth)])
def list_junctions(days: float = Query(30, gt=0, le=3650), until: float | None = None,
                   min_users: int = 500):
    """All junctions, ranked by severe conflicts per 1000 road users.

    Junctions with fewer than min_users road users in the window are listed
    last: their rates are too uncertain to rank.
    """
    start, end = _window(days, until)
    out = [_summary(j, start, end) for j in db().query("SELECT * FROM junctions")]

    def key(s):
        r = s["severe_rate"]["rate"]
        return (s["users"] < min_users, -(r if r is not None else -1))
    out.sort(key=key)
    for i, s in enumerate(out, 1):
        s["rank"] = i
        s["rankable"] = s["users"] >= min_users
    return {"start": start, "end": end, "junctions": out}


@app.post("/api/junctions", dependencies=[Depends(auth)], status_code=201)
def upsert_junction(j: JunctionIn):
    db().execute("INSERT INTO junctions (id, name, city, lat, lon, tz_offset_min) VALUES (?, ?, ?, ?, ?, ?) "
                 "ON CONFLICT (id) DO UPDATE SET name = excluded.name, city = excluded.city, "
                 "lat = excluded.lat, lon = excluded.lon, tz_offset_min = excluded.tz_offset_min",
                 (j.id, j.name, j.city, j.lat, j.lon, j.tz_offset_min))
    return j


@app.get("/api/junctions/{jid}", dependencies=[Depends(auth)])
def junction(jid: str, days: float = Query(30, gt=0, le=3650), until: float | None = None):
    j = _junction_or_404(jid)
    start, end = _window(days, until)
    s = _summary(j, start, end)
    rows = db().query("SELECT kind, cls_a, cls_b, severity FROM events WHERE junction_id = ? "
                      "AND ts >= ? AND ts < ?", (jid, start, end))
    pairs = Counter()
    for r in rows:
        a, b = sorted([C.name(r["cls_a"]), C.name(r["cls_b"])])
        pairs[(a, b)] += 1
    s["by_pair"] = [{"a": a, "b": b, "n": n} for (a, b), n in pairs.most_common()]
    s["by_kind"] = {"ttc": sum(r["kind"] == 0 for r in rows), "pet": sum(r["kind"] == 1 for r in rows)}
    users = db().query("SELECT cls, SUM(n) AS n FROM counts WHERE junction_id = ? AND start_ts >= ? "
                       "AND start_ts < ? GROUP BY cls", (jid, int(start), int(end)))
    s["users_by_class"] = {u["cls"]: int(u["n"]) for u in users}
    s["devices"] = db().query("SELECT device_id, last_seen FROM devices WHERE junction_id = ?", (jid,))
    s["interventions"] = db().query("SELECT * FROM interventions WHERE junction_id = ? ORDER BY ts", (jid,))
    s["start"], s["end"] = start, end
    return s


@app.get("/api/junctions/{jid}/heatmap", dependencies=[Depends(auth)])
def heatmap(jid: str, days: float = Query(30, gt=0, le=3650), until: float | None = None,
            cell: float = Query(2.0, ge=0.5, le=10), severe_only: bool = False):
    _junction_or_404(jid)
    start, end = _window(days, until)
    q = "SELECT x, y FROM events WHERE junction_id = ? AND ts >= ? AND ts < ?"
    if severe_only:
        q += " AND severity = 2"
    grid = Counter()
    for r in db().query(q, (jid, start, end)):
        grid[(math.floor(r["x"] / cell), math.floor(r["y"] / cell))] += 1
    return {"cell": cell, "cells": [{"x": (i + 0.5) * cell, "y": (j + 0.5) * cell, "n": n}
                                    for (i, j), n in grid.items()]}


@app.get("/api/junctions/{jid}/daily", dependencies=[Depends(auth)])
def daily(jid: str, days: float = Query(90, gt=0, le=3650), until: float | None = None):
    j = _junction_or_404(jid)
    start, end = _window(days, until)
    off = j["tz_offset_min"] * 60
    ev = defaultdict(lambda: {"conflicts": 0, "severe": 0, "users": 0})
    for r in db().query("SELECT ts, severity FROM events WHERE junction_id = ? AND ts >= ? AND ts < ?",
                        (jid, start, end)):
        d = ev[time.strftime("%Y-%m-%d", time.gmtime(r["ts"] + off))]
        d["conflicts"] += 1
        d["severe"] += r["severity"] == 2
    for r in db().query("SELECT start_ts, n FROM counts WHERE junction_id = ? AND start_ts >= ? "
                        "AND start_ts < ?", (jid, int(start), int(end))):
        ev[time.strftime("%Y-%m-%d", time.gmtime(r["start_ts"] + off))]["users"] += r["n"]
    return {"days": [{"date": k, **v} for k, v in sorted(ev.items())]}


@app.get("/api/junctions/{jid}/compare", dependencies=[Depends(auth)])
def compare(jid: str, split: float, days: float = Query(28, gt=0, le=365),
            control: str | None = Query(None, description="comma-separated control junction ids"),
            severe_only: bool = False):
    """Before/after the change at `split` (unix time), equal windows of `days` each.

    With control junctions, also reports the ratio of rate ratios, which
    removes city-wide trends. Leave a gap around the works period yourself by
    choosing split and days.
    """
    _junction_or_404(jid)
    key = "severe" if severe_only else "n"

    def rr_for(j):
        b0, b1 = split - days * DAY, split
        a0, a1 = split, split + days * DAY
        eb, ea = _event_counts(j, b0, b1), _event_counts(j, a0, a1)
        return stats.rate_ratio(eb[key], _exposure(j, b0, b1), ea[key], _exposure(j, a0, a1))

    out = {"junction": jid, "split": split, "days": days, "metric": key, "treated": rr_for(jid)}
    if control:
        ids = [c.strip() for c in control.split(",") if c.strip()]
        for c in ids:
            _junction_or_404(c)
        tot = {"kb": 0, "eb": 0, "ka": 0, "ea": 0}
        for c in ids:
            r = rr_for(c)
            tot["kb"] += r["before"]["count"]; tot["eb"] += r["before"]["exposure"]
            tot["ka"] += r["after"]["count"]; tot["ea"] += r["after"]["exposure"]
        ctrl = stats.rate_ratio(tot["kb"], tot["eb"], tot["ka"], tot["ea"])
        out["control"] = {"junctions": ids, **ctrl}
        out["difference_in_differences"] = stats.ratio_of_ratios(out["treated"], ctrl)
    return out


@app.get("/api/devices", dependencies=[Depends(auth)])
def devices():
    import json
    now = time.time()
    rows = db().query("SELECT * FROM devices ORDER BY device_id")
    for r in rows:
        r["online"] = bool(r["last_seen"] and now - r["last_seen"] < ONLINE_WINDOW_S)
        r["last_health"] = json.loads(r["last_health"]) if r["last_health"] else None
    return {"devices": rows}


@app.post("/api/devices", dependencies=[Depends(auth)], status_code=201)
def register_device(d: DeviceIn):
    _junction_or_404(d.junction_id)
    db().execute("INSERT INTO devices (device_id, junction_id, note) VALUES (?, ?, ?) "
                 "ON CONFLICT (device_id) DO UPDATE SET junction_id = excluded.junction_id, note = excluded.note",
                 (d.device_id, d.junction_id, d.note))
    # data that arrived before the device was registered
    n = db().execute("UPDATE events SET junction_id = ? WHERE device_id = ? AND junction_id IS NULL",
                     (d.junction_id, d.device_id))
    db().execute("UPDATE counts SET junction_id = ? WHERE device_id = ? AND junction_id IS NULL",
                 (d.junction_id, d.device_id))
    return {**d.model_dump(), "backfilled_events": n}


@app.post("/api/interventions", dependencies=[Depends(auth)], status_code=201)
def add_intervention(i: InterventionIn):
    _junction_or_404(i.junction_id)
    iid = time.time_ns() // 1000
    db().execute("INSERT INTO interventions (id, junction_id, ts, description) VALUES (?, ?, ?, ?)",
                 (iid, i.junction_id, i.ts, i.description))
    return {"id": iid, **i.model_dump()}


@app.get("/healthz")
def healthz():
    db().one("SELECT 1 AS ok")
    return {"ok": True}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
