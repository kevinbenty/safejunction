import copy
import json

from safejunction_edge import config as cfgmod
from safejunction_edge.events import decode_batch
from safejunction_edge.main import run
from safejunction_edge.uplink import Outbox, read_file_uplink


def test_synthetic_end_to_end(tmp_path):
    cfg = copy.deepcopy(cfgmod.DEFAULTS)
    cfg["device_id"] = 9
    cfg["source"] = {"type": "synthetic", "start_ts": 1767225600}
    cfg["uplink"].update(type="file", path=str(tmp_path / "up.bin"), outbox_db=str(tmp_path / "ob.sqlite"))
    cfg["counts_period_s"] = 60
    cfg["heartbeat_s"] = 30
    pipe = run(cfg, max_seconds=240, seed=3)
    msgs = list(read_file_uplink(str(tmp_path / "up.bin")))
    topics = {t for t, _ in msgs}
    assert {"sj/9/events", "sj/9/counts", "sj/9/health"} <= topics
    recs = [r for t, p in msgs if t.endswith("/events") for r in decode_batch(p)]
    assert len(recs) == pipe.stats["events"] > 0
    assert [r.seq for r in recs] == list(range(len(recs)))
    assert all(1767225600 <= r.event.ts <= 1767225600 + 250 for r in recs)
    counts = [json.loads(p) for t, p in msgs if t.endswith("/counts")]
    assert sum(sum(c["users"].values()) for c in counts) == sum(pipe.tracker.users_seen.values())
    # nothing left behind in the outbox
    assert len(Outbox(str(tmp_path / "ob.sqlite"))) == 0


def test_config_requires_homography_for_cameras(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("device_id: 3\nsource: {type: camera, uri: 0}\n")
    try:
        cfgmod.load(p)
    except ValueError as e:
        assert "calibrate" in str(e)
    else:
        raise AssertionError("expected ValueError")


def test_bad_conflict_setting_is_reported():
    try:
        cfgmod.conflict_config({"conflicts": {"ttc_maxx": 2}})
    except ValueError as e:
        assert "ttc_maxx" in str(e)
    else:
        raise AssertionError("expected ValueError")
