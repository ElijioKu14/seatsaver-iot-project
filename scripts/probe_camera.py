"""Watch the board after an upload and say whether the camera started.

  python -u scripts/probe_camera.py COM3 --seconds 60 --log tests/logs/camera-gc2053.log

Exit codes: 0 camera works (frames counted), 1 camera failed to open, 2 no output from the board,
3 board running but no frames yet.
"""
from __future__ import annotations

import argparse
import re
import sys
import time


def main() -> None:
    import serial

    ap = argparse.ArgumentParser()
    ap.add_argument("port")
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--log")
    args = ap.parse_args()
    log = open(args.log, "w", encoding="utf-8") if args.log else None
    ser = None
    for _ in range(15):
        try:
            ser = serial.Serial(args.port, 115200, timeout=1)
            break
        except serial.SerialException:
            time.sleep(2)
    if ser is None:
        print(f"Couldn't open {args.port}.", flush=True)
        sys.exit(2)
    start = time.time()
    last_line = start
    told = False
    booted = video_err = False
    fps_ok = 0
    with ser:
        while time.time() - start < args.seconds:
            line = ser.readline().decode("utf-8", errors="replace").rstrip()
            now = time.time()
            if not line:
                if not told and now - last_line > 12:
                    print(">>> Nothing from the board yet: press RESET on the board once.", flush=True)
                    told = True
                continue
            last_line = now
            if log:
                log.write(line + "\n")
                log.flush()
            if "[seat] zones" in line or "seatsaver-cam" in line:
                booted = True
            if "[VID Err]" in line or "hal_video_open fail" in line or "VOE not init" in line:
                video_err = True
            m = re.search(r"\[status\] fps=([\d.]+)", line)
            if m:
                print(line[:60], flush=True)
                if float(m.group(1)) > 0:
                    fps_ok += 1
                    if fps_ok >= 3:
                        break
                elif video_err and now - start > 25:
                    break
    if fps_ok >= 1:
        print("RESULT: camera works", flush=True)
        sys.exit(0)
    if video_err:
        print("RESULT: camera failed to open with this sensor setting", flush=True)
        sys.exit(1)
    if not booted:
        print("RESULT: no output from the board", flush=True)
        sys.exit(2)
    print("RESULT: board running, but no camera frames", flush=True)
    sys.exit(3)


if __name__ == "__main__":
    main()
