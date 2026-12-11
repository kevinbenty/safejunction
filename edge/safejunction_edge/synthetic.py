"""Synthetic junction for testing the pipeline without a camera.

Produces noisy ground-plane detections of cars, motorcycles, auto-rickshaws and
pedestrians at a four-arm junction with left-hand traffic. Some drivers do not
yield, so near-misses happen. It exercises the tracker, conflict detector,
encoder and uplink end to end. It is a test harness, not a traffic model:
its conflict rates say nothing about any real junction.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass

import numpy as np

from . import classes as C
from .conflicts import ttc_rect
from .tracker import Detection

LANE = 1.75
SPAWN = 45.0
# Left-hand traffic: (start, direction) for each approach.
ARMS = [
    ((-SPAWN, LANE), (1, 0)),     # eastbound keeps to the north side
    ((SPAWN, -LANE), (-1, 0)),
    ((-LANE, -SPAWN), (0, 1)),    # northbound keeps to the west side
    ((LANE, SPAWN), (0, -1)),
]
VEH_MIX = [(C.CAR, 0.4), (C.MOTORCYCLE, 0.35), (C.AUTO_RICKSHAW, 0.2), (C.BUS, 0.05)]


@dataclass
class Agent:
    id: int
    cls: int
    pos: np.ndarray
    dir: np.ndarray
    v_des: float
    v: float
    yields: bool
    ped: bool = False

    @property
    def vel(self):
        return self.dir * self.v

    def box(self, margin=0.0):
        length, width = C.SIZE[self.cls]
        return (float(self.pos[0]), float(self.pos[1]), float(self.dir[0] * self.v),
                float(self.dir[1] * self.v), math.atan2(self.dir[1], self.dir[0]),
                length + margin, width + margin)


class SyntheticScene:
    def __init__(self, seed=0, rate_veh=0.35, rate_ped=0.08, p_no_yield=0.25,
                 noise=0.2, miss=0.05, dt=0.1):
        self.rng = random.Random(seed)
        self.np_rng = np.random.default_rng(seed)
        self.rate_veh, self.rate_ped = rate_veh, rate_ped
        self.p_no_yield = p_no_yield
        self.noise, self.miss, self.dt = noise, miss, dt
        self.agents: list[Agent] = []
        self.t = 0.0
        self._id = 0

    def _spawn(self):
        if self.rng.random() < self.rate_veh * self.dt:
            start, d = self.rng.choice(ARMS)
            r, acc = self.rng.random(), 0
            cls = C.CAR
            for c, p in VEH_MIX:
                acc += p
                if r <= acc:
                    cls = c
                    break
            pos = np.array(start, float)
            if all(np.hypot(*(a.pos - pos)) > 10 for a in self.agents):
                v = self.rng.uniform(7, 13) if cls != C.BUS else self.rng.uniform(6, 9)
                self._id += 1
                self.agents.append(Agent(self._id, cls, pos, np.array(d, float), v, v,
                                         self.rng.random() > self.p_no_yield))
        if self.rng.random() < self.rate_ped * self.dt:
            side = self.rng.choice([-1, 1])
            y = self.rng.choice([9.0, -9.0])
            self._id += 1
            v = self.rng.uniform(1.1, 1.7)
            self.agents.append(Agent(self._id, C.PEDESTRIAN, np.array([-7.0 * side, y]),
                                     np.array([side, 0.0]), v, v, True, ped=True))

    def _target_speed(self, a: Agent) -> float:
        if a.ped:
            return a.v_des
        v = a.v_des
        for b in self.agents:
            if b is a:
                continue
            rel = b.pos - a.pos
            ahead = rel @ a.dir
            lateral = abs(rel @ np.array([-a.dir[1], a.dir[0]]))
            # car-following in the same lane
            if 0 < ahead < 2.0 * a.v + 6 and lateral < 1.5 and (b.dir @ a.dir) > 0.5:
                v = min(v, max(0.0, (ahead - 6) / 2.0))
            # yielding: a careful driver slows for crossing users close to the conflict
            if a.yields and 0 < ahead < 25 and lateral < 8 and (b.dir @ a.dir) < 0.5:
                t = ttc_rect(a.box(1.0), b.box(1.0), 3.5)
                if t is not None:
                    v = min(v, a.v * 0.6)
            # everyone brakes hard at the last moment
            t = ttc_rect(a.box(), b.box(), 0.6)
            if t is not None and ahead > 0:
                v = 0.0
        return v

    def step(self) -> list[Detection]:
        self._spawn()
        targets = [self._target_speed(a) for a in self.agents]
        for a, vt in zip(self.agents, targets):
            dv = np.clip(vt - a.v, -7.0 * self.dt, 2.5 * self.dt)
            a.v = max(0.0, a.v + dv)
            a.pos = a.pos + a.dir * a.v * self.dt
        self.agents = [a for a in self.agents if np.hypot(*a.pos) < SPAWN + 5]
        self.t += self.dt
        dets = []
        for a in self.agents:
            if self.rng.random() < self.miss:
                continue
            nx, ny = self.np_rng.normal(0, self.noise, 2)
            dets.append(Detection(float(a.pos[0] + nx), float(a.pos[1] + ny), a.cls,
                                  self.rng.uniform(0.35, 0.95)))
        return dets

    def __iter__(self):
        while True:
            dets = self.step()
            yield self.t, dets
