"""Tip recommendation system (step 15).

Waiters wear an orange shirt. The camera video tells *that* a waiter stopped at a table (a "visit", see
waiters.py); the waiter's own phone log tells *who* it was and *what* they did (duty numbers 1-9). A phone log
counts when a camera visit at the same table is within ±TIP_MATCH_MINUTES (3 min) of it; a log with no camera
visit is flagged, doesn't count, and the admin can count it or dismiss it.

At checkout the customer sees who served them, the duties in words and a suggested tip:

    base 10%
    +1% for each confirmed extra-effort duty (4 refill, 8 special request, 9 fix a problem), at most +5%
    +2% if the first visit came within 3 min of check-in, -2% if it took more than 10 min
    kept between 5% and 20%, rounded

plus the nearest round options below and above and a custom amount. The customer leaves a tip and a short
review (1-5 stars, quick tags, a comment). Every checkout is one row of training data; from
TIP_MODEL_MIN_ROWS (30) rows on, a small linear regression re-weights the formula from what customers really
leave. Tipping is always optional.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import json
import sqlite3
import time
from datetime import datetime, timedelta

from . import clock, waiters
from .config import settings
from .db import row, rows

DUTIES = {
    1: "Serve water", 2: "Take order", 3: "Serve food / drinks", 4: "Refill drink", 5: "Clear plates",
    6: "Clean / reset table", 7: "Bring bill / payment", 8: "Special request", 9: "Fix a problem / complaint",
}
# What the customer reads at checkout
DUTY_WORDS = {
    1: "Served water", 2: "Took your order", 3: "Served your food and drinks", 4: "Refilled your drink",
    5: "Cleared your plates", 6: "Cleaned your table", 7: "Brought the bill", 8: "Handled a special request",
    9: "Fixed a problem",
}
EXTRA_DUTIES = (4, 8, 9)
TAGS = ("Friendly", "Fast", "Attentive", "Slow", "Forgot something")
LADDER = (5, 8, 10, 12, 15, 18, 20)
BASE, PER_EXTRA, MAX_EXTRA, QUICK, SLOW = 10.0, 1.0, 5, 2.0, -2.0
QUICK_MIN, SLOW_MIN = 3, 10
TIP_MIN, TIP_MAX = 5, 20
FORMULA = {"base": BASE, "extra": PER_EXTRA, "quick": QUICK, "slow": SLOW}

SCHEMA = """
CREATE TABLE IF NOT EXISTS waiters (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT UNIQUE NOT NULL,
    pin         TEXT NOT NULL,                 -- 4-6 digits, set by the admin
    active      INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL
);

-- A waiter stopping at a table, seen by the camera (or sent by the fake camera).
CREATE TABLE IF NOT EXISTS waiter_visits (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    uid         TEXT UNIQUE,
    table_id    TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    ended_at    TEXT,                          -- NULL while the waiter is still there
    waiter_id   INTEGER REFERENCES waiters(id),-- filled in when a phone log matches
    status      TEXT NOT NULL DEFAULT 'ok',    -- ok | cancelled (a seated customer in orange)
    source      TEXT NOT NULL DEFAULT 'camera'
);
CREATE INDEX IF NOT EXISTS idx_visits_table ON waiter_visits(table_id, started_at);

-- What a waiter tapped on the phone: table + duty numbers.
CREATE TABLE IF NOT EXISTS duty_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    waiter_id   INTEGER NOT NULL REFERENCES waiters(id),
    table_id    TEXT NOT NULL,
    duties      TEXT NOT NULL,                 -- JSON list of numbers 1-9
    logged_at   TEXT NOT NULL,
    visit_id    INTEGER REFERENCES waiter_visits(id),
    status      TEXT NOT NULL DEFAULT 'pending', -- pending | confirmed | flagged | counted | dismissed
    reason      TEXT,                          -- why flagged: no_visit | camera_off
    client_id   TEXT UNIQUE,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_logs_table ON duty_logs(table_id, logged_at);

-- One row per checkout = one row of training data.
CREATE TABLE IF NOT EXISTS tip_checkouts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id      INTEGER UNIQUE NOT NULL,
    customer_id     INTEGER NOT NULL,
    table_id        TEXT NOT NULL,
    waiter_id       INTEGER,                   -- who gets the tip (most confirmed visits)
    shares          TEXT NOT NULL DEFAULT '[]',-- [{"waiter_id","name","share"}] if more than one waiter served
    confirmed_visits INTEGER NOT NULL DEFAULT 0,
    duties          TEXT NOT NULL DEFAULT '[]',
    extra_duties    INTEGER NOT NULL DEFAULT 0,
    first_visit_min REAL,
    flagged_logs    INTEGER NOT NULL DEFAULT 0,
    formula_pct     INTEGER,
    suggested_pct   INTEGER,
    suggested_by    TEXT,                      -- formula | model
    bill_twd        INTEGER,
    tip_pct         REAL,
    tip_twd         INTEGER NOT NULL DEFAULT 0,
    stars           INTEGER,
    tags            TEXT NOT NULL DEFAULT '[]',
    comment         TEXT,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tip_model (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    trained_at  TEXT NOT NULL,
    rows        INTEGER NOT NULL,
    weights     TEXT NOT NULL,                 -- {"base","extra","quick","slow"}
    formula_gap REAL,                          -- mean |formula - tip left|, percentage points
    learned_gap REAL
);

-- A table where the board saw "someone" but the server saw only a waiter: the live seat state is kept.
CREATE TABLE IF NOT EXISTS waiter_holds (
    table_id     TEXT PRIMARY KEY,
    since        TEXT NOT NULL,
    live_state   TEXT NOT NULL,                -- what the website kept showing
    device_state TEXT NOT NULL,                -- what the board says now
    people       INTEGER NOT NULL DEFAULT 0,
    objects      INTEGER NOT NULL DEFAULT 0
);
"""


class TipError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message, self.status = message, status


def _now() -> datetime:
    return clock.now()


def _iso(dt):
    return clock.iso(dt)


def _p(v):
    return clock.parse(v)


def _local_day_start(now: datetime) -> datetime:
    """Midnight in Taiwan (UTC+8), as UTC."""
    local = now + timedelta(hours=8)
    return local.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(hours=8)


# --------------------------------------------------------------------------- waiters + login

def _key() -> bytes:
    return hashlib.sha256(f"{settings.staff_password}:{settings.device_key}:seatsaver-waiter".encode()).digest()


def make_token(waiter_id: int, hours: int = 14) -> str:
    body = f"{waiter_id}.{int(time.time()) + 3600 * hours}"
    sig = hmac.new(_key(), body.encode(), hashlib.sha256).digest()[:18]
    return body + "." + base64.urlsafe_b64encode(sig).decode().rstrip("=")


def token_waiter_id(token: str | None) -> int | None:
    if not token or token.count(".") != 2:
        return None
    wid, exp, sig = token.split(".")
    if not wid.isdigit() or not exp.isdigit() or int(exp) < time.time():
        return None
    want = hmac.new(_key(), f"{wid}.{exp}".encode(), hashlib.sha256).digest()[:18]
    if not hmac.compare_digest(base64.urlsafe_b64encode(want).decode().rstrip("="), sig):
        return None
    return int(wid)


def waiter_by_token(conn, token: str | None) -> dict | None:
    wid = token_waiter_id(token)
    if wid is None:
        return None
    return row(conn, "SELECT id, name, active FROM waiters WHERE id = ? AND active = 1", (wid,))


def create_waiter(conn, name: str, pin: str) -> dict:
    name = " ".join(name.split())[:30]
    if not name:
        raise TipError("Enter the waiter's name.")
    if not (pin.isdigit() and 4 <= len(pin) <= 6):
        raise TipError("The PIN must be 4-6 digits.")
    old = row(conn, "SELECT * FROM waiters WHERE name = ? COLLATE NOCASE", (name,))
    if old:
        conn.execute("UPDATE waiters SET pin = ?, active = 1 WHERE id = ?", (pin, old["id"]))
        wid = old["id"]
    else:
        wid = conn.execute("INSERT INTO waiters (name, pin, created_at) VALUES (?, ?, ?)",
                           (name, pin, _iso(_now()))).lastrowid
    return row(conn, "SELECT id, name, active FROM waiters WHERE id = ?", (wid,))


def set_waiter_active(conn, waiter_id: int, active: bool) -> dict:
    conn.execute("UPDATE waiters SET active = ? WHERE id = ?", (1 if active else 0, waiter_id))
    w = row(conn, "SELECT id, name, active FROM waiters WHERE id = ?", (waiter_id,))
    if not w:
        raise TipError("No such waiter.", 404)
    return w


def waiter_login(conn, name: str, pin: str) -> dict:
    w = row(conn, "SELECT * FROM waiters WHERE name = ? COLLATE NOCASE AND active = 1", (" ".join(name.split()),))
    if not w or not hmac.compare_digest(w["pin"], pin.strip()):
        raise TipError("Wrong name or PIN.", 401)
    return {"token": make_token(w["id"]), "waiter": {"id": w["id"], "name": w["name"]}}


def list_waiters(conn) -> list[dict]:
    return rows(conn, "SELECT id, name, active, created_at FROM waiters ORDER BY active DESC, name")


# --------------------------------------------------------------------------- camera visits

def camera_active() -> bool:
    """Is the server's waiter detector looking at the camera right now? Set by the runner in main.py."""
    return time.time() - STATUS.get("last_frame", 0) < 30


STATUS: dict = {"last_frame": 0.0, "running": False, "message": "not started", "fps": 0.0, "people": []}


def visit_start(conn, table_id: str, started: datetime, uid: str, source: str = "camera") -> dict | None:
    known = row(conn, "SELECT id FROM tables WHERE id = ? AND active = 1", (table_id,))
    if not known:
        return None
    if not row(conn, "SELECT id FROM waiter_visits WHERE uid = ?", (uid,)):
        conn.execute("INSERT INTO waiter_visits (uid, table_id, started_at, source) VALUES (?, ?, ?, ?)",
                     (uid, table_id, _iso(started), source))
    match_logs(conn)
    return row(conn, "SELECT * FROM waiter_visits WHERE uid = ?", (uid,))


def visit_end(conn, uid: str, ended: datetime) -> None:
    conn.execute("UPDATE waiter_visits SET ended_at = ? WHERE uid = ? AND ended_at IS NULL", (_iso(ended), uid))
    match_logs(conn)


def visit_cancel(conn, uid: str) -> None:
    """The 'waiter' sat down for minutes: a customer in orange. Their visit and its matches don't count."""
    v = row(conn, "SELECT id FROM waiter_visits WHERE uid = ?", (uid,))
    if not v:
        return
    conn.execute("UPDATE waiter_visits SET status = 'cancelled', ended_at = COALESCE(ended_at, ?) WHERE id = ?",
                 (_iso(_now()), v["id"]))
    conn.execute("UPDATE duty_logs SET status = 'pending', visit_id = NULL WHERE visit_id = ? AND status = 'confirmed'",
                 (v["id"],))
    match_logs(conn)


def add_visit(conn, table_id: str, started: datetime, ended: datetime | None, uid: str, source: str) -> dict:
    """A whole visit at once (fake camera, tests)."""
    v = visit_start(conn, table_id, started, uid, source)
    if v is None:
        raise TipError(f"Unknown table {table_id}", 404)
    if ended:
        visit_end(conn, uid, ended)
    return row(conn, "SELECT * FROM waiter_visits WHERE uid = ?", (uid,))


# --------------------------------------------------------------------------- phone logs + matching

def add_log(conn, waiter: dict, table_id: str, duties: list[int], at: datetime | None = None,
            client_id: str | None = None) -> dict:
    if client_id:
        old = row(conn, "SELECT * FROM duty_logs WHERE client_id = ?", (client_id,))
        if old:
            return _log_out(old) | {"duplicate": True}
    if not row(conn, "SELECT id FROM tables WHERE id = ? AND active = 1", (table_id,)):
        raise TipError(f"Unknown table {table_id}", 404)
    clean = [int(d) for d in duties if str(d).isdigit() and int(d) in DUTIES]
    if not clean or len(clean) != len(duties) or len(clean) > 12:
        raise TipError("Pick one or more duty numbers from 1 to 9.")
    now = _now()
    at = at or now
    if at > now + timedelta(minutes=1) or at < now - timedelta(hours=2):
        at = now   # a phone with a wrong clock, or a very old queued tap: use the arrival time
    cur = conn.execute(
        "INSERT INTO duty_logs (waiter_id, table_id, duties, logged_at, client_id, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (waiter["id"], table_id, json.dumps(clean), _iso(at), client_id, _iso(now)))
    match_logs(conn)
    return _log_out(row(conn, "SELECT * FROM duty_logs WHERE id = ?", (cur.lastrowid,)))


def _log_out(lg: dict) -> dict:
    out = dict(lg)
    out["duties"] = json.loads(lg["duties"])
    out["duty_names"] = [DUTIES[d] for d in out["duties"]]
    out.pop("client_id", None)
    return out


def match_logs(conn, now: datetime | None = None) -> int:
    """Pair pending phone logs with camera visits; flag the ones whose window passed with no visit."""
    now = now or _now()
    win = timedelta(minutes=settings.tip_match_minutes)
    changed = 0
    for lg in rows(conn, "SELECT * FROM duty_logs WHERE status = 'pending' ORDER BY logged_at"):
        at = _p(lg["logged_at"])
        best, best_d = None, None
        for v in rows(conn, """SELECT * FROM waiter_visits WHERE table_id = ? AND status = 'ok'
                               AND started_at <= ? AND (waiter_id IS NULL OR waiter_id = ?)""",
                      (lg["table_id"], _iso(at + win), lg["waiter_id"])):
            start = _p(v["started_at"])
            end = _p(v["ended_at"]) if v["ended_at"] else now
            if not (start - win <= at <= end + win):
                continue
            d = 0.0 if start <= at <= end else min(abs((at - start).total_seconds()), abs((at - end).total_seconds()))
            # Prefer a visit already linked to this waiter, then the nearest one.
            key = (0 if v["waiter_id"] == lg["waiter_id"] else 1, d)
            if best is None or key < best_d:
                best, best_d = v, key
        if best:
            conn.execute("UPDATE duty_logs SET status = 'confirmed', visit_id = ?, reason = NULL WHERE id = ?",
                         (best["id"], lg["id"]))
            conn.execute("UPDATE waiter_visits SET waiter_id = ? WHERE id = ? AND waiter_id IS NULL",
                         (lg["waiter_id"], best["id"]))
            changed += 1
        elif at + win < now:
            open_visit = row(conn, """SELECT id FROM waiter_visits WHERE table_id = ? AND status = 'ok'
                                      AND ended_at IS NULL AND started_at <= ?""", (lg["table_id"], _iso(at + win)))
            if open_visit:
                continue   # matched on the next pass (it belongs to another waiter or is still open)
            conn.execute("UPDATE duty_logs SET status = 'flagged', reason = ? WHERE id = ?",
                         ("no_visit" if camera_active() or _any_visits_since(conn, at - timedelta(minutes=60)) else "camera_off",
                          lg["id"]))
            changed += 1
    return changed


def _any_visits_since(conn, since: datetime) -> bool:
    return bool(row(conn, "SELECT id FROM waiter_visits WHERE started_at >= ? LIMIT 1", (_iso(since),)))


def review_log(conn, log_id: int, count: bool) -> dict:
    lg = row(conn, "SELECT * FROM duty_logs WHERE id = ?", (log_id,))
    if not lg:
        raise TipError("No such log.", 404)
    if lg["status"] not in ("flagged", "counted", "dismissed"):
        raise TipError("Only a flagged log can be counted or dismissed.", 409)
    conn.execute("UPDATE duty_logs SET status = ? WHERE id = ?", ("counted" if count else "dismissed", log_id))
    return _log_out(row(conn, "SELECT * FROM duty_logs WHERE id = ?", (log_id,)))


# --------------------------------------------------------------------------- the suggestion

def _session_window(s: dict, now: datetime) -> tuple[datetime, datetime]:
    """Logs and visits that belong to a stay: from 2 min before check-in until it ended (or now)."""
    start = _p(s["started_at"]) - timedelta(minutes=2)
    end = _p(s["ended_at"]) if s.get("ended_at") else now
    return start, end + timedelta(minutes=settings.tip_match_minutes)


def formula(extra: int, first_visit_min: float | None, weights: dict | None = None) -> float:
    w = weights or FORMULA
    quick = 1 if first_visit_min is not None and first_visit_min <= QUICK_MIN else 0
    slow = 1 if first_visit_min is not None and first_visit_min > SLOW_MIN else 0
    return w["base"] + w["extra"] * min(extra, MAX_EXTRA) + w["quick"] * quick + w["slow"] * slow


def clamp_pct(v: float) -> int:
    return int(min(TIP_MAX, max(TIP_MIN, round(v))))


def options_for(pct: int) -> list[int]:
    lower = [x for x in LADDER if x <= pct - 2]
    higher = [x for x in LADDER if x >= pct + 2]
    return ([lower[-1]] if lower else []) + [pct] + ([higher[0]] if higher else [])


def suggestion(conn, s: dict, now: datetime | None = None) -> dict:
    """Everything the checkout and the admin view show for one stay."""
    now = now or _now()
    a, b = _session_window(s, now)
    logs = rows(conn, """SELECT l.*, w.name AS waiter_name FROM duty_logs l JOIN waiters w ON w.id = l.waiter_id
                         WHERE l.table_id = ? AND l.logged_at >= ? AND l.logged_at <= ? ORDER BY l.logged_at""",
                (s["table_id"], _iso(a), _iso(b)))
    good = [lg for lg in logs if lg["status"] in ("confirmed", "counted")]
    flagged = [lg for lg in logs if lg["status"] == "flagged"]
    duties: list[int] = []
    for lg in good:
        duties += json.loads(lg["duties"])
    counts = {d: duties.count(d) for d in sorted(set(duties))}
    extra = sum(counts.get(d, 0) for d in EXTRA_DUTIES)
    # first visit: earliest confirmed camera visit (or counted log) relative to check-in
    visit_ids = {lg["visit_id"] for lg in good if lg["visit_id"]}
    times = [_p(v["started_at"]) for v in rows(
        conn, f"SELECT started_at FROM waiter_visits WHERE id IN ({','.join('?' * len(visit_ids)) or 'NULL'})",
        tuple(visit_ids))]
    times += [_p(lg["logged_at"]) for lg in good if lg["status"] == "counted"]
    first_min = None
    if times:
        first_min = round(max(0.0, (min(times) - _p(s["started_at"])).total_seconds() / 60), 1)
    # who served: confirmed visits (counted logs count as one visit each) per waiter
    per: dict[int, dict] = {}
    for lg in good:
        p = per.setdefault(lg["waiter_id"], {"waiter_id": lg["waiter_id"], "name": lg["waiter_name"], "visits": set()})
        p["visits"].add(lg["visit_id"] or f"log{lg['id']}")
    total_visits = sum(len(p["visits"]) for p in per.values())
    shares = sorted(({"waiter_id": p["waiter_id"], "name": p["name"], "visits": len(p["visits"]),
                      "share": round(len(p["visits"]) / total_visits, 2)} for p in per.values()),
                    key=lambda x: -x["visits"])
    f_pct = clamp_pct(formula(extra, first_min))
    model = current_model(conn)
    pct, by = f_pct, "formula"
    if model and good:
        pct, by = clamp_pct(formula(extra, first_min, model["weights"])), "model"
    reasons = []
    if extra:
        names = [f"{counts[d]} {DUTIES[d].split(' /')[0].lower()}" for d in EXTRA_DUTIES if counts.get(d)]
        reasons.append(f"+{min(extra, MAX_EXTRA)}% extra effort ({', '.join(names)})")
    if first_min is not None and first_min <= QUICK_MIN:
        reasons.append(f"+2% quick first visit ({first_min:g} min)")
    elif first_min is not None and first_min > SLOW_MIN:
        reasons.append(f"−2% slow first visit ({first_min:g} min)")
    if flagged:
        reasons.append(f"{len(flagged)} log{'s' if len(flagged) > 1 else ''} not counted (no camera visit)")
    if not good:
        # Nobody's service was confirmed (the waiter forgot to log, or no orange shirt): still let the customer tip,
        # as the base tip for the team. The admin can give it to a waiter later (Nov 21 room test).
        pct, by = clamp_pct(BASE), "team"
        reasons.insert(0, "No duties were logged for your table, so this is the standard tip for the team")
    purchases = row(conn, "SELECT COALESCE(SUM(amount_twd), 0) AS n FROM purchases WHERE session_id = ?", (s["id"],))["n"]
    return {
        "session_id": s["id"], "table_id": s["table_id"],
        "served": bool(good),
        "tip_to": "waiter" if good else "team",
        "served_by": shares,
        "duties": [{"n": d, "name": DUTIES[d], "words": DUTY_WORDS[d], "count": c} for d, c in counts.items()],
        "confirmed_visits": total_visits,
        "extra_duties": extra,
        "first_visit_min": first_min,
        "flagged_logs": len(flagged),
        "pending_logs": sum(1 for lg in logs if lg["status"] == "pending"),
        "formula_pct": f_pct,
        "suggested_pct": pct,
        "suggested_by": by,
        "reasons": reasons,
        "options": options_for(pct),
        "bill_hint_twd": purchases or None,
    }


# --------------------------------------------------------------------------- checkout + review

def checkout(conn, customer: dict, session_id: int, bill_twd: int | None, tip_pct: float | None,
             tip_twd: int | None, stars: int | None, tags: list[str], comment: str) -> dict:
    from . import services   # services imports this module lazily too
    s = row(conn, "SELECT * FROM sessions WHERE id = ?", (session_id,))
    now = _now()
    if not s or s["customer_id"] != customer["id"]:
        raise TipError("Session not found.", 404)
    if row(conn, "SELECT id FROM tip_checkouts WHERE session_id = ?", (session_id,)):
        raise TipError("You've already checked out this visit.", 409)
    if s["ended_at"] and now - _p(s["ended_at"]) > timedelta(hours=3):
        raise TipError("This visit ended too long ago to tip here.", 409)
    if bill_twd is not None and not 0 < bill_twd <= 100000:
        raise TipError("Enter the bill in NT$.")
    if stars is not None and not 1 <= stars <= 5:
        raise TipError("Stars must be 1-5.")
    bad = [t for t in tags if t not in TAGS]
    if bad:
        raise TipError(f"Unknown tag: {bad[0]}")
    sug = suggestion(conn, s, now)
    if tip_twd is None and tip_pct is not None:
        if not 0 <= tip_pct <= 50:
            raise TipError("Tip must be 0-50%.")
        if tip_pct and not bill_twd:
            raise TipError("Enter the bill to tip a percentage, or tip an amount.")
        tip_twd = round((bill_twd or 0) * tip_pct / 100)
    elif tip_twd is not None:
        if not 0 <= tip_twd <= 10000:
            raise TipError("Tip must be NT$0-10000.")
        tip_pct = round(tip_twd / bill_twd * 100, 1) if bill_twd else None
    else:
        tip_twd, tip_pct = 0, 0.0
    top = sug["served_by"][0] if sug["served_by"] else None
    cur = conn.execute(
        """INSERT INTO tip_checkouts (session_id, customer_id, table_id, waiter_id, shares, confirmed_visits, duties,
             extra_duties, first_visit_min, flagged_logs, formula_pct, suggested_pct, suggested_by, bill_twd, tip_pct,
             tip_twd, stars, tags, comment, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (s["id"], customer["id"], s["table_id"], top["waiter_id"] if top else None,
         json.dumps([{k: x[k] for k in ("waiter_id", "name", "share")} for x in sug["served_by"]]),
         sug["confirmed_visits"], json.dumps([d["n"] for d in sug["duties"] for _ in range(d["count"])]),
         sug["extra_duties"], sug["first_visit_min"], sug["flagged_logs"], sug["formula_pct"],
         sug["suggested_pct"], sug["suggested_by"], bill_twd, tip_pct, tip_twd, stars, json.dumps(tags),
         (comment or "").strip()[:200] or None, _iso(now)))
    left = None
    if not s["ended_at"]:
        left = services.leave(conn, customer, s["id"])
    model = train(conn)
    return {"checkout": checkout_row(conn, cur.lastrowid), "left": left, "model_rows": model["rows"] if model else None}


def assign_team_tip(conn, checkout_id: int, waiter_id: int) -> dict:
    """A tip left 'for the team' (no confirmed service) given to one waiter by the admin. It counts on that waiter's
    card; it stays out of the learning data (no duties were recorded for it)."""
    c = row(conn, "SELECT * FROM tip_checkouts WHERE id = ?", (checkout_id,))
    if not c:
        raise TipError("Checkout not found.", 404)
    if c["waiter_id"] is not None or json.loads(c["shares"]):
        raise TipError("This tip already belongs to a waiter.", 409)
    w = row(conn, "SELECT id, name FROM waiters WHERE id = ?", (waiter_id,))
    if not w:
        raise TipError("Waiter not found.", 404)
    conn.execute("UPDATE tip_checkouts SET waiter_id = ?, shares = ? WHERE id = ?",
                 (w["id"], json.dumps([{"waiter_id": w["id"], "name": w["name"], "share": 1.0, "assigned": True}]),
                  checkout_id))
    return checkout_row(conn, checkout_id)


def team_tips(conn, limit: int = 30) -> list[dict]:
    """Tips left for the team that no waiter has been given yet."""
    return [checkout_row(conn, r["id"]) for r in rows(
        conn, "SELECT id FROM tip_checkouts WHERE waiter_id IS NULL AND shares = '[]' AND tip_twd > 0 "
              "ORDER BY id DESC LIMIT ?", (limit,))]


def tables_to_log(conn, now: datetime | None = None) -> list[dict]:
    """Checked-in tables where no waiter has logged anything since the customer checked in (waiter reminder)."""
    now = now or _now()
    out = []
    for s in rows(conn, """SELECT s.id, s.table_id, s.started_at, t.name FROM sessions s JOIN tables t ON t.id = s.table_id
                           WHERE s.ended_at IS NULL ORDER BY s.started_at"""):
        if row(conn, "SELECT id FROM duty_logs WHERE table_id = ? AND logged_at >= ? LIMIT 1",
               (s["table_id"], s["started_at"])):
            continue
        out.append({"table_id": s["table_id"], "name": s["name"],
                    "minutes": max(0, int((now - _p(s["started_at"])).total_seconds() // 60))})
    return out


def checkout_row(conn, cid: int) -> dict:
    c = row(conn, "SELECT * FROM tip_checkouts WHERE id = ?", (cid,))
    for k in ("shares", "duties", "tags"):
        c[k] = json.loads(c[k])
    return c


# --------------------------------------------------------------------------- learning

def _training(conn) -> list[dict]:
    """Rows usable for learning: someone served and the tip is known as a percentage."""
    return rows(conn, """SELECT extra_duties, first_visit_min, tip_pct, formula_pct FROM tip_checkouts
                         WHERE confirmed_visits > 0 AND tip_pct IS NOT NULL ORDER BY id""")


def _features(r: dict) -> list[float]:
    fm = r["first_visit_min"]
    return [1.0, float(min(r["extra_duties"], MAX_EXTRA)),
            1.0 if fm is not None and fm <= QUICK_MIN else 0.0,
            1.0 if fm is not None and fm > SLOW_MIN else 0.0]


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting for a small square system."""
    n = len(b)
    m = [a[i][:] + [b[i]] for i in range(n)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        m[c], m[p] = m[p], m[c]
        if abs(m[c][c]) < 1e-12:
            raise ValueError("singular")
        for r in range(n):
            if r != c:
                f = m[r][c] / m[c][c]
                m[r] = [x - f * y for x, y in zip(m[r], m[c])]
    return [m[i][n] / m[i][i] for i in range(n)]


def fit(data: list[dict], ridge: float = 4.0) -> dict:
    """Linear regression tip% ~ base + extra + quick + slow, pulled toward the formula (ridge) so a few
    unusual tips can't swing it. Returns the weights."""
    prior = [FORMULA["base"], FORMULA["extra"], FORMULA["quick"], FORMULA["slow"]]
    k = len(prior)
    xtx = [[0.0] * k for _ in range(k)]
    xty = [0.0] * k
    for r in data:
        x, y = _features(r), float(r["tip_pct"])
        for i in range(k):
            xty[i] += x[i] * y
            for j in range(k):
                xtx[i][j] += x[i] * x[j]
    for i in range(k):
        xtx[i][i] += ridge
        xty[i] += ridge * prior[i]
    w = _solve(xtx, xty)
    w = [min(25.0, max(0.0, w[0])), min(5.0, max(-5.0, w[1])), min(8.0, max(-8.0, w[2])), min(8.0, max(-8.0, w[3]))]
    return {"base": round(w[0], 2), "extra": round(w[1], 2), "quick": round(w[2], 2), "slow": round(w[3], 2)}


def _gap(data: list[dict], weights: dict | None) -> float | None:
    if not data:
        return None
    errs = []
    for r in data:
        x = _features(r)
        w = weights or FORMULA
        pred = clamp_pct(w["base"] * x[0] + w["extra"] * x[1] + w["quick"] * x[2] + w["slow"] * x[3])
        errs.append(abs(pred - r["tip_pct"]))
    return round(sum(errs) / len(errs), 2)


def train(conn) -> dict | None:
    data = _training(conn)
    if len(data) < settings.tip_model_min_rows:
        return None
    w = fit(data)
    conn.execute("INSERT INTO tip_model (trained_at, rows, weights, formula_gap, learned_gap) VALUES (?, ?, ?, ?, ?)",
                 (_iso(_now()), len(data), json.dumps(w), _gap(data, None), _gap(data, w)))
    return current_model(conn)


def current_model(conn) -> dict | None:
    m = row(conn, "SELECT * FROM tip_model ORDER BY id DESC LIMIT 1")
    if not m:
        return None
    m["weights"] = json.loads(m["weights"])
    return m


def model_info(conn) -> dict:
    data = _training(conn)
    m = current_model(conn)
    return {"rows": len(data), "min_rows": settings.tip_model_min_rows, "formula": FORMULA,
            "model": m, "formula_gap": _gap(data, None)}


def training_csv(conn) -> str:
    out = io.StringIO()
    cols = ["id", "created_at", "table_id", "waiter", "confirmed_visits", "duties", "extra_duties", "first_visit_min",
            "flagged_logs", "formula_pct", "suggested_pct", "suggested_by", "bill_twd", "tip_pct", "tip_twd", "stars",
            "tags", "comment"]
    wr = csv.writer(out)
    wr.writerow(cols)
    for c in rows(conn, """SELECT c.*, w.name AS waiter FROM tip_checkouts c LEFT JOIN waiters w ON w.id = c.waiter_id
                           ORDER BY c.id"""):
        c["duties"] = " ".join(str(d) for d in json.loads(c["duties"]))
        c["tags"] = ", ".join(json.loads(c["tags"]))
        wr.writerow([c.get(k) for k in cols])
    return out.getvalue()


# --------------------------------------------------------------------------- views

def _card(conn, waiter_id: int, since: datetime) -> dict:
    logs = rows(conn, "SELECT * FROM duty_logs WHERE waiter_id = ? AND logged_at >= ?", (waiter_id, _iso(since)))
    visits = {lg["visit_id"] for lg in logs if lg["status"] == "confirmed" and lg["visit_id"]}
    tables = {lg["table_id"] for lg in logs if lg["status"] in ("confirmed", "counted")}
    cos = rows(conn, "SELECT * FROM tip_checkouts WHERE created_at >= ? AND shares LIKE ?",
               (_iso(since), f'%"waiter_id": {waiter_id},%'))
    mine = [c for c in cos if any(x["waiter_id"] == waiter_id for x in json.loads(c["shares"]))]
    firsts = [c["first_visit_min"] for c in mine if c["first_visit_min"] is not None]
    tips = 0
    for c in mine:
        share = next(x["share"] for x in json.loads(c["shares"]) if x["waiter_id"] == waiter_id)
        tips += round(c["tip_twd"] * share)
    stars = [c["stars"] for c in mine if c["stars"]]
    left = [c["tip_pct"] for c in mine if c["tip_pct"] is not None]
    sug = [c["suggested_pct"] for c in mine if c["suggested_pct"] is not None]
    avg = lambda xs: round(sum(xs) / len(xs), 1) if xs else None  # noqa: E731
    return {
        "tables": len(tables), "confirmed_visits": len(visits),
        "logs": len(logs), "flagged": sum(1 for lg in logs if lg["status"] == "flagged"),
        "checkouts": len(mine), "first_visit_avg_min": avg(firsts),
        "suggested_avg_pct": avg(sug), "left_avg_pct": avg(left), "tips_twd": tips,
        "stars_avg": avg(stars), "reviews": len(stars),
        "comments": [{"stars": c["stars"], "tags": json.loads(c["tags"]), "comment": c["comment"]}
                     for c in mine if c["comment"] or json.loads(c["tags"])][-5:],
    }


def waiter_me(conn, waiter: dict, tables: list[dict]) -> dict:
    now = _now()
    since = _local_day_start(now)
    logs = rows(conn, "SELECT * FROM duty_logs WHERE waiter_id = ? AND logged_at >= ? ORDER BY logged_at DESC",
                (waiter["id"], _iso(since)))
    return {"waiter": {"id": waiter["id"], "name": waiter["name"]}, "duties": DUTIES,
            "tables": [{"id": t["id"], "name": t["name"], "state": t["state"]} for t in tables],
            "logs": [_log_out(lg) for lg in logs], "card": _card(conn, waiter["id"], since),
            "to_log": tables_to_log(conn, now),
            "camera": {"active": camera_active()}}


def admin_overview(conn) -> dict:
    now = _now()
    since = _local_day_start(now)
    active = rows(conn, "SELECT * FROM sessions WHERE ended_at IS NULL ORDER BY table_id")
    tables = []
    for s in active:
        sg = suggestion(conn, s, now)
        tables.append({**sg, "started_at": s["started_at"]})
    recent = [checkout_row(conn, c["id"]) for c in rows(conn, "SELECT id FROM tip_checkouts ORDER BY id DESC LIMIT 15")]
    for c in recent:
        c["served_by"] = ", ".join(x["name"] for x in c["shares"]) or ("Team" if c["tip_twd"] else "—")
    flagged = rows(conn, """SELECT l.*, w.name AS waiter_name FROM duty_logs l JOIN waiters w ON w.id = l.waiter_id
                            WHERE l.status = 'flagged' ORDER BY l.logged_at DESC LIMIT 50""")
    cards = []
    for w in list_waiters(conn):
        if w["active"]:
            cards.append({"id": w["id"], "name": w["name"], **_card(conn, w["id"], since)})
    return {
        "tables": tables,
        "waiters": cards,
        "all_waiters": list_waiters(conn),
        "flagged": [_log_out(lg) | {"waiter_name": lg["waiter_name"]} for lg in flagged],
        "recent_checkouts": recent,
        "team_tips": team_tips(conn),
        "to_log": tables_to_log(conn, now),
        "model": model_info(conn),
        "camera": {"active": camera_active(), **{k: STATUS[k] for k in ("running", "message", "fps")}},
        "visits_today": rows(conn, """SELECT v.*, w.name AS waiter_name FROM waiter_visits v
                                      LEFT JOIN waiters w ON w.id = v.waiter_id WHERE v.started_at >= ?
                                      ORDER BY v.started_at DESC LIMIT 30""", (_iso(since),)),
        "duties": DUTIES,
        "rules": {"base": BASE, "per_extra": PER_EXTRA, "max_extra": MAX_EXTRA, "quick": QUICK, "slow": SLOW,
                  "quick_min": QUICK_MIN, "slow_min": SLOW_MIN, "min": TIP_MIN, "max": TIP_MAX,
                  "match_minutes": settings.tip_match_minutes, "visit_min_s": settings.waiter_visit_min_s,
                  "orange_min_share": settings.orange_min_share},
    }


# --------------------------------------------------------------------------- waiters left out of seat tracking

def hold_device_event(conn, table_id: str, state: str, prev_live: str | None, people: int, objects: int,
                      happened: datetime) -> bool:
    """True = keep the website's seat state: the board is reacting to a waiter, not a customer.

    The board can't tell a waiter from a customer, so a waiter wiping an empty table for 5 s turns it
    "occupied" there. When the server saw only a waiter at that table, the live state stays as it was until
    the board's own timers bring it back (free), or a customer sits down (see release_holds)."""
    h = row(conn, "SELECT * FROM waiter_holds WHERE table_id = ?", (table_id,))
    if h:
        if state == "free" or (state == "abandoned" and h["live_state"] != "free"):
            conn.execute("DELETE FROM waiter_holds WHERE table_id = ?", (table_id,))
            return False
        conn.execute("UPDATE waiter_holds SET device_state = ?, people = ?, objects = ? WHERE table_id = ?",
                     (state, people, objects, table_id))
        if state == "occupied" and waiters.waiter_only(table_id, happened.timestamp()):
            # The waiter came back to the same empty table: renew the hold, so a waiter who keeps visiting
            # it doesn't make it look taken after 20 min (the board's timer restarts on every visit).
            conn.execute("UPDATE waiter_holds SET since = ? WHERE table_id = ?", (_iso(happened), table_id))
        return True
    if state == "occupied" and prev_live != "occupied" and waiters.waiter_only(table_id, happened.timestamp()):
        conn.execute("""INSERT INTO waiter_holds (table_id, since, live_state, device_state, people, objects)
                        VALUES (?, ?, ?, ?, ?, ?)""", (table_id, _iso(happened), prev_live or "free", state, people, objects))
        return True
    return False


def release_holds(conn, now: datetime | None = None) -> list[str]:
    """A customer sat down at a held table (or the hold is stale): show what the board says."""
    from . import services
    now = now or _now()
    released = []
    for h in rows(conn, "SELECT * FROM waiter_holds"):
        stale = now - _p(h["since"]) > timedelta(minutes=20)
        if not (stale or waiters.others_settled(h["table_id"], now.timestamp())):
            continue
        conn.execute("DELETE FROM waiter_holds WHERE table_id = ?", (h["table_id"],))
        cur = row(conn, "SELECT state FROM seat_states WHERE table_id = ?", (h["table_id"],))
        if cur and cur["state"] != h["device_state"]:
            conn.execute("""UPDATE seat_states SET state = ?, people = ?, objects = ?, since = ?, updated_at = ?
                            WHERE table_id = ?""",
                         (h["device_state"], h["people"], h["objects"], _iso(now), _iso(now), h["table_id"]))
            services._camera_effects(conn, h["table_id"], h["device_state"], now)
        released.append(h["table_id"])
    return released


def holds(conn) -> list[dict]:
    return rows(conn, "SELECT * FROM waiter_holds")
