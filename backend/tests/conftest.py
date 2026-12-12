from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import os  # noqa: E402

os.environ["SERVER_FINDER"] = "0"  # no network announcements during tests
os.environ["AUTO_SCAN"] = "0"
os.environ["WAITER_DETECT"] = "0"  # no live-video watcher during tests

from app import clock  # noqa: E402
from app.config import settings  # noqa: E402
from app import staff  # noqa: E402

KEY = {"X-Device-Key": settings.device_key}
STAFF = {"X-Staff-Token": staff.make_token()}
START = datetime(2026, 11, 2, 2, 0, tzinfo=timezone.utc)  # 10:00 Taipei


@pytest.fixture()
def client(tmp_path):
    from fastapi.testclient import TestClient

    from app.main import app

    settings.db_path = tmp_path / "test.db"
    demo = tmp_path / "zones.json"   # tests use the 4-table demo layout
    from app.config import PROJECT_DIR
    demo.write_text((PROJECT_DIR / "test-room" / "zones-demo.json").read_text(encoding="utf-8"), encoding="utf-8")
    settings.zones_file = demo
    settings.tick_seconds = 3600
    settings.push_seconds = 3600
    clock.freeze(START)
    with TestClient(app) as c:
        yield c
    clock.reset()


def login(client, contact: str, password: str = "secret123") -> dict:
    """Customer account: create it the first time, log in after that."""
    r = client.post("/api/auth/signup", json={"email": contact, "password": password})
    if r.status_code == 409:
        r = client.post("/api/auth/login", json={"email": contact, "password": password})
    return {"Authorization": f"Bearer {r.json()['token']}"}


def cam(client, table_id: str, state: str, people: int = 0, objects: int = 0, uid: str | None = None,
        device_ts: str | None = None):
    body = {"table_id": table_id, "state": state, "people": people, "objects": objects, "device_id": "cam-01"}
    if uid:
        body["event_uid"] = uid
    if device_ts:
        body["device_ts"] = device_ts
    r = client.post("/api/device/state", json=body, headers=KEY)
    assert r.status_code == 200, r.text
    return r.json()


def table_state(client, table_id: str, headers=None) -> dict:
    tables = client.get("/api/tables", headers=headers or {}).json()["tables"]
    return next(t for t in tables if t["id"] == table_id)
