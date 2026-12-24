from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

_LOCK = threading.RLock()


class JobDB:
    def __init__(self, db_path: str):
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def _init(self) -> None:
        with _LOCK, self._conn() as c:
            c.execute("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    parent_id TEXT,
                    type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    params TEXT NOT NULL,
                    artifacts TEXT NOT NULL DEFAULT '{}',
                    retries INTEGER NOT NULL DEFAULT 0,
                    error TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
            """)
            c.execute("""
                CREATE TABLE IF NOT EXISTS topic_history (
                    fingerprint TEXT PRIMARY KEY,
                    job_id TEXT,
                    title TEXT,
                    created_at REAL NOT NULL
                )
            """)
            c.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at)")

    @staticmethod
    def _row_to_dict(r: sqlite3.Row | None) -> dict | None:
        if r is None:
            return None
        d = dict(r)
        d["params"] = json.loads(d["params"] or "{}")
        d["artifacts"] = json.loads(d["artifacts"] or "{}")
        return d

    def create_job(self, job_id: str, params: dict, job_type: str = "topic", parent_id: str | None = None) -> dict:
        now = time.time()
        with _LOCK, self._conn() as c:
            c.execute(
                "INSERT INTO jobs (id, parent_id, type, status, stage, params, artifacts, retries, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (job_id, parent_id, job_type, "pending", "s1_trigger", json.dumps(params, ensure_ascii=False), "{}", 0, now, now),
            )
        return self.get_job(job_id)

    def get_job(self, job_id: str) -> dict | None:
        with _LOCK, self._conn() as c:
            r = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            return self._row_to_dict(r)

    def save_job(self, job: dict) -> None:
        with _LOCK, self._conn() as c:
            c.execute(
                "UPDATE jobs SET status=?, stage=?, params=?, artifacts=?, retries=?, error=?, updated_at=? WHERE id=?",
                (
                    job["status"], job["stage"],
                    json.dumps(job["params"], ensure_ascii=False),
                    json.dumps(job["artifacts"], ensure_ascii=False),
                    job["retries"], job.get("error"), time.time(), job["id"],
                ),
            )

    def claim_next_job(self) -> dict | None:
        with _LOCK, self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            r = c.execute("SELECT id FROM jobs WHERE status='pending' ORDER BY created_at ASC LIMIT 1").fetchone()
            if not r:
                c.execute("COMMIT")
                return None
            jid = r["id"]
            now = time.time()
            c.execute("UPDATE jobs SET status='running', updated_at=? WHERE id=? AND status='pending'", (now, jid))
            c.execute("COMMIT")
        return self.get_job(jid)

    def list_jobs(self, limit: int = 20, status: str | None = None) -> list[dict]:
        with _LOCK, self._conn() as c:
            if status:
                rows = c.execute("SELECT * FROM jobs WHERE status=? ORDER BY created_at DESC LIMIT ?", (status, limit)).fetchall()
            else:
                rows = c.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def is_topic_used(self, fingerprint: str) -> bool:
        with _LOCK, self._conn() as c:
            r = c.execute("SELECT 1 FROM topic_history WHERE fingerprint=?", (fingerprint,)).fetchone()
            return r is not None

    def mark_topic_used(self, fingerprint: str, job_id: str, title: str) -> None:
        with _LOCK, self._conn() as c:
            c.execute(
                "INSERT OR REPLACE INTO topic_history (fingerprint, job_id, title, created_at) VALUES (?,?,?,?)",
                (fingerprint, job_id, title, time.time()),
            )
