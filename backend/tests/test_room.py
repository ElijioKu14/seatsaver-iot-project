"""Room setup: scan logic (synthetic detections), layout save, board zones feed."""
from __future__ import annotations

import shutil

import pytest

from conftest import KEY, STAFF, cam, login, table_state  # noqa: F401
from app import layout, roomscan
from app.config import settings


@pytest.fixture()
def room(client, tmp_path, monkeypatch):
    return client  # the client fixture already points zones_file at a temporary copy of the demo layout


def D(cls, box, score=0.8):
    return roomscan.Det(cls, score, box)


def test_scan_finds_tables_and_counts_chairs():
    # two tables side by side, 3 chairs at the left one, 2 at the right one; a flickering false table
    frames = list(range(10))

    def detector(i):
        dets = [
            D(60, (0.10, 0.50, 0.30, 0.65)), D(60, (0.60, 0.50, 0.80, 0.66)),
            D(56, (0.05, 0.50, 0.11, 0.70)), D(56, (0.29, 0.50, 0.35, 0.70)), D(56, (0.17, 0.62, 0.23, 0.80)),
            D(56, (0.55, 0.50, 0.61, 0.70)), D(56, (0.79, 0.50, 0.85, 0.70)),
        ]
        if i == 3:
            dets.append(D(60, (0.40, 0.10, 0.50, 0.20)))  # seen once: ignored
        return dets

    r = roomscan.scan(frames, detector=detector)
    assert [t["id"] for t in r["tables"]] == ["T1", "T2"]
    assert [t["seats"] for t in r["tables"]] == [3, 2]
    a, b = r["tables"][0]["zone"], r["tables"][1]["zone"]
    assert a[1][0] <= b[0][0]  # zones don't overlap
    assert a[0][1] < 0.5  # zone reaches above the table (people sitting are taller)


def test_scan_with_no_tables_says_what_to_do():
    r = roomscan.scan([1, 2, 3, 4, 5, 6], detector=lambda i: [])
    assert r["tables"] == [] and "No tables found" in r["notes"][0]


def test_overlapping_zones_are_split():
    frames = list(range(5))
    det = lambda i: [D(60, (0.30, 0.40, 0.48, 0.55)), D(60, (0.52, 0.40, 0.70, 0.55))]
    t1, t2 = roomscan.scan(frames, detector=det)["tables"]
    assert t1["zone"][1][0] <= t2["zone"][0][0] + 1e-6


def test_save_layout_feeds_board_and_website(room):
    tables = [
        {"name": "Window", "seats": 2, "zone": [[0.05, 0.3], [0.35, 0.3], [0.35, 0.7], [0.05, 0.7]]},
        {"name": "Sofa", "seats": 4, "zone": [[0.4, 0.3], [0.7, 0.3], [0.7, 0.7], [0.4, 0.7]]},
        {"name": "Bar", "seats": 3, "zone": [[0.75, 0.2], [0.95, 0.2], [0.95, 0.9], [0.75, 0.9]]},
    ]
    old_v = room.get("/api/staff/room", headers=STAFF).json()["version"]
    r = room.post("/api/staff/room", json={"tables": tables}, headers=STAFF)
    assert r.status_code == 200, r.text
    assert r.json()["version"] == old_v + 1
    # website shows exactly the new tables, all free
    ts = room.get("/api/tables").json()["tables"]
    assert [t["name"] for t in ts] == ["Window", "Sofa", "Bar"]
    assert all(t["state"] == "free" for t in ts)
    assert all(0 <= t["map"]["x"] <= 100 for t in ts)
    # board: heartbeat tells the version, zones.txt has the polygons
    hb = room.post("/api/device/heartbeat", json={"device_id": "cam-01"}, headers=KEY).json()
    assert hb["zones_version"] == old_v + 1
    txt = room.get("/api/device/zones.txt", headers=KEY).text.splitlines()
    assert txt[0] == f"v {old_v + 1}" and txt[1].startswith("T1 4 0.05")
    assert room.get("/api/device/zones.txt").status_code == 401
    # events for a table that no longer exists are accepted but ignored (board's queue must not jam)
    r = room.post("/api/device/state", json={"table_id": "T4", "state": "occupied", "people": 1}, headers=KEY)
    assert r.status_code == 200 and r.json()["ignored"]


def test_removed_table_ends_session_without_penalty(room):
    h = login(room, "a@example.com")
    s = room.post("/api/checkin", json={"table_id": "T4"}, headers=h).json()["session"]
    tables = [{"name": "Only", "seats": 2, "zone": [[0.1, 0.1], [0.5, 0.1], [0.5, 0.5], [0.1, 0.5]]}]
    r = room.post("/api/staff/room", json={"tables": tables}, headers=STAFF).json()
    assert r["sessions_ended"] == 1
    assert room.post("/api/checkin", json={"table_id": "T4"}, headers=h).status_code == 404
    me = room.get("/api/me", headers=h).json()
    assert me.get("active_session") is None


def test_layout_validation(room):
    bad = [
        ([], "at least one"),
        ([{"name": "X", "seats": 0, "zone": [[0, 0], [0.5, 0], [0.5, 0.5]]}], "seats"),
        ([{"name": "X", "seats": 2, "zone": [[0, 0], [1.5, 0], [0.5, 0.5]]}], "inside"),
        ([{"name": "X", "seats": 2, "zone": [[0, 0], [0.01, 0], [0.01, 0.01]]}], "too small"),
    ]
    for tables, msg in bad:
        r = room.post("/api/staff/room", json={"tables": tables}, headers=STAFF)
        assert r.status_code == 400 and msg in r.json()["detail"], r.text
    assert room.post("/api/staff/room", json={"tables": []}).status_code == 401


def test_map_positions_dont_overlap():
    tables = [{"id": f"T{i}", "zone": [[0.1 + i * 0.05, 0.4], [0.2 + i * 0.05, 0.4], [0.2 + i * 0.05, 0.5], [0.1 + i * 0.05, 0.5]]}
              for i in range(5)]
    m = list(layout.map_positions(tables).values())
    for i in range(len(m)):
        for j in range(i + 1, len(m)):
            a, b = m[i], m[j]
            assert (a["x"] + a["w"] <= b["x"] + 0.5 or b["x"] + b["w"] <= a["x"] + 0.5 or
                    a["y"] + a["h"] <= b["y"] + 0.5 or b["y"] + b["h"] <= a["y"] + 0.5)
