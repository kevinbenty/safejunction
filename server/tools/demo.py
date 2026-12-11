"""Build a demo database by running the real edge pipeline on synthetic traffic.

Three demo junctions, 28 days, a few simulated minutes per day. At junction
DEMO-A a fix is "installed" halfway (fewer drivers fail to yield), so the
dashboard's before/after view has something to find. DEMO-B and DEMO-C are
unchanged controls.

Every number this produces is synthetic. It demonstrates the software only.

Run:  python tools/demo.py --db demo.db [--minutes 5] [--days 28]
Then: SJ_DATABASE_URL=sqlite:///demo.db uvicorn sj_server.api:app
"""
from __future__ import annotations

import argparse
import copy
import os
import sys
import tempfile
from multiprocessing import Pool
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "edge"), str(ROOT / "server")]

BASE_TS = 1767580200      # Monday 2026-01-05 08:00 IST (02:30 UTC); each day simulates from 08:00
JUNCTIONS = [
    # id, name, device, p_no_yield before, after
    ("DEMO-A", "Demo junction A (fix installed day 15)", 101, 0.30, 0.08),
    ("DEMO-B", "Demo junction B (control)", 102, 0.22, 0.22),
    ("DEMO-C", "Demo junction C (control)", 103, 0.18, 0.18),
]


def simulate(args):
    jid, device, p_before, p_after, days, minutes, outdir = args
    from safejunction_edge import config as cfgmod
    from safejunction_edge.main import run
    path = Path(outdir) / f"{jid}.bin"
    base = copy.deepcopy(cfgmod.DEFAULTS)
    for d in range(days):
        cfg = copy.deepcopy(base)
        cfg["device_id"] = device
        cfg["source"] = {"type": "synthetic", "start_ts": BASE_TS + d * 86400,
                         "p_no_yield": p_before if d < days // 2 else p_after,
                         "rate_veh": 0.30 + 0.05 * ((d * 7) % 3)}
        cfg["uplink"] = {**base["uplink"], "type": "file", "path": str(path),
                         "outbox_db": str(Path(outdir) / f"{jid}.sqlite")}
        cfg["counts_period_s"] = 3600
        run(cfg, minutes * 60, seed=device * 1000 + d)
    return jid, str(path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="demo.db")
    ap.add_argument("--days", type=int, default=28)
    ap.add_argument("--minutes", type=float, default=5)
    a = ap.parse_args(argv)

    from sj_server.api import add_intervention, register_device, set_db, upsert_junction
    from sj_server.api import DeviceIn, InterventionIn, JunctionIn
    from sj_server.db import Database
    from sj_server.ingest import Ingest
    from safejunction_edge.uplink import read_file_uplink

    if os.path.exists(a.db):
        os.remove(a.db)
    db = Database(f"sqlite:///{a.db}")
    set_db(db)
    for jid, name, dev, _, _ in JUNCTIONS:
        upsert_junction(JunctionIn(id=jid, name=name, city="Demo city", tz_offset_min=330))
        register_device(DeviceIn(device_id=dev, junction_id=jid, note="synthetic demo"))
    add_intervention(InterventionIn(junction_id="DEMO-A", ts=BASE_TS + (a.days // 2) * 86400,
                                    description="Raised crossing + 20 km/h zone (demo)"))

    with tempfile.TemporaryDirectory() as tmp:
        jobs = [(jid, dev, pb, pa, a.days, a.minutes, tmp) for jid, _, dev, pb, pa in JUNCTIONS]
        with Pool(len(jobs)) as pool:
            results = pool.map(simulate, jobs)
        ing = Ingest(db)
        for jid, path in results:
            n = sum(ing.handle(t, p) for t, p in read_file_uplink(path))
            print(f"{jid}: {n} rows")
    print(f"wrote {a.db}. Split for the before/after view: unix {BASE_TS + (a.days // 2) * 86400}")


if __name__ == "__main__":
    main()
