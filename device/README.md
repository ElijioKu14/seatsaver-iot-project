# Device — AMB82-mini camera firmware

`seatsaver_cam/` is the firmware for the Realtek AMB82-mini (AmebaPro2 Arduino core **4.1.0**).
It compiles cleanly (verified 2026-10-14 with the official Realtek toolchain: 9.58 MB of 16 MB flash).

| File | What it is |
|---|---|
| `seatsaver_cam/seatsaver_cam.ino` | Main sketch: camera + YOLOv4-tiny on the NPU, Wi-Fi, HTTP to the backend, microSD backlog, RTSP live view with zone overlay |
| `seatsaver_cam/seat_logic.h` | Tracker (anonymous IDs), table zones, seat state machine. No Arduino code, so it is unit-tested on a PC |
| `seatsaver_cam/config.h` | **Edit this:** Wi-Fi, PC IP, device key, timers |
| `seatsaver_cam/zones.h` | Starting layout, generated from `test-room/zones.json`. Newer layouts (Room setup) are downloaded over Wi-Fi |
| `tests/test_seat_logic.cpp` | 35 unit checks (sit down, walk-past, leave, restroom, bag-only, groups, flicker) |
| `tests/sim_sweep.cpp` | Tuning sweeps → `tests/sim_sweep.json` + charts |
| `tests/sim_scenarios.cpp` | 700 noisy simulated runs of the scenario tests → `tests/sim_results.json` |

## First time

With `arduino-cli` on any OS:

```bash
arduino-cli config add board_manager.additional_urls https://github.com/Ameba-AIoT/ameba-arduino-pro2/raw/main/Arduino_package/package_realtek_amebapro2_index.json
arduino-cli core update-index
arduino-cli core install realtek:AmebaPro2@4.1.0
pip install pyserial
```

On Windows, `scripts/device.ps1 -Setup` does the same (it installs `arduino-cli` with winget first):
`powershell -ExecutionPolicy Bypass -File scripts/device.ps1 -Setup`

## Configure

Edit `seatsaver_cam/config.h`:
- `WIFI_SSID` / `WIFI_PASS` — the café/test-room Wi-Fi.
- `SERVER_HOST` — the IP of the computer running the backend (printed by `scripts/start_all.ps1`). Leave it empty to let the board find the server by itself.
- `DEVICE_API_KEY` — same value as in `backend/.env`.
- Keep `ENABLE_RTSP 1` while calibrating zones; set it to `0` afterwards (privacy).

Wi-Fi is optional for step 1: without it, detection and FPS still show on the serial monitor.

## Build, upload, watch

On Windows the helper script builds (writing Wi-Fi, server address and device key from `backend/.env` into
`seatsaver_cam/secrets.h`, which git ignores), uploads and opens the serial log:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\device.ps1 -Upload            # Auto Flash Mode, no buttons
powershell -ExecutionPolicy Bypass -File scripts\device.ps1 -Monitor           # FPS + seat states, saved to tests\logs
```

Any OS, with `arduino-cli` directly (copy the Wi-Fi settings into `config.h` or a `secrets.h` first):

```bash
arduino-cli compile --fqbn realtek:AmebaPro2:Ameba_AMB82-MINI:04_CameraOption=f37 device/seatsaver_cam
arduino-cli upload -p <port> --fqbn realtek:AmebaPro2:Ameba_AMB82-MINI:04_CameraOption=f37 device/seatsaver_cam
```

Plug the board in with its **Micro USB** port. Upload uses Realtek's *Auto Flash Mode*, so normally no
buttons are needed. If the upload fails, run `-Upload -ManualButtons` and, when asked:
**hold UART_DOWNLOAD, press and release RESET, release UART_DOWNLOAD**. After a manual upload press RESET once.
If Windows shows no COM port, install the CH341 driver from wch-ic.com (Realtek's getting-started guide).

## What the serial output shows

```
[status] fps=9.8 ids=2 backlog=0 | T1=occupied p=1 | T2=free p=0 | T3=away p=0 items | T4=free p=0
[seat] T3 occupied -> away
```

- `fps` — frames the NPU processed in the last second (step 1 asks for this number).
- `ids` — people currently tracked (anonymous IDs).
- `backlog` — seat events waiting on the microSD card for Wi-Fi to come back.
- Set `LOG_DETECTIONS 1` to also print `LOG,ms,id,table,x,y` per person per frame (saved as CSV by the monitor).

## Calibrating zones (step 5)

1. Keep `ENABLE_RTSP 1`, upload, open `rtsp://<board-ip>:554/` in VLC (the IP is printed on serial).
2. The overlay draws each table zone (green free / red occupied / yellow away or released) and each person's ID.
3. Edit the `zone` polygons in `test-room/zones.json` (pixels of the 1920×1080 view) until each zone covers a table
   and its chairs, then `python scripts/gen_zones_h.py` and upload again.

## Run the logic tests on a PC (any machine with g++)

```bash
cd device/tests
g++ -std=c++17 -O1 -I../seatsaver_cam test_seat_logic.cpp -o t && ./t
g++ -std=c++17 -O2 -I../seatsaver_cam sim_scenarios.cpp -o sim && ./sim > ../../tests/sim_results.json
```

## Seat states

```
FREE --person 5 s--> OCCUPIED --nobody 30 s--> AWAY --back 5 s--> OCCUPIED
FREE --bag/laptop only 30 s--> AWAY                       (seat "saved" with a bag)
AWAY --no belongings 5 min--> ABANDONED (released)
AWAY --10 min--> ABANDONED (released; "items left" if a bag is still there)
AWAY (bag-only) --bag removed 10 s--> FREE
ABANDONED --empty 10 s--> FREE
```
All times are in `config.h`. Checked-in customers always get the full 10 minutes: if the camera
releases earlier, the backend keeps their session until 10 min after they left and warns them.
Why 5 s and 5/10 min: see `tests/scenarios.md` (tuning sweeps).
