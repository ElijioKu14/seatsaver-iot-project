"""The room layout: which tables exist, their names/seats, and each table's zone in the camera picture.

Stored in test-room/zones.json (shared with the firmware build). Saving a new layout bumps "version"; the
board sees the new version in its heartbeat reply and downloads the zones (GET /api/device/zones.txt), so no
re-upload is needed.
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from .config import settings

FRAME_W, FRAME_H = 1920, 1080
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,7}$")


class LayoutError(ValueError):
    pass


def read() -> dict:
    if not settings.zones_file.exists():
        return {"version": 0, "frame": {"width": FRAME_W, "height": FRAME_H}, "tables": []}
    return json.loads(settings.zones_file.read_text(encoding="utf-8"))


def normalized(data: dict | None = None) -> dict:
    """Layout with zones as fractions of the picture (what the website and the board use)."""
    data = data or read()
    w = data.get("frame", {}).get("width", FRAME_W)
    h = data.get("frame", {}).get("height", FRAME_H)
    tables = []
    for t in data.get("tables", []):
        tables.append({
            "id": t["id"], "name": t.get("name", t["id"]), "seats": int(t.get("seats", 2)),
            "features": t.get("features", []),
            "zone": [[round(x / w, 4), round(y / h, 4)] for x, y in t.get("zone", [])],
            "calibrate": bool(t.get("calibrate", False)),
        })
    return {"version": int(data.get("version", 1)), "source": data.get("source", "manual"), "tables": tables}


def zones_txt(data: dict | None = None) -> str:
    """Plain-text zones for the board: 'v <version>' then '<id> <n> x y x y ...' per table."""
    n = normalized(data)
    lines = [f"v {n['version']}"]
    for t in n["tables"]:
        pts = " ".join(f"{x:.4f} {y:.4f}" for x, y in t["zone"])
        lines.append(f"{t['id']} {len(t['zone'])} {pts}")
    return "\n".join(lines) + "\n"


def _bbox(poly):
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def map_positions(tables: list[dict]) -> dict[str, dict]:
    """Seat-map boxes (percent of the map) that follow where the tables are in the camera picture:
    left/right as the camera sees it, far tables at the top. Spread out to use the map, then de-overlapped."""
    if not tables:
        return {}
    shrink = min(1.0, (6 / len(tables)) ** 0.5)
    cs, sizes = [], []
    for t in tables:
        x0, y0, x1, y1 = t.get("table_box") or _bbox(t["zone"])
        cs.append([(x0 + x1) / 2, (y0 + y1) / 2])
        sizes.append([min(38.0, max(24.0, (x1 - x0) * 160)) * shrink, min(30.0, max(18.0, (y1 - y0) * 200)) * shrink])

    def spread(vals, lo, hi):
        a, b = min(vals), max(vals)
        return [(lo + hi) / 2 if b - a < 1e-6 else lo + (v - a) / (b - a) * (hi - lo) for v in vals]

    xs = spread([c[0] for c in cs], 22, 78)
    ys = spread([c[1] for c in cs], 22, 74)
    boxes = {t["id"]: [xs[i] - sizes[i][0] / 2, ys[i] - sizes[i][1] / 2, sizes[i][0], sizes[i][1]]
             for i, t in enumerate(tables)}
    ids = list(boxes)
    for _ in range(200):  # push overlapping boxes apart a little at a time
        moved = False
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                a, b = boxes[ids[i]], boxes[ids[j]]
                ox = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]) + 3
                oy = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]) + 3
                if ox > 0 and oy > 0:
                    moved = True
                    if ox < oy:
                        d = ox / 2 * (1 if a[0] + a[2] / 2 <= b[0] + b[2] / 2 else -1)
                        a[0] -= d; b[0] += d
                    else:
                        d = oy / 2 * (1 if a[1] + a[3] / 2 <= b[1] + b[3] / 2 else -1)
                        a[1] -= d; b[1] += d
        if not moved:
            break
    # fit inside the map, keeping relative positions
    minx = min(b[0] for b in boxes.values()); maxx = max(b[0] + b[2] for b in boxes.values())
    miny = min(b[1] for b in boxes.values()); maxy = max(b[1] + b[3] for b in boxes.values())
    sx = min(1.0, 94 / (maxx - minx)); sy = min(1.0, 86 / (maxy - miny))
    ox = 3 - minx * sx if minx < 3 or maxx > 97 else 0
    oy = 7 - miny * sy if miny < 7 or maxy > 93 else 0
    for b in boxes.values():
        if ox or sx < 1:
            b[0] = b[0] * sx + ox; b[2] *= sx
        if oy or sy < 1:
            b[1] = b[1] * sy + oy; b[3] *= sy
    return {k: {"x": round(v[0], 1), "y": round(v[1], 1), "w": round(v[2], 1), "h": round(v[3], 1)} for k, v in boxes.items()}


def validate(tables: list[dict]) -> list[dict]:
    if not tables:
        raise LayoutError("Add at least one table.")
    if len(tables) > 30:
        raise LayoutError("At most 30 tables per camera.")
    out, used = [], set()
    for i, t in enumerate(tables, 1):
        tid = str(t.get("id") or "").strip()
        if not tid or tid in used:
            n = i
            while f"T{n}" in used or any(str(x.get("id")) == f"T{n}" for x in tables[i:]):
                n += 1
            tid = f"T{n}"
        if not ID_RE.match(tid):
            raise LayoutError(f"Table id '{tid}' must be 1-7 letters/digits.")
        used.add(tid)
        name = str(t.get("name") or tid).strip()[:30]
        try:
            seats = int(t.get("seats", 2))
        except (TypeError, ValueError):
            raise LayoutError(f"{name}: seats must be a number.")
        if not 1 <= seats <= 20:
            raise LayoutError(f"{name}: seats must be 1-20.")
        zone = t.get("zone") or []
        if len(zone) < 3 or len(zone) > 12:
            raise LayoutError(f"{name}: the area needs 3-12 corners.")
        pts = []
        for p in zone:
            x, y = float(p[0]), float(p[1])
            if not (0 <= x <= 1 and 0 <= y <= 1):
                raise LayoutError(f"{name}: the area must be inside the picture.")
            pts.append([round(x, 4), round(y, 4)])
        x0, y0, x1, y1 = _bbox(pts)
        if (x1 - x0) < 0.02 or (y1 - y0) < 0.02:
            raise LayoutError(f"{name}: the area is too small.")
        row = {"id": tid, "name": name, "seats": seats, "features": list(t.get("features") or []), "zone": pts}
        if t.get("table_box"):
            row["table_box"] = [float(v) for v in t["table_box"]]
        out.append(row)
    return out


def save(tables: list[dict], source: str = "room-scan") -> dict:
    """Validate and write a new layout; returns the normalized layout. The caller updates the database."""
    rows = validate(tables)
    old = read()
    maps = map_positions(rows)
    data = {
        "_comment": "Room layout. Written by the staff view's Room setup (scan + review). Zones are camera-picture "
                    "pixels in a 1920x1080 frame. The board downloads changes by itself (version).",
        "version": int(old.get("version", 1)) + 1,
        "source": source,
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "frame": {"width": FRAME_W, "height": FRAME_H},
        "device_id": old.get("device_id", "cam-01"),
        "tables": [{
            "id": r["id"], "name": r["name"], "seats": r["seats"], "features": r["features"],
            "map": maps[r["id"]],
            "zone": [[round(x * FRAME_W), round(y * FRAME_H)] for x, y in r["zone"]],
        } for r in rows],
    }
    f = settings.zones_file
    f.parent.mkdir(parents=True, exist_ok=True)
    if f.exists():
        backup = f.with_name(f"zones-backup-{datetime.now():%Y%m%d-%H%M%S}.json")
        backup.write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(f)
    return normalized(data)
