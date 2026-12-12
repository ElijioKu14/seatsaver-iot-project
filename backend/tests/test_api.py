from __future__ import annotations

from datetime import timedelta

from app import clock
from conftest import KEY, STAFF, START, cam, login, table_state


def tick(client):
    return client.post("/api/admin/tick", headers=STAFF).json()["changes"]


# ----------------------------------------------------------------- step 3: device API

def test_tables_seeded_from_zones(client):
    tables = client.get("/api/tables").json()["tables"]
    assert [t["id"] for t in tables] == ["T1", "T2", "T3", "T4"]
    assert all(t["state"] == "free" for t in tables)


def test_device_key_required(client):
    r = client.post("/api/device/state", json={"table_id": "T1", "state": "occupied"})
    assert r.status_code == 401


def test_device_state_change_and_dedupe(client):
    first = cam(client, "T1", "occupied", people=2, uid="e1")
    assert first["changed"] and not first["duplicate"]
    again = cam(client, "T1", "occupied", people=2, uid="e1")
    assert again["duplicate"]
    t = table_state(client, "T1")
    assert t["state"] == "occupied" and t["people"] == 2


def test_bad_state_rejected(client):
    r = client.post("/api/device/state", json={"table_id": "T1", "state": "sleeping"}, headers=KEY)
    assert r.status_code == 400


def test_offline_replay_in_order_without_duplicates(client):
    events = [
        {"table_id": "T2", "state": "occupied", "people": 1, "event_uid": "r1",
         "device_ts": clock.iso(START - timedelta(minutes=5))},
        {"table_id": "T2", "state": "away", "people": 0, "objects": 1, "event_uid": "r2",
         "device_ts": clock.iso(START - timedelta(minutes=3))},
    ]
    r = client.post("/api/device/batch", json={"events": events}, headers=KEY).json()
    assert r["received"] == 2 and r["duplicates"] == 0
    r2 = client.post("/api/device/batch", json={"events": events}, headers=KEY).json()
    assert r2["duplicates"] == 2
    t = table_state(client, "T2")
    assert t["state"] == "away" and t["objects"] is True


def test_old_event_does_not_roll_back_live_state(client):
    cam(client, "T3", "occupied", people=1, uid="n1")
    cam(client, "T3", "free", uid="old", device_ts=clock.iso(START - timedelta(minutes=30)))
    assert table_state(client, "T3")["state"] == "occupied"


# ----------------------------------------------------------------- step 7: sessions

def test_checkin_extend_leave_points(client):
    h = login(client, "amy@example.com")
    s = client.post("/api/checkin", json={"table_id": "T1"}, headers=h).json()["session"]
    assert table_state(client, "T1")["state"] == "occupied"
    clock.advance(minutes=30)
    s2 = client.post(f"/api/sessions/{s['id']}/extend", json={"item": "drink"}, headers=h).json()["session"]
    assert s2["extended_count"] == 1
    res = client.post(f"/api/sessions/{s['id']}/leave", headers=h).json()
    assert res["fair"] is True and res["total"] == 10
    me = client.get("/api/me", headers=h).json()
    assert me["points"] == 10 and me["streak"] == 1
    assert table_state(client, "T1")["state"] == "free"


def test_cannot_take_occupied_table(client):
    a, b = login(client, "a@x.com"), login(client, "b@x.com")
    client.post("/api/checkin", json={"table_id": "T2"}, headers=a)
    r = client.post("/api/checkin", json={"table_id": "T2"}, headers=b)
    assert r.status_code == 409


def test_reminders_and_bonus_for_leaving_after_reminder(client):
    h = login(client, "rem@x.com")
    s = client.post("/api/checkin", json={"table_id": "T1"}, headers=h).json()["session"]
    clock.advance(minutes=111)
    assert any("soon" in c for c in tick(client))
    clock.advance(minutes=10)
    assert any("due" in c for c in tick(client))
    assert tick(client) == []  # no duplicate reminders
    notes = client.get("/api/me/notifications", headers=h).json()["notifications"]
    assert [n["kind"] for n in notes] == ["reminder_soon", "reminder_due"]
    res = client.post(f"/api/sessions/{s['id']}/leave", headers=h).json()
    assert res["total"] == 15


def test_late_leave_breaks_streak(client):
    h = login(client, "late@x.com")
    s = client.post("/api/checkin", json={"table_id": "T1"}, headers=h).json()["session"]
    clock.advance(minutes=150)
    res = client.post(f"/api/sessions/{s['id']}/leave", headers=h).json()
    assert res["fair"] is False and res["total"] == 2
    assert client.get("/api/me", headers=h).json()["streak"] == 0


def test_camera_abandoned_releases_session(client):
    h = login(client, "gone@x.com")
    client.post("/api/checkin", json={"table_id": "T4"}, headers=h)
    cam(client, "T4", "occupied", people=1)
    r = cam(client, "T4", "away", objects=1)
    assert "away_notice" in r["effects"]
    clock.advance(minutes=10)
    r = cam(client, "T4", "abandoned", objects=1)
    assert "session_released" in r["effects"]
    me = client.get("/api/me", headers=h).json()
    assert me["active_session"] is None and me["streak"] == 0


# ----------------------------------------------------------------- step 9: bookings + prediction

def test_booking_reserved_checkin_and_others_blocked(client):
    owner, other = login(client, "own@x.com"), login(client, "oth@x.com")
    start = clock.iso(START + timedelta(minutes=60))
    b = client.post("/api/bookings", json={"table_id": "T3", "start_at": start, "party_size": 2},
                    headers=owner).json()["booking"]
    assert b["status"] == "held"
    clock.advance(minutes=50)
    assert table_state(client, "T3")["state"] == "reserved"
    assert client.post("/api/checkin", json={"table_id": "T3"}, headers=other).status_code == 409
    cam(client, "T3", "occupied", people=2)
    s = client.post("/api/checkin", json={"table_id": "T3"}, headers=owner).json()["session"]
    assert s["booking_id"] == b["id"]


def test_no_show_releases_booking(client):
    h = login(client, "ns@x.com")
    start = clock.iso(START + timedelta(minutes=30))
    client.post("/api/bookings", json={"table_id": "T2", "start_at": start}, headers=h)
    clock.advance(minutes=41)
    assert any(c.startswith("no_show") for c in tick(client))
    assert table_state(client, "T2")["state"] == "free"


def test_booking_window_limit(client):
    h = login(client, "far@x.com")
    start = clock.iso(START + timedelta(days=3))
    r = client.post("/api/bookings", json={"table_id": "T1", "start_at": start}, headers=h)
    assert r.status_code == 400 and "2 days" in r.json()["detail"]


def test_free_soon_prediction(client):
    h = login(client, "fs@x.com")
    client.post("/api/checkin", json={"table_id": "T1"}, headers=h)
    for tid in ("T2", "T3", "T4"):
        cam(client, tid, "occupied", people=1)
    clock.advance(minutes=60)  # default stay 75 min -> T1 predicted free in ~15 min
    av = client.get("/api/availability", params={"party": 1}).json()
    t1 = next(t for t in av["tables"] if t["id"] == "T1")
    assert t1["available"] and t1["reason_code"] == "free_soon"


# ----------------------------------------------------------------- step 10: recommendations + points

def test_recommendation_prefers_usual_table(client):
    h = login(client, "fan@x.com")
    for _ in range(3):
        s = client.post("/api/checkin", json={"table_id": "T2"}, headers=h).json()["session"]
        clock.advance(minutes=40)
        client.post(f"/api/sessions/{s['id']}/leave", headers=h)
    rec = client.get("/api/availability", params={"party": 2}, headers=h).json()["recommended"]
    assert rec[0]["id"] == "T2" and rec[0]["reason"] == "Your usual table"


def test_new_customer_gets_popular_table(client):
    regular = login(client, "reg@x.com")
    for _ in range(3):
        s = client.post("/api/checkin", json={"table_id": "T4"}, headers=regular).json()["session"]
        clock.advance(minutes=30)
        client.post(f"/api/sessions/{s['id']}/leave", headers=regular)
    newbie = login(client, "new@x.com")
    rec = client.get("/api/availability", params={"party": 4}, headers=newbie).json()["recommended"]
    assert rec[0]["id"] == "T4"


def test_streak_unlocks_early_booking_window(client):
    h = login(client, "streak@x.com")
    for _ in range(5):
        s = client.post("/api/checkin", json={"table_id": "T1"}, headers=h).json()["session"]
        clock.advance(minutes=20)
        client.post(f"/api/sessions/{s['id']}/leave", headers=h)
    fs = client.get("/api/me", headers=h).json()["fair_share"]
    assert fs["booking_days_ahead"] == 7 and fs["trusted"] and fs["hold_minutes"] == 20
    start = clock.iso(clock.now() + timedelta(days=5))
    assert client.post("/api/bookings", json={"table_id": "T1", "start_at": start}, headers=h).status_code == 200


# ----------------------------------------------------------------- website glue

def test_qr_redirect(client):
    r = client.get("/checkin", params={"table": "T1"}, follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/#/checkin?table=T1"


def test_login_wrong_code(client, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "code_login", True)        # old code login, only when turned on
    client.post("/api/auth/request-code", json={"contact": "x@x.com"})
    r = client.post("/api/auth/verify", json={"contact": "x@x.com", "code": "000000x"})
    assert r.status_code == 401


def test_leave_frees_table_even_while_camera_says_away(client):
    h = login(client, "bye@x.com")
    s = client.post("/api/checkin", json={"table_id": "T2"}, headers=h).json()["session"]
    cam(client, "T2", "occupied", people=1)
    clock.advance(minutes=20)
    cam(client, "T2", "away")
    clock.advance(minutes=1)
    client.post(f"/api/sessions/{s['id']}/leave", headers=h)
    t = table_state(client, "T2")
    assert t["state"] == "free" and t["camera_state"] == "away"


def test_leave_then_walk_away_shows_free(client):
    h = login(client, "walk@x.com")
    s = client.post("/api/checkin", json={"table_id": "T1"}, headers=h).json()["session"]
    cam(client, "T1", "occupied", people=1)
    clock.advance(minutes=30)
    client.post(f"/api/sessions/{s['id']}/leave", headers=h)
    clock.advance(seconds=40)
    cam(client, "T1", "away")
    assert table_state(client, "T1")["state"] == "free"


# ----------------------------------------------------------------- staff tools

def test_staff_endpoints_need_login(client):
    assert client.get("/api/admin/summary").status_code == 401
    assert client.post("/api/staff/tables/T1/clear").status_code == 401
    assert client.get("/api/admin/summary", headers=STAFF).status_code == 200


def test_staff_clear_items_left_table_without_penalty(client):
    h = login(client, "items@x.com")
    s = client.post("/api/checkin", json={"table_id": "T3"}, headers=h).json()["session"]
    cam(client, "T3", "occupied", people=1)
    cam(client, "T3", "away", objects=1)
    clock.advance(minutes=10)
    cam(client, "T3", "abandoned", objects=1)          # camera releases it: session ends, streak reset
    assert table_state(client, "T3")["state"] == "abandoned"
    r = client.post("/api/staff/tables/T3/clear", headers=STAFF).json()
    assert r["ended_session"] is None                  # camera already ended it
    assert table_state(client, "T3")["state"] == "free"


def test_staff_end_session_keeps_streak(client):
    h = login(client, "keep@x.com")
    s = client.post("/api/checkin", json={"table_id": "T1"}, headers=h).json()["session"]
    clock.advance(minutes=5)
    client.post(f"/api/sessions/{s['id']}/leave", headers=h)          # streak 1
    s2 = client.post("/api/checkin", json={"table_id": "T1"}, headers=h).json()["session"]
    r = client.post(f"/api/staff/sessions/{s2['id']}/end", headers=STAFF)
    assert r.status_code == 200
    assert client.get("/api/me", headers=h).json()["streak"] == 1


def test_camera_health(client):
    assert client.get("/api/tables").json()["camera"]["known"] is False
    client.post("/api/device/heartbeat", json={"device_id": "cam-01"}, headers=KEY)
    assert client.get("/api/tables").json()["camera"]["online"] is True
    clock.advance(minutes=4)
    assert client.get("/api/tables").json()["camera"]["online"] is False


def test_checked_in_customer_keeps_full_grace_when_camera_releases_early(client):
    h = login(client, "call@x.com")
    client.post("/api/checkin", json={"table_id": "T2"}, headers=h)
    cam(client, "T2", "occupied", people=1)
    clock.advance(minutes=20)
    cam(client, "T2", "away")                           # stepped out, took nothing
    clock.advance(minutes=5, seconds=30)
    r = cam(client, "T2", "abandoned")                  # camera's quick release for empty tables
    assert r["effects"] == ["release_pending"]
    cam(client, "T2", "free")                           # camera clears 10 s later: no second notice
    kinds = [n["kind"] for n in client.get("/api/me/notifications", headers=h).json()["notifications"]]
    assert kinds.count("release_pending") == 1
    assert client.get("/api/me", headers=h).json()["active_session"] is not None
    clock.advance(minutes=3)
    assert tick(client) == []                           # still inside the 10-minute grace
    clock.advance(minutes=2)
    assert any(c.startswith("released:") for c in tick(client))
    me = client.get("/api/me", headers=h).json()
    assert me["active_session"] is None and me["streak"] == 0


def test_back_within_grace_keeps_session(client):
    h = login(client, "back@x.com")
    client.post("/api/checkin", json={"table_id": "T1"}, headers=h)
    cam(client, "T1", "occupied", people=1)
    cam(client, "T1", "away")
    clock.advance(minutes=6)
    cam(client, "T1", "abandoned")
    clock.advance(minutes=1)
    cam(client, "T1", "occupied", people=1)             # came back at 7 min
    clock.advance(minutes=10)
    tick(client)
    assert client.get("/api/me", headers=h).json()["active_session"] is not None


# ----------------------------------------------------------------- staff login + live video

def test_staff_login(client):
    assert client.post("/api/staff/login", json={"username": "admin", "password": "nope"}).status_code == 401
    r = client.post("/api/staff/login", json={"username": "admin", "password": "admin"})
    assert r.status_code == 200
    tok = r.json()["token"]
    assert client.get("/api/admin/summary", headers={"X-Staff-Token": tok}).status_code == 200
    assert client.get("/api/admin/summary", headers={"X-Staff-Token": tok + "x"}).status_code == 401
    assert client.get("/api/admin/summary", headers={"X-Staff-Pin": "1234"}).status_code == 401


def test_staff_token_expires_and_changes_with_password(monkeypatch):
    from app import staff
    from app.config import settings
    tok = staff.make_token()
    assert staff.valid_token(tok)
    monkeypatch.setattr(settings, "staff_password", "something-else")
    assert not staff.valid_token(tok)
    monkeypatch.undo()
    import time
    monkeypatch.setattr(time, "time", lambda: 4_000_000_000)
    assert not staff.valid_token(tok)


def test_video_needs_login_and_local_network(client):
    from app import staff
    tok = staff.make_token()
    assert client.get("/api/staff/video.mjpg").status_code == 401
    assert client.get("/api/staff/video/status").status_code == 401
    st = client.get("/api/staff/video/status", headers={"X-Staff-Token": tok}).json()
    assert st["local"] and st["allowed"]
    # Through the Cloudflare tunnel the video is refused (public address, simple password).
    r = client.get(f"/api/staff/video.mjpg?token={tok}", headers={"cf-connecting-ip": "203.0.113.9"})
    assert r.status_code == 403


def test_video_source_comes_from_heartbeat(client):
    from app import main
    assert main._camera_source() is None
    client.post("/api/device/heartbeat", json={"device_id": "cam-01", "ip": "192.168.50.23", "fps": 5.1}, headers=KEY)
    assert main._camera_source() == "rtsp://192.168.50.23:554"


def test_video_relay_test_pattern():
    import time
    from app import video
    if video.cv2 is None:
        import pytest
        pytest.skip("OpenCV not installed")
    relay = video.VideoRelay(lambda: "test")
    relay.acquire()
    deadline = time.time() + 5
    while relay.frame is None and time.time() < deadline:
        time.sleep(0.05)
    relay.release()
    assert relay.frame is not None and relay.frame[:2] == b"\xff\xd8"  # JPEG
    assert relay.info()["streaming"]


def test_finder_answers_board_question():
    import socket, time
    from app import finder
    f = finder.Finder(8123)
    f.start()
    time.sleep(0.3)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(3)
    s.bind(("127.0.0.1", 0))
    s.sendto(b"SEATSAVER?", ("127.0.0.1", finder.FIND_PORT))
    data, addr = s.recvfrom(64)
    f.stop()
    assert data == b"SEATSAVER port=8123"


def test_batch_labels_live_and_replayed_events(client):
    events = [
        {"table_id": "T4", "state": "occupied", "people": 1, "event_uid": "b1",
         "device_ts": clock.iso(START - timedelta(minutes=10))},
        {"table_id": "T4", "state": "away", "people": 0, "event_uid": "b2", "device_ts": clock.iso(START)},
    ]
    client.post("/api/device/batch", json={"events": events}, headers=KEY)
    from app import db
    with db.tx() as conn:
        rows = conn.execute("SELECT state, source FROM events WHERE table_id = 'T4' ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [("occupied", "replay"), ("away", "device")]


def test_board_loading_a_layout_resets_seat_states(client):
    """Nov 21 room test: the board starts every table at FREE when it loads a (re-saved) layout and sends nothing;
    the server must not keep showing the table occupied."""
    cam(client, "T1", "occupied", people=2, uid="z1")
    assert table_state(client, "T1")["state"] == "occupied"
    r = client.get("/api/device/zones.txt", headers=KEY)
    assert r.status_code == 200
    from app import db
    with db.tx() as conn:
        st = conn.execute("SELECT state, people FROM seat_states WHERE table_id = 'T1'").fetchone()
        ev = conn.execute("SELECT state, prev_state, source FROM events ORDER BY id DESC LIMIT 1").fetchone()
    assert tuple(st) == ("free", 0) and tuple(ev) == ("free", "occupied", "layout")
    # the board sees the person again a few seconds later and says so
    clock.advance(seconds=6)
    cam(client, "T1", "occupied", people=2, uid="z2")
    with db.tx() as conn:
        assert conn.execute("SELECT state FROM seat_states WHERE table_id = 'T1'").fetchone()[0] == "occupied"
