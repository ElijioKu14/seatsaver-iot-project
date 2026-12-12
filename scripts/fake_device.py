"""Fake camera: posts realistic seat-state changes to the backend so the website can be built
and demoed without the AMB82-mini. Standard library only.

  python scripts/fake_device.py                      # random café activity every few seconds
  python scripts/fake_device.py --once T1 occupied   # send one state
  python scripts/fake_device.py --url http://192.168.1.20:8000 --interval 2
  python scripts/fake_device.py --visit T3           # a waiter (orange shirt) just stopped at T3 for 40 s

In random mode it also sends a waiter visit now and then at an occupied table, so waiter phone logs made
during a demo without the board get confirmed (tip system, step 15).
"""
from __future__ import annotations

import argparse
import json
import random
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NEXT = {
    "free": [("occupied", 0.35), ("free", 0.65)],
    "occupied": [("occupied", 0.75), ("away", 0.25)],
    "away": [("occupied", 0.45), ("away", 0.30), ("abandoned", 0.25)],
    "abandoned": [("free", 0.7), ("abandoned", 0.3)],
}


def device_key() -> str:
    env = ROOT / "backend" / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.startswith("DEVICE_API_KEY="):
                return line.split("=", 1)[1].strip()
    return "dev-device-key-change-me"


def post(url: str, key: str, table_id: str, state: str) -> dict:
    people = random.randint(1, 3) if state == "occupied" else 0
    objects = 1 if state in ("away", "abandoned") and random.random() < 0.7 else 0
    body = {
        "table_id": table_id, "state": state, "people": people, "objects": objects,
        "device_id": "fake-cam", "event_uid": str(uuid.uuid4()),
        "device_ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    req = urllib.request.Request(f"{url}/api/device/state", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "X-Device-Key": key},
                                 method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


def post_visit(url: str, key: str, table_id: str, seconds: int = 40) -> dict:
    """A waiter visit as the server's camera check would record it (started `seconds` ago, just ended)."""
    end = datetime.now(timezone.utc)
    start = datetime.fromtimestamp(end.timestamp() - seconds, timezone.utc)
    body = {"table_id": table_id, "started_at": start.isoformat(timespec="seconds"),
            "ended_at": end.isoformat(timespec="seconds"), "uid": "fake-" + str(uuid.uuid4()), "source": "fake"}
    req = urllib.request.Request(f"{url}/api/device/waiter-visit", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "X-Device-Key": key}, method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


def pick(options):
    r, acc = random.random(), 0.0
    for state, p in options:
        acc += p
        if r <= acc:
            return state
    return options[-1][0]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--interval", type=float, default=3.0)
    ap.add_argument("--once", nargs=2, metavar=("TABLE", "STATE"))
    ap.add_argument("--visit", metavar="TABLE", help="send one waiter visit at this table and stop")
    args = ap.parse_args()
    key = device_key()
    if args.once:
        print(post(args.url, key, *args.once))
        return
    if args.visit:
        print(post_visit(args.url, key, args.visit))
        return
    tables = []
    while not tables:  # use whatever tables the server has (demo layout in fake mode, or the scanned room)
        try:
            with urllib.request.urlopen(args.url + "/api/tables", timeout=5) as r:
                tables = [t["id"] for t in json.loads(r.read())["tables"]]
        except OSError:
            pass
        if not tables:
            print("Fake camera: the server has no tables yet (Room setup) or isn't running; retrying in 10 s")
            time.sleep(10)
    state = {t: "free" for t in tables}
    print(f"Fake camera -> {args.url}  tables={tables}  (Ctrl+C to stop)")
    while True:
        t = random.choice(tables)
        new = pick(NEXT[state[t]])
        if new != state[t]:
            try:
                post(args.url, key, t, new)
                print(f"{datetime.now():%H:%M:%S}  {t}: {state[t]} -> {new}")
                state[t] = new
            except Exception as exc:
                print("post failed:", exc)
        busy = [x for x in tables if state[x] == "occupied"]
        if busy and random.random() < 0.15:
            try:
                tv = random.choice(busy)
                post_visit(args.url, key, tv)
                print(f"{datetime.now():%H:%M:%S}  {tv}: waiter visit")
            except Exception as exc:
                print("visit post failed:", exc)
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
