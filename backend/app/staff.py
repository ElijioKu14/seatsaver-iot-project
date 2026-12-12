"""Staff login: username + password -> a signed token the staff view sends with each request.

Tokens are stateless (expiry + HMAC signature), so they survive a server restart and stop working when the
password changes. Header: X-Staff-Token. The live video <img> can't send headers, so it uses ?token=.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import time

from .config import settings


def _key() -> bytes:
    material = f"{settings.staff_user}:{settings.staff_password}:{settings.device_key}:seatsaver-staff"
    return hashlib.sha256(material.encode()).digest()


def check_login(username: str, password: str) -> bool:
    ok_user = hmac.compare_digest(username.strip().encode(), settings.staff_user.encode())
    ok_pass = hmac.compare_digest(password.encode(), settings.staff_password.encode())
    return ok_user and ok_pass


def make_token(hours: int | None = None) -> str:
    expires = int(time.time()) + 3600 * (hours or settings.staff_token_hours)
    body = f"{settings.staff_user}.{expires}"
    sig = hmac.new(_key(), body.encode(), hashlib.sha256).digest()[:18]
    return body + "." + base64.urlsafe_b64encode(sig).decode().rstrip("=")


def valid_token(token: str | None) -> bool:
    if not token or token.count(".") < 2:
        return False
    body, sig = token.rsplit(".", 1)
    user, _, expires = body.rpartition(".")
    if user != settings.staff_user or not expires.isdigit() or int(expires) < time.time():
        return False
    want = hmac.new(_key(), body.encode(), hashlib.sha256).digest()[:18]
    return hmac.compare_digest(base64.urlsafe_b64encode(want).decode().rstrip("="), sig)
