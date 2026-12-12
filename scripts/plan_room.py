"""Plan the test room: camera height/tilt so the 130° lens covers every seat, plus a top-down layout.

  python scripts/plan_room.py            # reads test-room/room-measurements.json

Writes test-room/layout.svg and test-room/camera-plan.md. Seats are modelled as a 60 cm band
around each table (where chairs and people are). Assumes the camera is centred on the camera wall,
pointing straight into the room and tilted down. The 130° figure is treated as the horizontal field
of view; if Realtek's figure is diagonal the real view is narrower, so the plan keeps a 10% margin.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "test-room" / "room-measurements.json"
SEAT_BAND = 60      # cm around a table where people sit
PERSON_HEAD = 130   # cm: head height of a seated person
MARGIN = 0.90       # use 90% of the field of view


def plan(cfg: dict) -> dict:
    room, cam = cfg["room"], cfg["camera"]
    hfov = math.radians(cam["hfov_deg"]) * MARGIN
    aw, ah = cam["aspect"]
    vfov = 2 * math.atan(math.tan(math.radians(cam["hfov_deg"]) / 2) * ah / aw) * MARGIN
    cx = room["width"] / 2
    # Area that must be visible: tables plus the seat band, clipped to the room.
    xs, ys = [], []
    for t in cfg["tables"]:
        xs += [max(0, t["x"] - SEAT_BAND), min(room["width"], t["x"] + t["w"] + SEAT_BAND)]
        ys += [max(1, t["y"] - SEAT_BAND), min(room["depth"], t["y"] + t["d"] + SEAT_BAND)]
    x0, x1, y_near, y_far = min(xs), max(xs), min(ys), max(ys)
    # Horizontal: the nearest row must fit across the view.
    half_w = max(cx - x0, x1 - cx)
    need_dist = half_w / math.tan(hfov / 2)
    best = None
    corners = [(x - cx, y, z) for x in (x0, x1) for y in (y_near, y_far) for z in (0, PERSON_HEAD)]
    for h in range(150, int(min(cam.get("max_height", 260), room["ceiling"] - 10)) + 1, 5):
        for tilt_deg in range(10, 81):
            t = math.radians(tilt_deg)
            ok = True
            worst = 0.0
            for dx, dy, z in corners:
                dz = z - h  # negative: below the camera
                forward = dy * math.cos(t) - dz * math.sin(t)
                up = dy * math.sin(t) + dz * math.cos(t)
                if forward <= 0:
                    ok = False
                    break
                ha, va = abs(math.atan2(dx, forward)), abs(math.atan2(up, forward))
                worst = max(worst, ha / (hfov / 2), va / (vfov / 2))
                if ha > hfov / 2 or va > vfov / 2:
                    ok = False
                    break
            if ok:
                # prefer the most margin (centred view), then a lower mount
                score = (worst, h)
                if best is None or score < best[0]:
                    best = (score, h, float(tilt_deg), worst)
    result = {
        "area_cm": {"x0": x0, "x1": x1, "y_near": y_near, "y_far": y_far},
        "camera_x_cm": cx, "min_distance_for_width_cm": round(need_dist),
        "hfov_used_deg": round(math.degrees(hfov), 1), "vfov_used_deg": round(math.degrees(vfov), 1),
    }
    if best:
        _, h, tilt, worst = best
        result.update(ok=True, height_cm=h, tilt_down_deg=round(tilt, 1), fov_used_pct=round(worst * 100))
    else:
        result.update(ok=False)
    return result


def half_w_needed(p: dict) -> float:
    a = p["area_cm"]
    return max(p["camera_x_cm"] - a["x0"], a["x1"] - p["camera_x_cm"])


def svg(cfg: dict, p: dict) -> str:
    room = cfg["room"]
    s = 1.0
    W, D = room["width"] * s, room["depth"] * s
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="-40 -60 {W + 80} {D + 110}" font-family="sans-serif" font-size="14">',
           f'<rect x="0" y="0" width="{W}" height="{D}" fill="#faf7f2" stroke="#2b1d14" stroke-width="3"/>',
           f'<text x="0" y="-38" font-size="18" font-weight="bold">Test room (top view, cm) {"" if cfg.get("measured") else "— EXAMPLE VALUES"}</text>']
    cx = p["camera_x_cm"] * s
    half = math.radians(p["hfov_used_deg"]) / 2
    L = D * 1.2
    out.append(f'<clipPath id="room"><rect x="0" y="0" width="{W}" height="{D}"/></clipPath>')
    out.append(f'<path clip-path="url(#room)" d="M{cx},0 L{cx - L * math.tan(half)},{L} L{cx + L * math.tan(half)},{L} Z" fill="#b5693a" opacity="0.10"/>')
    a = p["area_cm"]
    out.append(f'<rect x="{a["x0"]}" y="{a["y_near"]}" width="{a["x1"] - a["x0"]}" height="{a["y_far"] - a["y_near"]}" fill="none" stroke="#b5693a" stroke-dasharray="6 5"/>')
    for t in cfg["tables"]:
        out.append(f'<rect x="{t["x"] - SEAT_BAND / 2}" y="{t["y"] - SEAT_BAND / 2}" width="{t["w"] + SEAT_BAND}" height="{t["d"] + SEAT_BAND}" rx="10" fill="#f3ece1"/>')
        out.append(f'<rect x="{t["x"]}" y="{t["y"]}" width="{t["w"]}" height="{t["d"]}" rx="6" fill="#2b1d14"/>')
        out.append(f'<text x="{t["x"] + t["w"] / 2}" y="{t["y"] + t["d"] / 2 + 5}" fill="#faf7f2" text-anchor="middle" font-weight="bold">{t["id"]}</text>')
        out.append(f'<text x="{t["x"] + t["w"] / 2}" y="{t["y"] + t["d"] + SEAT_BAND / 2 + 16}" text-anchor="middle" fill="#7a6a5e">{t["name"]} · {t["seats"]} seats</text>')
    out.append(f'<circle cx="{cx}" cy="0" r="10" fill="#b5693a"/>')
    label = f'Camera: {p["height_cm"]} cm high, tilted {p["tilt_down_deg"]}° down' if p.get("ok") else "Camera: no valid height — see camera-plan.md"
    out.append(f'<text x="{cx + 16}" y="-12" fill="#b5693a" font-weight="bold">{label}</text>')
    out.append(f'<text x="0" y="{D + 30}" fill="#7a6a5e">Dashed box = area the camera must see (tables + 60 cm seat band). Shaded = horizontal field of view.</text>')
    out.append("</svg>")
    return "\n".join(out)


def main() -> None:
    cfg = json.loads(SRC.read_text(encoding="utf-8"))
    p = plan(cfg)
    (ROOT / "test-room" / "layout.svg").write_text(svg(cfg, p), encoding="utf-8")
    lines = ["# Camera plan", "",
             "_Generated by `scripts/plan_room.py` from `test-room/room-measurements.json`._",
             "" if cfg.get("measured") else "\n> **These are example room values.** Measure the real room, update the JSON, set `\"measured\": true` and run the script again.\n",
             f"- Area to cover (incl. 60 cm seat band): x {p['area_cm']['x0']}–{p['area_cm']['x1']} cm, "
             f"y {p['area_cm']['y_near']}–{p['area_cm']['y_far']} cm from the camera wall",
             f"- Field of view used (90% of spec): {p['hfov_used_deg']}° horizontal, {p['vfov_used_deg']}° vertical",
             f"- Camera position: centred on the camera wall, {p['camera_x_cm']} cm from the left corner"]
    if p.get("ok"):
        lines += [f"- **Mount height: {p['height_cm']} cm**, **tilt: {p['tilt_down_deg']}° downward**",
                  f"- The farthest corner of the seating area uses {p['fov_used_pct']}% of the (already 10%-reduced) view",
                  "", "Maths: every corner of the seating area, at floor level and at seated-head height (130 cm), is projected",
                  "into the tilted camera's frame: forward = dy·cos(t) − dz·sin(t), up = dy·sin(t) + dz·cos(t). Its horizontal",
                  "angle atan(dx/forward) and vertical angle atan(up/forward) must stay inside half the field of view.",
                  "The script tries every height (5 cm steps) and tilt (1° steps) and keeps the one with the most margin."]
    else:
        lines += ["- **No height/tilt up to the limit covers every seat.** Each side of the nearest row must be at least",
                  f"  {round(half_w_needed(p) / math.tan(math.radians(p['hfov_used_deg']) / 2))} cm from the camera wall "
                  "(the 130° lens is wide, but not at its edges). Move the first row back,",
                  "  bring the tables closer together, or use a second camera for some tables."]
    (ROOT / "test-room" / "camera-plan.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps(p, indent=2))


if __name__ == "__main__":
    main()
