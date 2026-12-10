"""Capa de persistencia SQLite para auditoría y estado."""

from __future__ import annotations

import json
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
    device_key TEXT,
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

CREATE TABLE IF NOT EXISTS devices (
    device_key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    mac TEXT NOT NULL UNIQUE,
    source TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS device_macs (
    device_key TEXT PRIMARY KEY,
    mac TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    source TEXT,
    actor_name TEXT,
    actor_ip TEXT,
    actor_mac TEXT,
    user_agent TEXT
);

CREATE TABLE IF NOT EXISTS mac_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_key TEXT NOT NULL,
    old_mac TEXT,
    new_mac TEXT NOT NULL,
    detected_name TEXT,
    detected_ip TEXT,
    source TEXT,
    actor_name TEXT,
    actor_ip TEXT,
    actor_mac TEXT,
    user_agent TEXT,
    reason TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS parental_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_key TEXT NOT NULL,
    group_key TEXT,
    name TEXT NOT NULL,
    days TEXT NOT NULL,
    start_minute INTEGER NOT NULL,
    end_minute INTEGER NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS parental_skips (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id INTEGER NOT NULL,
    skip_date TEXT NOT NULL,
    reason TEXT,
    actor_name TEXT,
    actor_ip TEXT,
    actor_mac TEXT,
    user_agent TEXT,
    source TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(rule_id, skip_date),
    FOREIGN KEY (rule_id) REFERENCES parental_rules(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS parental_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id INTEGER NOT NULL,
    device_key TEXT NOT NULL,
    mac TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    end_reason TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS parental_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id INTEGER,
    device_key TEXT,
    event_type TEXT NOT NULL,
    actor_name TEXT,
    actor_ip TEXT,
    actor_mac TEXT,
    user_agent TEXT,
    source TEXT,
    message TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_blocks_active
    ON blocks (ended_at, planned_end_at);
CREATE INDEX IF NOT EXISTS idx_events_created
    ON events (created_at);
CREATE INDEX IF NOT EXISTS idx_events_type
    ON events (event_type, created_at);
CREATE INDEX IF NOT EXISTS idx_suppressions_until
    ON suppressions (suppress_until);
CREATE INDEX IF NOT EXISTS idx_mac_changes_device
    ON mac_changes (device_key, created_at);
CREATE INDEX IF NOT EXISTS idx_parental_rules_device
    ON parental_rules (device_key, enabled);
CREATE INDEX IF NOT EXISTS idx_parental_skips_date
    ON parental_skips (skip_date);
CREATE INDEX IF NOT EXISTS idx_parental_sessions_time
    ON parental_sessions (started_at, ended_at);
CREATE INDEX IF NOT EXISTS idx_parental_events_created
    ON parental_events (created_at);
"""


class Database:
    def __init__(self, path: str | Path):
        self._memory = str(path) == ":memory:"
        self.path = Path(path)
        if not self._memory:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._conn = sqlite3.connect(
            ":memory:" if self._memory else self.path,
            timeout=30.0,
            check_same_thread=False,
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
            if self._tx_depth:
                yield self._conn
                return
            self._tx_depth = 1
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            finally:
                self._tx_depth = 0

    @contextmanager
    def transaction(self):
        """Agrupa varias operaciones para confirmarlas o revertirlas juntas."""
        with self._connection() as connection:
            yield connection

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

            # Supresión por dispositivo. Las filas antiguas quedan con
            # device_key NULL y se interpretan como una pausa global.
            suppression_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(suppressions)"
                ).fetchall()
            }
            if "device_key" not in suppression_columns:
                connection.execute(
                    "ALTER TABLE suppressions ADD COLUMN device_key TEXT"
                )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_suppressions_device_until
                ON suppressions (device_key, suppress_until)
                """
            )

            # Las sesiones parentales son historial: no deben desaparecer al
            # borrar una regla. Versiones anteriores tenían ON DELETE CASCADE.
            session_fks = connection.execute(
                "PRAGMA foreign_key_list(parental_sessions)"
            ).fetchall()
            if any(row["table"] == "parental_rules" for row in session_fks):
                connection.execute(
                    "ALTER TABLE parental_sessions RENAME TO parental_sessions_old"
                )
                connection.execute(
                    """
                    CREATE TABLE parental_sessions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        rule_id INTEGER NOT NULL,
                        device_key TEXT NOT NULL,
                        mac TEXT NOT NULL,
                        started_at TEXT NOT NULL,
                        ended_at TEXT,
                        end_reason TEXT,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO parental_sessions (
                        id, rule_id, device_key, mac, started_at,
                        ended_at, end_reason, created_at
                    )
                    SELECT id, rule_id, device_key, mac, started_at,
                           ended_at, end_reason, created_at
                    FROM parental_sessions_old
                    """
                )
                connection.execute("DROP TABLE parental_sessions_old")
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_parental_sessions_time
                    ON parental_sessions (started_at, ended_at)
                    """
                )

            # Agrupa las filas que se crearon juntas para varios dispositivos.
            # Las reglas antiguas comparten nombre, horario y created_at, así que
            # se pueden reconstruir sin perder la separación de reglas distintas.
            parental_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(parental_rules)"
                ).fetchall()
            }
            if "group_key" not in parental_columns:
                connection.execute(
                    "ALTER TABLE parental_rules ADD COLUMN group_key TEXT"
                )
            pending_groups = connection.execute(
                """
                SELECT id, name, days, start_minute, end_minute, created_at
                FROM parental_rules
                WHERE group_key IS NULL OR group_key = ''
                ORDER BY id ASC
                """
            ).fetchall()
            legacy_groups: dict[tuple[Any, ...], str] = {}
            for row in pending_groups:
                signature = (
                    row["name"],
                    row["days"],
                    row["start_minute"],
                    row["end_minute"],
                    row["created_at"],
                )
                group_key = legacy_groups.setdefault(
                    signature, f"legacy-{int(row['id'])}"
                )
                connection.execute(
                    "UPDATE parental_rules SET group_key = ? WHERE id = ?",
                    (group_key, int(row["id"])),
                )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_parental_rules_group
                ON parental_rules (group_key)
                """
            )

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

    def get_active_blocks(self) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM blocks
                WHERE ended_at IS NULL
                ORDER BY id ASC
                """
            ).fetchall()
            return [dict(row) for row in rows]

    def get_block(self, block_id: int) -> Optional[dict[str, Any]]:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM blocks WHERE id = ?", (block_id,)
            ).fetchone()
            return dict(row) if row else None

    def update_block_planned_end(
        self,
        block_id: int,
        *,
        planned_end_at: datetime,
        details: str | None = None,
    ) -> bool:
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE blocks
                SET planned_end_at = ?,
                    details = CASE
                        WHEN ? IS NULL THEN details
                        WHEN details IS NULL OR details = '' THEN ?
                        ELSE details || ' | ' || ?
                    END
                WHERE id = ? AND ended_at IS NULL
                """,
                (
                    to_iso(planned_end_at),
                    details,
                    details,
                    details,
                    block_id,
                ),
            )
            return cursor.rowcount > 0

    def update_block_mac(
        self,
        block_id: int,
        *,
        mac: str,
        details: str | None = None,
    ) -> bool:
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE blocks
                SET mac = ?,
                    details = CASE
                        WHEN ? IS NULL THEN details
                        WHEN details IS NULL OR details = '' THEN ?
                        ELSE details || ' | ' || ?
                    END
                WHERE id = ? AND ended_at IS NULL
                """,
                (mac, details, details, details, block_id),
            )
            return cursor.rowcount > 0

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
    # Dispositivos registrados
    # ------------------------------------------------------------------
    def list_devices(self) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM devices ORDER BY rowid ASC"
            ).fetchall()
            return [dict(row) for row in rows]

    def get_device(self, device_key: str) -> Optional[dict[str, Any]]:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM devices WHERE device_key = ?", (device_key,)
            ).fetchone()
            return dict(row) if row else None

    def get_device_by_mac(self, mac: str) -> Optional[dict[str, Any]]:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM devices WHERE mac = ?", (mac,)
            ).fetchone()
            return dict(row) if row else None

    def create_device(
        self,
        *,
        device_key: str,
        name: str,
        mac: str,
        source: str | None = None,
        created_at: datetime | None = None,
        updated_at: datetime | None = None,
    ) -> None:
        moment = to_iso(created_at or utc_now())
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO devices (
                    device_key, name, mac, source, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    device_key,
                    name,
                    mac,
                    source,
                    moment,
                    to_iso(updated_at or created_at or utc_now()),
                ),
            )

    def seed_device(
        self,
        *,
        device_key: str,
        name: str,
        mac: str,
        source: str | None = None,
        created_at: datetime | None = None,
    ) -> bool:
        """Inserta el dispositivo solo si no existe (migración inicial)."""
        moment = to_iso(created_at or utc_now())
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO devices (
                    device_key, name, mac, source, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_key) DO NOTHING
                """,
                (device_key, name, mac, source, moment, moment),
            )
            return cursor.rowcount > 0

    def update_device_name(
        self,
        device_key: str,
        *,
        name: str,
        updated_at: datetime | None = None,
    ) -> bool:
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE devices
                SET name = ?, updated_at = ?
                WHERE device_key = ?
                """,
                (name, to_iso(updated_at or utc_now()), device_key),
            )
            return cursor.rowcount > 0

    def update_device(
        self,
        device_key: str,
        *,
        name: str,
        mac: str,
        updated_at: datetime | None = None,
    ) -> bool:
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE devices
                SET name = ?, mac = ?, updated_at = ?
                WHERE device_key = ?
                """,
                (name, mac, to_iso(updated_at or utc_now()), device_key),
            )
            return cursor.rowcount > 0

    def delete_device(self, device_key: str) -> bool:
        with self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM devices WHERE device_key = ?", (device_key,)
            )
            return cursor.rowcount > 0

    # ------------------------------------------------------------------
    # Configuración interactiva (overlay sobre config.yaml)
    # ------------------------------------------------------------------
    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
            return row["value"] if row else default

    def get_settings(self) -> dict[str, str]:
        with self._connection() as connection:
            rows = connection.execute("SELECT key, value FROM settings").fetchall()
            return {row["key"]: row["value"] for row in rows}

    def set_settings(self, values: dict[str, str]) -> None:
        moment = to_iso(utc_now())
        with self._connection() as connection:
            for key, value in values.items():
                connection.execute(
                    """
                    INSERT INTO settings (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = excluded.updated_at
                    """,
                    (key, value, moment),
                )

    def clear_settings(self) -> None:
        with self._connection() as connection:
            connection.execute("DELETE FROM settings")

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
        device_key: str | None = None,
        created_at: datetime | None = None,
    ) -> int:
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO suppressions (
                    device_key, suppression_date, suppress_until, reason,
                    actor_name, actor_ip, actor_mac, user_agent,
                    source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    device_key,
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

    def get_active_suppression(
        self,
        now: datetime | None = None,
        device_key: str | None = None,
    ) -> Optional[dict[str, Any]]:
        moment = to_iso(now or utc_now())
        with self._connection() as connection:
            if device_key is None:
                row = connection.execute(
                    """
                    SELECT * FROM suppressions
                    WHERE suppress_until > ?
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (moment,),
                ).fetchone()
            else:
                row = connection.execute(
                    """
                    SELECT * FROM suppressions
                    WHERE suppress_until > ?
                      AND (device_key IS NULL OR device_key = ?)
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (moment, device_key),
                ).fetchone()
            return dict(row) if row else None

    def delete_device_suppressions(self, device_key: str) -> int:
        with self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM suppressions WHERE device_key = ?", (device_key,)
            )
            return cursor.rowcount

    def get_active_suppressions(
        self, now: datetime | None = None
    ) -> list[dict[str, Any]]:
        """Devuelve la supresión vigente más reciente de cada dispositivo.

        Las filas antiguas con device_key NULL se exponen como una sola
        supresión global.
        """
        moment = to_iso(now or utc_now())
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM suppressions
                WHERE suppress_until > ?
                ORDER BY id DESC
                """,
                (moment,),
            ).fetchall()
        latest: dict[str | None, dict[str, Any]] = {}
        for row in rows:
            item = dict(row)
            key = item.get("device_key")
            if key not in latest:
                latest[key] = item
        return list(latest.values())

    # ------------------------------------------------------------------
    # MAC vigente por dispositivo e historial de cambios
    # ------------------------------------------------------------------
    def get_device_mac(self, device_key: str) -> Optional[dict[str, Any]]:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM device_macs WHERE device_key = ?", (device_key,)
            ).fetchone()
            return dict(row) if row else None

    def get_device_macs(self) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM device_macs ORDER BY device_key ASC"
            ).fetchall()
            return [dict(row) for row in rows]

    def delete_device_mac(self, device_key: str) -> bool:
        with self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM device_macs WHERE device_key = ?", (device_key,)
            )
            return cursor.rowcount > 0

    def record_mac_change(
        self,
        *,
        device_key: str,
        old_mac: str | None,
        new_mac: str,
        detected_name: str | None,
        detected_ip: str | None,
        source: str | None,
        actor_name: str | None,
        actor_ip: str | None,
        actor_mac: str | None,
        user_agent: str | None,
        reason: str | None,
        created_at: datetime | None = None,
    ) -> int:
        moment = to_iso(created_at or utc_now())
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO device_macs (
                    device_key, mac, updated_at, source,
                    actor_name, actor_ip, actor_mac, user_agent
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_key) DO UPDATE SET
                    mac = excluded.mac,
                    updated_at = excluded.updated_at,
                    source = excluded.source,
                    actor_name = excluded.actor_name,
                    actor_ip = excluded.actor_ip,
                    actor_mac = excluded.actor_mac,
                    user_agent = excluded.user_agent
                """,
                (
                    device_key,
                    new_mac,
                    moment,
                    source,
                    actor_name,
                    actor_ip,
                    actor_mac,
                    user_agent,
                ),
            )
            cursor = connection.execute(
                """
                INSERT INTO mac_changes (
                    device_key, old_mac, new_mac, detected_name, detected_ip,
                    source, actor_name, actor_ip, actor_mac, user_agent,
                    reason, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    device_key,
                    old_mac,
                    new_mac,
                    detected_name,
                    detected_ip,
                    source,
                    actor_name,
                    actor_ip,
                    actor_mac,
                    user_agent,
                    reason,
                    moment,
                ),
            )
            return int(cursor.lastrowid)

    def recent_mac_changes(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM mac_changes ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(row) for row in rows]

    def all_mac_changes(self) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM mac_changes ORDER BY created_at ASC, id ASC"
            ).fetchall()
            return [dict(row) for row in rows]

    # ------------------------------------------------------------------
    # Control parental de la aplicación
    # ------------------------------------------------------------------
    def create_parental_rule(
        self,
        *,
        device_key: str,
        name: str,
        days: list[int],
        start_minute: int,
        end_minute: int,
        enabled: bool = True,
        group_key: str | None = None,
        created_at: datetime | None = None,
    ) -> int:
        moment = to_iso(created_at or utc_now())
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO parental_rules (
                    device_key, group_key, name, days, start_minute, end_minute,
                    enabled, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    device_key,
                    group_key,
                    name,
                    json.dumps(days),
                    int(start_minute),
                    int(end_minute),
                    1 if enabled else 0,
                    moment,
                    moment,
                ),
            )
            rule_id = int(cursor.lastrowid)
            if not group_key:
                connection.execute(
                    "UPDATE parental_rules SET group_key = ? WHERE id = ?",
                    (f"legacy-{rule_id}", rule_id),
                )
            return rule_id

    def update_parental_rule(
        self,
        rule_id: int,
        *,
        device_key: str,
        name: str,
        days: list[int],
        start_minute: int,
        end_minute: int,
        enabled: bool,
        updated_at: datetime | None = None,
    ) -> bool:
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE parental_rules
                SET device_key = ?, name = ?, days = ?,
                    start_minute = ?, end_minute = ?, enabled = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    device_key,
                    name,
                    json.dumps(days),
                    int(start_minute),
                    int(end_minute),
                    1 if enabled else 0,
                    to_iso(updated_at or utc_now()),
                    rule_id,
                ),
            )
            return cursor.rowcount > 0

    def set_parental_rule_enabled(
        self,
        rule_id: int,
        enabled: bool,
        *,
        updated_at: datetime | None = None,
    ) -> bool:
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE parental_rules
                SET enabled = ?, updated_at = ?
                WHERE id = ?
                """,
                (1 if enabled else 0, to_iso(updated_at or utc_now()), rule_id),
            )
            return cursor.rowcount > 0

    def delete_parental_rule(self, rule_id: int) -> bool:
        with self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM parental_rules WHERE id = ?", (rule_id,)
            )
            return cursor.rowcount > 0

    def get_parental_rule(self, rule_id: int) -> Optional[dict[str, Any]]:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM parental_rules WHERE id = ?", (rule_id,)
            ).fetchone()
            return dict(row) if row else None

    def list_parental_rules(self) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM parental_rules ORDER BY id ASC"
            ).fetchall()
            return [dict(row) for row in rows]

    def list_parental_rules_by_group(self, group_key: str) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM parental_rules WHERE group_key = ? ORDER BY id ASC",
                (group_key,),
            ).fetchall()
            return [dict(row) for row in rows]

    def set_parental_skip(
        self,
        rule_id: int,
        skip_date: str,
        *,
        reason: str | None,
        actor_name: str | None,
        actor_ip: str | None,
        actor_mac: str | None,
        user_agent: str | None,
        source: str | None,
        created_at: datetime | None = None,
    ) -> int:
        moment = to_iso(created_at or utc_now())
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO parental_skips (
                    rule_id, skip_date, reason, actor_name, actor_ip,
                    actor_mac, user_agent, source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(rule_id, skip_date) DO UPDATE SET
                    reason = excluded.reason,
                    actor_name = excluded.actor_name,
                    actor_ip = excluded.actor_ip,
                    actor_mac = excluded.actor_mac,
                    user_agent = excluded.user_agent,
                    source = excluded.source,
                    created_at = excluded.created_at
                """,
                (
                    rule_id,
                    skip_date,
                    reason,
                    actor_name,
                    actor_ip,
                    actor_mac,
                    user_agent,
                    source,
                    moment,
                ),
            )
            row = connection.execute(
                "SELECT id FROM parental_skips WHERE rule_id = ? AND skip_date = ?",
                (rule_id, skip_date),
            ).fetchone()
            return int(row["id"]) if row else 0

    def remove_parental_skip(self, rule_id: int, skip_date: str) -> bool:
        with self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM parental_skips WHERE rule_id = ? AND skip_date = ?",
                (rule_id, skip_date),
            )
            return cursor.rowcount > 0

    def get_parental_skips(self, skip_date: str) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM parental_skips WHERE skip_date = ? ORDER BY id ASC",
                (skip_date,),
            ).fetchall()
            return [dict(row) for row in rows]

    def is_parental_rule_skipped(self, rule_id: int, skip_date: str) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT 1 FROM parental_skips WHERE rule_id = ? AND skip_date = ?",
                (rule_id, skip_date),
            ).fetchone()
            return row is not None

    def open_parental_session(
        self,
        *,
        rule_id: int,
        device_key: str,
        mac: str,
        started_at: datetime | None = None,
        created_at: datetime | None = None,
    ) -> int:
        moment = to_iso(started_at or utc_now())
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO parental_sessions (
                    rule_id, device_key, mac, started_at, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (rule_id, device_key, mac, moment, to_iso(created_at or utc_now())),
            )
            return int(cursor.lastrowid)

    def close_parental_session(
        self,
        session_id: int,
        *,
        ended_at: datetime | None = None,
        end_reason: str = "window_end",
    ) -> bool:
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE parental_sessions
                SET ended_at = ?, end_reason = ?
                WHERE id = ? AND ended_at IS NULL
                """,
                (to_iso(ended_at or utc_now()), end_reason, session_id),
            )
            return cursor.rowcount > 0

    def close_open_parental_sessions(
        self,
        *,
        rule_id: int | None = None,
        ended_at: datetime | None = None,
        end_reason: str = "window_end",
    ) -> int:
        moment = to_iso(ended_at or utc_now())
        with self._connection() as connection:
            if rule_id is None:
                cursor = connection.execute(
                    """
                    UPDATE parental_sessions
                    SET ended_at = ?, end_reason = ?
                    WHERE ended_at IS NULL
                    """,
                    (moment, end_reason),
                )
            else:
                cursor = connection.execute(
                    """
                    UPDATE parental_sessions
                    SET ended_at = ?, end_reason = ?
                    WHERE ended_at IS NULL AND rule_id = ?
                    """,
                    (moment, end_reason, rule_id),
                )
            return cursor.rowcount

    def get_open_parental_sessions(
        self, rule_id: int | None = None
    ) -> list[dict[str, Any]]:
        with self._connection() as connection:
            if rule_id is None:
                rows = connection.execute(
                    """
                    SELECT * FROM parental_sessions
                    WHERE ended_at IS NULL
                    ORDER BY id ASC
                    """
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT * FROM parental_sessions
                    WHERE ended_at IS NULL AND rule_id = ?
                    ORDER BY id ASC
                    """,
                    (rule_id,),
                ).fetchall()
            return [dict(row) for row in rows]

    def parental_sessions_since(self, start: datetime) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM parental_sessions
                WHERE ended_at IS NULL OR ended_at >= ? OR started_at >= ?
                ORDER BY started_at ASC, id ASC
                """,
                (to_iso(start), to_iso(start)),
            ).fetchall()
            return [dict(row) for row in rows]

    def add_parental_event(
        self,
        *,
        event_type: str,
        rule_id: int | None = None,
        device_key: str | None = None,
        actor_name: str | None = None,
        actor_ip: str | None = None,
        actor_mac: str | None = None,
        user_agent: str | None = None,
        source: str | None = None,
        message: str | None = None,
        created_at: datetime | None = None,
    ) -> int:
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO parental_events (
                    rule_id, device_key, event_type, actor_name, actor_ip,
                    actor_mac, user_agent, source, message, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rule_id,
                    device_key,
                    event_type,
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

    def recent_parental_events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM parental_events ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(row) for row in rows]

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
