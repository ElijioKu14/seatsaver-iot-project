"""Settings, read from environment variables (or backend/.env)."""
from __future__ import annotations

import os
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = BACKEND_DIR.parent


def _load_dotenv() -> None:
    env_file = BACKEND_DIR / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


_load_dotenv()


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


class Settings:
    def __init__(self) -> None:
        self.db_path = Path(os.environ.get("SEATSAVER_DB", BACKEND_DIR / "data" / "seatsaver.db"))
        self.zones_file = Path(os.environ.get("SEATSAVER_ZONES", PROJECT_DIR / "test-room" / "zones.json"))
        self.website_dir = Path(os.environ.get("SEATSAVER_WEBSITE", PROJECT_DIR / "website"))
        # Shared key the camera sends in the X-Device-Key header.
        self.device_key = os.environ.get("DEVICE_API_KEY", "dev-device-key-change-me")
        # Staff view login (username + password). Change STAFF_PASSWORD in backend/.env for anything but tests.
        self.staff_user = os.environ.get("STAFF_USER", "admin")
        self.staff_password = os.environ.get("STAFF_PASSWORD", "admin")
        self.staff_token_hours = _int("STAFF_TOKEN_HOURS", 12)
        # Live camera video for the staff view. CAMERA_SOURCE: empty = the board's RTSP stream (its IP comes
        # from the heartbeat), an rtsp:// URL or a video file path, or "test" for a moving test pattern.
        self.camera_source = os.environ.get("CAMERA_SOURCE", "")
        self.camera_rtsp_port = _int("CAMERA_RTSP_PORT", 554)
        # Live video is only served on the local network unless this is 1 (the HTTPS tunnel is public).
        self.allow_remote_video = os.environ.get("ALLOW_REMOTE_VIDEO", "0") == "1"
        # Announce this server on the local network so the camera board finds it (UDP 37020). PORT = web port.
        self.finder = os.environ.get("SERVER_FINDER", "1") == "1"
        # While no tables are set up, scan the camera picture by itself and offer the result for review.
        self.auto_scan = os.environ.get("AUTO_SCAN", "1") == "1"
        self.http_port = _int("PORT", 8000)
        # Show login codes in the API response (no email/SMS service needed for the prototype).
        self.dev_show_codes = os.environ.get("DEV_SHOW_CODES", "1") == "1"
        # Customers log in with email + password. The old 6-digit code login (code shown on screen in prototype
        # mode) would let anyone into any account, so it is off unless CODE_LOGIN=1.
        self.code_login = os.environ.get("CODE_LOGIN", "0") == "1"
        # Session and booking rules (minutes).
        self.session_minutes = _int("SESSION_MINUTES", 120)
        self.extension_minutes = _int("EXTENSION_MINUTES", 60)
        self.reminder_before_minutes = _int("REMINDER_BEFORE_MINUTES", 10)
        self.booking_hold_minutes = _int("BOOKING_HOLD_MINUTES", 10)
        self.booking_hold_minutes_trusted = _int("BOOKING_HOLD_MINUTES_TRUSTED", 20)
        self.booking_reserve_lead_minutes = _int("BOOKING_RESERVE_LEAD_MINUTES", 15)
        self.booking_days_ahead = _int("BOOKING_DAYS_AHEAD", 2)
        self.booking_days_ahead_streak = _int("BOOKING_DAYS_AHEAD_STREAK", 7)
        self.default_stay_minutes = _int("DEFAULT_STAY_MINUTES", 75)
        self.away_to_abandon_minutes = _int("AWAY_TO_ABANDON_MINUTES", 10)
        self.free_soon_window_minutes = _int("FREE_SOON_WINDOW_MINUTES", 30)
        self.tick_seconds = _int("TICK_SECONDS", 15)
        self.push_seconds = _int("PUSH_SECONDS", 5)
        # Tip system (step 15). Waiters wear an orange shirt; the server checks the shoulder colour of each person
        # in the board's live video (the board's Arduino SDK has no raw-pixel access) and logs table visits.
        self.waiter_detect = os.environ.get("WAITER_DETECT", "1") == "1"
        self.waiter_fps = _float("WAITER_FPS", 2.0)                 # pictures checked per second
        self.orange_min_share = _float("ORANGE_MIN_SHARE", 0.40)    # share of orange shoulder pixels = waiter
        self.orange_h_lo = _int("ORANGE_H_LO", 5)                   # OpenCV hue 0-180: orange is about 5-22
        self.orange_h_hi = _int("ORANGE_H_HI", 22)
        self.orange_s_min = _int("ORANGE_S_MIN", 160)               # saturation: skin, tan and beige stay below this
        self.orange_v_min = _int("ORANGE_V_MIN", 120)               # brightness: dark browns stay below this
        self.waiter_visit_min_s = _int("WAITER_VISIT_MIN_S", 10)    # a stop this long at a table = one visit
        self.waiter_max_stay_s = _int("WAITER_MAX_STAY_S", 300)     # longer = a seated customer in orange
        self.tip_match_minutes = _int("TIP_MATCH_MINUTES", 3)       # phone log <-> camera visit window (±)
        self.tip_model_min_rows = _int("TIP_MODEL_MIN_ROWS", 30)    # checkouts before the model takes over


settings = Settings()
