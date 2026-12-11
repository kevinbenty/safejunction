"""Multi-object tracker in the ground plane.

Detections are first mapped to metres, so tracking, speeds and conflict
measures all use real units. Each track is a constant-velocity Kalman filter.
Association follows the ByteTrack idea: match confident detections first,
then try low-confidence detections against tracks that are still unmatched,
which keeps tracks alive through partial occlusion.
"""
from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import linear_sum_assignment

from . import classes as C


@dataclass
class Detection:
    x: float          # ground position, metres
    y: float
    cls: int
    score: float


@dataclass
class Track:
    id: int
    state: np.ndarray            # [x, y, vx, vy]
    cov: np.ndarray              # 4x4
    t_last: float
    votes: Counter = field(default_factory=Counter)
    hits: int = 1
    misses: int = 0
    confirmed: bool = False
    history: deque = field(default_factory=lambda: deque(maxlen=50))  # (t, x, y)
    heading: float = 0.0     # radians; kept from the last time the user was moving

    @property
    def cls(self) -> int:
        return self.votes.most_common(1)[0][0] if self.votes else C.UNKNOWN

    @property
    def pos(self) -> np.ndarray:
        return self.state[:2]

    @property
    def vel(self) -> np.ndarray:
        return self.state[2:]

    @property
    def speed(self) -> float:
        return float(np.hypot(*self.state[2:]))


# Process noise: how hard each class can accelerate, m/s^2 (1 sigma).
ACCEL_SIGMA = {C.PEDESTRIAN: 1.0, C.BICYCLE: 1.5}
DEFAULT_ACCEL_SIGMA = 3.0


class Tracker:
    def __init__(self, meas_sigma=0.35, gate_m=3.0, high_score=0.5, low_score=0.15,
                 confirm_hits=3, max_misses=10):
        self.meas_sigma = meas_sigma
        self.gate_m = gate_m
        self.high_score = high_score
        self.low_score = low_score
        self.confirm_hits = confirm_hits
        self.max_misses = max_misses
        self.tracks: list[Track] = []
        self._next_id = 1
        self.finished: list[Track] = []   # tracks removed in the last update
        self.users_seen = Counter()       # confirmed tracks per class, for exposure counts

    # ---- Kalman filter ----
    def _predict(self, tr: Track, t: float) -> None:
        dt = max(t - tr.t_last, 1e-3)
        F = np.eye(4)
        F[0, 2] = F[1, 3] = dt
        q = ACCEL_SIGMA.get(tr.cls, DEFAULT_ACCEL_SIGMA) ** 2
        G = np.array([[dt * dt / 2, 0], [0, dt * dt / 2], [dt, 0], [0, dt]])
        tr.state = F @ tr.state
        tr.cov = F @ tr.cov @ F.T + G @ G.T * q
        tr.t_last = t

    def _update(self, tr: Track, det: Detection, t: float) -> None:
        Hm = np.array([[1.0, 0, 0, 0], [0, 1.0, 0, 0]])
        R = np.eye(2) * self.meas_sigma ** 2
        z = np.array([det.x, det.y])
        S = Hm @ tr.cov @ Hm.T + R
        K = tr.cov @ Hm.T @ np.linalg.inv(S)
        tr.state = tr.state + K @ (z - Hm @ tr.state)
        tr.cov = (np.eye(4) - K @ Hm) @ tr.cov
        tr.votes[det.cls] += 1
        tr.hits += 1
        tr.misses = 0
        tr.history.append((t, float(tr.state[0]), float(tr.state[1])))
        if tr.speed > 1.0:
            tr.heading = float(np.arctan2(tr.state[3], tr.state[2]))
        if not tr.confirmed and tr.hits >= self.confirm_hits:
            tr.confirmed = True
            self.users_seen[tr.cls] += 1

    def _new_track(self, det: Detection, t: float) -> None:
        cov = np.diag([self.meas_sigma ** 2] * 2 + [4.0, 4.0])
        tr = Track(self._next_id, np.array([det.x, det.y, 0.0, 0.0]), cov, t)
        tr.votes[det.cls] += 1
        tr.history.append((t, det.x, det.y))
        self._next_id += 1
        self.tracks.append(tr)

    def _match(self, tracks, dets):
        if not tracks or not dets:
            return [], list(range(len(tracks))), list(range(len(dets)))
        cost = np.array([[np.hypot(tr.state[0] - d.x, tr.state[1] - d.y) for d in dets]
                         for tr in tracks])
        rows, cols = linear_sum_assignment(cost)
        pairs = [(r, c) for r, c in zip(rows, cols) if cost[r, c] <= self.gate_m]
        mt = {r for r, _ in pairs}
        md = {c for _, c in pairs}
        return (pairs, [i for i in range(len(tracks)) if i not in mt],
                [j for j in range(len(dets)) if j not in md])

    def update(self, dets: list[Detection], t: float) -> list[Track]:
        """Advance to time t with this frame's detections. Returns confirmed tracks."""
        for tr in self.tracks:
            self._predict(tr, t)
        high = [d for d in dets if d.score >= self.high_score]
        low = [d for d in dets if self.low_score <= d.score < self.high_score]

        pairs, un_t, un_d = self._match(self.tracks, high)
        for r, c in pairs:
            self._update(self.tracks[r], high[c], t)

        rest = [self.tracks[i] for i in un_t]
        pairs2, un_t2, _ = self._match(rest, low)
        for r, c in pairs2:
            self._update(rest[r], low[c], t)
        for i in un_t2:
            rest[i].misses += 1

        for j in un_d:
            self._new_track(high[j], t)

        self.finished = [tr for tr in self.tracks if tr.misses > self.max_misses]
        self.tracks = [tr for tr in self.tracks if tr.misses <= self.max_misses]
        return [tr for tr in self.tracks if tr.confirmed and tr.misses == 0]
