"""SQLite persistence for anti-duplicate deal history and activity logs."""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "deals.db"


class DealDatabase:
    """Thread-safe SQLite store for seen deals and dashboard activity logs."""

    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS seen_deals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    deal_key TEXT UNIQUE NOT NULL,
                    deal_type TEXT NOT NULL,
                    source_channel TEXT NOT NULL,
                    original_url TEXT NOT NULL,
                    converted_url TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS activity_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    source_channel TEXT NOT NULL,
                    title_or_link TEXT NOT NULL,
                    original_link TEXT NOT NULL,
                    converted_link TEXT NOT NULL,
                    status TEXT NOT NULL,
                    details TEXT NOT NULL DEFAULT ''
                )
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_seen_created ON seen_deals(created_at)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_logs_id ON activity_logs(id DESC)")
            self._conn.commit()

    def is_duplicate(self, deal_key: str, dedupe_hours: int = 72) -> bool:
        """Return True if deal_key was already recorded within the dedupe window (0 = forever)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT created_at FROM seen_deals WHERE deal_key = ?",
                (deal_key,),
            ).fetchone()
            if row is None:
                return False
            if dedupe_hours <= 0:
                return True
            cutoff = int(time.time()) - (dedupe_hours * 3600)
            return int(row["created_at"]) >= cutoff

    def record_deal(
        self,
        deal_key: str,
        deal_type: str,
        source_channel: str,
        original_url: str,
        converted_url: str,
    ) -> None:
        now = int(time.time())
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO seen_deals (deal_key, deal_type, source_channel, original_url, converted_url, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(deal_key) DO UPDATE SET
                    source_channel = excluded.source_channel,
                    original_url = excluded.original_url,
                    converted_url = excluded.converted_url,
                    created_at = excluded.created_at
                """,
                (deal_key, deal_type, source_channel, original_url, converted_url, now),
            )
            self._conn.commit()

    def add_log(
        self,
        source_channel: str,
        title_or_link: str,
        original_link: str,
        converted_link: str,
        status: str,
        details: str = "",
    ) -> dict[str, Any]:
        now_ts = int(time.time())
        formatted_time = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now_ts))
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO activity_logs (
                    timestamp, created_at, source_channel, title_or_link,
                    original_link, converted_link, status, details
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    formatted_time,
                    now_ts,
                    source_channel,
                    title_or_link,
                    original_link,
                    converted_link,
                    status,
                    details,
                ),
            )
            self._conn.commit()
            row_id = cur.lastrowid
        return {
            "id": row_id,
            "timestamp": formatted_time,
            "created_at": now_ts,
            "source_channel": source_channel,
            "title_or_link": title_or_link,
            "original_link": original_link,
            "converted_link": converted_link,
            "status": status,
            "details": details,
        }

    def get_logs(self, limit: int = 100, status_filter: str | None = None) -> list[dict[str, Any]]:
        limit = max(1, min(500, limit))
        with self._lock:
            if status_filter and status_filter.lower() != "all":
                rows = self._conn.execute(
                    """
                    SELECT id, timestamp, created_at, source_channel, title_or_link,
                           original_link, converted_link, status, details
                    FROM activity_logs
                    WHERE LOWER(status) = LOWER(?)
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (status_filter, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT id, timestamp, created_at, source_channel, title_or_link,
                           original_link, converted_link, status, details
                    FROM activity_logs
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [dict(row) for row in rows]

    def get_stats(self) -> dict[str, int]:
        with self._lock:
            counts = {"posted": 0, "skipped": 0, "error": 0, "system": 0, "tracked_deals": 0}
            rows = self._conn.execute(
                "SELECT LOWER(status) AS st, COUNT(*) AS cnt FROM activity_logs GROUP BY LOWER(status)"
            ).fetchall()
            for row in rows:
                st = row["st"]
                if st in counts:
                    counts[st] = int(row["cnt"])
            deal_row = self._conn.execute("SELECT COUNT(*) AS cnt FROM seen_deals").fetchone()
            counts["tracked_deals"] = int(deal_row["cnt"]) if deal_row else 0
            return counts

    def clear_logs(self) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM activity_logs")
            self._conn.commit()
            return cur.rowcount

    def clear_seen_deals(self) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM seen_deals")
            self._conn.commit()
            return cur.rowcount

    def close(self) -> None:
        with self._lock:
            self._conn.close()
