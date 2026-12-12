"""Business rules: camera events, sessions, bookings, prediction, recommendations, points."""
from __future__ import annotations

import json
import hashlib
import hmac
import re
import secrets
import sqlite3
import statistics
from datetime import datetime, timedelta

from . import clock, tips
from .config import settings
from .db import row, rows

CAMERA_STATES = ("free", "occupied", "away", "abandoned")
POINTS = {
    "left_on_time": 10,
    "released_after_reminder": 5,
    "released_late": 2,
}
REWARDS = [
    {"points": 100, "name": "Free drink"},
    {"points": 60, "name": "Free pastry"},
    {"points": 30, "name": "NT$30 off"},
]
EXTENSION_ITEMS = {
    "drink": ("Drink", 90),
    "pastry": ("Pastry", 80),
    "snack": ("Snack", 60),
}


class RuleError(Exception):
    """A request that breaks a rule. status is the HTTP status to return."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def _now() -> datetime:
    return clock.now()


def _iso(dt: datetime | None) -> str | None:
    return clock.iso(dt)


def _p(value: str | None) -> datetime | None:
    return clock.parse(value)


# --------------------------------------------------------------------------- notifications

def notify(conn: sqlite3.Connection, customer_id: int, kind: str, title: str, body: str,
           session_id: int | None = None, booking_id: int | None = None) -> None:
    conn.execute(
        """INSERT INTO notifications (customer_id, kind, title, body, session_id, booking_id, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (customer_id, kind, title, body, session_id, booking_id, _iso(_now())),
    )


# --------------------------------------------------------------------------- lookups

def table(conn: sqlite3.Connection, table_id: str) -> dict:
    t = row(conn, "SELECT * FROM tables WHERE id = ?", (table_id,))
    if not t or not t.get("active", 1):
        raise RuleError(f"Unknown table {table_id}", 404)
    t["features"] = json.loads(t["features"])
    t["map"] = json.loads(t.pop("map_json"))
    return t


def active_session(conn: sqlite3.Connection, table_id: str) -> dict | None:
    return row(conn, "SELECT * FROM sessions WHERE table_id = ? AND ended_at IS NULL ORDER BY id DESC LIMIT 1",
               (table_id,))


def customer_active_session(conn: sqlite3.Connection, customer_id: int) -> dict | None:
    return row(conn, "SELECT * FROM sessions WHERE customer_id = ? AND ended_at IS NULL ORDER BY id DESC LIMIT 1",
               (customer_id,))


def current_booking(conn: sqlite3.Connection, table_id: str, at: datetime | None = None) -> dict | None:
    """A held booking whose reserve window covers `at` (start - lead .. hold_until)."""
    at = at or _now()
    lead = timedelta(minutes=settings.booking_reserve_lead_minutes)
    for b in rows(conn, "SELECT * FROM bookings WHERE table_id = ? AND status = 'held' ORDER BY start_at",
                  (table_id,)):
        if _p(b["start_at"]) - lead <= at <= _p(b["hold_until"]):
            return b
    return None


# --------------------------------------------------------------------------- camera events

def reset_after_board_layout(conn: sqlite3.Connection, device_id: str = "cam-01") -> list[str]:
    """The board starts every table at FREE when it loads a table layout (at boot and after Room setup is saved)
    and doesn't send events for that. Do the same here, so the website doesn't keep a stale 'occupied'; anyone
    really at a table is seen again within ~5 s. Logged in the event history with source 'layout'."""
    now = _now()
    reset = []
    for r in rows(conn, "SELECT table_id, state FROM seat_states WHERE state != 'free'"):
        conn.execute("""UPDATE seat_states SET state = 'free', people = 0, objects = 0, since = ?, updated_at = ?
                        WHERE table_id = ?""", (_iso(now), _iso(now), r["table_id"]))
        conn.execute("""INSERT INTO events (event_uid, device_id, table_id, state, prev_state, people, objects,
                        device_ts, received_at, source) VALUES (NULL, ?, ?, 'free', ?, 0, 0, ?, ?, 'layout')""",
                     (device_id, r["table_id"], r["state"], _iso(now), _iso(now)))
        reset.append(r["table_id"])
    conn.execute("DELETE FROM waiter_holds")
    return reset


def apply_device_event(conn: sqlite3.Connection, ev: dict, source: str = "device") -> dict:
    """Store one camera state change. Returns {"duplicate": bool, "changed": bool, ...}."""
    state = ev.get("state")
    if state not in CAMERA_STATES:
        raise RuleError(f"state must be one of {CAMERA_STATES}")
    known = row(conn, "SELECT active FROM tables WHERE id = ?", (ev["table_id"],))
    if not known or not known["active"]:
        # The board may still have an older layout for a moment: accept and ignore, so its queue doesn't jam.
        return {"duplicate": False, "changed": False, "ignored": True, "table_id": ev["table_id"]}
    now = _now()
    uid = ev.get("event_uid")
    if uid and row(conn, "SELECT id FROM events WHERE event_uid = ?", (uid,)):
        return {"duplicate": True, "changed": False, "table_id": ev["table_id"]}

    happened = _p(ev.get("device_ts")) if ev.get("device_ts") else None
    if happened is None or happened > now + timedelta(minutes=5) or happened < now - timedelta(days=2):
        happened = now
    people = int(ev.get("people", 0))
    objects = int(bool(ev.get("objects", 0)))

    cur = row(conn, "SELECT * FROM seat_states WHERE table_id = ?", (ev["table_id"],))
    prev_state = cur["state"] if cur else None
    changed = prev_state != state
    last = row(conn, "SELECT MAX(device_ts) AS ts FROM events WHERE table_id = ?", (ev["table_id"],))
    held = False
    if last and last["ts"] and happened < _p(last["ts"]):
        # An older event replayed after a newer one: keep it in history, don't roll the live state back.
        changed_live = False
    elif tips.hold_device_event(conn, ev["table_id"], state, prev_state, people, objects, happened):
        # Only a waiter (orange shirt) is at the table: keep the seat state the website shows (step 15).
        changed_live = False
        held = True
    else:
        changed_live = True
        conn.execute(
            """UPDATE seat_states SET state = ?, people = ?, objects = ?,
                 since = CASE WHEN state = ? THEN since ELSE ? END, updated_at = ?
               WHERE table_id = ?""",
            (state, people, objects, state, _iso(happened), _iso(now), ev["table_id"]),
        )
    conn.execute(
        """INSERT INTO events (event_uid, device_id, table_id, state, prev_state, people, objects,
                               device_ts, received_at, source)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (uid, ev.get("device_id"), ev["table_id"], state, prev_state, people, objects,
         _iso(happened), _iso(now), source),
    )
    if ev.get("device_id"):
        conn.execute(
            """INSERT INTO devices (id, last_seen) VALUES (?, ?)
               ON CONFLICT(id) DO UPDATE SET last_seen = excluded.last_seen""",
            (ev["device_id"], _iso(now)),
        )
    effects: list[str] = []
    if changed and changed_live:
        effects = _camera_effects(conn, ev["table_id"], state, happened)
    out = {"duplicate": False, "changed": changed and changed_live, "table_id": ev["table_id"],
           "state": state, "prev_state": prev_state, "effects": effects}
    if held:
        out["held_for_waiter"] = True
    return out


def _camera_effects(conn: sqlite3.Connection, table_id: str, state: str, happened: datetime) -> list[str]:
    effects = []
    s = active_session(conn, table_id)
    if s:
        if state == "away":
            notify(conn, s["customer_id"], "away", "Your table is marked as away",
                   f"Come back within {settings.away_to_abandon_minutes} min or tap Leave to release it "
                   "and earn seat points.", session_id=s["id"])
            effects.append("away_notice")
        elif state in ("abandoned", "free"):
            started = _p(s["started_at"])
            away_start = away_started(conn, table_id)
            grace = timedelta(minutes=settings.away_to_abandon_minutes)
            if away_start and happened - away_start < grace:
                # The camera releases empty tables fast (5 min), but a checked-in customer keeps the full grace.
                release_at = away_start + grace
                already = row(conn, """SELECT id FROM notifications WHERE session_id = ? AND kind = 'release_pending'
                                       AND created_at >= ?""", (s["id"], _iso(away_start)))
                if not already:
                    notify(conn, s["customer_id"], "release_pending", "Your table will be released soon",
                           f"Come back by {_local_hhmm(release_at)} or tap Leave to release it and earn points.",
                           session_id=s["id"])
                effects.append("release_pending")
            elif state == "abandoned" or happened - started > timedelta(minutes=2):
                end_session(conn, s, "abandoned", fair=False)
                notify(conn, s["customer_id"], "released", "Your table was released",
                       "The camera saw the table empty past the grace period, so it was released "
                       "for other customers.", session_id=s["id"])
                effects.append("session_released")
    if state == "occupied":
        b = current_booking(conn, table_id, happened)
        if b and not b["camera_confirmed"]:
            conn.execute("UPDATE bookings SET camera_confirmed = 1 WHERE id = ?", (b["id"],))
            effects.append("booking_camera_confirmed")
    return effects


def away_started(conn: sqlite3.Connection, table_id: str) -> datetime | None:
    """When the current absence began: the latest 'away' event after the latest 'occupied' one."""
    last_occ = row(conn, "SELECT MAX(id) AS id FROM events WHERE table_id = ? AND state = 'occupied'", (table_id,))
    away = row(conn, """SELECT device_ts FROM events WHERE table_id = ? AND state = 'away' AND id > ?
                        ORDER BY id LIMIT 1""", (table_id, last_occ["id"] or 0))
    return _p(away["device_ts"]) if away else None


# --------------------------------------------------------------------------- stay estimates

def _durations(rs: list[dict]) -> list[float]:
    out = []
    for r in rs:
        a, b = _p(r["started_at"]), _p(r["ended_at"])
        if a and b and b > a:
            out.append((b - a).total_seconds() / 60)
    return out


def typical_stay_minutes(conn: sqlite3.Connection, customer_id: int | None = None) -> float:
    if customer_id is not None:
        mine = _durations(rows(conn, """SELECT started_at, ended_at FROM sessions
                                        WHERE customer_id = ? AND ended_at IS NOT NULL
                                        ORDER BY id DESC LIMIT 10""", (customer_id,)))
        if len(mine) >= 2:
            return statistics.median(mine)
    everyone = _durations(rows(conn, """SELECT started_at, ended_at FROM sessions
                                        WHERE ended_at IS NOT NULL ORDER BY id DESC LIMIT 200"""))
    if len(everyone) >= 3:
        return statistics.median(everyone)
    return float(settings.default_stay_minutes)


# --------------------------------------------------------------------------- table view + prediction

def table_view(conn: sqlite3.Connection, customer_id: int | None = None) -> list[dict]:
    now = _now()
    out = []
    for t in rows(conn, "SELECT id FROM tables WHERE active = 1 ORDER BY length(id), id"):
        out.append(table_status(conn, t["id"], now, customer_id))
    return out


def table_status(conn: sqlite3.Connection, table_id: str, now: datetime | None = None,
                 customer_id: int | None = None) -> dict:
    now = now or _now()
    t = table(conn, table_id)
    cam = row(conn, "SELECT * FROM seat_states WHERE table_id = ?", (table_id,))
    s = active_session(conn, table_id)
    b = current_booking(conn, table_id, now)
    raw_cam_state = cam_state = cam["state"] if cam else "free"
    if cam_state in ("away", "abandoned") and not s and cam and not cam["objects"]:
        # The customer tapped Leave after the camera last changed: the table is really free.
        last = row(conn, """SELECT ended_at, end_reason FROM sessions WHERE table_id = ? AND ended_at IS NOT NULL
                            ORDER BY id DESC LIMIT 1""", (table_id,))
        # Leave tapped before or up to 10 min before the camera noticed the table empty.
        if last and last["end_reason"] == "left" and _p(last["ended_at"]) >= _p(cam["since"]) - timedelta(minutes=10):
            cam_state = "free"
    if cam_state in ("occupied", "away", "abandoned"):
        display = cam_state
    elif s:
        display = "occupied"
    elif b:
        display = "reserved"
    else:
        display = "free"
    free_at = predicted_free_at(conn, table_id, now, display, cam, s, b)
    return {
        "id": t["id"], "name": t["name"], "seats": t["seats"], "features": t["features"], "map": t["map"],
        "camera_state": raw_cam_state, "state": display,
        "people": cam["people"] if cam else 0, "objects": bool(cam["objects"]) if cam else False,
        "state_since": cam["since"] if cam else None,
        "session": ({"id": s["id"], "ends_at": s["ends_at"], "mine": s["customer_id"] == customer_id}
                    if s else None),
        "reserved_until": b["hold_until"] if b else None,
        "reserved_mine": bool(b and b["customer_id"] == customer_id),
        "predicted_free_at": _iso(free_at),
    }


def predicted_free_at(conn, table_id, now, display, cam, s, b) -> datetime:
    soon = now + timedelta(minutes=5)
    if display == "free":
        return now
    if display == "abandoned":
        return now
    if display == "away" and cam:
        return max(_p(cam["since"]) + timedelta(minutes=settings.away_to_abandon_minutes), now + timedelta(minutes=1))
    if display == "reserved" and b:
        return _p(b["start_at"]) + timedelta(minutes=typical_stay_minutes(conn, b["customer_id"]))
    if s:
        ends = _p(s["ends_at"])
        if s["extended_count"] > 0:
            return max(ends, soon)
        est = _p(s["started_at"]) + timedelta(minutes=typical_stay_minutes(conn, s["customer_id"]))
        return max(min(est, ends), soon) if ends > now else soon
    since = _p(cam["since"]) if cam else now
    return max(since + timedelta(minutes=typical_stay_minutes(conn)), soon)


# --------------------------------------------------------------------------- availability + recommendations

def availability(conn: sqlite3.Connection, at: datetime | None, party: int,
                 customer_id: int | None) -> dict:
    now = _now()
    at = at or now
    if at < now - timedelta(minutes=1):
        raise RuleError("That time has already passed.")
    booking_now = at <= now + timedelta(minutes=5)
    stay = timedelta(minutes=typical_stay_minutes(conn, customer_id))
    result = []
    for t in table_view(conn, customer_id):
        item = dict(t)
        if t["seats"] < party:
            item.update(available=False, label="Too small", reason_code="too_small")
            result.append(item)
            continue
        conflict = _booking_conflict(conn, t["id"], at, at + stay)
        free_at = _p(t["predicted_free_at"])
        if conflict:
            item.update(available=False, label="Booked", reason_code="booked")
        elif booking_now:
            if t["state"] == "free":
                item.update(available=True, label="Free now", reason_code="free_now")
            elif free_at <= now + timedelta(minutes=settings.free_soon_window_minutes) and t["state"] != "reserved":
                item.update(available=True, label=f"Free soon (~{_local_hhmm(free_at)})", reason_code="free_soon")
            else:
                item.update(available=False, label="In use", reason_code="in_use")
        else:
            if free_at <= at + timedelta(minutes=5):
                item.update(available=True, label="Free at that time", reason_code="free_then")
            else:
                item.update(available=False, label=f"Likely busy until ~{_local_hhmm(free_at)}",
                            reason_code="busy_then")
        result.append(item)
    ranked = recommend(conn, customer_id, [r for r in result if r["available"]], party, now)
    return {"at": _iso(at), "party": party, "tables": result, "recommended": ranked}


def _booking_conflict(conn, table_id: str, start: datetime, end: datetime) -> dict | None:
    for b in rows(conn, "SELECT * FROM bookings WHERE table_id = ? AND status IN ('held','checked_in')",
                  (table_id,)):
        b_start = _p(b["start_at"])
        b_end = b_start + timedelta(minutes=typical_stay_minutes(conn, b["customer_id"]))
        if b["status"] == "checked_in":
            continue  # a checked-in booking is represented by its session
        if b_start < end and start < b_end:
            return b
    return None


def _local_hhmm(dt: datetime) -> str:
    # Taiwan time for labels (UTC+8); the website shows its own local times from ISO values.
    return (dt + timedelta(hours=8)).strftime("%H:%M")


def recommend(conn: sqlite3.Connection, customer_id: int | None, candidates: list[dict], party: int,
              now: datetime) -> list[dict]:
    history = rows(conn, """SELECT table_id, features FROM visits WHERE customer_id = ?
                            ORDER BY id DESC LIMIT 30""", (customer_id,)) if customer_id else []
    table_counts: dict[str, int] = {}
    feature_counts: dict[str, int] = {}
    for h in history:
        table_counts[h["table_id"]] = table_counts.get(h["table_id"], 0) + 1
        for f in json.loads(h["features"]):
            feature_counts[f] = feature_counts.get(f, 0) + 1
    popularity = {r["table_id"]: r["n"] for r in rows(
        conn, "SELECT table_id, COUNT(*) AS n FROM sessions GROUP BY table_id")}
    max_pop = max(popularity.values()) if popularity else 0
    n_hist = max(len(history), 1)

    scored = []
    for t in candidates:
        score = 0.0
        reasons = []
        if t["reason_code"] in ("free_now", "free_then"):
            score += 3
        elif t["reason_code"] == "free_soon":
            mins = max(0.0, (_p(t["predicted_free_at"]) - now).total_seconds() / 60)
            score += 2 - min(mins / 30, 1.5)
        visits = table_counts.get(t["id"], 0)
        if visits:
            score += min(visits, 5) * 0.8
            if visits >= 2:
                reasons.append("Your usual table")
        liked = [f for f in t["features"] if feature_counts.get(f, 0) / n_hist >= 0.5]
        score += sum(feature_counts.get(f, 0) / n_hist for f in t["features"]) * 1.5
        if liked and not (visits >= 2):
            reasons.append(f"You often pick {liked[0]} seats")
        if not history and max_pop:
            pop = popularity.get(t["id"], 0) / max_pop
            score += pop
            if pop >= 0.75:
                reasons.append("Popular with other customers")
        extra = t["seats"] - party
        if extra == 0:
            score += 1
            reasons.append("Right size for your group")
        elif extra > 1:
            score -= 0.4 * (extra - 1)
        if t["reason_code"] == "free_soon":
            reasons.append(t["label"])
        scored.append({"id": t["id"], "name": t["name"], "score": round(score, 2),
                       "label": t["label"], "reason": reasons[0] if reasons else t["label"],
                       "reasons": reasons})
    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored


# --------------------------------------------------------------------------- customers / auth

def request_login_code(conn: sqlite3.Connection, contact: str) -> str:
    contact = contact.strip().lower()
    if len(contact) < 4:
        raise RuleError("Enter an email or phone number.")
    code = f"{secrets.randbelow(1_000_000):06d}"
    conn.execute(
        """INSERT INTO login_codes (contact, code, expires_at) VALUES (?, ?, ?)
           ON CONFLICT(contact) DO UPDATE SET code = excluded.code, expires_at = excluded.expires_at""",
        (contact, code, _iso(_now() + timedelta(minutes=10))),
    )
    return code


def verify_login_code(conn: sqlite3.Connection, contact: str, code: str, name: str | None = None) -> dict:
    contact = contact.strip().lower()
    lc = row(conn, "SELECT * FROM login_codes WHERE contact = ?", (contact,))
    if not lc or lc["code"] != code.strip() or _p(lc["expires_at"]) < _now():
        raise RuleError("That code is wrong or expired.", 401)
    conn.execute("DELETE FROM login_codes WHERE contact = ?", (contact,))
    c = row(conn, "SELECT * FROM customers WHERE contact = ?", (contact,))
    if not c:
        conn.execute("INSERT INTO customers (contact, display_name, created_at) VALUES (?, ?, ?)",
                     (contact, name or contact.split("@")[0], _iso(_now())))
        c = row(conn, "SELECT * FROM customers WHERE contact = ?", (contact,))
    token = secrets.token_urlsafe(24)
    conn.execute("INSERT INTO auth_tokens (token, customer_id, created_at) VALUES (?, ?, ?)",
                 (token, c["id"], _iso(_now())))
    return {"token": token, "customer": c}


# ---- accounts with email + password (customers choose their own password)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PW_MIN, PW_MAX, PW_ROUNDS = 6, 128, 200_000


def normalize_email(email: str) -> str:
    email = (email or "").strip().lower()
    if not EMAIL_RE.match(email) or len(email) > 254:
        raise RuleError("Enter a valid email address.")
    return email


def hash_password(password: str, salt: bytes | None = None, rounds: int = PW_ROUNDS) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
    return f"pbkdf2_sha256${rounds}${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str | None) -> bool:
    try:
        algo, rounds, salt, digest = (stored or "").split("$")
        if algo != "pbkdf2_sha256":
            return False
        test = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(test.hex(), digest)
    except (ValueError, TypeError):
        return False


def _new_token(conn: sqlite3.Connection, customer_id: int) -> str:
    token = secrets.token_urlsafe(24)
    conn.execute("INSERT INTO auth_tokens (token, customer_id, created_at) VALUES (?, ?, ?)",
                 (token, customer_id, _iso(_now())))
    return token


def create_account(conn: sqlite3.Connection, email: str, password: str, name: str | None = None) -> dict:
    email = normalize_email(email)
    if not (PW_MIN <= len(password or "") <= PW_MAX):
        raise RuleError(f"Choose a password of at least {PW_MIN} characters.")
    if row(conn, "SELECT id FROM customers WHERE contact = ?", (email,)):
        raise RuleError("There's already an account with this email. Log in instead.", 409)
    name = " ".join((name or "").split())[:30] or email.split("@")[0]
    cid = conn.execute("INSERT INTO customers (contact, display_name, created_at, password_hash) VALUES (?, ?, ?, ?)",
                       (email, name, _iso(_now()), hash_password(password))).lastrowid
    c = row(conn, "SELECT * FROM customers WHERE id = ?", (cid,))
    return {"token": _new_token(conn, cid), "customer": c}


def password_login(conn: sqlite3.Connection, email: str, password: str) -> dict:
    c = row(conn, "SELECT * FROM customers WHERE contact = ?", ((email or "").strip().lower(),))
    if not c or not check_password(password or "", c.get("password_hash")):
        raise RuleError("Wrong email or password.", 401)
    return {"token": _new_token(conn, c["id"]), "customer": c}


def customer_by_token(conn: sqlite3.Connection, token: str | None) -> dict | None:
    if not token:
        return None
    return row(conn, """SELECT c.* FROM auth_tokens a JOIN customers c ON c.id = a.customer_id
                        WHERE a.token = ?""", (token,))


# --------------------------------------------------------------------------- fair share + points

def fair_share(conn: sqlite3.Connection, customer_id: int) -> dict:
    done = rows(conn, """SELECT fair FROM sessions WHERE customer_id = ? AND ended_at IS NOT NULL
                         ORDER BY id DESC LIMIT 20""", (customer_id,))
    n = len(done)
    fair_n = sum(1 for d in done if d["fair"])
    no_shows = row(conn, """SELECT COUNT(*) AS n FROM (SELECT status FROM bookings WHERE customer_id = ?
                            ORDER BY id DESC LIMIT 5) WHERE status = 'no_show'""", (customer_id,))["n"]
    c = row(conn, "SELECT streak FROM customers WHERE id = ?", (customer_id,))
    score = round(fair_n / n, 2) if n else None
    trusted = n >= 5 and score is not None and score >= 0.8 and no_shows == 0
    early = (c["streak"] if c else 0) >= 5
    return {
        "sessions": n, "fair_sessions": fair_n, "score": score, "no_shows_recent": no_shows,
        "trusted": trusted, "streak": c["streak"] if c else 0,
        "booking_days_ahead": settings.booking_days_ahead_streak if early else settings.booking_days_ahead,
        "hold_minutes": settings.booking_hold_minutes_trusted if trusted else settings.booking_hold_minutes,
    }


def award(conn: sqlite3.Connection, customer_id: int, delta: int, reason: str, session_id: int | None) -> None:
    conn.execute("INSERT INTO points_ledger (customer_id, delta, reason, session_id, created_at) VALUES (?,?,?,?,?)",
                 (customer_id, delta, reason, session_id, _iso(_now())))
    conn.execute("UPDATE customers SET points = points + ? WHERE id = ?", (delta, customer_id))


def end_session(conn: sqlite3.Connection, s: dict, reason: str, fair: bool | None) -> None:
    """fair=True/False updates the streak; fair=None (staff action) leaves it alone."""
    conn.execute("UPDATE sessions SET ended_at = ?, end_reason = ?, fair = ? WHERE id = ? AND ended_at IS NULL",
                 (_iso(_now()), reason, None if fair is None else (1 if fair else 0), s["id"]))
    if fair is None:
        return
    if fair:
        conn.execute("UPDATE customers SET streak = streak + 1 WHERE id = ?", (s["customer_id"],))
    else:
        conn.execute("UPDATE customers SET streak = 0 WHERE id = ?", (s["customer_id"],))


# --------------------------------------------------------------------------- sessions

def checkin(conn: sqlite3.Connection, customer: dict, table_id: str, party: int = 1) -> dict:
    t = table(conn, table_id)
    now = _now()
    mine = customer_active_session(conn, customer["id"])
    if mine:
        if mine["table_id"] == table_id:
            return mine
        raise RuleError(f"You are already checked in at {mine['table_id']}. Tap Leave there first.", 409)
    other = active_session(conn, table_id)
    if other:
        raise RuleError("Someone is already checked in at this table.", 409)
    b = current_booking(conn, table_id, now)
    booking_id = None
    if b:
        if b["customer_id"] != customer["id"]:
            raise RuleError("This table is reserved for another customer right now.", 409)
        booking_id = b["id"]
        party = max(party, b["party_size"])
        conn.execute("UPDATE bookings SET status = 'checked_in' WHERE id = ?", (b["id"],))
    if party > t["seats"]:
        raise RuleError(f"This table seats {t['seats']}.", 400)
    ends = now + timedelta(minutes=settings.session_minutes)
    cur = conn.execute(
        """INSERT INTO sessions (table_id, customer_id, booking_id, party_size, started_at, ends_at, last_reminder)
           VALUES (?, ?, ?, ?, ?, ?, '')""",
        (table_id, customer["id"], booking_id, party, _iso(now), _iso(ends)),
    )
    return row(conn, "SELECT * FROM sessions WHERE id = ?", (cur.lastrowid,))


def _own_session(conn, customer: dict, session_id: int) -> dict:
    s = row(conn, "SELECT * FROM sessions WHERE id = ?", (session_id,))
    if not s or s["customer_id"] != customer["id"]:
        raise RuleError("Session not found.", 404)
    if s["ended_at"]:
        raise RuleError("This session has already ended.", 409)
    return s


def extend(conn: sqlite3.Connection, customer: dict, session_id: int, item: str) -> dict:
    s = _own_session(conn, customer, session_id)
    if item not in EXTENSION_ITEMS:
        raise RuleError(f"Pick one of: {', '.join(EXTENSION_ITEMS)}")
    name, price = EXTENSION_ITEMS[item]
    now = _now()
    conn.execute("INSERT INTO purchases (session_id, item, amount_twd, created_at) VALUES (?, ?, ?, ?)",
                 (s["id"], name, price, _iso(now)))
    new_end = max(_p(s["ends_at"]), now) + timedelta(minutes=settings.extension_minutes)
    conn.execute("""UPDATE sessions SET ends_at = ?, extended_count = extended_count + 1,
                    last_reminder = '' WHERE id = ?""", (_iso(new_end), s["id"]))
    return row(conn, "SELECT * FROM sessions WHERE id = ?", (s["id"],))


def leave(conn: sqlite3.Connection, customer: dict, session_id: int) -> dict:
    s = _own_session(conn, customer, session_id)
    now = _now()
    on_time = now <= _p(s["ends_at"]) + timedelta(minutes=10)
    earned = []
    if on_time:
        award(conn, customer["id"], POINTS["left_on_time"], "Left on time", s["id"])
        earned.append(("Left on time", POINTS["left_on_time"]))
        if s["reminded_at"] and now - _p(s["reminded_at"]) <= timedelta(minutes=15):
            award(conn, customer["id"], POINTS["released_after_reminder"], "Released after a reminder", s["id"])
            earned.append(("Released after a reminder", POINTS["released_after_reminder"]))
    else:
        award(conn, customer["id"], POINTS["released_late"], "Released your seat", s["id"])
        earned.append(("Released your seat", POINTS["released_late"]))
    end_session(conn, s, "left", fair=on_time)
    return {"session_id": s["id"], "fair": on_time,
            "earned": [{"reason": r, "points": p} for r, p in earned],
            "total": sum(p for _, p in earned)}


# --------------------------------------------------------------------------- bookings

def create_booking(conn: sqlite3.Connection, customer: dict, table_id: str, start_at: datetime,
                   party: int) -> dict:
    t = table(conn, table_id)
    now = _now()
    fs = fair_share(conn, customer["id"])
    if start_at < now - timedelta(minutes=1):
        raise RuleError("That time has already passed.")
    if start_at > now + timedelta(days=fs["booking_days_ahead"]):
        raise RuleError(f"You can book up to {fs['booking_days_ahead']} days ahead. "
                        "A fair-share streak of 5 unlocks 7 days.")
    if party > t["seats"]:
        raise RuleError(f"This table seats {t['seats']}.")
    for b in rows(conn, "SELECT * FROM bookings WHERE customer_id = ? AND status = 'held'", (customer["id"],)):
        if abs((_p(b["start_at"]) - start_at).total_seconds()) < 2 * 3600:
            raise RuleError("You already have a booking around that time.", 409)
    avail = availability(conn, start_at, party, customer["id"])
    match = next((x for x in avail["tables"] if x["id"] == table_id), None)
    if not match or not match["available"]:
        raise RuleError(f"{t['name']} isn't available then ({match['label'] if match else 'unknown'}).", 409)
    start = max(start_at, now)
    hold_until = start + timedelta(minutes=fs["hold_minutes"])
    cur = conn.execute(
        """INSERT INTO bookings (customer_id, table_id, party_size, start_at, hold_until, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (customer["id"], table_id, party, _iso(start), _iso(hold_until), _iso(now)),
    )
    return row(conn, "SELECT * FROM bookings WHERE id = ?", (cur.lastrowid,))


def cancel_booking(conn: sqlite3.Connection, customer: dict, booking_id: int) -> dict:
    b = row(conn, "SELECT * FROM bookings WHERE id = ?", (booking_id,))
    if not b or b["customer_id"] != customer["id"]:
        raise RuleError("Booking not found.", 404)
    if b["status"] != "held":
        raise RuleError("Only a held booking can be cancelled.", 409)
    conn.execute("UPDATE bookings SET status = 'cancelled' WHERE id = ?", (booking_id,))
    return row(conn, "SELECT * FROM bookings WHERE id = ?", (booking_id,))


# --------------------------------------------------------------------------- periodic jobs

def tick(conn: sqlite3.Connection) -> list[str]:
    """Reminders, no-shows and expiries. Runs every few seconds; safe to run repeatedly."""
    now = _now()
    changes: list[str] = []
    before = timedelta(minutes=settings.reminder_before_minutes)
    for s in rows(conn, "SELECT * FROM sessions WHERE ended_at IS NULL"):
        ends = _p(s["ends_at"])
        stage = s["last_reminder"] or ""
        new_stage = None
        if now >= ends + timedelta(minutes=15) and stage != "overdue":
            new_stage = ("overdue", "Please release your table",
                         "Other customers are waiting. Tap Leave to release it, or extend with a purchase.")
        elif ends <= now < ends + timedelta(minutes=15) and stage not in ("due", "overdue"):
            new_stage = ("due", "Your time is up",
                         f"Extend +{settings.extension_minutes} min with a purchase, or tap Leave to earn "
                         f"{POINTS['left_on_time'] + POINTS['released_after_reminder']} seat points.")
        elif ends - before <= now < ends and stage == "":
            new_stage = ("soon", f"{settings.reminder_before_minutes} minutes left",
                         f"Leave on time to earn {POINTS['left_on_time']} seat points, or extend with a purchase.")
        if new_stage:
            kind, title, body = new_stage
            conn.execute("UPDATE sessions SET last_reminder = ?, reminded_at = ? WHERE id = ?",
                         (kind, _iso(now), s["id"]))
            notify(conn, s["customer_id"], f"reminder_{kind}", title, body, session_id=s["id"])
            changes.append(f"reminder:{s['id']}:{kind}")
        cam = row(conn, "SELECT * FROM seat_states WHERE table_id = ?", (s["table_id"],))
        if cam and cam["state"] in ("free", "abandoned") and _p(cam["since"]) >= _p(s["started_at"]):
            away_start = away_started(conn, s["table_id"])
            if away_start and now - away_start >= timedelta(minutes=settings.away_to_abandon_minutes):
                end_session(conn, s, "abandoned", fair=False)
                notify(conn, s["customer_id"], "released", "Your table was released",
                       "You were away past the grace period, so the table was released for other customers.",
                       session_id=s["id"])
                changes.append(f"released:{s['id']}")
                continue
        if now >= ends + timedelta(minutes=30) and cam and cam["state"] in ("free", "abandoned"):
            end_session(conn, s, "expired", fair=False)
            changes.append(f"expired:{s['id']}")
    for b in rows(conn, "SELECT * FROM bookings WHERE status = 'held'"):
        start, hold = _p(b["start_at"]), _p(b["hold_until"])
        if now > hold:
            conn.execute("UPDATE bookings SET status = 'no_show' WHERE id = ?", (b["id"],))
            conn.execute("UPDATE customers SET streak = 0 WHERE id = ?", (b["customer_id"],))
            notify(conn, b["customer_id"], "no_show", "Booking released",
                   "You didn't check in during the hold time, so the table was released.", booking_id=b["id"])
            changes.append(f"no_show:{b['id']}")
        elif start - timedelta(minutes=15) <= now < start:
            sent = row(conn, "SELECT id FROM notifications WHERE booking_id = ? AND kind = 'booking_soon'", (b["id"],))
            if not sent:
                notify(conn, b["customer_id"], "booking_soon", "Your table is almost ready",
                       f"Check in with the table QR code by {_local_hhmm(hold)}.", booking_id=b["id"])
                changes.append(f"booking_soon:{b['id']}")
    if tips.match_logs(conn, now):            # step 15: flag phone logs that never got a camera visit
        changes.append("tips")
    for tid in tips.release_holds(conn, now):  # waiter holds that a customer or the clock has ended
        changes.append(f"hold_released:{tid}")
    return changes


# --------------------------------------------------------------------------- staff

def staff_clear_table(conn: sqlite3.Connection, table_id: str) -> dict:
    """Staff removed left items / reset the table: mark it free and end any session without penalty."""
    table(conn, table_id)
    now = _now()
    s = active_session(conn, table_id)
    if s:
        end_session(conn, s, "staff_cleared", fair=None)
        notify(conn, s["customer_id"], "staff_cleared", "Your table was reset by staff",
               "If you're still here, scan the table QR code again.", session_id=s["id"])
    cur = row(conn, "SELECT state FROM seat_states WHERE table_id = ?", (table_id,))
    conn.execute("UPDATE seat_states SET state = 'free', people = 0, objects = 0, since = ?, updated_at = ? "
                 "WHERE table_id = ?", (_iso(now), _iso(now), table_id))
    conn.execute("""INSERT INTO events (table_id, state, prev_state, device_ts, received_at, source)
                    VALUES (?, 'free', ?, ?, ?, 'staff')""", (table_id, cur["state"] if cur else None, _iso(now), _iso(now)))
    return {"table_id": table_id, "ended_session": s["id"] if s else None}


def staff_end_session(conn: sqlite3.Connection, session_id: int) -> dict:
    s = row(conn, "SELECT * FROM sessions WHERE id = ? AND ended_at IS NULL", (session_id,))
    if not s:
        raise RuleError("No active session with that id.", 404)
    end_session(conn, s, "staff_ended", fair=None)
    return {"session_id": session_id, "table_id": s["table_id"]}


CAMERA_OFFLINE_SECONDS = 180


def camera_health(conn: sqlite3.Connection) -> dict:
    """Online = any camera reported in the last 3 minutes (heartbeat is every 60 s)."""
    devs = rows(conn, "SELECT id, last_seen FROM devices WHERE id != 'fake-cam' ORDER BY last_seen DESC")
    if not devs:
        fake = row(conn, "SELECT last_seen FROM devices WHERE id = 'fake-cam'")
        return {"known": bool(fake), "online": bool(fake), "last_seen": fake["last_seen"] if fake else None,
                "fake": bool(fake)}
    last = _p(devs[0]["last_seen"])
    return {"known": True, "online": (_now() - last).total_seconds() <= CAMERA_OFFLINE_SECONDS,
            "last_seen": devs[0]["last_seen"], "fake": False}


def me(conn: sqlite3.Connection, customer: dict) -> dict:
    c = row(conn, "SELECT * FROM customers WHERE id = ?", (customer["id"],))
    s = customer_active_session(conn, c["id"])
    bookings = rows(conn, """SELECT b.*, t.name AS table_name FROM bookings b JOIN tables t ON t.id = b.table_id
                             WHERE b.customer_id = ? AND b.status = 'held' ORDER BY b.start_at""", (c["id"],))
    ledger = rows(conn, "SELECT delta, reason, created_at FROM points_ledger WHERE customer_id = ? "
                        "ORDER BY id DESC LIMIT 10", (c["id"],))
    nxt = next((r for r in sorted(REWARDS, key=lambda r: r["points"]) if r["points"] > c["points"]), None)
    return {
        "customer": {"id": c["id"], "name": c["display_name"], "contact": c["contact"]},
        "points": c["points"], "streak": c["streak"], "fair_share": fair_share(conn, c["id"]),
        "active_session": s, "bookings": bookings, "recent_points": ledger,
        "rewards": REWARDS, "next_reward": nxt,
    }


# --------------------------------------------------------------------------- room layout

def apply_layout(conn: sqlite3.Connection, active_ids: list[str]) -> dict:
    """After a new room layout: tables start free; sessions/bookings on removed tables end without penalty."""
    now = _iso(_now())
    for tid in active_ids:
        conn.execute("""INSERT INTO seat_states (table_id, state, since, updated_at) VALUES (?, 'free', ?, ?)
                        ON CONFLICT(table_id) DO UPDATE SET state='free', people=0, objects=0, since=?, updated_at=?""",
                     (tid, now, now, now, now))
    marks = ",".join("?" * len(active_ids)) or "NULL"
    ended = cancelled = 0
    for s in rows(conn, f"SELECT * FROM sessions WHERE ended_at IS NULL AND table_id NOT IN ({marks})", tuple(active_ids)):
        end_session(conn, s, "table_removed", fair=None)
        notify(conn, s["customer_id"], "released", "Your table changed",
               "The café changed its table layout, so your check-in ended (no effect on your points).", session_id=s["id"])
        ended += 1
    for b in rows(conn, f"SELECT * FROM bookings WHERE status = 'held' AND table_id NOT IN ({marks})", tuple(active_ids)):
        conn.execute("UPDATE bookings SET status = 'cancelled' WHERE id = ?", (b["id"],))
        notify(conn, b["customer_id"], "booking_cancelled", "Booking cancelled",
               "That table is no longer in the café's layout. Please book another table.", booking_id=b["id"])
        cancelled += 1
    return {"sessions_ended": ended, "bookings_cancelled": cancelled}
