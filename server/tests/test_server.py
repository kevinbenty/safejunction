import json
import math

import pytest
from fastapi.testclient import TestClient

from safejunction_edge import classes as C
from safejunction_edge.conflicts import SEVERE, SERIOUS, TTC, Event
from safejunction_edge.events import encode
from sj_server import api, stats
from sj_server.db import Database
from sj_server.ingest import Ingest

T0 = 1767225600
DAY = 86400


# ---------- stats ----------
def test_poisson_ci_close_to_exact():
    lo, hi = stats.poisson_ci(10)
    assert lo == pytest.approx(4.795, abs=0.02) and hi == pytest.approx(18.39, abs=0.05)


def test_rate_ratio_detects_a_real_drop():
    r = stats.rate_ratio(200, 10000, 120, 10000)
    assert r["rr"] == pytest.approx(0.6)
    assert r["hi"] < 1 and r["p"] < 0.001


def test_rate_ratio_accounts_for_exposure():
    r = stats.rate_ratio(100, 10000, 50, 5000)       # same rate, half the traffic
    assert r["rr"] == pytest.approx(1.0) and r["p"] > 0.9


def test_binomial_p_symmetric_case():
    assert stats.binom_two_sided_p(5, 10, 0.5) == pytest.approx(1.0)
    assert stats.binom_two_sided_p(0, 10, 0.5) == pytest.approx(2 / 1024)


def test_ratio_of_ratios_removes_common_trend():
    treated = stats.rate_ratio(200, 10000, 140, 10000)    # -30%
    control = stats.rate_ratio(200, 10000, 160, 10000)    # -20% city-wide
    did = stats.ratio_of_ratios(treated, control)
    assert did["rr"] == pytest.approx(0.875)


# ---------- ingest + API ----------
@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("SJ_API_TOKEN", raising=False)
    db = Database(f"sqlite:///{tmp_path / 't.db'}")
    api.set_db(db)
    c = TestClient(api.app)
    c.db = db
    return c


def ev(ts, sev=SERIOUS, a=C.CAR, b=C.PEDESTRIAN, x=1.0, y=2.0):
    return Event(ts=ts, kind=TTC, value=0.6 if sev == SEVERE else 1.2, severity=sev, cls_a=a, cls_b=b,
                 speed_a=8, speed_b=1.4, x=x, y=y, angle=90)


def feed(ing, device, events, start_seq=0, users_per_day=1000, days=()):
    payload = b"".join(encode(e, device, start_seq + i) for i, e in enumerate(events))
    ing.handle(f"sj/{device}/events", payload)
    for d in days:
        ing.handle(f"sj/{device}/counts", json.dumps(
            {"device": device, "start": T0 + d * DAY, "end": T0 + d * DAY + 3600,
             "users": {"car": users_per_day // 2, "pedestrian": users_per_day // 2}}).encode())


def setup_junctions(c):
    for jid in ("J1", "J2"):
        assert c.post("/api/junctions", json={"id": jid, "name": f"Junction {jid}"}).status_code == 201
    c.post("/api/devices", json={"device_id": 11, "junction_id": "J1"})
    c.post("/api/devices", json={"device_id": 12, "junction_id": "J2"})


def test_ranking_heatmap_and_details(client):
    setup_junctions(client)
    ing = Ingest(client.db)
    feed(ing, 11, [ev(T0 + i * 60, SEVERE if i % 2 else SERIOUS) for i in range(40)], days=range(2))
    feed(ing, 12, [ev(T0 + i * 60) for i in range(10)], days=range(2))
    r = client.get(f"/api/junctions?days=5&until={T0 + 3 * DAY}").json()["junctions"]
    assert [j["id"] for j in r] == ["J1", "J2"]
    assert r[0]["conflicts"] == 40 and r[0]["severe"] == 20 and r[0]["users"] == 2000
    assert r[0]["severe_rate"]["rate"] == pytest.approx(10.0)
    d = client.get(f"/api/junctions/J1?days=5&until={T0 + 3 * DAY}").json()
    assert d["by_pair"] == [{"a": "car", "b": "pedestrian", "n": 40}]
    h = client.get(f"/api/junctions/J1/heatmap?days=5&until={T0 + 3 * DAY}&cell=2").json()
    assert h["cells"] == [{"x": 1.0, "y": 3.0, "n": 40}]
    daily = client.get(f"/api/junctions/J1/daily?days=5&until={T0 + 3 * DAY}").json()["days"]
    assert daily[0]["conflicts"] == 40


def test_duplicates_ignored_and_gaps_counted(client):
    setup_junctions(client)
    ing = Ingest(client.db)
    events = [ev(T0 + i) for i in range(5)]
    feed(ing, 11, events)
    feed(ing, 11, events)                                    # resend after a reconnect
    feed(ing, 11, [ev(T0 + 100)], start_seq=8)               # seq 5-7 lost
    n = client.db.one("SELECT COUNT(*) AS n FROM events")["n"]
    dev = client.db.one("SELECT lost_records FROM devices WHERE device_id = 11")
    assert n == 6 and dev["lost_records"] == 3


def test_unknown_device_is_backfilled_on_registration(client):
    client.post("/api/junctions", json={"id": "J9", "name": "Late"})
    ing = Ingest(client.db)
    feed(ing, 99, [ev(T0 + i) for i in range(3)])
    assert client.db.one("SELECT COUNT(*) AS n FROM events WHERE junction_id IS NULL")["n"] == 3
    r = client.post("/api/devices", json={"device_id": 99, "junction_id": "J9"}).json()
    assert r["backfilled_events"] == 3


def test_compare_before_after_with_control(client):
    setup_junctions(client)
    ing = Ingest(client.db)
    split = T0 + 14 * DAY
    # J1: 60 conflicts/day before, 30 after. J2 (control): 40 every day.
    seq = {11: 0, 12: 0}
    for d in range(28):
        n1 = 60 if d < 14 else 30
        feed(ing, 11, [ev(T0 + d * DAY + i * 30) for i in range(n1)], start_seq=seq[11], days=[d])
        seq[11] += n1
        feed(ing, 12, [ev(T0 + d * DAY + i * 30) for i in range(40)], start_seq=seq[12], days=[d])
        seq[12] += 40
    r = client.get(f"/api/junctions/J1/compare?split={split}&days=14&control=J2").json()
    assert r["treated"]["rr"] == pytest.approx(0.5)
    assert r["treated"]["p"] < 1e-6
    assert r["control"]["rr"] == pytest.approx(1.0)
    assert r["difference_in_differences"]["rr"] == pytest.approx(0.5)


def test_token_required_when_set(client, monkeypatch):
    monkeypatch.setenv("SJ_API_TOKEN", "s3cret")
    assert client.get("/api/junctions").status_code == 401
    assert client.get("/api/junctions", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    assert client.get("/healthz").status_code == 200


def test_device_health(client):
    setup_junctions(client)
    ing = Ingest(client.db)
    ing.handle("sj/11/health", json.dumps({"device": 11, "status": "online", "queue": 4}).encode())
    devs = {d["device_id"]: d for d in client.get("/api/devices").json()["devices"]}
    assert devs[11]["online"] and devs[11]["last_health"]["queue"] == 4
    assert not devs[12]["online"]


def test_corrupt_payload_counted(client):
    setup_junctions(client)
    ing = Ingest(client.db)
    good = encode(ev(T0), 11, 0)
    bad = bytearray(encode(ev(T0 + 1), 11, 1))
    bad[3] ^= 0xFF
    ing.handle("sj/11/events", good + bytes(bad))
    assert client.db.one("SELECT bad_records FROM devices WHERE device_id = 11")["bad_records"] == 1
    assert client.db.one("SELECT COUNT(*) AS n FROM events")["n"] == 1
