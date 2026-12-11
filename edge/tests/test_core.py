import math
from types import SimpleNamespace

import numpy as np
import pytest

from safejunction_edge import classes as C
from safejunction_edge.conflicts import (PET, SEVERE, TTC, ConflictConfig, ConflictDetector, Event,
                                         rects_overlap, ttc, ttc_rect, _corners)
from safejunction_edge.events import SIZE, decode, decode_batch, encode
from safejunction_edge.geometry import (homography_from_points, point_in_polygon,
                                        reprojection_error, to_ground)
from safejunction_edge.tracker import Detection, Tracker


# ---------- events ----------
def make_event(**kw):
    base = dict(ts=1767225600.123, kind=TTC, value=0.62, severity=SEVERE, cls_a=C.CAR,
                cls_b=C.PEDESTRIAN, speed_a=8.4, speed_b=1.4, x=-3.2, y=7.9, angle=88.0)
    base.update(kw)
    return Event(**base)


def test_record_is_24_bytes_and_round_trips():
    ev = make_event()
    buf = encode(ev, device_id=42, seq=7)
    assert len(buf) == SIZE == 24
    rec = decode(buf)
    assert rec.device_id == 42 and rec.seq == 7
    e = rec.event
    assert e.kind == TTC and e.severity == SEVERE and e.vru
    assert e.cls_a == C.CAR and e.cls_b == C.PEDESTRIAN
    assert abs(e.ts - ev.ts) < 0.001
    assert abs(e.value - 0.62) < 0.001
    assert abs(e.speed_a - 8.4) <= 0.1 and abs(e.speed_b - 1.4) <= 0.1
    assert abs(e.x + 3.2) <= 0.05 and abs(e.y - 7.9) <= 0.05
    assert e.angle == 88


def test_corrupted_record_is_rejected():
    buf = bytearray(encode(make_event(), 1, 1))
    buf[5] ^= 0x10
    with pytest.raises(ValueError, match="CRC"):
        decode(bytes(buf))


def test_out_of_range_values_are_clipped_not_wrapped():
    e = decode(encode(make_event(speed_a=99, x=99999, value=200), 1, 70000)).event
    assert e.speed_a == pytest.approx(51.0)
    assert e.x == pytest.approx(3276.7)
    assert e.value == pytest.approx(65.535)


def test_batch_decode():
    payload = b"".join(encode(make_event(), 3, i) for i in range(5))
    recs = decode_batch(payload)
    assert [r.seq for r in recs] == [0, 1, 2, 3, 4]
    with pytest.raises(ValueError):
        decode_batch(payload[:-1])


# ---------- geometry ----------
def test_homography_recovers_a_known_mapping():
    H_true = np.array([[0.05, 0.002, -30.0], [0.001, -0.08, 40.0], [0.00001, 0.0004, 1.0]])
    img = np.array([[100, 600], [1200, 620], [900, 300], [300, 280], [640, 450], [50, 400]], float)
    gnd = to_ground(H_true, img)
    H = homography_from_points(img, gnd)
    assert reprojection_error(H, img, gnd) < 1e-6
    assert np.allclose(to_ground(H, [[500, 500]]), to_ground(H_true, [[500, 500]]), atol=1e-6)


def test_point_in_polygon():
    sq = [(0, 0), (10, 0), (10, 10), (0, 10)]
    assert point_in_polygon(5, 5, sq)
    assert not point_in_polygon(15, 5, sq)


# ---------- TTC ----------
def test_circle_ttc_head_on():
    # 20 m apart, closing at 10 m/s, radii sum 2 m -> contact after 1.8 s
    assert ttc((0, 0), (5, 0), (20, 0), (-5, 0), 2.0) == pytest.approx(1.8)
    assert ttc((0, 0), (-5, 0), (20, 0), (5, 0), 2.0) is None        # separating
    assert ttc((0, 0), (5, 0), (0, 10), (5, 0), 2.0) is None          # parallel


def test_rect_ttc_crossing_cars():
    # car A eastbound at 10 m/s, front at x=-10; car B northbound, stopped across its path
    a = (-12.2, 0.0, 10.0, 0.0, 0.0, 4.4, 1.8)
    b = (0.0, 0.0, 0.0, 0.0, math.pi / 2, 4.4, 1.8)
    t = ttc_rect(a, b, 3.0, step=0.01)
    # A's front reaches B's west side (x = -0.9) when -12.2 + 2.2 + 10 t = -0.9
    assert t == pytest.approx(0.91, abs=0.02)


def test_adjacent_opposing_lanes_are_not_a_conflict():
    # left-hand traffic: lanes 3.5 m apart, cars pass each other at 12 m/s each
    a = (-15.0, 1.75, 12.0, 0.0, 0.0, 4.4, 1.8)
    b = (15.0, -1.75, -12.0, 0.0, math.pi, 4.4, 1.8)
    assert ttc_rect(a, b, 3.0) is None


def test_rects_overlap():
    assert rects_overlap(_corners(0, 0, 0, 4, 2), _corners(3, 0, 0.3, 4, 2))
    assert not rects_overlap(_corners(0, 0, 0, 4, 2), _corners(0, 3, 0, 4, 2))


# ---------- conflict detector ----------
def fake_track(tid, cls, x, y, vx, vy):
    st = np.array([x, y, vx, vy], float)
    return SimpleNamespace(id=tid, cls=cls, state=st, pos=st[:2], vel=st[2:],
                           speed=float(math.hypot(vx, vy)), heading=math.atan2(vy, vx) if (vx or vy) else 0.0)


def run_detector(cfg, frames, dt=0.1):
    det = ConflictDetector(cfg)
    events = []
    t = 0.0
    for tracks in frames:
        events += det.step(tracks, t)
        t += dt
    events += det.flush(t)
    return events


def test_one_event_per_encounter_with_minimum_ttc():
    # car heads for a pedestrian standing in its lane, stops 1 m short
    frames = []
    x, v = -25.0, 10.0
    for _ in range(80):
        frames.append([fake_track(1, C.CAR, x, 0.0, v, 0.0), fake_track(2, C.PEDESTRIAN, 0.0, 0.0, 0.0, 0.0)])
        gap = -x - 2.2 - 0.25
        if gap < 9:
            v = max(0.0, v - 1.5)       # hard braking: 15 m/s^2
        x += v * 0.1
    evs = run_detector(ConflictConfig(), frames)
    ttc_evs = [e for e in evs if e.kind == TTC]
    assert len(ttc_evs) == 1
    e = ttc_evs[0]
    assert e.vru and e.value <= 1.5
    assert {e.cls_a, e.cls_b} == {C.CAR, C.PEDESTRIAN}


def test_slow_traffic_is_ignored():
    frames = []
    for k in range(40):
        frames.append([fake_track(1, C.CAR, -10 + 2.0 * 0.1 * k, 0.0, 2.0, 0.0),
                       fake_track(2, C.CAR, 0.0, 0.0, 0.0, 0.0)])
    assert run_detector(ConflictConfig(), frames) == []


def test_pet_for_crossing_paths():
    # A motorcycle crosses the junction eastbound; a car crosses northbound right behind it.
    frames = []
    for k in range(60):
        t = k * 0.1
        tr = [fake_track(1, C.MOTORCYCLE, -10 + 10 * t, 0.0, 10.0, 0.0)]
        yb = -12 + 10 * (t - 0.4)
        tr.append(fake_track(2, C.CAR, 0.0, yb, 0.0, 10.0))
        frames.append(tr)
    evs = run_detector(ConflictConfig(), frames)
    pets = [e for e in evs if e.kind == PET]
    assert len(pets) == 1
    assert 0 < pets[0].value <= 1.0
    assert pets[0].cls_a == C.MOTORCYCLE and pets[0].angle == pytest.approx(90, abs=1)


def test_zone_filters_events_outside():
    frames = []
    for k in range(30):
        frames.append([fake_track(1, C.CAR, 80 + k, 0.0, 10.0, 0.0), fake_track(2, C.CAR, 95.0, 0.0, 0.0, 0.0)])
    cfg = ConflictConfig(zone=[(-30, -30), (30, -30), (30, 30), (-30, 30)])
    assert run_detector(cfg, frames) == []


# ---------- tracker ----------
def test_tracker_keeps_identities_and_estimates_speed():
    rng = np.random.default_rng(1)
    trk = Tracker()
    for k in range(60):
        t = k * 0.1
        dets = [Detection(-20 + 10 * t + rng.normal(0, 0.2), 1.75 + rng.normal(0, 0.2), C.CAR, 0.9),
                Detection(-1.75 + rng.normal(0, 0.2), -20 + 6 * t + rng.normal(0, 0.2), C.MOTORCYCLE, 0.8)]
        if k == 30:
            dets = dets[:1]                         # one missed detection
        tracks = trk.update(dets, t)
    assert len(tracks) == 2
    assert trk._next_id == 3                        # no identity switches or duplicates
    by_cls = {tr.cls: tr for tr in tracks}
    assert by_cls[C.CAR].speed == pytest.approx(10, abs=0.8)
    assert by_cls[C.MOTORCYCLE].speed == pytest.approx(6, abs=0.8)
    assert sum(trk.users_seen.values()) == 2


def test_low_score_detections_keep_a_track_alive():
    trk = Tracker(max_misses=2)
    for k in range(10):
        trk.update([Detection(k * 1.0, 0.0, C.CAR, 0.9)], k * 0.1)
    for k in range(10, 20):
        trk.update([Detection(k * 1.0, 0.0, C.CAR, 0.2)], k * 0.1)   # occluded: weak detections
    assert len(trk.tracks) == 1 and trk.tracks[0].misses == 0


def test_pet_keeps_class_when_first_user_misses_a_frame():
    # same crossing as test_pet_for_crossing_paths, but the motorcycle is not
    # detected for one frame right after it clears the conflict area
    frames = []
    for k in range(60):
        t = k * 0.1
        tr = []
        if k != 12:
            tr.append(fake_track(1, C.MOTORCYCLE, -10 + 10 * t, 0.0, 10.0, 0.0))
        tr.append(fake_track(2, C.CAR, 0.0, -12 + 10 * (t - 0.4), 0.0, 10.0))
        frames.append(tr)
    pets = [e for e in run_detector(ConflictConfig(), frames) if e.kind == PET]
    assert pets and all(e.cls_a == C.MOTORCYCLE for e in pets)
