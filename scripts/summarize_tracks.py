"""Summarise a room test's detection log: how stable the person IDs were, how long people were seen at each
table, and which bags/laptops the camera saw. With a room-test run export, also how often the camera saw a
person / bag when one was really there (from the observer's taps).

  python scripts/summarize_tracks.py                                    # newest tests/logs/tracks-*.csv
  python scripts/summarize_tracks.py tests/logs/tracks-20261105-150000.csv
  python scripts/summarize_tracks.py --run seatsaver-run-3.csv          # + compare with a scored run

The run export is the "This run, second by second (CSV)" button on the room-test results page.
Writes a Markdown summary next to the log (summary-<time>.md). Standard library only.
"""
from __future__ import annotations

import argparse
import csv
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOGS = ROOT / "tests" / "logs"
BREAK_GAP_S = 3.0      # a track ending and another starting this close in time...
BREAK_DIST = 0.12      # ...and this close on the picture is probably the same person with a new ID
SHORT_TRACK_S = 2.0    # tracks shorter than this are mostly flicker or people walking past


def _utc(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()


def read_tracks(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                t = _utc(r["utc"]) if r.get("utc") else int(r["ms"]) / 1000.0  # old logs: board time only
                rows.append({"t": t, "ms": int(r["ms"]), "id": r["track_id"], "table": r["table"],
                             "x": float(r["x"]), "y": float(r["y"])})
            except (KeyError, ValueError):
                continue
    return rows


def read_objects(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    with path.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                rows.append({"t": _utc(r["utc"]), "cls": r["class"], "score": int(r["score"]), "table": r["table"]})
            except (KeyError, ValueError):
                continue
    return rows


def summarize(tracks: list[dict], objects: list[dict]) -> dict:
    by_id: dict[str, list[dict]] = defaultdict(list)
    for r in tracks:
        by_id[r["id"]].append(r)
    info = []
    for tid, rs in by_id.items():
        rs.sort(key=lambda r: r["t"])
        tables = Counter(r["table"] for r in rs)
        switches = sum(1 for a, b in zip(rs, rs[1:]) if a["table"] != b["table"])
        gaps = [b["t"] - a["t"] for a, b in zip(rs, rs[1:]) if b["t"] - a["t"] > 1.0]
        info.append({"id": tid, "start": rs[0]["t"], "end": rs[-1]["t"], "dur": rs[-1]["t"] - rs[0]["t"],
                     "frames": len(rs), "table": tables.most_common(1)[0][0], "switches": switches,
                     "gaps": len(gaps), "first": rs[0], "last": rs[-1]})
    info.sort(key=lambda i: i["start"])
    breaks = []
    for a in info:
        for b in info:
            if b is a or not (0 <= b["start"] - a["end"] <= BREAK_GAP_S):
                continue
            d = ((a["last"]["x"] - b["first"]["x"]) ** 2 + (a["last"]["y"] - b["first"]["y"]) ** 2) ** 0.5
            if d <= BREAK_DIST:
                breaks.append((a["id"], b["id"], round(b["start"] - a["end"], 1)))
                break
    seconds_per_table: dict[str, set] = defaultdict(set)
    for r in tracks:
        if r["table"] != "-":
            seconds_per_table[r["table"]].add(int(r["t"]))
    frames = sorted({r["ms"] for r in tracks})
    span = (max(r["t"] for r in tracks) - min(r["t"] for r in tracks)) if tracks else 0
    obj: dict[tuple, list] = defaultdict(list)
    for o in objects:
        obj[(o["table"], o["cls"])].append(o)
    long_tracks = [i for i in info if i["dur"] >= SHORT_TRACK_S]
    person_minutes = sum(i["dur"] for i in long_tracks) / 60
    return {"tracks": info, "breaks": breaks, "span": span, "frames": len(frames),
            "fps": round(len(frames) / span, 1) if span else None, "short": len(info) - len(long_tracks),
            "person_minutes": person_minutes,
            "breaks_per_person_hour": round(len(breaks) / person_minutes * 60, 1) if person_minutes else None,
            "seconds_per_table": {k: len(v) for k, v in sorted(seconds_per_table.items())},
            "objects": {k: {"seconds": len({int(o["t"]) for o in v}), "mean_score": round(statistics.mean(o["score"] for o in v))}
                        for k, v in sorted(obj.items())}}


def compare_with_run(run_csv: Path, tracks: list[dict], objects: list[dict]) -> dict:
    """Per table: how often the camera saw a person / bag in the seconds the observer said one was there."""
    seen_person = defaultdict(set)
    for r in tracks:
        seen_person[r["table"]].add(int(r["t"]))
    seen_bag = defaultdict(set)
    for o in objects:
        seen_bag[o["table"]].add(int(o["t"]))
    out: dict[str, dict] = {}
    with run_csv.open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if not r.get("utc"):
                raise SystemExit("This run export has no utc column; export it again from the results page.")
            sec, table, truth = int(_utc(r["utc"])), r["table"], r["really there"]
            s = out.setdefault(table, Counter())
            s[truth] += 1
            if sec in seen_person[table] or sec - 1 in seen_person[table]:   # 1 s slack for frame timing
                s[f"person_seen_{truth}"] += 1
            if sec in seen_bag[table] or sec - 1 in seen_bag[table]:
                s[f"bag_seen_{truth}"] += 1

    def pct(a, b):
        return round(100 * a / b, 1) if b else None

    return {t: {"person_s": c["person"], "bag_s": c["bag"], "empty_s": c["empty"],
                "person_found": pct(c["person_seen_person"], c["person"]),
                "person_false": pct(c["person_seen_empty"] + c["person_seen_bag"], c["empty"] + c["bag"]),
                "bag_found": pct(c["bag_seen_bag"], c["bag"]),
                "bag_false": pct(c["bag_seen_empty"], c["empty"])} for t, c in sorted(out.items())}


def fmt(v, unit=""):
    return "—" if v is None else f"{v}{unit}"


def report(path: Path, s: dict, cmp: dict | None) -> str:
    L = [f"# Detection log summary · {path.name}", "",
         f"- Length: {s['span'] / 60:.1f} min, {s['frames']} camera frames ({fmt(s['fps'], ' per s')})",
         f"- Person IDs: {len(s['tracks'])} ({s['short']} shorter than {SHORT_TRACK_S:.0f} s: walk-pasts or flicker)",
         f"- Likely ID breaks (same person, new ID): **{len(s['breaks'])}**"
         f" ({fmt(s['breaks_per_person_hour'], ' per person-hour')})", ""]
    if s["seconds_per_table"]:
        L += ["## People seen per table", "", "| Table | Seconds with someone |", "|---|---|"]
        L += [f"| {t} | {n} |" for t, n in s["seconds_per_table"].items()] + [""]
    if s["objects"]:
        L += ["## Bags and laptops", "", "| Table | Kind | Seconds seen | Mean score |", "|---|---|---|---|"]
        L += [f"| {t} | {c} | {v['seconds']} | {v['mean_score']} |" for (t, c), v in s["objects"].items()] + [""]
    if s["breaks"]:
        L += ["## ID breaks", "", "| Old ID | New ID | Gap |", "|---|---|---|"]
        L += [f"| {a} | {b} | {g} s |" for a, b, g in s["breaks"]] + [""]
    L += ["## Longest tracks", "", "| ID | Table | Seen for | Frames | Table switches | Gaps > 1 s |", "|---|---|---|---|---|---|"]
    for i in sorted(s["tracks"], key=lambda i: -i["dur"])[:15]:
        L.append(f"| {i['id']} | {i['table']} | {i['dur']:.0f} s | {i['frames']} | {i['switches']} | {i['gaps']} |")
    if cmp:
        L += ["", "## Against the observer's taps", "",
              "| Table | Person found when there | Person seen when not | Bag found when there | Bag seen on empty table |",
              "|---|---|---|---|---|"]
        L += [f"| {t} | {fmt(c['person_found'], '%')} of {c['person_s']} s | {fmt(c['person_false'], '%')} |"
              f" {fmt(c['bag_found'], '%')} of {c['bag_s']} s | {fmt(c['bag_false'], '%')} |" for t, c in cmp.items()]
    L += ["", "Low *person found* → lower CONF_THRESHOLD or move the camera; many ID breaks → raise trackTimeoutMs;",
          "high *person seen when not* → check the zone boxes in Room setup (a neighbour's chair inside the zone)."]
    return "\n".join(L) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("tracks", nargs="?", help="tests/logs/tracks-*.csv (default: newest with data)")
    ap.add_argument("--run", help="room-test export: seatsaver-run-<n>.csv")
    a = ap.parse_args()
    if a.tracks:
        path = Path(a.tracks)
    else:
        found = [p for p in sorted(LOGS.glob("tracks-*.csv")) if p.stat().st_size > 60]
        if not found:
            raise SystemExit("No tracks-*.csv with data in tests/logs. Is LOG_DETECTIONS 1 and serial_monitor running?")
        path = found[-1]
    tracks = read_tracks(path)
    if not tracks:
        raise SystemExit(f"{path.name} has no person lines.")
    objects = read_objects(path.with_name(path.name.replace("tracks-", "objects-")))
    s = summarize(tracks, objects)
    cmp = compare_with_run(Path(a.run), tracks, objects) if a.run else None
    text = report(path, s, cmp)
    out = path.with_name(path.name.replace("tracks-", "summary-").replace(".csv", ".md"))
    out.write_text(text, encoding="utf-8")
    print(text)
    print(f"Saved {out}")


if __name__ == "__main__":
    main()
