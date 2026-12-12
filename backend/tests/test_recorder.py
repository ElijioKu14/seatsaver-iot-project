"""Record button in the staff view: records the live video with waiter boxes and a table-state bar."""
from __future__ import annotations

import time

import pytest

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

from app import main, recorder, tips  # noqa: E402
from app.config import settings  # noqa: E402
from conftest import STAFF  # noqa: E402

TOKEN = STAFF["X-Staff-Token"]
PUB = {"host": "x.tail1a2b3c.ts.net"}


@pytest.fixture()
def rec(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "camera_source", "test")      # the server's built-in moving test picture
    monkeypatch.setattr(main.recordings, "folder", tmp_path / "recordings")
    yield main.recordings
    main.recordings.stop()


def test_nothing_is_recorded_until_record_is_pressed(rec, client):
    r = client.get("/api/staff/recordings", headers=STAFF).json()
    assert r["recording"] is False and r["files"] == [] and r["allowed"] is True
    assert not rec.folder.exists()


def test_record_stop_play_download_delete(rec, client):
    st = client.post("/api/staff/recordings/start", headers=STAFF).json()
    assert st["recording"] and st["file"].startswith("seatsaver-")
    time.sleep(3.5)
    assert client.get("/api/staff/recordings", headers=STAFF).json()["recording"] is True
    done = client.post("/api/staff/recordings/stop", headers=STAFF).json()
    assert done["recording"] is False and done["frames"] >= 15 and done["message"].startswith("Saved")
    [f] = done["files"]
    name = f["name"]
    path = rec.folder / name
    cap = cv2.VideoCapture(str(path))
    ok, img = cap.read()
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    cap.release()
    assert ok and img.shape[0] == 540 + recorder.BAR_H and img.shape[1] == 960
    assert n >= 15                                             # ~10 pictures a second of real time
    assert img[-recorder.BAR_H:].mean() < 80                   # the dark bar under the picture

    assert client.get(f"/api/staff/recordings/{name}").status_code == 401                 # needs the token
    r = client.get(f"/api/staff/recordings/{name}", params={"token": TOKEN})
    assert r.status_code == 200 and r.content == path.read_bytes()
    d = client.get(f"/api/staff/recordings/{name}", params={"token": TOKEN, "download": 1})
    assert "attachment" in d.headers["content-disposition"]
    assert client.delete(f"/api/staff/recordings/{name}", headers=STAFF).json()["files"] == []
    assert not path.exists()


def test_recording_is_only_on_the_cafe_network(rec, client):
    assert client.post("/api/staff/recordings/start", headers={**STAFF, **PUB}).status_code == 403
    assert client.get("/api/staff/recordings", headers={**STAFF, **PUB}).json()["allowed"] is False
    assert client.post("/api/staff/recordings/start", headers=STAFF).status_code == 200    # on the laptop
    time.sleep(2)
    rec.stop()
    files = client.get("/api/staff/recordings", headers=STAFF).json()["files"]
    assert files
    for f in files:
        r = client.get(f"/api/staff/recordings/{f['name']}", params={"token": TOKEN}, headers=PUB)
        assert r.status_code == 403


def test_only_recording_files_can_be_opened(rec, client):
    for bad in ("..%2Fseatsaver.db", "seatsaver.db", "seatsaver-1-2.mp4", "x.mp4"):
        assert client.get(f"/api/staff/recordings/{bad}", params={"token": TOKEN}).status_code == 404
        assert client.delete(f"/api/staff/recordings/{bad}", headers=STAFF).status_code in (404, 405)


def test_waiter_box_and_table_bar_are_drawn(rec):
    img = np.full((540, 960, 3), 200, np.uint8)
    people = [{"box": [0.4, 0.3, 0.5, 0.8], "waiter": True, "table": "T3"},
              {"box": [0.1, 0.3, 0.2, 0.8], "waiter": False, "table": "T1"}]
    out = rec.compose(img.copy(), time.time(), [("T1", "occupied"), ("T2", "free")], people)
    assert out.shape == (540 + recorder.BAR_H, 960, 3)
    orange = np.all(out[:540] == recorder.ORANGE, axis=2)
    ys, xs = np.nonzero(orange)
    assert len(xs) and 380 <= xs.min() <= 390 and xs.max() >= 475   # around the waiter only
    assert not orange[:, 90:200].any()                                # customers get no box from the server
    bar = out[540:]
    assert np.all(bar[:, 270:300] == recorder.STATE_COLOR["occupied"], axis=2).any()   # T1 occupied dot


def test_waiter_boxes_come_from_the_live_waiter_check(client):
    tips.STATUS.update(last_frame=time.time(), people=[{"box": [0, 0, 1, 1], "waiter": True}])
    assert main._rec_people()
    tips.STATUS.update(last_frame=time.time() - 10)
    assert main._rec_people() == []                                   # old result: don't draw it
    assert [t for t, _ in main._rec_tables()] == ["T1", "T2", "T3", "T4"]


def test_without_the_mp4_encoder_it_saves_avi(rec, client, monkeypatch):
    monkeypatch.setattr(recorder, "ffmpeg_exe", lambda: None)
    st = client.post("/api/staff/recordings/start", headers=STAFF).json()
    assert st["file"].endswith(".avi") and st["format"] == "avi"
    time.sleep(2.5)
    [f] = client.post("/api/staff/recordings/stop", headers=STAFF).json()["files"]
    assert f["name"].endswith(".avi") and not f["plays_in_browser"]
    cap = cv2.VideoCapture(str(rec.folder / f["name"]))
    assert cap.read()[0]
    cap.release()
