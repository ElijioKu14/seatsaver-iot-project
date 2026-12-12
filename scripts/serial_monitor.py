"""Read the AMB82-mini's serial output, save it, and summarise FPS and seat changes.

  python scripts/serial_monitor.py                 # auto-pick the board's COM port
  python scripts/serial_monitor.py --port COM5 --minutes 5

Writes tests/logs/serial-<time>.log (everything), and with LOG_DETECTIONS 1 in device/seatsaver_cam/config.h
tests/logs/tracks-<time>.csv (each person track, every frame) and objects-<time>.csv (bags / laptops).
Each row starts with the PC's UTC time so it lines up with room-test runs. Summary: scripts/summarize_tracks.py.
Needs: pip install pyserial
"""
from __future__ import annotations

import argparse
import re
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def pick_port() -> str:
    from serial.tools import list_ports

    ports = list(list_ports.comports())
    for p in ports:
        text = f"{p.description} {p.manufacturer} {p.hwid}".lower()
        if any(k in text for k in ("ch34", "wch", "usb serial", "usb-serial", "cp210", "ftdi")):
            return p.device
    if ports:
        return ports[0].device
    raise SystemExit("No serial port found. Is the board plugged in? Check Device Manager > Ports.")


def main() -> None:
    import serial

    ap = argparse.ArgumentParser()
    ap.add_argument("--port")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--minutes", type=float, default=0, help="stop after this long (0 = until Ctrl+C)")
    args = ap.parse_args()
    port = args.port or pick_port()
    logs = ROOT / "tests" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    raw = (logs / f"serial-{stamp}.log").open("w", encoding="utf-8")
    csv = (logs / f"tracks-{stamp}.csv").open("w", encoding="utf-8")
    csv.write("utc,ms,track_id,table,x,y,hits\n")
    objs = (logs / f"objects-{stamp}.csv").open("w", encoding="utf-8")
    objs.write("utc,ms,class,score,table,x,y\n")
    fps_values: list[float] = []
    changes: list[str] = []
    print(f"Reading {port} at {args.baud} baud. Ctrl+C to stop.", flush=True)
    end = time.time() + args.minutes * 60 if args.minutes else None
    ser = None
    for attempt in range(10):  # the port can stay busy for a moment right after an upload
        try:
            ser = serial.Serial(port, args.baud, timeout=1)
            break
        except serial.SerialException as e:
            if attempt == 9:
                raise SystemExit(f"Couldn't open {port}: {e}. Close other serial programs or replug the board.")
            time.sleep(2)
    with ser:
        try:
            while end is None or time.time() < end:
                line = ser.readline().decode("utf-8", errors="replace").strip()  # the board puts stray \r before some lines
                if not line:
                    continue
                print(line, flush=True)
                raw.write(f"{datetime.now():%H:%M:%S.%f}"[:-3] + " " + line + "\n")
                raw.flush()
                if line.startswith(("LOG,", "OBJ,")):
                    utc = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                    (csv if line.startswith("LOG,") else objs).write(f"{utc},{line[4:]}\n")
                m = re.search(r"fps=([\d.]+)", line)
                if m and float(m.group(1)) > 0:
                    fps_values.append(float(m.group(1)))
                if line.startswith("[seat]") and "->" in line:
                    changes.append(line)
        except KeyboardInterrupt:
            pass
    raw.close()
    csv.close()
    objs.close()
    print("\n=== summary ===")
    if fps_values:
        print(f"FPS: mean {statistics.mean(fps_values):.1f}, min {min(fps_values):.1f}, "
              f"max {max(fps_values):.1f} over {len(fps_values)} s")
    print(f"Seat changes: {len(changes)}")
    for c in changes[-10:]:
        print("  " + c)
    print(f"Saved: {raw.name}")


if __name__ == "__main__":
    main()
