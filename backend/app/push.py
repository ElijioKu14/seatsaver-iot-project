"""Web Push (background notifications to phones), implemented with the `cryptography` package only.

- VAPID keys are created on first run and kept in backend/data/vapid.json.
- Payloads are encrypted with aes128gcm as in RFC 8291 / RFC 8188.
- Browsers only allow push subscriptions on HTTPS pages (or localhost): see scripts/start_all.ps1 -Https.
"""
from __future__ import annotations

import base64
import json
import os
import struct
import time
from pathlib import Path

from cryptography.hazmat.primitives import hashes, hmac, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .config import settings

VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT", "mailto:seatsaver@example.com")


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _hmac(key: bytes, data: bytes) -> bytes:
    h = hmac.HMAC(key, hashes.SHA256())
    h.update(data)
    return h.finalize()


def _raw_public(pub: ec.EllipticCurvePublicKey) -> bytes:
    return pub.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


# --------------------------------------------------------------------------- VAPID

def _vapid_file() -> Path:
    return settings.db_path.parent / "vapid.json"


def vapid_keys() -> tuple[ec.EllipticCurvePrivateKey, str]:
    f = _vapid_file()
    if f.exists():
        data = json.loads(f.read_text(encoding="utf-8"))
        key = serialization.load_pem_private_key(data["private_pem"].encode(), password=None)
        return key, data["public"]
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    public = b64u(_raw_public(key.public_key()))
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"private_pem": pem, "public": public}), encoding="utf-8")
    return key, public


def vapid_header(endpoint: str, key: ec.EllipticCurvePrivateKey, public: str, ttl_s: int = 12 * 3600) -> str:
    from urllib.parse import urlparse

    u = urlparse(endpoint)
    header = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    claims = b64u(json.dumps({"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + ttl_s,
                              "sub": VAPID_SUBJECT}, separators=(",", ":")).encode())
    signing_input = f"{header}.{claims}".encode()
    r, s = decode_dss_signature(key.sign(signing_input, ec.ECDSA(hashes.SHA256())))
    sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"vapid t={header}.{claims}.{b64u(sig)}, k={public}"


# --------------------------------------------------------------------------- payload encryption (RFC 8291)

def encrypt(payload: bytes, p256dh: str, auth: str, salt: bytes | None = None,
            server_key: ec.EllipticCurvePrivateKey | None = None, record_size: int = 4096) -> bytes:
    ua_public = unb64u(p256dh)
    auth_secret = unb64u(auth)
    salt = salt or os.urandom(16)
    as_key = server_key or ec.generate_private_key(ec.SECP256R1())
    as_public = _raw_public(as_key.public_key())
    ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    shared = as_key.exchange(ec.ECDH(), ua_key)
    prk_key = _hmac(auth_secret, shared)
    ikm = _hmac(prk_key, b"WebPush: info\x00" + ua_public + as_public + b"\x01")[:32]
    prk = _hmac(salt, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    if len(payload) + 17 > record_size:
        raise ValueError("payload too large for one record")
    ciphertext = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    header = salt + struct.pack("!IB", record_size, len(as_public)) + as_public
    return header + ciphertext


# --------------------------------------------------------------------------- sending

def send(subscription: dict, message: dict, ttl: int = 3600) -> int:
    """Send one push. Returns the HTTP status (201 = accepted; 404/410 = subscription gone)."""
    import httpx

    key, public = vapid_keys()
    body = encrypt(json.dumps(message).encode(), subscription["p256dh"], subscription["auth"])
    r = httpx.post(subscription["endpoint"], content=body, timeout=10, headers={
        "TTL": str(ttl), "Urgency": "high", "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "Authorization": vapid_header(subscription["endpoint"], key, public),
    })
    return r.status_code


def send_pending(conn) -> int:
    """Push every notification not pushed yet to that customer's subscriptions."""
    pending = conn.execute(
        """SELECT n.id, n.customer_id, n.title, n.body, n.kind FROM notifications n
           WHERE n.pushed = 0 ORDER BY n.id LIMIT 50""").fetchall()
    sent = 0
    for n in pending:
        subs = conn.execute("SELECT * FROM push_subscriptions WHERE customer_id = ?", (n["customer_id"],)).fetchall()
        for sub in subs:
            try:
                status = send(dict(sub), {"title": n["title"], "body": n["body"], "tag": n["kind"],
                                          "url": "/#/session"})
                if status in (404, 410):
                    conn.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (sub["endpoint"],))
                elif status < 300:
                    sent += 1
            except Exception as exc:  # network problems: keep going, try the next one
                print("push failed:", exc)
        conn.execute("UPDATE notifications SET pushed = 1 WHERE id = ?", (n["id"],))
    return sent
