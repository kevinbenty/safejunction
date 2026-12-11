# SafeJunction system

Software for the SafeJunction edge-AI near-miss detector (WFEO Hackathon 2027,
Challenge 3). A camera box at a junction finds traffic conflicts (near-misses)
on the device and sends each one as a 24-byte anonymous record. A city server
collects the records, ranks junctions by risk and tests whether a fix worked.
No video leaves the box.

**[▶ Live demo](https://kevinbenty.github.io/safejunction/)**: the prototype and a city dashboard demo in your browser (synthetic data).

**Hackathon entry:** [written submission (PDF)](hackathon/SafeJunction_written_submission.pdf) ·
[browser prototype](hackathon/prototype/) (open `index.html` in a browser; `node ab_test.js` reruns the A/B test).
Team SafeJunction, Chalmers University of Technology: Kevin Benty (lead), Harrison Seby, Gokul Sureshkumar.

```
camera ─► detector ─► tracker ─► TTC / PET ─► 24-byte record ─► outbox ─► MQTT/TLS ─► ingest ─► PostgreSQL ─► API + dashboard
          (Hailo-8L)  (Kalman,    (oriented                     (SQLite,   (4G)
                       ByteTrack)  footprints)                   offline-safe)
```

## Status

| Part | State |
|---|---|
| Conflict maths (TTC, PET, footprints, encounters) | Done, unit-tested |
| Tracker (ground-plane Kalman, two-stage association) | Done, unit-tested |
| 24-byte record, CRC, store-and-forward uplink | Done, tested end to end |
| Ingest, statistics, API, dashboard | Done, tested on SQLite |
| Calibration tool | Written, needs a real camera to try |
| Hailo-8L detector | Written against HailoRT 4.x, **not run on hardware yet** |
| PostgreSQL, Mosquitto, Docker deployment | Tested on Docker Desktop: TLS MQTT, per-box ACL, ingest to PostgreSQL, API and dashboard |
| Detection accuracy on Indian traffic, threshold validation | **Field work**: see [docs/VALIDATION.md](docs/VALIDATION.md) |

## Try it without hardware

```bash
python -m venv .venv && . .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e "edge[dev,video]" -r server/requirements.txt httpx

# tests
cd edge && pytest && cd ../server && PYTHONPATH=../edge:. pytest && cd ..

# demo: 3 synthetic junctions x 28 days through the real pipeline, then the dashboard
cd server
python tools/demo.py --db demo.db
SJ_DATABASE_URL=sqlite:///demo.db PYTHONPATH=../edge:. uvicorn sj_server.api:app --port 8000
# open http://localhost:8000

# rebuild the static GitHub Pages copy (needs Node + Playwright, server running on port 8010)
node tools/build_pages.js http://localhost:8010 ../site
```

The demo data is synthetic. It shows the software working, not the safety of
any real junction.

## Layout

```
edge/                      runs on the box
  safejunction_edge/
    main.py                pipeline loop, systemd watchdog, heartbeat, exposure counts
    detectors.py           Hailo-8L (production) and Ultralytics (dev) detectors
    sources.py             camera, RTSP, video file
    geometry.py            homography, image -> ground metres
    tracker.py             Kalman + ByteTrack-style association in metres
    conflicts.py           TTC and PET with oriented footprints, one event per encounter
    events.py              the 24-byte record
    uplink.py              SQLite outbox, MQTT QoS 1, file/stdout sinks
    synthetic.py           synthetic junction for tests and demos
  tools/calibrate.py       on-site homography and analysis-zone tool
  deploy/                  install.sh, systemd unit, example config and points
server/                    runs in the city's cloud or data centre
  sj_server/
    ingest.py              MQTT -> database, de-duplication, loss counting
    api.py                 REST API + dashboard
    stats.py               Poisson rates, before/after, ratio of rate ratios
    db.py                  PostgreSQL / SQLite
    static/index.html      dashboard
  tools/demo.py            builds a demo database
  docker-compose.yml       broker, ingest, database, API
docs/                      architecture, deployment, validation plan
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for design choices and
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for installing a pilot.
