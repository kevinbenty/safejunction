"""Database access. PostgreSQL in production, SQLite for development and tests.

SQL here is written once with '?' placeholders and portable types; for
PostgreSQL the placeholders are rewritten to '%s'.
Set SJ_DATABASE_URL to  postgresql://user:pass@host/db  or  sqlite:///path.db
"""
from __future__ import annotations

import os
import sqlite3
import threading

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS junctions (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        city TEXT,
        lat DOUBLE PRECISION,
        lon DOUBLE PRECISION,
        tz_offset_min INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS devices (
        device_id INTEGER PRIMARY KEY,
        junction_id TEXT REFERENCES junctions(id),
        note TEXT,
        last_seen BIGINT,
        last_health TEXT,
        last_seq INTEGER,
        lost_records INTEGER NOT NULL DEFAULT 0,
        bad_records INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS events (
        device_id INTEGER NOT NULL,
        junction_id TEXT,
        seq INTEGER NOT NULL,
        ts DOUBLE PRECISION NOT NULL,
        kind SMALLINT NOT NULL,
        severity SMALLINT NOT NULL,
        vru SMALLINT NOT NULL,
        cls_a SMALLINT NOT NULL,
        cls_b SMALLINT NOT NULL,
        value DOUBLE PRECISION NOT NULL,
        speed_a DOUBLE PRECISION,
        speed_b DOUBLE PRECISION,
        x DOUBLE PRECISION,
        y DOUBLE PRECISION,
        angle DOUBLE PRECISION,
        UNIQUE (device_id, ts, seq)
    )""",
    "CREATE INDEX IF NOT EXISTS events_junction_ts ON events (junction_id, ts)",
    """CREATE TABLE IF NOT EXISTS counts (
        device_id INTEGER NOT NULL,
        junction_id TEXT,
        start_ts BIGINT NOT NULL,
        end_ts BIGINT NOT NULL,
        cls TEXT NOT NULL,
        n INTEGER NOT NULL,
        UNIQUE (device_id, start_ts, cls)
    )""",
    "CREATE INDEX IF NOT EXISTS counts_junction_ts ON counts (junction_id, start_ts)",
    """CREATE TABLE IF NOT EXISTS interventions (
        id BIGINT PRIMARY KEY,
        junction_id TEXT NOT NULL REFERENCES junctions(id),
        ts BIGINT NOT NULL,
        description TEXT NOT NULL
    )""",
]


class Database:
    def __init__(self, url: str | None = None):
        self.url = url or os.environ.get("SJ_DATABASE_URL", "sqlite:///safejunction.db")
        self.lock = threading.Lock()
        if self.url.startswith("sqlite:///"):
            self.kind = "sqlite"
            self.conn = sqlite3.connect(self.url[len("sqlite:///"):], check_same_thread=False)
            self.conn.execute("PRAGMA journal_mode=WAL")
        elif self.url.startswith(("postgresql://", "postgres://")):
            import psycopg
            self.kind = "postgres"
            self.conn = psycopg.connect(self.url, autocommit=False)
        else:
            raise ValueError("SJ_DATABASE_URL must start with sqlite:/// or postgresql://")
        self.init_schema()

    def _sql(self, q: str) -> str:
        return q.replace("?", "%s") if self.kind == "postgres" else q

    def init_schema(self):
        with self.lock:
            cur = self.conn.cursor()
            for stmt in SCHEMA:
                cur.execute(stmt)
            self.conn.commit()

    def execute(self, q: str, params=(), many=False):
        with self.lock:
            cur = self.conn.cursor()
            try:
                if many:
                    cur.executemany(self._sql(q), params)
                else:
                    cur.execute(self._sql(q), params)
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise
            return cur.rowcount

    def query(self, q: str, params=()) -> list[dict]:
        with self.lock:
            cur = self.conn.cursor()
            cur.execute(self._sql(q), params)
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            if self.kind == "postgres":
                self.conn.commit()          # end the read transaction
            return rows

    def one(self, q: str, params=()):
        rows = self.query(q, params)
        return rows[0] if rows else None
