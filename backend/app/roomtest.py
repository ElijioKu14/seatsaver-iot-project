"""Room-test scoring (steps 8 and 11).

One teammate (the observer) taps what is really at each table on a phone: Empty, Person, or Bag only.
This module compares those taps with what the camera reported and produces the three numbers from the
project plan:

  * state accuracy  - % of seconds the camera's seat state was right,
  * wrong releases  - seats released while someone still had them,
  * time to detect  - seconds from a change in the room (sit down, leave) to the camera noticing.

"Right" means what a perfect camera running our own firmware timers would show (it waits 5 s before
"occupied", 30 s before "away", and so on), allowing the camera TOLERANCE_S seconds of extra lag.
The perfect camera is the same state machine as device/seatsaver_cam/seat_logic.h, stepped once per second
on the observer's taps, with the timer values read from config.h.
"""
from __future__ import annotations

import csv
import io
import re
import sqlite3
from dataclasses import dataclass, asdict
from datetime import datetime
from statistics import mean, median
from typing import Iterable, Optional

from . import clock
from .config import PROJECT_DIR

TRUTHS = ("empty", "person", "bag")
RELEASED = ("abandoned", "free")
TOLERANCE_S = 10   # "each change within ±10 s" (tests/scenarios.md)

SCENARIOS = [
    {"id": "step8", "name": "Prototype test (step 8 script)",
     "how": "Follow tests/prototype-test-script.md with 3-4 people."},
    {"id": "normal", "name": "1 · Normal stay, then leave",
     "how": "Sit 5 min, leave with everything.", "expect": "Occupied → Away (30 s) → released (5 min) → Free"},
    {"id": "restroom", "name": "2 · Restroom break",
     "how": "Sit, leave the bag, come back after 4 min.", "expect": "Occupied → Away → Occupied, never released"},
    {"id": "bag", "name": "3 · Bag left, nobody returns",
     "how": "Sit, leave the bag, don't come back.", "expect": "Away, then released at 10 min with items left"},
    {"id": "overstay", "name": "4 · Overstay",
     "how": "Check in with SESSION_MINUTES=5; extend or leave after the reminders.", "expect": "Reminders at 4 and 5 min"},
    {"id": "noshow", "name": "5 · Booking no-show",
     "how": "Book a table for now and don't check in.", "expect": "Reserved, then released after the hold"},
    {"id": "group", "name": "6 · Group of 3-4",
     "how": "3-4 people at one table.", "expect": "One table occupied, all IDs at the same table"},
    {"id": "wifi", "name": "7 · Wi-Fi off",
     "how": "Unplug the router 5 min mid-session.", "expect": "Events replay afterwards, none missing or doubled"},
    {"id": "dim", "name": "8 · Lights dimmed",
     "how": "Repeat 1 with the lights half off.", "expect": "Same as 1; note the accuracy drop"},
    {"id": "free", "name": "Free play",
     "how": "Anything: tap what really happens.", "expect": ""},
]
SCENARIO_NAMES = {s["id"]: s["name"] for s in SCENARIOS}

SCHEMA = """
CREATE TABLE IF NOT EXISTS test_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    scenario    TEXT NOT NULL,
    notes       TEXT NOT NULL DEFAULT '',
    started_at  TEXT NOT NULL,
    ended_at    TEXT,
    discarded   INTEGER NOT NULL DEFAULT 0
);
-- What was really at a table, from the moment `at` until the next mark for that table.
CREATE TABLE IF NOT EXISTS test_marks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      INTEGER NOT NULL REFERENCES test_runs(id),
    table_id    TEXT NOT NULL,
    truth       TEXT NOT NULL,          -- empty | person | bag
    at          TEXT NOT NULL,
    client_id   TEXT UNIQUE,            -- the phone's id for this tap, so a retried tap is stored once
    initial     INTEGER NOT NULL DEFAULT 0,   -- 1 = the table's state when the run started
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_test_marks ON test_marks(run_id, table_id, at);
"""


# --------------------------------------------------------------------------- firmware timers

@dataclass
class Timers:
    occupy_confirm: int = 5      # s, OCCUPY_CONFIRM_MS
    away_after: int = 30         # s, AWAY_AFTER_MS
    leave_no_items: int = 300    # s, LEAVE_NO_ITEMS_MS
    abandon_after: int = 600     # s, ABANDON_AFTER_MS
    clear_after: int = 10        # s, CLEAR_AFTER_MS


_CONFIG_NAMES = {"OCCUPY_CONFIRM_MS": "occupy_confirm", "AWAY_AFTER_MS": "away_after",
                 "LEAVE_NO_ITEMS_MS": "leave_no_items", "ABANDON_AFTER_MS": "abandon_after",
                 "CLEAR_AFTER_MS": "clear_after"}


def firmware_timers(config_h=None) -> Timers:
    """The timer values the board was built with (device/seatsaver_cam/config.h); defaults if unreadable."""
    t = Timers()
    path = config_h or PROJECT_DIR / "device" / "seatsaver_cam" / "config.h"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return t
    for name, attr in _CONFIG_NAMES.items():
        m = re.search(rf"#define\s+{name}\s+(\d+)", text)
        if m:
            setattr(t, attr, max(1, round(int(m.group(1)) / 1000)))
    return t


# --------------------------------------------------------------------------- the perfect camera

def ideal_states(truth: list[str], timers: Timers, initial_truth: str = "empty") -> list[str]:
    """Seat state a perfect camera would show each second, given what was really there each second.

    Same transitions as seat_logic.h (FREE -> OCCUPIED -> AWAY -> ABANDONED -> FREE), stepped once a second.
    The table starts settled in the state that matches `initial_truth`.
    """
    far = -10 ** 6
    state = {"person": "occupied", "bag": "away", "empty": "free"}[initial_truth]
    since = far
    had_person = initial_truth == "person"
    person_since = far if initial_truth == "person" else None
    person_last = 0 if initial_truth == "person" else None
    empty_since = None
    objects_last = far if initial_truth == "bag" else None
    obj_start = far if initial_truth == "bag" else None
    out: list[str] = []
    for t, what in enumerate(truth):
        people, objects = what == "person", what == "bag"
        if people:
            if person_since is None:
                person_since = t
            person_last = t
            empty_since = None
        else:
            person_since = None
            if empty_since is None:
                empty_since = person_last + 1 if person_last is not None else t
        if objects:
            objects_last = t
            obj_start = t if obj_start is None else obj_start
        else:
            obj_start = None
        present = person_since is not None
        confirmed = present and t - person_since >= timers.occupy_confirm
        empty_for = t - empty_since if (not present and empty_since is not None) else 0
        new = state
        if state == "free":
            if confirmed:
                new, had_person = "occupied", True
            elif not present and objects and t - obj_start >= timers.away_after:
                new = "away"
        elif state == "occupied":
            if empty_for >= timers.away_after:
                new = "away"
        elif state == "away":
            if confirmed:
                new = "occupied"
            elif t - since >= timers.abandon_after:
                new = "abandoned"
            elif (had_person and not objects and t - since >= timers.leave_no_items
                  and (objects_last is None or t - objects_last >= timers.leave_no_items)):
                new = "abandoned"
            elif not had_person and not objects and (objects_last is None or t - objects_last >= timers.clear_after):
                new = "free"
        elif state == "abandoned":
            if confirmed:
                new, had_person = "occupied", True
            elif (not objects and (objects_last is None or t - objects_last >= timers.clear_after)
                  and t - since >= timers.clear_after):
                new = "free"
        if new != state:
            state, since = new, t
            if new == "free":
                had_person = False
        out.append(state)
    return out


# --------------------------------------------------------------------------- scoring

def _expand(changes: list[tuple[int, str]], initial: str, length: int) -> list[str]:
    """[(second, value), ...] -> one value per second."""
    out, cur, i = [], initial, 0
    changes = sorted(changes)
    for t in range(length):
        while i < len(changes) and changes[i][0] <= t:
            cur = changes[i][1]
            i += 1
        out.append(cur)
    return out


def _first(seq: list[str], start: int, stop: int, want: Iterable[str]) -> Optional[int]:
    want = set(want)
    for t in range(max(start, 0), min(stop, len(seq))):
        if seq[t] in want:
            return t
    return None


def score_table(truth_changes: list[tuple[int, str]], cam_changes: list[tuple[int, str]], length: int,
                initial_truth: str, initial_cam: str, timers: Timers, tolerance: int = TOLERANCE_S) -> dict:
    """Score one table for one run. Times are whole seconds from the start of the run."""
    length = max(1, length)
    truth = _expand(truth_changes, initial_truth, length)
    cam = _expand(cam_changes, initial_cam, length)
    ideal = ideal_states(truth, timers, initial_truth)

    # State accuracy: the camera may lag a perfect camera by up to `tolerance` seconds.
    wrong_secs = []
    for t in range(length):
        window = ideal[max(0, t - tolerance): t + 3]   # +2 s for clock differences between phone and board
        if cam[t] not in window:
            wrong_secs.append(t)
    correct = length - len(wrong_secs)

    # Releases the perfect camera wouldn't make (someone still had the seat), and ones the camera missed.
    wrong_releases, missed_releases = [], []
    for t in range(1, length):
        if cam[t] in RELEASED and cam[t - 1] not in RELEASED:
            near = ideal[max(0, t - tolerance): t + tolerance + 1]
            if not any(s in RELEASED for s in near):
                wrong_releases.append({"t": t, "truth": truth[t], "camera": cam[t]})
        if ideal[t] in RELEASED and ideal[t - 1] not in RELEASED:
            near = cam[max(0, t - tolerance): t + tolerance + 1]
            if not any(s in RELEASED for s in near):
                missed_releases.append({"t": t, "truth": truth[t]})

    # Time to detect, for every change the observer tapped.
    detections = []
    marks = sorted(set(truth_changes))
    bounds = [t for t, _ in marks] + [length]
    prev_truth = initial_truth
    for i, (t, what) in enumerate(marks):
        nxt = next((b for b in bounds if b > t), length)
        if what == prev_truth:
            continue
        kinds = []
        if what == "person":
            kinds.append(("sit", "Sit down → occupied", ("occupied",)))
        elif prev_truth == "person":
            kinds.append(("leave_away", "Leave → away", ("away", "abandoned", "free")))
            kinds.append(("leave_release", "Leave → released", RELEASED))
        elif what == "bag" and prev_truth == "empty":
            kinds.append(("bag_away", "Bag on empty seat → away", ("away",)))
        for kind, label, states in kinds:
            # A camera already showing the target state counts from the tap (e.g. it never saw them leave).
            got = _first(cam, t, nxt, states)
            exp = _first(ideal, t, nxt, states)
            detections.append({
                "t": t, "kind": kind, "label": label,
                "actual_s": None if got is None else got - t,
                "expected_s": None if exp is None else exp - t,
                "ok": (got is None and exp is None) or (got is not None and exp is not None
                                                         and abs((got - t) - (exp - t)) <= tolerance),
            })
        prev_truth = what

    return {
        "seconds": length, "correct_seconds": correct,
        "accuracy": round(100 * correct / length, 1),
        "wrong_releases": wrong_releases, "missed_releases": missed_releases,
        "detections": detections,
        "segments": {"truth": _segments(truth), "ideal": _segments(ideal), "camera": _segments(cam)},
        "wrong_spans": _spans(wrong_secs),
    }


def _segments(seq: list[str]) -> list[list]:
    """[[start, end, value], ...] runs of equal values, for the timeline chart."""
    out = []
    for t, v in enumerate(seq):
        if out and out[-1][2] == v:
            out[-1][1] = t + 1
        else:
            out.append([t, t + 1, v])
    return out


def _spans(ts: list[int]) -> list[list[int]]:
    out: list[list[int]] = []
    for t in ts:
        if out and out[-1][1] == t:
            out[-1][1] = t + 1
        else:
            out.append([t, t + 1])
    return out


def summarize(tables: dict[str, dict]) -> dict:
    """Run-level numbers from the per-table scores."""
    secs = sum(s["seconds"] for s in tables.values())
    good = sum(s["correct_seconds"] for s in tables.values())
    dets = [d for s in tables.values() for d in s["detections"]]

    def delays(kind):
        return [d["actual_s"] for d in dets if d["kind"] == kind and d["actual_s"] is not None]

    def stat(kind):
        v = delays(kind)
        exp = [d["expected_s"] for d in dets if d["kind"] == kind and d["expected_s"] is not None]
        return {"n": len([d for d in dets if d["kind"] == kind]), "detected": len(v),
                "ok": sum(d["ok"] for d in dets if d["kind"] == kind),
                "mean_s": round(mean(v), 1) if v else None, "median_s": round(median(v), 1) if v else None,
                "expected_s": round(mean(exp), 1) if exp else None}

    return {
        "accuracy": round(100 * good / secs, 1) if secs else None,
        "seconds": secs,
        "wrong_releases": sum(len(s["wrong_releases"]) for s in tables.values()),
        "missed_releases": sum(len(s["missed_releases"]) for s in tables.values()),
        "detections_ok": sum(d["ok"] for d in dets), "detections": len(dets),
        "sit": stat("sit"), "leave_away": stat("leave_away"), "leave_release": stat("leave_release"),
        "bag_away": stat("bag_away"),
    }


# --------------------------------------------------------------------------- database

def init(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def _secs(a: datetime, b: datetime) -> int:
    return int(round((b - a).total_seconds()))


def active_run(conn: sqlite3.Connection) -> Optional[dict]:
    r = conn.execute("SELECT * FROM test_runs WHERE ended_at IS NULL AND discarded = 0 ORDER BY id DESC LIMIT 1").fetchone()
    return dict(r) if r else None


def get_run(conn: sqlite3.Connection, run_id: int) -> Optional[dict]:
    r = conn.execute("SELECT * FROM test_runs WHERE id = ? AND discarded = 0", (run_id,)).fetchone()
    return dict(r) if r else None


def start_run(conn: sqlite3.Connection, scenario: str, notes: str, initial: dict[str, str]) -> dict:
    now = clock.iso(clock.now())
    cur = conn.execute("INSERT INTO test_runs (scenario, notes, started_at) VALUES (?, ?, ?)", (scenario, notes, now))
    run_id = cur.lastrowid
    for table_id, truth in initial.items():
        conn.execute("INSERT INTO test_marks (run_id, table_id, truth, at, initial, created_at) VALUES (?, ?, ?, ?, 1, ?)",
                     (run_id, table_id, truth, now, now))
    return get_run(conn, run_id)


def add_mark(conn: sqlite3.Connection, run: dict, table_id: str, truth: str, at: Optional[datetime],
             client_id: Optional[str]) -> dict:
    now = clock.now()
    if client_id:
        dup = conn.execute("SELECT * FROM test_marks WHERE client_id = ?", (client_id,)).fetchone()
        if dup:
            return {**dict(dup), "duplicate": True}
    start = clock.parse(run["started_at"])
    end = clock.parse(run["ended_at"]) if run["ended_at"] else now
    when = at or now
    when = min(max(when, start), end)   # a phone clock a little off can't put a tap outside the run
    cur = conn.execute(
        "INSERT INTO test_marks (run_id, table_id, truth, at, client_id, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (run["id"], table_id, truth, clock.iso(when), client_id, clock.iso(now)))
    return {**dict(conn.execute("SELECT * FROM test_marks WHERE id = ?", (cur.lastrowid,)).fetchone()),
            "duplicate": False}


def undo_last(conn: sqlite3.Connection, run: dict) -> Optional[dict]:
    """Remove the latest tap (not the starting state)."""
    last = conn.execute("SELECT * FROM test_marks WHERE run_id = ? AND initial = 0 ORDER BY id DESC LIMIT 1",
                        (run["id"],)).fetchone()
    if not last:
        return None
    conn.execute("DELETE FROM test_marks WHERE id = ?", (last["id"],))
    return dict(last)


def stop_run(conn: sqlite3.Connection, run: dict) -> dict:
    conn.execute("UPDATE test_runs SET ended_at = ? WHERE id = ?", (clock.iso(clock.now()), run["id"]))
    return get_run(conn, run["id"])


def discard_run(conn: sqlite3.Connection, run: dict) -> None:
    conn.execute("UPDATE test_runs SET discarded = 1, ended_at = COALESCE(ended_at, ?) WHERE id = ?",
                 (clock.iso(clock.now()), run["id"]))


def _event_time(e: dict) -> datetime:
    return clock.parse(e["device_ts"] or e["received_at"])


def score_run(conn: sqlite3.Connection, run: dict, timers: Optional[Timers] = None,
              tolerance: int = TOLERANCE_S) -> dict:
    timers = timers or firmware_timers()
    start = clock.parse(run["started_at"])
    end = clock.parse(run["ended_at"]) if run["ended_at"] else clock.now()
    length = max(1, _secs(start, end))
    marks = [dict(r) for r in conn.execute("SELECT * FROM test_marks WHERE run_id = ? ORDER BY at, id", (run["id"],))]
    table_ids = sorted({m["table_id"] for m in marks})
    names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM tables")}
    tables = {}
    for tid in table_ids:
        tm = [m for m in marks if m["table_id"] == tid]
        initial_truth = tm[0]["truth"]
        truth_changes = [(_secs(start, clock.parse(m["at"])), m["truth"]) for m in tm[1:]]
        # Camera events, by the board's clock (synced from the internet); staff "Mark free" is not the camera.
        evs = [dict(r) for r in conn.execute(
            "SELECT * FROM events WHERE table_id = ? AND source != 'staff' ORDER BY id", (tid,))]
        before = [e for e in evs if _event_time(e) <= start]
        initial_cam = max(before, key=_event_time)["state"] if before else "free"
        cam_changes = sorted((_secs(start, _event_time(e)), e["state"]) for e in evs if start < _event_time(e) <= end)
        tables[tid] = {"name": names.get(tid, tid), **score_table(
            truth_changes, cam_changes, length, initial_truth, initial_cam, timers, tolerance)}
    return {"run": {**run, "scenario_name": SCENARIO_NAMES.get(run["scenario"], run["scenario"]),
                    "seconds": length, "active": run["ended_at"] is None},
            "timers": asdict(timers), "tolerance_s": tolerance,
            "summary": summarize(tables), "tables": tables, "marks": marks}


def list_runs(conn: sqlite3.Connection) -> list[dict]:
    runs = [dict(r) for r in conn.execute("SELECT * FROM test_runs WHERE discarded = 0 ORDER BY id DESC")]
    timers = firmware_timers()
    out = []
    for r in runs:
        s = score_run(conn, r, timers)
        out.append({**s["run"], "summary": s["summary"], "tables": len(s["tables"])})
    return out


# --------------------------------------------------------------------------- exports

def _fmt(v) -> str:
    return "" if v is None else str(v)


def summary_csv(conn: sqlite3.Connection) -> str:
    """One row per run: the table for the report / slides."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["run", "scenario", "started (UTC)", "minutes", "tables", "state accuracy %", "wrong releases",
                "missed releases", "sit→occupied s", "leave→away s", "leave→released s",
                "expected leave→away s", "expected leave→released s", "notes"])
    for r in reversed(list_runs(conn)):
        s = r["summary"]
        w.writerow([r["id"], r["scenario_name"], r["started_at"], round(r["seconds"] / 60, 1), r["tables"],
                    _fmt(s["accuracy"]), s["wrong_releases"], s["missed_releases"], _fmt(s["sit"]["mean_s"]),
                    _fmt(s["leave_away"]["mean_s"]), _fmt(s["leave_release"]["mean_s"]),
                    _fmt(s["leave_away"]["expected_s"]), _fmt(s["leave_release"]["expected_s"]), r["notes"]])
    return buf.getvalue()


def run_csv(conn: sqlite3.Connection, run: dict) -> str:
    """Every second of one run: what was really there, what a perfect camera shows, what the camera showed."""
    res = score_run(conn, run)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["second", "utc", "table", "really there", "perfect camera", "camera", "correct"])
    from datetime import timedelta
    start = clock.parse(run["started_at"])
    for tid, s in res["tables"].items():
        cols = {k: _expand([(a, v) for a, _, v in s["segments"][k]], "", s["seconds"]) for k in ("truth", "ideal", "camera")}
        wrong = {t for a, b in s["wrong_spans"] for t in range(a, b)}
        for t in range(s["seconds"]):
            w.writerow([t, clock.iso(start + timedelta(seconds=t)), tid, cols["truth"][t], cols["ideal"][t],
                        cols["camera"][t], 0 if t in wrong else 1])
    return buf.getvalue()
