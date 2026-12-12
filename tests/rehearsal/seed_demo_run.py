"""Put one finished, made-up room-test run into a database, using the real backend code with a moved clock.

For screenshots and for trying the results page without a room. NEVER run this on the real test database:
  SEATSAVER_DB=<scratch.db> SEATSAVER_ZONES=<zones.json> python tests/rehearsal/seed_demo_run.py
"""
from __future__ import annotations

import os
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
if "SEATSAVER_DB" not in os.environ:
    raise SystemExit("Set SEATSAVER_DB to a scratch database first.")

from app import clock, db, roomtest, services  # noqa: E402

db.init_db()
start = clock.now() - timedelta(minutes=30)
T = lambda m, s=0: start + timedelta(minutes=m, seconds=s)  # noqa: E731

# What really happened (the observer's taps) and what the camera reported, minutes:seconds into the run.
truth = [((0, 20), "T1", "person"), ((1, 0), "T2", "bag"), ((2, 0), "T3", "person"), ((3, 0), "T3", "bag"),
         ((5, 0), "T3", "person"), ((5, 30), "T2", "empty"), ((6, 0), "T1", "empty"), ((9, 0), "T3", "empty")]
camera = [((0, 27), "T1", "occupied", 1, 0), ((1, 33), "T2", "away", 0, 1), ((2, 6), "T3", "occupied", 1, 0),
          ((3, 31), "T3", "away", 0, 1), ((5, 7), "T3", "occupied", 1, 1), ((5, 42), "T2", "free", 0, 0),
          ((6, 32), "T1", "away", 0, 0), ((7, 35), "T3", "away", 0, 0), ((7, 50), "T3", "occupied", 1, 0),
          ((9, 31), "T3", "away", 0, 0), ((11, 33), "T1", "abandoned", 0, 0), ((11, 43), "T1", "free", 0, 0),
          ((14, 32), "T3", "abandoned", 0, 0), ((14, 42), "T3", "free", 0, 0)]

clock.freeze(start)
with db.tx() as conn:
    run = roomtest.start_run(conn, "step8", "Demo data (made up) · lights dimmed at 7:00", {"T1": "empty", "T2": "empty", "T3": "empty", "T4": "empty"})
steps = sorted([(T(*k), "mark", rest) for k, *rest in truth] + [(T(*k), "cam", rest) for k, *rest in camera], key=lambda x: x[0])
for when, kind, rest in steps:
    clock.freeze(when)
    with db.tx() as conn:
        if kind == "mark":
            roomtest.add_mark(conn, roomtest.get_run(conn, run["id"]), rest[0], rest[1], when, None)
        else:
            tid, state, people, objects = rest
            services.apply_device_event(conn, {"table_id": tid, "state": state, "people": people, "objects": objects,
                                               "device_id": "cam-01", "device_ts": clock.iso(when)}, source="device")
clock.freeze(T(16))
with db.tx() as conn:
    roomtest.stop_run(conn, roomtest.get_run(conn, run["id"]))
    s = roomtest.score_run(conn, roomtest.get_run(conn, run["id"]))
clock.reset()
print(f"run {run['id']}: accuracy {s['summary']['accuracy']}%, wrong releases {s['summary']['wrong_releases']}")
