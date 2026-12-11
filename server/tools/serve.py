"""Run the API + dashboard locally on a SQLite database (development only).

    python tools/serve.py --db demo.db --port 8000
"""
import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "edge"), str(ROOT / "server")]

ap = argparse.ArgumentParser()
ap.add_argument("--db", default=str(ROOT / "server" / "demo.db"))
ap.add_argument("--port", type=int, default=8000)
a = ap.parse_args()
os.environ["SJ_DATABASE_URL"] = "sqlite:///" + str(Path(a.db).resolve()).replace("\\", "/")

import uvicorn  # noqa: E402

uvicorn.run("sj_server.api:app", host="127.0.0.1", port=a.port)
