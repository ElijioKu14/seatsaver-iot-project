"""Room-test scoring: the observer's taps vs. the camera (steps 8 and 11)."""
from app import clock
from app.roomtest import Timers, ideal_states, score_table, summarize
from conftest import STAFF, cam

T = Timers()


def test_perfect_camera_follows_firmware_timers():
    truth = ["empty"] * 10 + ["person"] * 300 + ["empty"] * 400
    ideal = ideal_states(truth, T)
    assert ideal[14] == "free" and ideal[15] == "occupied"          # 5 s to confirm
    assert ideal[339] == "occupied" and ideal[340] == "away"         # 30 s after leaving
    assert ideal[640] == "abandoned"                                 # 5 min more with nothing left
    assert ideal[650] == "free"


def test_bag_keeps_seat_until_abandon_timer():
    truth = ["person"] * 100 + ["bag"] * 800
    ideal = ideal_states(truth, T, "person")
    assert ideal[129] == "occupied" and ideal[130] == "away" and ideal[400] == "away"             # no early release while items stay
    assert ideal[730] == "abandoned"                                 # released at 10 min, items left


def test_normal_stay_scores_full_marks():
    r = score_table([(10, "person"), (310, "empty")],
                    [(16, "occupied"), (341, "away"), (641, "abandoned"), (651, "free")], 700, "empty", "free", T)
    assert r["accuracy"] == 100.0 and not r["wrong_releases"] and not r["missed_releases"]
    kinds = {d["kind"]: d for d in r["detections"]}
    assert kinds["sit"]["actual_s"] == 6 and kinds["sit"]["expected_s"] == 5
    assert kinds["leave_away"]["actual_s"] == 31 and kinds["leave_away"]["expected_s"] == 30
    assert all(d["ok"] for d in r["detections"])


def test_release_while_person_sits_is_wrong():
    r = score_table([(10, "person")], [(16, "occupied"), (200, "away"), (205, "free")], 400, "empty", "free", T)
    assert len(r["wrong_releases"]) == 1 and r["wrong_releases"][0]["truth"] == "person"
    assert r["accuracy"] < 60


def test_restroom_break_is_never_released():
    r = score_table([(5, "person"), (100, "bag"), (340, "person")],
                    [(11, "occupied"), (131, "away"), (346, "occupied")], 500, "empty", "free", T)
    assert r["accuracy"] == 100.0
    rel = [d for d in r["detections"] if d["kind"] == "leave_release"][0]
    assert rel["actual_s"] is None and rel["expected_s"] is None and rel["ok"]


def test_missed_release_is_counted():
    r = score_table([(5, "person"), (100, "empty")], [(11, "occupied"), (131, "away")], 800, "empty", "free", T)
    assert len(r["missed_releases"]) == 1
    s = summarize({"T1": r})
    assert s["missed_releases"] == 1 and s["leave_release"]["detected"] == 0


def test_lagging_camera_within_tolerance_still_counts():
    # 8 s slow on every change: inside the 10 s tolerance.
    r = score_table([(10, "person"), (310, "empty")],
                    [(23, "occupied"), (348, "away"), (648, "abandoned"), (658, "free")], 700, "empty", "free", T)
    assert r["accuracy"] == 100.0
    # 20 s slow: the late seconds count as wrong.
    r2 = score_table([(10, "person"), (310, "empty")],
                     [(35, "occupied"), (360, "away"), (660, "abandoned"), (670, "free")], 700, "empty", "free", T)
    assert 90 < r2["accuracy"] < 100


def test_run_through_the_api(client):
    r = client.post("/api/staff/test/runs", json={"scenario": "normal", "initial": {"T1": "empty"}}, headers=STAFF)
    assert r.status_code == 200, r.text
    run = r.json()
    assert client.post("/api/staff/test/runs", json={"scenario": "normal"}, headers=STAFF).status_code == 409
    clock.advance(seconds=10)
    m = client.post(f"/api/staff/test/runs/{run['id']}/marks",
                    json={"table_id": "T1", "truth": "person", "client_id": "tap-1"}, headers=STAFF)
    assert m.status_code == 200 and not m.json()["duplicate"]
    again = client.post(f"/api/staff/test/runs/{run['id']}/marks",
                        json={"table_id": "T1", "truth": "person", "client_id": "tap-1"}, headers=STAFF)
    assert again.json()["duplicate"]                                   # a retried tap is stored once
    clock.advance(seconds=6)
    cam(client, "T1", "occupied", people=1)
    clock.advance(seconds=294)
    client.post(f"/api/staff/test/runs/{run['id']}/marks", json={"table_id": "T1", "truth": "empty"}, headers=STAFF)
    clock.advance(seconds=31)
    cam(client, "T1", "away")
    clock.advance(seconds=300)
    cam(client, "T1", "abandoned")
    clock.advance(seconds=10)
    cam(client, "T1", "free")
    clock.advance(seconds=49)
    res = client.post(f"/api/staff/test/runs/{run['id']}/stop", headers=STAFF).json()
    t1 = res["tables"]["T1"]
    assert t1["accuracy"] == 100.0 and res["summary"]["wrong_releases"] == 0
    assert res["summary"]["sit"]["mean_s"] == 6 and res["summary"]["leave_away"]["mean_s"] == 31
    # Tables nobody touched (still empty, camera free) are right too.
    assert res["tables"]["T2"]["accuracy"] == 100.0
    ov = client.get("/api/staff/test", headers=STAFF).json()
    assert ov["active"] is None and ov["runs"][0]["id"] == run["id"]
    tok = STAFF["X-Staff-Token"]
    csv = client.get(f"/api/staff/test/summary.csv?token={tok}")
    assert csv.status_code == 200 and "state accuracy %" in csv.text and "Normal stay" in csv.text
    per = client.get(f"/api/staff/test/runs/{run['id']}.csv?token={tok}")
    assert per.status_code == 200 and per.text.count("\n") > 700
    assert client.get("/api/staff/test/summary.csv").status_code == 401


def test_undo_and_discard(client):
    run = client.post("/api/staff/test/runs", json={"scenario": "free"}, headers=STAFF).json()
    assert client.post(f"/api/staff/test/runs/{run['id']}/undo", headers=STAFF).status_code == 409  # only start marks
    clock.advance(seconds=5)
    client.post(f"/api/staff/test/runs/{run['id']}/marks", json={"table_id": "T2", "truth": "bag"}, headers=STAFF)
    u = client.post(f"/api/staff/test/runs/{run['id']}/undo", headers=STAFF)
    assert u.status_code == 200 and u.json()["truth"] == "bag"
    assert client.post(f"/api/staff/test/runs/{run['id']}/discard", headers=STAFF).json()["ok"]
    assert client.get("/api/staff/test", headers=STAFF).json()["runs"] == []


def test_tap_times_stay_inside_the_run(client):
    run = client.post("/api/staff/test/runs", json={"scenario": "free"}, headers=STAFF).json()
    clock.advance(seconds=20)
    m = client.post(f"/api/staff/test/runs/{run['id']}/marks",
                    json={"table_id": "T1", "truth": "person", "at": "2020-01-01T00:00:00+00:00"}, headers=STAFF).json()
    assert m["at"] == run["started_at"]
    assert client.post(f"/api/staff/test/runs/{run['id']}/marks", json={"table_id": "T9", "truth": "person"},
                       headers=STAFF).status_code == 400
    assert client.post("/api/staff/test/runs", json={"scenario": "nope"}, headers=STAFF).status_code == 400
