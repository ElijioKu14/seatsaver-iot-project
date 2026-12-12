"""SQLite access. One short-lived connection per request keeps things simple and thread-safe."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from . import clock, roomtest
from .config import settings

SCHEMA = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")


def connect() -> sqlite3.Connection:
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with tx() as conn:
        conn.executescript(SCHEMA)
        conn.executescript(roomtest.SCHEMA)
        from . import tips   # tips uses row()/rows() from this module
        conn.executescript(tips.SCHEMA)
        _migrate(conn)
    seed_tables()


def _migrate(conn: sqlite3.Connection) -> None:
    """Small in-place upgrades for databases created by older versions."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(notifications)")}
    if "pushed" not in cols:
        conn.execute("ALTER TABLE notifications ADD COLUMN pushed INTEGER NOT NULL DEFAULT 0")
    ccols = {r[1] for r in conn.execute("PRAGMA table_info(customers)")}
    if "password_hash" not in ccols:  # customer accounts with email + password (Nov 18)
        conn.execute("ALTER TABLE customers ADD COLUMN password_hash TEXT")
    tcols = {r[1] for r in conn.execute("PRAGMA table_info(tables)")}
    if "active" not in tcols:  # tables removed by a new room layout stay for history but are hidden
        conn.execute("ALTER TABLE tables ADD COLUMN active INTEGER NOT NULL DEFAULT 1")


def seed_tables() -> None:
    """Create/update tables from test-room/zones.json so device, backend and website agree."""
    if not settings.zones_file.exists():
        return
    data = json.loads(settings.zones_file.read_text(encoding="utf-8"))
    now = clock.iso(clock.now())
    with tx() as conn:
        ids = [t["id"] for t in data.get("tables", [])]
        conn.execute(f"UPDATE tables SET active = CASE WHEN id IN ({','.join('?' * len(ids)) or 'NULL'}) THEN 1 ELSE 0 END",
                     tuple(ids))
        for t in data.get("tables", []):
            conn.execute(
                """INSERT INTO tables (id, name, seats, features, map_json, device_id, active)
                   VALUES (?, ?, ?, ?, ?, ?, 1)
                   ON CONFLICT(id) DO UPDATE SET name=excluded.name, seats=excluded.seats,
                     features=excluded.features, map_json=excluded.map_json, device_id=excluded.device_id, active=1""",
                (t["id"], t.get("name", t["id"]), int(t.get("seats", 2)),
                 json.dumps(t.get("features", [])), json.dumps(t.get("map", {})),
                 data.get("device_id")),
            )
            conn.execute(
                "INSERT OR IGNORE INTO seat_states (table_id, state, since, updated_at) VALUES (?, 'free', ?, ?)",
                (t["id"], now, now),
            )


def rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def row(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> dict | None:
    r = conn.execute(sql, params).fetchone()
    return dict(r) if r else None
