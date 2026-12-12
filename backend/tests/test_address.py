"""Staff view: the address phones use, and the static table QR cards (one per table in the room layout)."""
from __future__ import annotations

import pytest

try:                                    # only needed to read the QR cards back; start_all installs it
    import cv2
    import numpy as np
except ImportError:
    cv2 = np = None

from app import finder
from app.config import settings
from conftest import STAFF

LAN = "http://192.168.66.40:8000"


@pytest.fixture(autouse=True)
def _lan(monkeypatch):
    monkeypatch.setenv("LAN_BASE", LAN)
    monkeypatch.delenv("PUBLIC_BASE", raising=False)


def decode(png: bytes) -> str:
    if cv2 is None:
        pytest.skip("opencv-python-headless not installed (start_all installs it)")
    img = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
    return cv2.QRCodeDetector().detectAndDecode(img)[0]


def test_address_needs_staff(client):
    assert client.get("/api/staff/address").status_code == 401


def test_address_without_cards(client):
    a = client.get("/api/staff/address", headers=STAFF).json()
    assert a["phones"] == LAN and a["waiter"] == LAN + "/#/waiter" and a["staff"] == LAN + "/#/staff"
    assert a["qr"]["base"] is None and a["qr"]["matches"] is False and a["qr"]["tables"] == []


def test_https_address_is_shown_first(client, monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE", "https://abc.trycloudflare.com")
    a = client.get("/api/staff/address", headers=STAFF).json()
    assert a["phones"] == "https://abc.trycloudflare.com" and a["lan"] == LAN


def test_without_start_all_uses_this_computers_ip(client, monkeypatch):
    monkeypatch.delenv("LAN_BASE")
    monkeypatch.setattr(finder, "primary_ipv4", lambda: "10.0.0.7")
    assert client.get("/api/staff/address", headers=STAFF).json()["phones"] == "http://10.0.0.7:8000"


def test_make_cards_once_then_they_stay(client, monkeypatch):
    r = client.post("/api/staff/qr/remake", json={}, headers=STAFF)
    assert r.status_code == 200, r.text
    q = r.json()["qr"]
    assert q["base"] == LAN and q["matches"] and q["tables"] == ["T1", "T2", "T3", "T4"] and q["pdf"]
    tok = STAFF["X-Staff-Token"]
    png = client.get("/api/staff/qr/T3.png", params={"token": tok})
    assert png.status_code == 200 and png.headers["content-type"] == "image/png"
    assert decode(png.content) == LAN + "/checkin?table=T3"
    pdf = client.get("/api/staff/qr/table-cards.pdf", params={"token": tok})
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    assert client.get("/api/staff/qr/T3.png").status_code == 401
    assert client.get("/api/staff/qr/..%2Fzones.json", params={"token": tok}).status_code == 404
    # the laptop moved to another network: the cards stay, the staff view warns
    monkeypatch.setenv("LAN_BASE", "http://10.0.0.7:8000")
    q2 = client.get("/api/staff/address", headers=STAFF).json()["qr"]
    assert q2["base"] == LAN and q2["matches"] is False
    # saving a room layout doesn't remake them either
    tables = [{"id": f"T{i}", "name": f"Table {i}", "seats": 2,
               "zone": [[0.15 * i, 0.4], [0.15 * i + 0.1, 0.4], [0.15 * i + 0.1, 0.5], [0.15 * i, 0.5]]} for i in range(1, 5)]
    assert client.post("/api/staff/room", json={"tables": tables, "source": "manual"}, headers=STAFF).status_code == 200
    assert client.get("/api/staff/address", headers=STAFF).json()["qr"]["base"] == LAN


def test_a_fifth_table_is_reported_and_added_on_remake(client):
    client.post("/api/staff/qr/remake", json={}, headers=STAFF)
    tables = [{"id": f"T{i}", "name": f"Table {i}", "seats": 2,
               "zone": [[0.15 * i, 0.4], [0.15 * i + 0.1, 0.4], [0.15 * i + 0.1, 0.5], [0.15 * i, 0.5]]} for i in range(1, 6)]
    client.post("/api/staff/room", json={"tables": tables, "source": "manual"}, headers=STAFF)
    q = client.get("/api/staff/address", headers=STAFF).json()["qr"]
    assert q["missing"] == ["T5"]
    q = client.post("/api/staff/qr/remake", json={}, headers=STAFF).json()["qr"]
    assert q["tables"] == ["T1", "T2", "T3", "T4", "T5"] and q["missing"] == []


def test_bad_address_is_refused(client):
    r = client.post("/api/staff/qr/remake", json={"base": "javascript:alert(1)"}, headers=STAFF)
    assert r.status_code == 400
    r = client.post("/api/staff/qr/remake", json={"base": "http://127.0.0.1:8000"}, headers=STAFF)
    assert r.status_code == 400 and "only works on this laptop" in r.json()["detail"]


def test_one_table_room_gets_one_card(client):
    """The prototype room has one table (T1): cards follow the room layout, old T2-T4 cards are reported."""
    client.post("/api/staff/qr/remake", json={}, headers=STAFF)                  # 4-table practice layout
    t1 = [{"id": "T1", "name": "Table 1", "seats": 4, "zone": [[0.39, 0.39], [0.68, 0.39], [0.68, 0.76], [0.39, 0.76]]}]
    assert client.post("/api/staff/room", json={"tables": t1, "source": "manual"}, headers=STAFF).status_code == 200
    q = client.get("/api/staff/address", headers=STAFF).json()["qr"]
    assert q["extra"] == ["T2", "T3", "T4"] and q["missing"] == []
    q = client.post("/api/staff/qr/remake", json={}, headers=STAFF).json()["qr"]
    assert q["tables"] == ["T1"] and q["extra"] == [] and q["matches"]
    tok = STAFF["X-Staff-Token"]
    assert client.get("/api/staff/qr/T2.png", params={"token": tok}).status_code == 404   # old card removed


def test_start_all_before_the_wifi_was_up(client, monkeypatch):
    """Nov 21: start_all ran without a Wi-Fi address and passed 127.0.0.1; the cards were made for it."""
    monkeypatch.setenv("LAN_BASE", "http://127.0.0.1:8000")
    monkeypatch.setenv("QR_TARGET", "http://127.0.0.1:8000")
    monkeypatch.setattr(finder, "primary_ipv4", lambda: "172.20.10.14")       # the Wi-Fi is up now
    a = client.get("/api/staff/address", headers=STAFF).json()
    assert a["lan"] == a["qr_target"] == "http://172.20.10.14:8000" and a["phones"] == "http://172.20.10.14:8000"
    monkeypatch.setattr(finder, "primary_ipv4", lambda: None)                 # still no Wi-Fi
    a = client.get("/api/staff/address", headers=STAFF).json()
    assert a["qr_target"] is None
    r = client.post("/api/staff/qr/remake", json={}, headers=STAFF)
    assert r.status_code == 409 and "no Wi-Fi address" in r.json()["detail"]



# ---- public address (Tailscale Funnel): phones on any network, board + PC on the same Wi-Fi

FUNNEL = "https://desktop-2pgcsct.tail1a2b3c.ts.net"


def test_funnel_address_is_shown_and_cards_should_point_to_it(client, monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE", FUNNEL)
    monkeypatch.setenv("QR_TARGET", FUNNEL)
    a = client.get("/api/staff/address", headers=STAFF).json()
    assert a["phones"] == FUNNEL and a["public_fixed"] and a["qr_target"] == FUNNEL and a["lan"] == LAN
    assert a["waiter"] == FUNNEL + "/#/waiter"
    q = client.post("/api/staff/qr/remake", json={}, headers=STAFF).json()["qr"]
    assert q["base"] == FUNNEL and q["matches"]
    png = client.get("/api/staff/qr/T1.png", params={"token": STAFF["X-Staff-Token"]}).content
    assert decode(png) == FUNNEL + "/checkin?table=T1"


def test_requests_through_the_public_address_are_not_local(client):
    from app import main
    from starlette.requests import Request

    def req(host, client_ip="127.0.0.1", extra=()):
        headers = [(b"host", host.encode())] + [(k.encode(), v.encode()) for k, v in extra]
        return Request({"type": "http", "headers": headers, "client": (client_ip, 5000), "method": "GET", "path": "/"})
    assert main.is_local_request(req("127.0.0.1:8000"))
    assert main.is_local_request(req("172.20.10.14:8000", "172.20.10.3"))
    assert not main.is_local_request(req("desktop-2pgcsct.tail1a2b3c.ts.net"))           # Funnel, from 127.0.0.1
    assert not main.is_local_request(req("127.0.0.1:8000", extra=[("x-forwarded-for", "1.2.3.4")]))
    assert not main.is_local_request(req("172.20.10.14:8000", "8.8.8.8"))


def test_staff_login_over_the_public_address_needs_a_real_password(client, monkeypatch):
    monkeypatch.setattr(settings, "staff_password", "admin")
    pub = {"host": "desktop-2pgcsct.tail1a2b3c.ts.net"}
    r = client.post("/api/staff/login", json={"username": "admin", "password": "admin"}, headers=pub)
    assert r.status_code == 403 and "STAFF_PASSWORD" in r.json()["detail"]
    assert client.post("/api/staff/login", json={"username": "admin", "password": "admin"}).status_code == 200  # local
    monkeypatch.setattr(settings, "staff_password", "Tea-Room-42")
    assert client.post("/api/staff/login", json={"username": "admin", "password": "Tea-Room-42"}, headers=pub).status_code == 200


def test_live_video_is_refused_through_the_public_address(client):
    pub = {"host": "x.tail1a2b3c.ts.net"}
    st = client.get("/api/staff/video/status", headers={**STAFF, **pub}).json()
    assert st["local"] is False and st["allowed"] is False
    r = client.get("/api/staff/video.mjpg", params={"token": STAFF["X-Staff-Token"]}, headers=pub)
    assert r.status_code == 403
    assert client.get("/api/staff/video/status", headers=STAFF).json()["local"] is True   # on the laptop


def test_too_many_wrong_pins_are_slowed_down(client):
    from app import main
    main._login_fails.clear()
    client.post("/api/staff/waiters", json={"name": "Mei", "pin": "1234"}, headers=STAFF)
    for _ in range(main.LOGIN_MAX_FAILS):
        assert client.post("/api/waiter/login", json={"name": "Mei", "pin": "0000"}).status_code == 401
    r = client.post("/api/waiter/login", json={"name": "Mei", "pin": "1234"})
    assert r.status_code == 429 and "Too many" in r.json()["detail"]
    main._login_fails.clear()
    assert client.post("/api/waiter/login", json={"name": "Mei", "pin": "1234"}).status_code == 200
