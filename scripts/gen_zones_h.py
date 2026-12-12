"""Generate device/seatsaver_cam/zones.h from test-room/zones.json (run after editing zones).

  python scripts/gen_zones_h.py
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "test-room" / "zones.json"
DST = ROOT / "device" / "seatsaver_cam" / "zones.h"


def main() -> None:
    data = json.loads(SRC.read_text(encoding="utf-8"))
    w, h = data["frame"]["width"], data["frame"]["height"]
    lines = [
        "// zones.h — GENERATED from test-room/zones.json by scripts/gen_zones_h.py. Do not edit by hand.",
        "#pragma once",
        '#include "seat_logic.h"',
        "",
        f"#define ZONES_VERSION {int(data.get('version', 1))}   // the board fetches newer layouts from the server",
        "",
        "inline std::vector<seat::Zone> buildZones() {",
        "    std::vector<seat::Zone> zones;   // empty until Room setup has scanned the room",
    ]
    if data["tables"]:
        lines.append("    seat::Zone z;")
    for t in data["tables"]:
        pts = ", ".join(f"{{{x / w:.4f}f, {y / h:.4f}f}}" for x, y in t["zone"])
        lines += [
            f'    memset(z.id, 0, sizeof(z.id)); strncpy(z.id, "{t["id"]}", sizeof(z.id) - 1);',
            f"    z.poly = {{{pts}}};",
            "    zones.push_back(z);",
        ]
    lines += ["    return zones;", "}", ""]
    DST.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {DST} ({len(data['tables'])} zones)")


if __name__ == "__main__":
    main()
