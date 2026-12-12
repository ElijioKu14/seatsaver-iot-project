"""Make the table QR cards: one PNG per table and a printable PDF (test-room/qr/).

The cards are static: start_all does NOT remake them. Make them once (or again when the laptop's address
changes, the staff view warns you):

  python scripts/make_qr.py --base http://172.20.10.14:8000           # one card per table in the room layout (T1)
  python scripts/make_qr.py --base http://172.20.10.14:8000 --tables T1,T2

Each code opens <base>/checkin?table=<id>. Use the laptop's Wi-Fi address (http://<ip>:8000), not the
temporary https tunnel address, which changes on every start.
Needs: pip install qrcode pillow
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import qrcode
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TABLES = ["T1"]          # the prototype room has one table; more come from Room setup


def font(size: int):
    for name in ("arialbd.ttf", "Arial Bold.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def layout_tables() -> list[dict]:
    zones = Path(os.environ.get("SEATSAVER_ZONES", ROOT / "test-room" / "zones.json"))
    try:
        return json.loads(zones.read_text(encoding="utf-8")).get("tables", [])
    except (OSError, ValueError):
        return []


def make(base: str, tables: list[str], out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    base = base.rstrip("/")
    cards = []
    for tid in tables:
        url = f"{base}/checkin?table={tid}"
        img = qrcode.make(url, box_size=12, border=2).convert("RGB")
        img.save(out / f"{tid}.png")
        # A6-ish card at 150 dpi: 620 x 874 px
        card = Image.new("RGB", (620, 874), "#faf7f2")
        d = ImageDraw.Draw(card)
        d.rectangle([0, 0, 620, 110], fill="#2b1d14")
        d.text((310, 55), "SeatSaver", fill="#faf7f2", font=font(48), anchor="mm")
        card.paste(img.resize((480, 480)), (70, 150))
        d.text((310, 680), f"Table {tid}", fill="#2b1d14", font=font(44), anchor="mm")
        d.text((310, 745), "Scan to check in, extend or leave", fill="#7a6a5e", font=font(28), anchor="mm")
        d.text((310, 800), "Leave on time = seat points", fill="#b5693a", font=font(28), anchor="mm")
        cards.append(card)
    cards[0].save(out / "table-cards.pdf", save_all=True, append_images=cards[1:], resolution=150)
    for old in out.glob("*.png"):          # cards for tables that are no longer in the room
        if old.stem not in tables:
            try:
                old.unlink()
            except OSError:
                pass
    (out / "url.txt").write_text(base + "\n", encoding="utf-8")
    info = {"base": base, "tables": tables, "made_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    (out / "qr.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    return info


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True, help="website address phones reach, e.g. http://192.168.66.40:8000")
    ap.add_argument("--tables", default="", help="comma list; default: the tables in the room layout (T1 if none)")
    ap.add_argument("--out", default=str(ROOT / "test-room" / "qr"))
    args = ap.parse_args()
    if args.tables:
        tables = [t.strip() for t in args.tables.split(",") if t.strip()]
    else:
        tables = [t["id"] for t in layout_tables()] or DEFAULT_TABLES
    host = args.base.split("//")[-1].split(":")[0].split("/")[0]
    if host in ("localhost", "0.0.0.0") or host.startswith("127."):
        raise SystemExit(f"{args.base} only works on this laptop (loopback), not on phones. Connect the laptop to the "
                         "Wi-Fi and use its address, e.g. http://172.20.10.14:8000")
    info = make(args.base, tables, Path(args.out))
    print(f"QR cards for {', '.join(tables)} -> {args.out} (base {info['base']})")


if __name__ == "__main__":
    main()
