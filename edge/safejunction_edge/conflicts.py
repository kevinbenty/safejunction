"""Traffic-conflict detection (Traffic Conflict Technique).

Two surrogate safety measures are computed between pairs of tracked road users:

* TTC, time to collision: if both keep their current velocity, how long until
  their footprints (circles) touch. Low TTC means a near-miss in progress.
* PET, post-encroachment time: the gap between one user leaving a patch of road
  and another user entering it. Low PET means paths crossed with little margin.

One encounter between two users can last several frames. Its minimum value is
kept and a single event is emitted when the encounter ends. Thresholds follow
the conflict literature (Hyden 1987; FHWA SSAM 2008) and are set in the config;
they must be validated against field observation before a city relies on them.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from . import classes as C
from .geometry import point_in_polygon

TTC = 0
PET = 1

NONE, SERIOUS, SEVERE = 0, 1, 2


@dataclass
class ConflictConfig:
    ttc_max: float = 1.5        # s: TTC at or below this is a conflict
    ttc_severe: float = 0.75    # s
    pet_max: float = 1.0        # s
    pet_severe: float = 0.5     # s
    min_speed: float = 3.0      # m/s: faster user must be at least this fast
    cell: float = 1.0           # m: PET grid size
    min_crossing_deg: float = 30.0   # PET only counts paths crossing at 30-150 degrees
    end_after: float = 0.5      # s without conflict that closes an encounter
    cooldown: float = 5.0       # s before the same pair can raise a new event
    zone: list = field(default_factory=list)   # analysis polygon in metres; empty = everywhere


@dataclass
class Event:
    ts: float
    kind: int           # TTC or PET
    value: float        # seconds
    severity: int
    cls_a: int
    cls_b: int
    speed_a: float      # m/s
    speed_b: float
    x: float            # ground position of the conflict, metres
    y: float
    angle: float        # degrees between the two headings, 0-180

    @property
    def vru(self) -> bool:
        return self.cls_a in C.VRU or self.cls_b in C.VRU


def ttc(pa, va, pb, vb, radius) -> float | None:
    """Time until two moving circles touch, or None if they never do.

    Returns None when the circles already overlap: that is a detector or
    footprint artefact (or an actual collision), not a near-miss.
    """
    # plain floats: this runs for every pair every frame, and numpy is slow on 2-vectors
    dx, dy = float(pb[0]) - float(pa[0]), float(pb[1]) - float(pa[1])
    ux, uy = float(vb[0]) - float(va[0]), float(vb[1]) - float(va[1])
    c = dx * dx + dy * dy - radius * radius
    if c <= 0:
        return None
    a = ux * ux + uy * uy
    b = 2 * (dx * ux + dy * uy)
    if a < 1e-9 or b >= 0:          # not moving relative to each other, or separating
        return None
    disc = b * b - 4 * a * c
    if disc < 0:                    # paths miss each other
        return None
    t = (-b - math.sqrt(disc)) / (2 * a)
    return t if t > 0 else None


def _corners(x, y, h, length, width):
    c, s = math.cos(h), math.sin(h)
    hl, hw = length / 2, width / 2
    return [(x + c * dx - s * dy, y + s * dx + c * dy)
            for dx, dy in ((hl, hw), (hl, -hw), (-hl, -hw), (-hl, hw))]


def rects_overlap(ra, rb) -> bool:
    """Separating-axis test for two convex quadrilaterals given as corner lists."""
    for poly in (ra, rb):
        for i in range(4):
            x1, y1 = poly[i]
            x2, y2 = poly[(i + 1) % 4]
            nx, ny = y2 - y1, x1 - x2
            pa = [nx * px + ny * py for px, py in ra]
            pb = [nx * px + ny * py for px, py in rb]
            if max(pa) < min(pb) or max(pb) < min(pa):
                return False
    return True


def ttc_rect(a, b, horizon: float, step: float = 0.05) -> float | None:
    """TTC between two oriented rectangles moving at constant velocity.

    a and b are tuples (x, y, vx, vy, heading, length, width). The bounding
    circles give the earliest possible contact; from there time is stepped
    until the rectangles overlap. Returns None if they are already overlapping
    or do not touch within the horizon.
    """
    ax, ay, avx, avy, ah, al, aw = a
    bx, by, bvx, bvy, bh, bl, bw = b
    ra = math.hypot(al, aw) / 2
    rb = math.hypot(bl, bw) / 2
    t0 = ttc((ax, ay), (avx, avy), (bx, by), (bvx, bvy), ra + rb)
    if t0 is None or t0 > horizon:
        return None
    if rects_overlap(_corners(ax, ay, ah, al, aw), _corners(bx, by, bh, bl, bw)):
        return None
    t = t0
    while t <= horizon:
        if rects_overlap(_corners(ax + avx * t, ay + avy * t, ah, al, aw),
                         _corners(bx + bvx * t, by + bvy * t, bh, bl, bw)):
            return t
        t += step
    return None


def _footprint(tr):
    length, width = C.SIZE.get(tr.cls, C.SIZE[C.UNKNOWN])
    return (float(tr.state[0]), float(tr.state[1]), float(tr.state[2]), float(tr.state[3]),
            tr.heading, length, width)


def heading_angle(va, vb) -> float:
    na, nb = np.hypot(*va), np.hypot(*vb)
    if na < 0.3 or nb < 0.3:
        return 90.0                 # a standing user: treat as crossing
    cosv = float(np.clip(np.dot(va, vb) / (na * nb), -1, 1))
    return math.degrees(math.acos(cosv))


@dataclass
class _Encounter:
    kind: int
    best: float
    t_best: float
    last: float
    snap: tuple       # (cls_a, cls_b, speed_a, speed_b, x, y, angle)


class ConflictDetector:
    def __init__(self, cfg: ConflictConfig):
        self.cfg = cfg
        self.open: dict[tuple, _Encounter] = {}
        self.cooldown_until: dict[tuple, float] = {}
        self.cells_prev: dict[int, set] = {}            # track id -> cells occupied last frame
        self.info_prev: dict[int, tuple] = {}           # track id -> (cls, speed, vel) last frame
        self.exits: dict[tuple, list] = {}               # cell -> [(t_exit, id, cls, speed, vel)]

    # ---- helpers ----
    def _in_zone(self, x, y) -> bool:
        return not self.cfg.zone or point_in_polygon(x, y, self.cfg.zone)

    def _severity(self, kind, v) -> int:
        if kind == TTC:
            return SEVERE if v < self.cfg.ttc_severe else SERIOUS
        return SEVERE if v < self.cfg.pet_severe else SERIOUS

    def _cells(self, tr) -> set:
        """Grid cells whose centre lies inside the user's footprint (+0.25 m margin)."""
        length, width = C.SIZE.get(tr.cls, C.SIZE[C.UNKNOWN])
        hl, hw = length / 2 + 0.25, width / 2 + 0.25
        r = math.hypot(hl, hw)
        c, sn = math.cos(tr.heading), math.sin(tr.heading)
        s = self.cfg.cell
        x, y = float(tr.state[0]), float(tr.state[1])
        out = set()
        for i in range(int(math.floor((x - r) / s)), int(math.floor((x + r) / s)) + 1):
            for j in range(int(math.floor((y - r) / s)), int(math.floor((y + r) / s)) + 1):
                dx, dy = (i + 0.5) * s - x, (j + 0.5) * s - y
                if abs(c * dx + sn * dy) <= hl and abs(-sn * dx + c * dy) <= hw:
                    out.add((i, j))
        if not out:                       # small users always occupy their own cell
            out.add((int(math.floor(x / s)), int(math.floor(y / s))))
        return out

    def _observe(self, key, kind, value, t, snap) -> None:
        if self.cooldown_until.get((key, kind), -1) > t:
            return
        enc = self.open.get((key, kind))
        if enc is None:
            self.open[(key, kind)] = _Encounter(kind, value, t, t, snap)
        else:
            enc.last = t
            if value < enc.best:
                enc.best, enc.t_best, enc.snap = value, t, snap

    def _close(self, t, force=False) -> list[Event]:
        out = []
        for k in list(self.open):
            enc = self.open[k]
            if force or t - enc.last > self.cfg.end_after:
                ca, cb, sa, sb, x, y, ang = enc.snap
                out.append(Event(enc.t_best, enc.kind, enc.best, self._severity(enc.kind, enc.best),
                                 ca, cb, sa, sb, x, y, ang))
                self.cooldown_until[k] = enc.t_best + self.cfg.cooldown
                del self.open[k]
        return out

    # ---- main entry ----
    def step(self, tracks, t: float, wall_ts: float | None = None) -> list[Event]:
        """Process one frame of confirmed tracks. Returns events that just closed.

        t is the monotonic time used for maths; wall_ts (unix seconds) is what
        gets stamped on events. If wall_ts is None, t is used for both.
        """
        cfg = self.cfg
        offset = (wall_ts - t) if wall_ts is not None else 0.0

        # TTC between every pair
        n = len(tracks)
        for i in range(n):
            a = tracks[i]
            for j in range(i + 1, n):
                b = tracks[j]
                if max(a.speed, b.speed) < cfg.min_speed:
                    continue
                v = ttc_rect(_footprint(a), _footprint(b), cfg.ttc_max)
                if v is None:
                    continue
                mx, my = (a.pos + b.pos) / 2
                if not self._in_zone(mx, my):
                    continue
                key = (min(a.id, b.id), max(a.id, b.id))
                first, second = (a, b) if a.id < b.id else (b, a)
                snap = (first.cls, second.cls, first.speed, second.speed, float(mx), float(my),
                        heading_angle(first.vel, second.vel))
                self._observe(key, TTC, v, t + offset, snap)

        # PET on a grid of road cells
        now_cells = {tr.id: self._cells(tr) for tr in tracks}
        for tid, prev in self.cells_prev.items():
            cur = now_cells.get(tid, set())
            # a track missing this frame keeps the class and motion it had when last seen
            cls_p, speed_p, vel_p = self.info_prev[tid]
            for cell in prev - cur:
                info = (t, tid, cls_p, speed_p, vel_p)
                self.exits.setdefault(cell, []).append(info)
        for tr in tracks:
            entered = now_cells[tr.id] - self.cells_prev.get(tr.id, set())
            for cell in entered:
                occupied_by_other = any(cell in cs for oid, cs in now_cells.items() if oid != tr.id)
                if occupied_by_other:
                    continue
                for (t_exit, oid, ocls, ospeed, ovel) in self.exits.get(cell, []):
                    if oid == tr.id:
                        continue
                    pet = t - t_exit
                    if pet <= 0 or pet > cfg.pet_max:
                        continue
                    if max(tr.speed, ospeed) < cfg.min_speed:
                        continue
                    ang = heading_angle(ovel, tr.vel)
                    # same direction is car-following; opposite direction is two
                    # lanes passing. Neither is a crossing: head-on risk is TTC's job.
                    if ang < cfg.min_crossing_deg or ang > 180 - cfg.min_crossing_deg:
                        continue
                    cx, cy = (cell[0] + 0.5) * cfg.cell, (cell[1] + 0.5) * cfg.cell
                    if not self._in_zone(cx, cy):
                        continue
                    key = (min(oid, tr.id), max(oid, tr.id))
                    # first = the user who passed first
                    snap = (ocls, tr.cls, ospeed, tr.speed, cx, cy, ang)
                    self._observe(key, PET, pet, t + offset, snap)
        self.cells_prev = now_cells
        self.info_prev = {tr.id: (tr.cls, tr.speed, np.array(tr.vel, float)) for tr in tracks}
        horizon = t - cfg.pet_max
        for cell in list(self.exits):
            self.exits[cell] = [e for e in self.exits[cell] if e[0] >= horizon]
            if not self.exits[cell]:
                del self.exits[cell]
        if len(self.cooldown_until) > 10000:
            self.cooldown_until = {k: v for k, v in self.cooldown_until.items() if v > t + offset}

        return self._close(t + offset)

    def flush(self, t: float) -> list[Event]:
        return self._close(t, force=True)
