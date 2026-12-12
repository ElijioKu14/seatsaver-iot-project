"""Web Push crypto checked against the worked example in RFC 8291 (section 5), plus VAPID JWT checks."""
from __future__ import annotations

import base64
import json

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from app import push
from conftest import login

RFC = {
    "plaintext": b"When I grow up, I want to be a watermelon",
    "as_private": "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw",
    "ua_public": "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
    "auth": "BTBZMqHH6r4Tts7J_aSIgg",
    "salt": "DGv6ra1nlYgDCS1FRnbzlw",
    "message": ("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8w"
                "EqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"),
}


def test_encrypt_matches_rfc8291_example():
    key = ec.derive_private_key(int.from_bytes(push.unb64u(RFC["as_private"]), "big"), ec.SECP256R1())
    out = push.encrypt(RFC["plaintext"], RFC["ua_public"], RFC["auth"], salt=push.unb64u(RFC["salt"]),
                       server_key=key, record_size=4096)
    assert push.b64u(out) == RFC["message"]


def test_vapid_jwt_is_valid_es256(tmp_path):
    from app.config import settings
    settings.db_path = tmp_path / "x.db"
    key, public = push.vapid_keys()
    hdr = push.vapid_header("https://fcm.googleapis.com/fcm/send/abc", key, public)
    token = hdr.split("t=")[1].split(",")[0]
    h, c, s = token.split(".")
    claims = json.loads(push.unb64u(c))
    assert claims["aud"] == "https://fcm.googleapis.com" and claims["sub"].startswith("mailto:")
    sig = push.unb64u(s)
    pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), push.unb64u(public))
    pub.verify(encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")),
               f"{h}.{c}".encode(), ec.ECDSA(hashes.SHA256()))  # raises if invalid
    assert push.vapid_keys()[1] == public  # keys persist


def test_subscribe_and_pending_push(client, monkeypatch):
    h = login(client, "push@x.com")
    sub = {"endpoint": "https://push.example.com/abc", "keys": {"p256dh": RFC["ua_public"], "auth": RFC["auth"]}}
    assert client.post("/api/push/subscribe", json=sub, headers=h).status_code == 200
    assert client.post("/api/push/subscribe", json={**sub, "endpoint": "http://x"}, headers=h).status_code == 400
    sent = []
    monkeypatch.setattr(push, "send", lambda s, m, ttl=3600: sent.append((s["endpoint"], m["title"])) or 201)
    s = client.post("/api/checkin", json={"table_id": "T1"}, headers=h).json()["session"]
    from app import clock, db
    clock.advance(minutes=115)
    from app import staff
    client.post("/api/admin/tick", headers={"X-Staff-Token": staff.make_token()})
    with db.tx() as conn:
        assert push.send_pending(conn) == 1
        assert push.send_pending(conn) == 0  # not sent twice
    assert sent == [("https://push.example.com/abc", "10 minutes left")]
    assert client.get("/api/push/key").json()["public_key"]
