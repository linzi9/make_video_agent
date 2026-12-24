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
            c.execute("""
                CREATE TABLE IF NOT EXISTS douyin_publish (
                    video_sha256 TEXT NOT NULL,
                    account TEXT NOT NULL,
                    job_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_started_at REAL,
                    submitted_at REAL,
                    last_error TEXT,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (video_sha256, account)
                )
            """)
            c.execute("CREATE INDEX IF NOT EXISTS idx_douyin_publish_account ON douyin_publish(account, status, updated_at)")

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

    def list_used_topic_titles(self, limit: int = 10000) -> list[str]:
        """返回最近已选题历史标题（用于跨轮次同题不同表述的近似去重）。"""
        with _LOCK, self._conn() as c:
            rows = c.execute(
                "SELECT DISTINCT title FROM topic_history WHERE title IS NOT NULL AND title != '' "
                "ORDER BY created_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [str(r[0]) for r in rows if r and r[0]]

    # ---------------- 抖音发布台账（跨任务防重、崩溃后防盲重发） ----------------

    def get_douyin_publish(self, video_sha256: str, account: str) -> dict | None:
        with _LOCK, self._conn() as c:
            r = c.execute(
                "SELECT * FROM douyin_publish WHERE video_sha256=? AND account=?",
                (video_sha256, account),
            ).fetchone()
            return dict(r) if r else None

    def begin_douyin_publish(self, video_sha256: str, account: str, job_id: str, title: str,
                             force: bool = False, stale_sec: float = 3600) -> tuple[str, dict | None]:
        """原子认领一次上传：submitted 去重；uncertain（结果未知）默认拦截；新鲜 running 拒绝并发。"""
        now = time.time()
        with _LOCK, self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            r = c.execute(
                "SELECT * FROM douyin_publish WHERE video_sha256=? AND account=?",
                (video_sha256, account),
            ).fetchone()
            row = dict(r) if r else None
            if row and not force:
                if row["status"] == "submitted":
                    c.execute("COMMIT")
                    return "already_submitted", row
                if row["status"] == "uncertain":
                    c.execute("COMMIT")
                    return "uncertain", row
                if row["status"] == "running" and now - float(row.get("updated_at") or now) < stale_sec:
                    c.execute("COMMIT")
                    return "in_progress", row
            attempts = int(row["attempts"]) if row else 0
            c.execute(
                "INSERT INTO douyin_publish (video_sha256, account, job_id, status, title, attempts, last_started_at, submitted_at, last_error, updated_at) "
                "VALUES (?,?,?,'running',?,?,?,NULL,NULL,?) "
                "ON CONFLICT(video_sha256, account) DO UPDATE SET job_id=excluded.job_id, status='running', "
                "title=excluded.title, attempts=excluded.attempts, last_started_at=excluded.last_started_at, updated_at=excluded.updated_at",
                (video_sha256, account, job_id, title, attempts + 1, now, now),
            )
            c.execute("COMMIT")
        return "started", self.get_douyin_publish(video_sha256, account)

    def complete_douyin_publish(self, video_sha256: str, account: str, job_id: str, status: str,
                                error: str = "", submitted: bool = False, title: str = "") -> None:
        now = time.time()
        submitted_at = now if submitted else None
        with _LOCK, self._conn() as c:
            c.execute(
                "INSERT INTO douyin_publish (video_sha256, account, job_id, status, title, attempts, last_started_at, submitted_at, last_error, updated_at) "
                "VALUES (?,?,?,?,?,0,?, ?, ?, ?) "
                "ON CONFLICT(video_sha256, account) DO UPDATE SET job_id=excluded.job_id, status=excluded.status, "
                "title=CASE WHEN excluded.title != '' THEN excluded.title ELSE douyin_publish.title END, "
                "submitted_at=COALESCE(excluded.submitted_at, douyin_publish.submitted_at), "
                "last_error=excluded.last_error, updated_at=excluded.updated_at",
                (video_sha256, account, job_id, status, title, now, submitted_at, error[-2000:] if error else None, now),
            )

    def last_douyin_publish_time(self, account: str) -> float:
        with _LOCK, self._conn() as c:
            r = c.execute(
                "SELECT MAX(COALESCE(submitted_at, last_started_at)) AS ts FROM douyin_publish "
                "WHERE account=? AND status IN ('submitted', 'running')",
                (account,),
            ).fetchone()
            return float(r["ts"] or 0.0) if r else 0.0
