# Backend

FastAPI + SQLite. Serves the API and the website (`../website`) on one port.

```bash
cd backend
python -m pip install -r requirements.txt                 # core server
python -m pip install -r requirements-optional.txt        # live video, room scan, waiter check, recording
cp .env.example .env                                      # then edit it
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

On Windows, `scripts/start_all.bat` from the project root does all of this (venv, packages, `.env`, server).

Tests: `cd backend && python -m pytest -q` (117 tests with the optional packages; without OpenCV
and NumPy, the video, room-scan and recording test files are skipped). Load test: `python tests/load_test.py` from the project root.

| Endpoint | Who | What |
|---|---|---|
| `POST /api/device/state` | camera | one seat-state change (`X-Device-Key` header) |
| `POST /api/device/batch` | camera | offline replay, in order; duplicate `event_uid`s skipped |
| `POST /api/device/heartbeat`, `GET /api/time` | camera | health, clock fallback |
| `GET /api/tables`, `GET /api/stream` | website | seat states + predicted free time; live updates (SSE) |
| `GET /api/availability?at=&party=` | website | free now / free soon / free then, plus ranked recommendations |
| `POST /api/auth/signup`, `/api/auth/login` | website | customer account: email + password chosen by the customer (PBKDF2 hash; 8 wrong tries → 10-min wait) |
| `POST /api/auth/request-code`, `/verify` | — | old 6-digit code login; off unless `CODE_LOGIN=1` |
| `POST /api/checkin`, `/api/sessions/{id}/extend`, `/leave` | website | session flow, points |
| `POST /api/bookings`, `DELETE /api/bookings/{id}` | website | book-ahead |
| `GET /api/me`, `/api/me/notifications` | website | points, fair-share, bookings, reminders |
| `GET /api/push/key`, `POST /api/push/subscribe` | website | Web Push (background reminders; page must be HTTPS) |
| `GET /api/admin/summary`, `POST /api/admin/tick` | staff | tables, cameras, events; run reminders now |
| `POST /api/staff/tables/{id}/clear`, `/api/staff/sessions/{id}/end` | staff | mark a table free; end a session (no penalty) |
| `GET /checkin?table=T1` | QR code | redirects to the website check-in page |

Data: `backend/data/seatsaver.db` (delete it to start fresh); `backend/data/vapid.json` holds the push keys (keep it).
Neither is in git. Settings: `backend/.env` (device key, staff login, timers, Wi-Fi for the firmware build); see
`.env.example`. Tables come from `test-room/zones.json`. The room scan and waiter check download the YOLO11n
ONNX model (11 MB) into `backend/data/models/` the first time they run.
