"""Capa de persistencia SQLite para auditoría y estado."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional
from zoneinfo import ZoneInfo

from .utils import from_iso, to_iso, utc_now


SCHEMA = """
CREATE TABLE IF NOT EXISTS blocks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mac TEXT NOT NULL,
    device_name TEXT,
    started_at TEXT NOT NULL,
    planned_end_at TEXT NOT NULL,
    ended_at TEXT,
    end_reason TEXT,
    trigger TEXT NOT NULL,
    router_rule_name TEXT,
    router_state TEXT,
    details TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    block_id INTEGER,
    mac TEXT,
    device_name TEXT,
    trigger TEXT NOT NULL,
    actor_name TEXT,
    actor_ip TEXT,
    actor_mac TEXT,
    user_agent TEXT,
    source TEXT,
    message TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (block_id) REFERENCES blocks(id)
);

CREATE TABLE IF NOT EXISTS suppressions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    suppression_date TEXT NOT NULL,
    suppress_until TEXT NOT NULL,
    reason TEXT,
    actor_name TEXT,
    actor_ip TEXT,
    actor_mac TEXT,
    user_agent TEXT,
    source TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS state (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_blocks_active
    ON blocks (ended_at, planned_end_at);
CREATE INDEX IF NOT EXISTS idx_events_created
    ON events (created_at);
CREATE INDEX IF NOT EXISTS idx_events_type
    ON events (event_type, created_at);
CREATE INDEX IF NOT EXISTS idx_suppressions_until
    ON suppressions (suppress_until);
"""


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self.path, timeout=30.0, check_same_thread=False
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 30000")
        self._conn.execute("PRAGMA synchronous = NORMAL")

    def _connect(self) -> sqlite3.Connection:
        return self._conn

    @contextmanager
    def _connection(self):
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def init_schema(self) -> None:
        with self._connection() as connection:
            connection.executescript(SCHEMA)
            connection.execute("PRAGMA journal_mode = WAL")
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(blocks)").fetchall()
            }
            if "router_state" not in columns:
                connection.execute("ALTER TABLE blocks ADD COLUMN router_state TEXT")

    # ------------------------------------------------------------------
    # Bloques
    # ------------------------------------------------------------------
    def create_block(
        self,
        *,
        mac: str,
        device_name: str,
        started_at: datetime,
        planned_end_at: datetime,
        trigger: str,
        router_rule_name: str,
        router_state: str | None = None,
        details: str | None = None,
        created_at: datetime | None = None,
    ) -> int:
        created = created_at or started_at
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO blocks (
                    mac, device_name, started_at, planned_end_at,
                    trigger, router_rule_name, router_state, details, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mac,
                    device_name,
                    to_iso(started_at),
                    to_iso(planned_end_at),
                    trigger,
                    router_rule_name,
                    router_state,
                    details,
                    to_iso(created),
                ),
            )
            return int(cursor.lastrowid)

    def get_active_block(self) -> Optional[dict[str, Any]]:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT * FROM blocks
                WHERE ended_at IS NULL
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()
            return dict(row) if row else None

    def get_block(self, block_id: int) -> Optional[dict[str, Any]]:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM blocks WHERE id = ?", (block_id,)
            ).fetchone()
            return dict(row) if row else None

    def end_block(
        self,
        block_id: int,
        *,
        ended_at: datetime,
        reason: str,
        details: str | None = None,
    ) -> bool:
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE blocks
                SET ended_at = ?, end_reason = ?,
                    details = CASE
                        WHEN ? IS NULL THEN details
                        WHEN details IS NULL OR details = '' THEN ?
                        ELSE details || ' | ' || ?
                    END
                WHERE id = ? AND ended_at IS NULL
                """,
                (to_iso(ended_at), reason, details, details, details, block_id),
            )
            return cursor.rowcount > 0

    def recent_blocks(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM blocks ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(row) for row in rows]

    # ------------------------------------------------------------------
    # Eventos
    # ------------------------------------------------------------------
    def add_event(
        self,
        *,
        event_type: str,
        trigger: str,
        created_at: datetime | None = None,
        block_id: int | None = None,
        mac: str | None = None,
        device_name: str | None = None,
        actor_name: str | None = None,
        actor_ip: str | None = None,
        actor_mac: str | None = None,
        user_agent: str | None = None,
        source: str | None = None,
        message: str | None = None,
    ) -> int:
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO events (
                    event_type, block_id, mac, device_name, trigger,
                    actor_name, actor_ip, actor_mac, user_agent, source,
                    message, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_type,
                    block_id,
                    mac,
                    device_name,
                    trigger,
                    actor_name,
                    actor_ip,
                    actor_mac,
                    user_agent,
                    source,
                    message,
                    to_iso(created_at or utc_now()),
                ),
            )
            return int(cursor.lastrowid)

    def recent_events(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(row) for row in rows]

    def events_since(self, start: datetime) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM events WHERE created_at >= ? ORDER BY id ASC",
                (to_iso(start),),
            ).fetchall()
            return [dict(row) for row in rows]

    # ------------------------------------------------------------------
    # Supresión temporal (minutos o resto del día)
    # ------------------------------------------------------------------
    def create_suppression(
        self,
        *,
        suppression_date: str,
        suppress_until: datetime,
        reason: str | None,
        actor_name: str,
        actor_ip: str | None,
        actor_mac: str | None,
        user_agent: str | None,
        source: str,
        created_at: datetime | None = None,
    ) -> int:
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO suppressions (
                    suppression_date, suppress_until, reason,
                    actor_name, actor_ip, actor_mac, user_agent,
                    source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    suppression_date,
                    to_iso(suppress_until),
                    reason,
                    actor_name,
                    actor_ip,
                    actor_mac,
                    user_agent,
                    source,
                    to_iso(created_at or utc_now()),
                ),
            )
            return int(cursor.lastrowid)

    def get_active_suppression(self, now: datetime | None = None) -> Optional[dict[str, Any]]:
        moment = to_iso(now or utc_now())
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT * FROM suppressions
                WHERE suppress_until > ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (moment,),
            ).fetchone()
            return dict(row) if row else None

    # ------------------------------------------------------------------
    # Estado clave/valor
    # ------------------------------------------------------------------
    def set_state(self, key: str, value: str) -> None:
        now = to_iso(utc_now())
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO state (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, value, now),
            )

    def get_state(self, key: str, default: str | None = None) -> str | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT value FROM state WHERE key = ?", (key,)
            ).fetchone()
            return row["value"] if row else default

    def get_all_state(self) -> dict[str, Any]:
        with self._connection() as connection:
            rows = connection.execute("SELECT key, value, updated_at FROM state").fetchall()
            return {row["key"]: dict(row) for row in rows}

    # ------------------------------------------------------------------
    # Consultas para el dashboard
    # ------------------------------------------------------------------
    def daily_event_counts(
        self,
        *,
        days: int,
        tz: ZoneInfo,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        now_utc = now or utc_now()
        now_local = now_utc.astimezone(tz)
        start_local = (now_local - timedelta(days=days - 1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        start_utc = start_local.astimezone(timezone.utc)
        events = self.events_since(start_utc)

        labels: list[str] = []
        date_keys: list[str] = []
        for offset in range(days):
            day = start_local.date() + timedelta(days=offset)
            date_keys.append(day.isoformat())
            labels.append(day.strftime("%d/%m"))

        buckets: dict[str, dict[str, int]] = {
            key: {"block": 0, "unblock": 0, "manual_skip": 0} for key in date_keys
        }
        for event in events:
            event_local = from_iso(event["created_at"]).astimezone(tz)
            key = event_local.date().isoformat()
            if key not in buckets:
                continue
            event_type = event["event_type"]
            if event_type in buckets[key]:
                buckets[key][event_type] += 1

        return {
            "labels": labels,
            "blocks": [buckets[key]["block"] for key in date_keys],
            "unblocks": [buckets[key]["unblock"] for key in date_keys],
            "manual_skips": [buckets[key]["manual_skip"] for key in date_keys],
        }

    def end_reason_counts(
        self,
        *,
        days: int,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        now_utc = now or utc_now()
        start = now_utc - timedelta(days=days)
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT COALESCE(end_reason, 'sin_motivo') AS reason, COUNT(*) AS total
                FROM blocks
                WHERE ended_at IS NOT NULL AND ended_at >= ?
                GROUP BY COALESCE(end_reason, 'sin_motivo')
                ORDER BY total DESC
                """,
                (to_iso(start),),
            ).fetchall()
        return {
            "labels": [row["reason"] for row in rows],
            "values": [int(row["total"]) for row in rows],
        }

    def top_actors(
        self,
        *,
        days: int,
        now: datetime | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        now_utc = now or utc_now()
        start = now_utc - timedelta(days=days)
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT COALESCE(actor_name, 'Sin identificador') AS actor,
                       COUNT(*) AS total
                FROM events
                WHERE event_type IN ('unblock', 'manual_skip')
                  AND created_at >= ?
                GROUP BY COALESCE(actor_name, 'Sin identificador')
                ORDER BY total DESC
                LIMIT ?
                """,
                (to_iso(start), limit),
            ).fetchall()
        return {
            "labels": [row["actor"] for row in rows],
            "values": [int(row["total"]) for row in rows],
        }

    def counts_summary(self) -> dict[str, int]:
        with self._connection() as connection:
            blocks = connection.execute("SELECT COUNT(*) AS n FROM blocks").fetchone()["n"]
            active = connection.execute(
                "SELECT COUNT(*) AS n FROM blocks WHERE ended_at IS NULL"
            ).fetchone()["n"]
            events = connection.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"]
        return {"blocks": int(blocks), "active_blocks": int(active), "events": int(events)}
