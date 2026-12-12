"""Live camera video for the staff view.

Browsers can't play the board's RTSP (H.264) stream, so the server reads it with OpenCV and re-serves it as
MJPEG (a stream of JPEG pictures) that a plain <img> tag shows. The relay saves nothing: only the latest picture
is kept in memory (the staff view's Record button, recorder.py, is the only thing that writes video), and the reader stops 20 s after the last staff viewer leaves.

Needs: pip install opencv-python-headless (start_all does this; the rest of SeatSaver works without it).
"""
from __future__ import annotations

import atexit
import os
import threading
import time
import weakref
from typing import Callable, Optional

# Hide the decoder's start-up chatter ("non-existing PPS 0 referenced"): normal when joining a live stream
# before its next full picture arrives. Must be set before OpenCV opens its first video.
os.environ.setdefault("OPENCV_FFMPEG_LOGLEVEL", "-8")

try:  # optional dependency
    import cv2  # type: ignore
    import numpy as np  # type: ignore
except Exception:  # pragma: no cover - depends on the PC
    cv2 = None
    np = None

# RTSP over TCP: fewer broken frames on Wi-Fi than UDP.
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")

MAX_WIDTH = 960       # resize before JPEG so phones and laptops get a light stream
OUT_FPS = 10          # pictures per second sent to viewers
JPEG_QUALITY = 70
IDLE_STOP_S = 20

_RELAYS: "weakref.WeakSet[VideoRelay]" = weakref.WeakSet()


class VideoRelay:
    def __init__(self, get_source: Callable[[], Optional[str]]):
        self._get_source = get_source
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._viewers = 0
        self._idle_since = time.time()
        self.frame: Optional[bytes] = None
        self.frame_id = 0
        self.frame_time = 0.0
        self.status = "idle"
        self.source: Optional[str] = None
        self._stop = threading.Event()   # set on shutdown so the reader leaves OpenCV before Python exits
        _RELAYS.add(self)

    # ---- viewers
    def acquire(self) -> None:
        with self._lock:
            self._viewers += 1
            if self._thread is None or not self._thread.is_alive():
                self._stop.clear()
                self._thread = threading.Thread(target=self._run, name="video-relay", daemon=True)
                self._thread.start()

    def release(self) -> None:
        with self._lock:
            self._viewers = max(0, self._viewers - 1)
            if self._viewers == 0:
                self._idle_since = time.time()

    def shutdown(self, timeout: float = 8.0) -> None:
        """Stop the reader thread and wait for it (server shutdown, interpreter exit)."""
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout)

    def info(self) -> dict:
        age = time.time() - self.frame_time if self.frame_time else None
        return {
            "available": cv2 is not None,
            "status": self.status if cv2 is not None else "Live video needs OpenCV: pip install opencv-python-headless",
            "source": _redact(self.source or self._source()),
            "streaming": age is not None and age < 3,
            "viewers": self._viewers,
        }

    # ---- reader thread
    def _source(self) -> Optional[str]:
        try:
            return self._get_source()
        except Exception:      # e.g. the database busy for a moment: try again on the next pass
            return None

    def _should_stop(self) -> bool:
        if self._stop.is_set():
            return True
        with self._lock:
            return self._viewers == 0 and time.time() - self._idle_since > IDLE_STOP_S

    def _publish(self, img) -> None:
        h, w = img.shape[:2]
        if w > MAX_WIDTH:
            img = cv2.resize(img, (MAX_WIDTH, int(h * MAX_WIDTH / w)), interpolation=cv2.INTER_AREA)
        ok, jpg = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), JPEG_QUALITY])
        if ok:
            self.frame = jpg.tobytes()
            self.frame_time = time.time()
            self.frame_id += 1

    def _run(self) -> None:
        if cv2 is None:
            return
        while not self._should_stop():
            src = self._source()
            self.source = src
            if not src:
                self.status = "Waiting for the camera to report its address (heartbeat)"
                self._stop.wait(2)
                continue
            if src == "test":
                self._run_test_pattern()
                continue
            self.status = "Connecting to the camera"
            params = []
            if hasattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC"):
                params = [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 6000, cv2.CAP_PROP_READ_TIMEOUT_MSEC, 6000]
            cap = cv2.VideoCapture(src, cv2.CAP_FFMPEG, params) if params else cv2.VideoCapture(src)
            if not cap.isOpened():
                self.status = "Can't reach the camera video (is the board on the same network?)"
                cap.release()
                self._stop.wait(3)
                continue
            self.status = "Live"
            is_file = not src.lower().startswith(("rtsp://", "http://", "https://"))
            last_out = 0.0
            fails = 0
            while not self._should_stop():
                ok, img = cap.read()
                if not ok:
                    if is_file:  # loop a test video file
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        continue
                    fails += 1
                    if fails > 20:
                        self.status = "Camera video stopped; reconnecting"
                        break
                    time.sleep(0.05)
                    continue
                fails = 0
                now = time.time()
                if now - last_out >= 1.0 / OUT_FPS:
                    last_out = now
                    self._publish(img)
                if is_file:
                    time.sleep(1.0 / 30)
            cap.release()
        self.status = "idle"

    def _run_test_pattern(self) -> None:
        self.status = "Live (test pattern: no camera connected)"
        start = time.time()
        while not self._should_stop() and self._source() == "test":
            t = time.time() - start
            img = np.full((540, 960, 3), (40, 32, 26), np.uint8)
            x = int(480 + 380 * np.sin(t * 0.8))
            cv2.rectangle(img, (x - 60, 200), (x + 60, 460), (255, 255, 255), 3)
            cv2.putText(img, "ID 1", (x - 60, 192), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 0), 2)
            for i, (zx, zy) in enumerate([(60, 60), (520, 60), (60, 300), (520, 300)]):
                cv2.rectangle(img, (zx, zy), (zx + 380, zy + 200), (80, 200, 80), 2)
                cv2.putText(img, f"T{i + 1}", (zx + 8, zy + 30), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (80, 200, 80), 2)
            cv2.putText(img, "SeatSaver test pattern " + time.strftime("%H:%M:%S"), (20, 525),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (220, 220, 220), 2)
            self._publish(img)
            self._stop.wait(1.0 / OUT_FPS)


@atexit.register
def _shutdown_all() -> None:
    # A daemon thread still inside OpenCV when the interpreter exits aborts the process
    # ("terminate called without an active exception"), so stop every reader first.
    for relay in list(_RELAYS):
        relay.shutdown()


def _redact(src: Optional[str]) -> Optional[str]:
    """Hide any user:password@ in a camera URL before showing it."""
    if src and "@" in src and "://" in src:
        scheme, rest = src.split("://", 1)
        return scheme + "://***@" + rest.split("@", 1)[1]
    return src
