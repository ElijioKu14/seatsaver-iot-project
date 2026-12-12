"""scripts/summarize_tracks.py on a made-up detection log and room-test export."""
import csv
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("summarize_tracks", ROOT / "scripts" / "summarize_tracks.py")
st = importlib.util.module_from_spec(spec)
spec.loader.exec_module(st)
T0 = datetime(2026, 11, 5, 7, 0, tzinfo=timezone.utc)


def iso(s):
    return (T0 + timedelta(seconds=s)).isoformat(timespec="milliseconds")


def make_logs(tmp: Path):
    tr = tmp / "tracks-1.csv"
    with tr.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["utc", "ms", "track_id", "table", "x", "y", "hits"])
        for k in range(0, 600):            # person at T1 for 120 s at 5 fps, new ID after a 1 s drop-out at 60 s
            s = k * 0.2
            if 60 <= s < 61:
                continue
            w.writerow([iso(s), int(s * 1000), 1 if s < 60 else 2, "T1", 0.25, 0.5, 10])
        w.writerow([iso(30), 30000, 9, "-", 0.9, 0.9, 1])   # someone walking past, outside every zone
    ob = tmp / "objects-1.csv"
    with ob.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["utc", "ms", "class", "score", "table", "x", "y"])
        for s in range(120, 160):
            w.writerow([iso(s), s * 1000, "backpack", 60, "T1", 0.2, 0.7])
    run = tmp / "seatsaver-run-1.csv"
    with run.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["second", "utc", "table", "really there", "perfect camera", "camera", "correct"])
        for s in range(0, 180):
            truth = "person" if s < 120 else "bag" if s < 160 else "empty"
            w.writerow([s, iso(s)[:19] + "+00:00", "T1", truth, "", "", 1])
    return tr, ob, run


def test_summary_and_comparison(tmp_path):
    tr, ob, run = make_logs(tmp_path)
    tracks, objects = st.read_tracks(tr), st.read_objects(ob)
    s = st.summarize(tracks, objects)
    assert len(s["breaks"]) == 1 and s["breaks"][0][:2] == ("1", "2")    # same person, new ID after the drop-out
    assert s["short"] == 1                                                # the walk-past
    assert 115 <= s["seconds_per_table"]["T1"] <= 120
    assert s["objects"][("T1", "backpack")]["seconds"] == 40
    c = st.compare_with_run(run, tracks, objects)["T1"]
    assert c["person_found"] >= 98 and c["person_false"] < 2   # 1 s slack at the change
    assert c["bag_found"] >= 95 and c["bag_false"] < 6
    text = st.report(tr, s, {"T1": c})
    assert "Likely ID breaks (same person, new ID): **1**" in text and "Against the observer" in text
