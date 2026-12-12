# SeatSaver: camera-based smart seating for cafés

[![CI](https://github.com/ElijioKu14/seatsaver-iot-project/actions/workflows/ci.yml/badge.svg)](https://github.com/ElijioKu14/seatsaver-iot-project/actions/workflows/ci.yml)

Café seats get "saved" with a bag or held for hours while other people wait, and reservation apps can't see
who is actually sitting down. SeatSaver puts one Realtek AMB82-mini camera board over a group of tables. The
board runs YOLOv4-tiny on its own NPU, gives each person an anonymous ID, maps people and bags to table zones
and runs seat timers (occupied, away, released). A FastAPI server and a mobile-first website then turn those
seat states into QR check-in, reminders, a +60 min extension with a purchase, booking of tables that are free
now or soon, recommendations, and seat points for leaving on time (no fines). A tip recommendation add-on
uses the same camera to confirm which waiter served a table and suggests a tip at checkout. No images are
stored unless staff press Record; seat events carry only table IDs, states and counts.

![Website on emulated phones: live seat map, my table, bookings, waiter duty pad, checkout thank-you](docs/screenshots/overview.png)

## Key results

| What | Result | Source |
|---|---|---|
| Detection on the board | **5.2 frames/s** (4.8–5.9), **65 ms** per frame on the NPU, YOLOv4-tiny | Board serial log, Oct 17 |
| Firmware size | 9.58 MB of 16 MB flash (Realtek AmebaPro2 core 4.1.0) | [`device/README.md`](device/README.md) |
| First room test (Nov 21, one table, 4 people) | Occupied at 13:55:51; away about 30 s after the customers left (13:57:27); released 5 min later (14:02:27); free 11 s after that. Each change reached the server within 2 s | Event log, [slides](docs/slides/seatsaver-presentation.pdf) 14–16 |
| Simulated scenarios (700 noisy runs, real seat logic) | **0 wrong releases**, state accuracy 98.3–100% per scenario, leaving detected after about 30 s | [`tests/scenarios.md`](tests/scenarios.md), [`tests/sim_results.json`](tests/sim_results.json) |
| Load test (60 phones on the live stream, 20 customers, 5 camera events/s, 60 s) | **0 errors**, p95 under 28 ms for every endpoint, camera change reached all phones in 20 ms (p95) | [`tests/load_results.json`](tests/load_results.json) |
| Automated checks | 117 backend tests, 35 seat-logic checks, 14/14 tip-system checks on emulated phones | CI, [`tests/rehearsal/`](tests/rehearsal) |

Tuning in simulation changed two settings before the room test:

| Setting | Before | After | Why |
|---|---|---|---|
| Person present before "occupied" | 3 s | **5 s** | Walk-pasts shown as occupied: 58.7% → 3.0% |
| Grace for checked-in customers | camera's 5 min | **10 min** (server side) | At 5 min, about 56% of 1–10 min step-outs without a bag would be released; at 10 min, 0% |

![Tuning sweeps](docs/charts/tuning-occupied.png)

## Limitations and what I'd improve

- **One real-room test so far.** The Nov 21 test covered one normal visit at one table. The other room
  scenarios (restroom break, bag left behind, no-show, group, Wi-Fi off, dim light) have only been run in
  simulation; the scoring page for them (`/#/test`) is built but has no real-room numbers yet.
- **The tip system has not been tested in a room.** In the Nov 21 test the waiter wore no orange shirt and
  logged no duties, so nothing was matched. It passes on emulated phones and in a simulated whole-system run.
- **The table zone was too small** in the room test: it covered only the tabletop, so a backpack on a bench
  was not counted. The fix is to redo Room setup with the benches inside the zone.
- **Background reminders need HTTPS** (Web Push). Notifications with the site closed have not been checked on
  a real phone yet; reminders inside the open page work.
- **Accounts:** emails are not verified and there is no password reset (no email service).
- **Simulated numbers are from synthetic detections**, not camera footage, and the load test ran on one fast
  development machine. Re-running the release-time sweep gives values within 0.6 points of the saved file;
  the occupied-time sweep and the 700-run scenario results reproduce exactly (checked in CI).
- One camera's field of view limits the zone, and the wide-angle lens distorts the edges.
- Next steps I'd take: run every scenario in the room and report accuracy, wrong releases and time to detect
  before and after tuning; host the backend with a permanent HTTPS address; support several cameras per room.

## How it works

```
AMB82-mini (YOLOv4-tiny on the NPU -> anonymous IDs -> table zones -> seat timers)
   |  POST /api/device/state  (X-Device-Key)      offline: microSD backlog -> POST /api/device/batch
   v
backend (FastAPI + SQLite) --SSE /api/stream--> website (seat map, check-in, booking, points, staff, tips)
   ^
   |  RTSP live video (café network only): staff view, Room setup scan (YOLO11n), orange-shirt waiter check
```

Seat states (all times are settings in `device/seatsaver_cam/config.h`):

```
FREE --person 5 s--> OCCUPIED --nobody 30 s--> AWAY --back 5 s--> OCCUPIED
FREE --bag/laptop only 30 s--> AWAY                       (seat "saved" with a bag)
AWAY --no belongings 5 min--> ABANDONED (released)
AWAY --10 min--> ABANDONED (released; "items left" if a bag is still there)
ABANDONED --empty 10 s--> FREE
```

- The board finds the server by itself on whatever Wi-Fi it joins, and keeps seat events on its microSD card
  when the network is down (replayed in order, duplicates skipped).
- **Room setup:** staff press *Scan room*; the server grabs frames from the board, finds tables and chairs with
  YOLO11n, proposes zones, and the board downloads the saved layout over Wi-Fi (no firmware upload).
- **Customers:** live seat map, QR check-in, reminders, extend, release for points, booking with "free soon"
  prediction and ranked recommendations ([rules](docs/points-rules.md)).
- **Staff:** live camera with zone overlay, Record button, mark a table free, end a session, QR card printing.
- **Tip system:** waiters log duties 1–9 on their phone; the server confirms an orange shirt stopped at that
  table within ±3 min; checkout suggests a tip (base 10%, kept between 5% and 20%) and collects a review; after
  30 checkouts the weights are learned from real tips ([how it works](docs/tip-system.md),
  [walkthrough video](docs/tip-system-walkthrough.mp4)).

## Contents

| Path | What's in it |
|---|---|
| [`backend/`](backend) | FastAPI + SQLite server: device API, live stream, sessions, bookings, prediction, recommendations, points, staff tools, Web Push (VAPID + RFC 8291), room scan, recording, tip system; tests |
| [`website/`](website) | Mobile-first site in plain HTML/JS, served by the backend (installable, service worker for push) |
| [`device/`](device) | AMB82-mini firmware (`seatsaver_cam/`); seat logic in a portable header with PC unit tests and simulators |
| [`scripts/`](scripts) | Start scripts, firmware build/upload/monitor (Windows PowerShell), fake camera, QR cards, zone and room tools, tuning charts |
| [`test-room/`](test-room) | Room layouts (`zones.json`, `zones-demo.json`), camera mounting guide, layout drawing |
| [`tests/`](tests) | Scenario plan and simulated results, tuning sweep, load test, room-test script, emulated-phone rehearsals, a board detection-log summary |
| [`docs/`](docs) | Presentation (PDF), screenshots, tuning charts, tip-system guide and video, demo checklist, room-test and setup guides |

Screenshots: [customer and staff flows](docs/screenshots/customer), [tip system](docs/screenshots/tips). They
were taken on emulated phones (iPhone 13, Pixel 7) against a server with the fake camera.

## Tools used

Python · FastAPI · SQLite · Server-Sent Events · Web Push (VAPID, RFC 8291) · HTML/CSS/JavaScript · C++ (Arduino) · Realtek AMB82-mini · YOLOv4-tiny · OpenCV · YOLO11n (ONNX) · pytest · Playwright · GitHub Actions

## How to run

**Website and server without the board** (any OS, Python 3.10+):

```bash
cd backend
python -m pip install -r requirements.txt
cp .env.example .env
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
# in a second terminal, from the project root: a fake camera
python scripts/fake_device.py --url http://127.0.0.1:8000
```

Open `http://127.0.0.1:8000` (phones on the same Wi-Fi use the computer's IP address). The staff view is
`/#/staff` (login from `STAFF_USER` / `STAFF_PASSWORD` in `backend/.env`; change the default before using it
anywhere else). For live video, Room setup, recording and the waiter check, also install
`backend/requirements-optional.txt`; the room-scan model (11 MB) downloads on first use.

On Windows, `scripts/start_all.bat fake` does all of the above, and `scripts/start_all.bat https` adds a
temporary HTTPS address for phone push reminders. [`docs/public-address.md`](docs/public-address.md) sets up a
fixed public address with Tailscale Funnel.

**Tests:**

```bash
cd backend && python -m pytest -q
cd device/tests && g++ -std=c++17 -O1 -I../seatsaver_cam test_seat_logic.cpp -o t && ./t
```

**Firmware:** needs an AMB82-mini with the JXF37 camera and the Realtek AmebaPro2 Arduino core 4.1.0; see
[`device/README.md`](device/README.md) for setup, Wi-Fi settings, upload and zone calibration, and
[`docs/room-test.md`](docs/room-test.md) for running and scoring a room test. Not included in the repo: the
local database, push keys, `.env`, the downloaded model, recordings, serial logs and the table QR cards (all
made on the machine that runs the server).

## Credits and about

Built as a four-person team project. The board uses Realtek's Ameba Arduino SDK and its YOLOv4-tiny object
detection model; the room scan uses the Ultralytics YOLO11n model in ONNX format.

IoT team project, 2026.
