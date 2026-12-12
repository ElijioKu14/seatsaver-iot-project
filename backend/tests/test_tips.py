"""Step 15: tip recommendation system — waiters, duty logs, camera matching, suggestion, checkout, learning,
and waiters left out of seat tracking."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from app import clock, db, tips, waiters
from app.config import settings
from conftest import KEY, STAFF, START, cam, login, table_state


def iso(dt):
    return clock.iso(dt)


def add_waiter(client, name="Mei", pin="1234"):
    r = client.post("/api/staff/waiters", json={"name": name, "pin": pin}, headers=STAFF)
    assert r.status_code == 200, r.text
    tok = client.post("/api/waiter/login", json={"name": name, "pin": pin}).json()["token"]
    return {"X-Waiter-Token": tok}


def visit(client, table, start_min, length_s=40, uid=None):
    start = START + timedelta(minutes=start_min)
    body = {"table_id": table, "started_at": iso(start), "ended_at": iso(start + timedelta(seconds=length_s)),
            "uid": uid or f"v-{table}-{start_min}", "source": "test"}
    r = client.post("/api/device/waiter-visit", json=body, headers=KEY)
    assert r.status_code == 200, r.text
    return r.json()["visit"]


def log(client, w, table, duties, at_min, cid=None):
    clock.freeze(START + timedelta(minutes=at_min))
    r = client.post("/api/waiter/logs", json={"table_id": table, "duties": duties, "client_id": cid}, headers=w)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture(autouse=True)
def _clean_presence():
    waiters.reset_presence()
    yield
    waiters.reset_presence()


# ----------------------------------------------------------------- waiters

def test_waiter_login_and_wrong_pin(client):
    add_waiter(client)
    assert client.post("/api/waiter/login", json={"name": "mei", "pin": "0000"}).status_code == 401
    assert client.post("/api/staff/waiters", json={"name": "X", "pin": "12"}, headers=STAFF).status_code == 400
    assert client.get("/api/waiter/me").status_code == 401
    assert client.post("/api/staff/waiters", json={"name": "Jun", "pin": "1111"}).status_code == 401  # staff only


def test_log_validation_and_retry_is_safe(client):
    w = add_waiter(client)
    assert client.post("/api/waiter/logs", json={"table_id": "T1", "duties": [0]}, headers=w).status_code == 400
    assert client.post("/api/waiter/logs", json={"table_id": "T1", "duties": []}, headers=w).status_code == 400
    assert client.post("/api/waiter/logs", json={"table_id": "T9", "duties": [1]}, headers=w).status_code == 404
    a = log(client, w, "T1", [1, 2], 1, cid="tap-1")
    b = log(client, w, "T1", [1, 2], 1, cid="tap-1")
    assert b["duplicate"] and b["id"] == a["id"]
    me = client.get("/api/waiter/me", headers=w).json()
    assert len(me["logs"]) == 1 and me["logs"][0]["duty_names"] == ["Serve water", "Take order"]


# ----------------------------------------------------------------- matching

def test_log_matches_a_camera_visit_within_3_minutes(client):
    w = add_waiter(client)
    lg = log(client, w, "T3", [1, 2], 2)          # tapped at 14:02 (START = check-in time)
    assert lg["status"] == "pending"
    v = visit(client, "T3", 1)                    # camera: waiter at T3 from 14:01, 40 s
    assert v["waiter_id"] is not None             # the visit now belongs to Mei
    me = client.get("/api/waiter/me", headers=w).json()
    assert me["logs"][0]["status"] == "confirmed"


def test_log_without_visit_is_flagged_and_admin_can_count_it(client):
    w = add_waiter(client)
    visit(client, "T3", 1)
    lg = log(client, w, "T3", [9], 55)            # nothing at 14:55
    clock.freeze(START + timedelta(minutes=59))
    client.post("/api/admin/tick", headers=STAFF)
    over = client.get("/api/staff/tips", headers=STAFF).json()
    flagged = [f for f in over["flagged"] if f["id"] == lg["id"]]
    assert flagged and flagged[0]["reason"] == "no_visit" and flagged[0]["waiter_name"] == "Mei"
    r = client.post(f"/api/staff/tips/logs/{lg['id']}/count", headers=STAFF).json()
    assert r["status"] == "counted"
    assert client.post(f"/api/staff/tips/logs/{lg['id']}/nope", headers=STAFF).status_code == 404


def test_another_table_or_waiter_does_not_match(client):
    mei, jun = add_waiter(client), add_waiter(client, "Jun", "2222")
    visit(client, "T1", 1)
    log(client, mei, "T1", [1], 2)                  # Mei claims the T1 visit
    lj = log(client, jun, "T1", [2], 2)             # Jun can't claim the same visit
    lt = log(client, mei, "T2", [2], 2)             # wrong table
    clock.freeze(START + timedelta(minutes=10))
    tips_view = client.get("/api/staff/tips", headers=STAFF).json()
    ids = {f["id"] for f in tips_view["flagged"]}
    assert lj["id"] in ids and lt["id"] in ids


# ----------------------------------------------------------------- the suggestion (walkthrough example)

def walkthrough(client):
    """14:00 check-in at T3; visits 14:01, 14:15, 14:40; logs 1 2, 3, 4 and a 9 with no visit -> 13%."""
    w = add_waiter(client)
    h = login(client, "amy@example.com")
    clock.freeze(START)
    s = client.post("/api/checkin", json={"table_id": "T3"}, headers=h).json()["session"]
    visit(client, "T3", 1)
    log(client, w, "T3", [1, 2], 2)
    visit(client, "T3", 15)
    log(client, w, "T3", [3], 15)
    visit(client, "T3", 40)
    log(client, w, "T3", [4], 41)
    log(client, w, "T3", [9], 55)
    clock.freeze(START + timedelta(minutes=80))
    client.post("/api/admin/tick", headers=STAFF)
    return w, h, s


def test_suggestion_matches_the_walkthrough(client):
    _, h, s = walkthrough(client)
    t = client.get(f"/api/sessions/{s['id']}/tip", headers=h).json()
    assert t["served_by"][0]["name"] == "Mei" and t["confirmed_visits"] == 3
    assert [d["n"] for d in t["duties"]] == [1, 2, 3, 4]
    assert t["first_visit_min"] == 1 and t["extra_duties"] == 1 and t["flagged_logs"] == 1
    assert t["suggested_pct"] == 13 and t["options"] == [10, 13, 15] and t["suggested_by"] == "formula"
    assert any("quick first visit" in r for r in t["reasons"])
    assert any("not counted" in r for r in t["reasons"])


def test_formula_rules():
    assert tips.clamp_pct(tips.formula(0, 2)) == 12            # quick
    assert tips.clamp_pct(tips.formula(0, 12)) == 8            # slow
    assert tips.clamp_pct(tips.formula(0, 5)) == 10            # in between
    assert tips.clamp_pct(tips.formula(9, 1)) == 17            # extra capped at +5
    assert tips.clamp_pct(tips.formula(0, 30, {"base": 2, "extra": 0, "quick": 0, "slow": -2})) == 5   # floor
    assert tips.options_for(13) == [10, 13, 15]
    assert tips.options_for(5) == [5, 8]
    assert tips.options_for(20) == [18, 20]


# ----------------------------------------------------------------- checkout + review

def test_checkout_saves_tip_review_and_releases_table(client):
    _, h, s = walkthrough(client)
    r = client.post(f"/api/sessions/{s['id']}/checkout", headers=h, json={
        "bill_twd": 420, "tip_pct": 15, "stars": 5, "tags": ["Friendly", "Fast"], "comment": "Quick refill, very kind"})
    assert r.status_code == 200, r.text
    c = r.json()["checkout"]
    assert c["tip_twd"] == 63 and c["suggested_pct"] == 13 and c["stars"] == 5 and c["waiter_id"]
    assert c["duties"] == [1, 2, 3, 4] and c["first_visit_min"] == 1 and c["flagged_logs"] == 1
    assert r.json()["left"]["session_id"] == s["id"]            # checked out = left the table
    assert table_state(client, "T3")["state"] == "free"
    again = client.post(f"/api/sessions/{s['id']}/checkout", headers=h, json={"tip_pct": 10, "bill_twd": 100})
    assert again.status_code == 409
    csv = client.get("/api/staff/tips/training.csv", params={"token": STAFF["X-Staff-Token"]}).text
    assert "Quick refill, very kind" in csv and "1 2 3 4" in csv
    over = client.get("/api/staff/tips", headers=STAFF).json()
    mei = next(x for x in over["waiters"] if x["name"] == "Mei")
    assert mei["tips_twd"] == 63 and mei["stars_avg"] == 5 and mei["confirmed_visits"] == 3


def test_tip_after_leaving_and_no_service(client):
    h = login(client, "bo@example.com")
    s = client.post("/api/checkin", json={"table_id": "T2"}, headers=h).json()["session"]
    clock.advance(minutes=30)
    client.post(f"/api/sessions/{s['id']}/leave", headers=h)
    me = client.get("/api/me", headers=h).json()
    assert me["tip_pending"]["id"] == s["id"]                  # offered after leaving
    t = client.get(f"/api/sessions/{s['id']}/tip", headers=h).json()
    # Nothing logged (Nov 21 room test): still a tip, the standard 10%, for the team
    assert t["served"] is False and t["tip_to"] == "team" and t["suggested_pct"] == 10
    assert t["suggested_by"] == "team" and "No duties were logged" in t["reasons"][0] and 10 in t["options"]
    ok = client.post(f"/api/sessions/{s['id']}/checkout", headers=h, json={"stars": 4, "tags": ["Slow"]})
    assert ok.status_code == 200 and ok.json()["checkout"]["tip_twd"] == 0
    assert client.get("/api/me", headers=h).json()["tip_pending"] is None


def test_team_tip_given_to_a_waiter_by_the_admin(client):
    client.post("/api/staff/waiters", json={"name": "Waiter1", "pin": "1111"}, headers=STAFF)
    h = login(client, "c1@example.com")
    s = client.post("/api/checkin", json={"table_id": "T2"}, headers=h).json()["session"]
    clock.advance(minutes=20)
    r = client.post(f"/api/sessions/{s['id']}/checkout", headers=h,
                    json={"bill_twd": 400, "tip_pct": 10, "stars": 5, "tags": ["Friendly"]})
    c = r.json()["checkout"]
    assert r.status_code == 200 and c["tip_twd"] == 40 and c["waiter_id"] is None and c["suggested_by"] == "team"
    over = client.get("/api/staff/tips", headers=STAFF).json()
    assert [x["id"] for x in over["team_tips"]] == [c["id"]]
    assert over["recent_checkouts"][0]["served_by"] == "Team"
    w1 = next(w for w in over["all_waiters"] if w["name"] == "Waiter1")
    a = client.post(f"/api/staff/tips/checkouts/{c['id']}/assign", json={"waiter_id": w1["id"]}, headers=STAFF)
    assert a.status_code == 200 and a.json()["shares"][0]["assigned"] is True
    again = client.post(f"/api/staff/tips/checkouts/{c['id']}/assign", json={"waiter_id": w1["id"]}, headers=STAFF)
    assert again.status_code == 409
    over = client.get("/api/staff/tips", headers=STAFF).json()
    assert over["team_tips"] == []
    card = next(x for x in over["waiters"] if x["name"] == "Waiter1")
    assert card["tips_twd"] == 40 and card["reviews"] == 1
    wt = {"X-Waiter-Token": client.post("/api/waiter/login", json={"name": "Waiter1", "pin": "1111"}).json()["token"]}
    assert client.get("/api/waiter/me", headers=wt).json()["card"]["tips_twd"] == 40      # on the waiter's own phone
    with db.tx() as conn:
        assert tips._training(conn) == []                     # no duties recorded: not used for learning
    assert client.post("/api/staff/tips/checkouts/999/assign", json={"waiter_id": w1["id"]}, headers=STAFF).status_code == 404


def test_waiter_reminded_of_tables_with_nothing_logged(client):
    wt = add_waiter(client, "Waiter1", "1111")
    h = login(client, "c2@example.com")
    client.post("/api/checkin", json={"table_id": "T2"}, headers=h)
    clock.advance(minutes=4)
    me = client.get("/api/waiter/me", headers=wt).json()
    assert me["to_log"] == [{"table_id": "T2", "name": me["to_log"][0]["name"], "minutes": 4}]
    assert client.get("/api/staff/tips", headers=STAFF).json()["to_log"][0]["table_id"] == "T2"
    assert client.post("/api/waiter/logs", headers=wt, json={"table_id": "T2", "duties": [1, 2], "client_id": "x1"}).status_code == 200
    assert client.get("/api/waiter/me", headers=wt).json()["to_log"] == []


def test_checkout_validation(client):
    _, h, s = walkthrough(client)
    assert client.post(f"/api/sessions/{s['id']}/checkout", headers=h, json={"tip_pct": 15}).status_code == 400
    assert client.post(f"/api/sessions/{s['id']}/checkout", headers=h, json={"stars": 9}).status_code == 400
    assert client.post(f"/api/sessions/{s['id']}/checkout", headers=h, json={"tags": ["Rude"]}).status_code == 400
    other = login(client, "eve@example.com")
    assert client.get(f"/api/sessions/{s['id']}/tip", headers=other).status_code == 404


# ----------------------------------------------------------------- learning

def test_model_learns_after_30_checkouts(client):
    with db.tx() as conn:
        for i in range(30):
            quick = i % 2 == 0
            extra = i % 3
            # customers pay +3.5 for quick service instead of the formula's +2
            tip = 10 + extra * 1.0 + (3.5 if quick else 0)
            conn.execute("""INSERT INTO tip_checkouts (session_id, customer_id, table_id, confirmed_visits, extra_duties,
                              first_visit_min, formula_pct, tip_pct, tip_twd, created_at)
                            VALUES (?, 1, 'T1', 2, ?, ?, 10, ?, 50, ?)""",
                         (1000 + i, extra, 1.0 if quick else 6.0, tip, iso(START)))
        m = tips.train(conn)
    assert m and m["rows"] == 30
    assert m["weights"]["quick"] > 2.6                     # moved toward 3.5, held back by the ridge prior
    assert m["learned_gap"] < m["formula_gap"]
    _, h, s = walkthrough(client)
    t = client.get(f"/api/sessions/{s['id']}/tip", headers=h).json()
    assert t["suggested_by"] == "model" and t["suggested_pct"] >= 14
    assert t["formula_pct"] == 13


def test_too_few_rows_keeps_the_formula(client):
    with db.tx() as conn:
        assert tips.train(conn) is None
        assert tips.model_info(conn)["rows"] == 0


# ----------------------------------------------------------------- waiters don't take seats

def test_waiter_alone_does_not_make_a_table_occupied(client):
    t = START.timestamp()
    waiters.PRESENCE["T4"] = {"waiter_t": t, "other_t": None, "other_since": None}
    r = cam(client, "T4", "occupied", people=1)
    assert r.get("held_for_waiter") and table_state(client, "T4")["state"] == "free"
    cam(client, "T4", "away")                               # the board's timers carry on...
    assert table_state(client, "T4")["state"] == "free"
    cam(client, "T4", "abandoned")
    assert table_state(client, "T4")["state"] == "free"
    cam(client, "T4", "free")                               # ...until it's free again: hold over
    with db.tx() as conn:
        assert tips.holds(conn) == []


def test_customer_sitting_down_releases_the_hold(client):
    t = START.timestamp()
    waiters.PRESENCE["T1"] = {"waiter_t": t, "other_t": None, "other_since": None}
    cam(client, "T1", "occupied", people=1)
    assert table_state(client, "T1")["state"] == "free"
    clock.advance(seconds=10)
    t2 = clock.now().timestamp()
    waiters.PRESENCE["T1"] = {"waiter_t": t2, "other_t": t2, "other_since": t2 - 6}
    client.post("/api/admin/tick", headers=STAFF)
    assert table_state(client, "T1")["state"] == "occupied"


def test_customer_and_waiter_together_is_not_held(client):
    t = START.timestamp()
    waiters.PRESENCE["T2"] = {"waiter_t": t, "other_t": t, "other_since": t - 10}
    r = cam(client, "T2", "occupied", people=2)
    assert not r.get("held_for_waiter") and table_state(client, "T2")["state"] == "occupied"


def test_live_status_endpoint(client):
    r = client.get("/api/staff/waiters/live", headers=STAFF).json()
    assert r["enabled"] is False and r["threshold"] == settings.orange_min_share


def test_waiter_returning_to_an_empty_table_renews_the_hold(client):
    for _ in range(4):                                      # every 8 min for 32 min: the board never reaches free
        t = clock.now().timestamp()
        waiters.PRESENCE["T4"] = {"waiter_t": t, "other_t": None, "other_since": None}
        cam(client, "T4", "occupied", people=1)
        clock.advance(minutes=4)
        waiters.reset_presence()
        cam(client, "T4", "away")
        client.post("/api/admin/tick", headers=STAFF)
        clock.advance(minutes=4)
        client.post("/api/admin/tick", headers=STAFF)
        assert table_state(client, "T4")["state"] == "free"
    clock.advance(minutes=21)                               # nobody comes back for 21 min: hold goes stale
    client.post("/api/admin/tick", headers=STAFF)
    with db.tx() as conn:
        assert tips.holds(conn) == []
