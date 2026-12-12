"""Check that the board's serial port can be opened (nothing else is using it).

  python scripts/port_check.py COM3            # exit 0 = free, 2 = busy, 3 = not found
  python scripts/port_check.py COM3 --wait 120 # keep trying for up to 120 s
"""
from __future__ import annotations

import argparse
import sys
import time


def try_open(port: str) -> tuple[int, str]:
    import serial
    from serial.tools import list_ports

    if port.upper() not in {p.device.upper() for p in list_ports.comports()}:
        return 3, f"{port} not found (is the board plugged in?)"
    try:
        with serial.Serial(port, 115200, timeout=0.2):
            pass
        return 0, f"{port} is free"
    except serial.SerialException as e:
        return 2, f"{port} is busy or blocked: {e}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("port")
    ap.add_argument("--wait", type=float, default=0, help="seconds to keep retrying")
    args = ap.parse_args()
    end = time.time() + args.wait
    code, msg = try_open(args.port)
    print(msg, flush=True)
    told = False
    while code != 0 and time.time() < end:
        if not told:
            print(f"Waiting up to {args.wait:.0f} s for {args.port}. Close any serial monitor "
                  "(Arduino IDE, PuTTY, Tera Term...), or unplug the board and plug it back in.", flush=True)
            told = True
        time.sleep(3)
        code, msg = try_open(args.port)
        if code == 0:
            print(msg, flush=True)
    sys.exit(code)


if __name__ == "__main__":
    main()
