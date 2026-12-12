"""Record the camera video from the staff view (proof of concept for the presentation).

Nothing is saved unless staff press **Record**. While recording, the server takes the same live pictures as the
staff view (the board's own drawing is already on them: table outlines with the board's seat state, people boxes
with IDs) and adds what only the server knows:
  - an orange "Waiter" box around people the orange-shirt check marks as waiters,
  - a bar under the picture: REC, date and time, and each table's state as the website shows it.

Files: backend/data/recordings/seatsaver-YYYYMMDD-HHMMSS.mp4 (H.264, plays in any browser and in PowerPoint).
Writing uses the ffmpeg that comes with the `imageio-ffmpeg` package (start_all installs it); without it the
recording is saved as .avi (Motion-JPEG), which VLC and PowerPoint play but browsers don't.

Safety limits: stops by itself after MAX_MINUTES or when the disk has less than MIN_FREE_GB left.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from . import video

FPS = 10
MAX_MINUTES = 30
MIN_FREE_GB = 1.0
BAR_H = 44
NAME_RE = re.compile(r"^seatsaver-\d{8}-\d{6}\.(mp4|avi)$")

ORANGE = (0, 140, 255)          # BGR
STATE_COLOR = {"free": (80, 190, 80), "occupied": (60, 60, 230), "reserved": (220, 140, 60),
               "away": (40, 200, 230), "abandoned": (40, 120, 240)}


def ffmpeg_exe() -> Optional[str]:
    try:
        import imageio_ffmpeg  # type: ignore
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


class Recorder:
    def __init__(self, relay: "video.VideoRelay", folder: Path,
                 get_tables: Callable[[], list[tuple[str, str]]], get_people: Callable[[], list[dict]]):
        self.relay = relay
        self.folder = Path(folder)
        self._get_tables = get_tables
        self._get_people = get_people
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.file: Optional[Path] = None
        self.started_at: Optional[float] = None
        self.frames = 0
        self.message = ""

    # ---- control
    @property
    def recording(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> dict:
        if video.cv2 is None:
            raise RuntimeError("Recording needs OpenCV on this computer: pip install opencv-python-headless")
        with self._lock:
            if self.recording:
                return self.status()
            self.folder.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(self.folder).free < MIN_FREE_GB * 1e9:
                raise RuntimeError(f"Less than {MIN_FREE_GB:g} GB free on this computer's disk.")
            ext = "mp4" if ffmpeg_exe() else "avi"
            self.file = self.folder / f"seatsaver-{datetime.now():%Y%m%d-%H%M%S}.{ext}"
            live = self.relay.frame is not None and time.time() - self.relay.frame_time < 3
            self.started_at, self.frames = time.time(), 0
            self.message = "Recording" if live else "Waiting for the camera picture"
            self._stop.clear()
            self.relay.acquire()
            self._thread = threading.Thread(target=self._run, name="recorder", daemon=True)
            self._thread.start()
        return self.status()

    def stop(self, wait: float = 15.0) -> dict:
        t = self._thread
        self._stop.set()
        if t is not None:
            t.join(wait)
        return self.status()

    def status(self) -> dict:
        rec = self.recording
        return {"recording": rec, "file": self.file.name if (rec and self.file) else None,
                "seconds": round(time.time() - self.started_at) if (rec and self.started_at) else 0,
                "frames": self.frames, "message": self.message, "max_minutes": MAX_MINUTES,
                "format": "mp4" if ffmpeg_exe() else "avi", "available": video.cv2 is not None}

    # ---- files
    def files(self) -> list[dict]:
        if not self.folder.exists():
            return []
        out = []
        current = self.file.name if (self.recording and self.file) else None
        for p in sorted(self.folder.iterdir(), reverse=True):
            if NAME_RE.match(p.name) and p.name != current:
                st = p.stat()
                out.append({"name": p.name, "bytes": st.st_size, "mb": round(st.st_size / 1e6, 1),
                            "created": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                            "plays_in_browser": p.suffix == ".mp4"})
        return out

    def path(self, name: str) -> Optional[Path]:
        if not NAME_RE.match(name):
            return None
        p = self.folder / name
        return p if p.is_file() else None

    def delete(self, name: str) -> bool:
        if self.recording and self.file and self.file.name == name:
            return False
        p = self.path(name)
        if p is None:
            return False
        p.unlink()
        return True

    # ---- drawing
    def compose(self, img, now: float, tables: list[tuple[str, str]], people: list[dict]):
        cv2, np = video.cv2, video.np
        h, w = img.shape[:2]
        for p in people:
            if not p.get("waiter"):
                continue
            x0, y0, x1, y1 = p["box"]
            a, b = (int(x0 * w), int(y0 * h)), (int(x1 * w), int(y1 * h))
            cv2.rectangle(img, a, b, ORANGE, 3)
            label = "Waiter" + (f" @ {p['table']}" if p.get("table") else "")
            (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
            ty = a[1] - 6 if a[1] - th - 10 > 0 else b[1] + th + 8
            cv2.rectangle(img, (a[0], ty - th - 6), (a[0] + tw + 8, ty + 4), ORANGE, -1)
            cv2.putText(img, label, (a[0] + 4, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
        bar = np.full((BAR_H, w, 3), (26, 32, 40), np.uint8)
        if int(now * 2) % 2 == 0:
            cv2.circle(bar, (18, BAR_H // 2), 8, (40, 40, 230), -1)
        cv2.putText(bar, "REC  " + datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S"), (32, 29),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (235, 235, 235), 2)
        x = 270
        for tid, state in tables:
            text = f"{tid} {state.capitalize()}"
            (tw, _), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 2)
            if x + tw + 24 > w - 90:
                break
            cv2.circle(bar, (x + 6, BAR_H // 2), 6, STATE_COLOR.get(state, (180, 180, 180)), -1)
            cv2.putText(bar, text, (x + 16, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (235, 235, 235), 2)
            x += tw + 34
        cv2.putText(bar, "SeatSaver", (w - 88, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (150, 170, 190), 1)
        return np.vstack([img, bar])

    # ---- writer thread
    def _open_writer(self, w: int, h: int):
        exe = ffmpeg_exe()
        if self.file.suffix == ".mp4" and exe:
            cmd = [exe, "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}",
                   "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                   "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(self.file)]
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags)
            return ("ffmpeg", proc)
        vw = video.cv2.VideoWriter(str(self.file), video.cv2.VideoWriter_fourcc(*"MJPG"), FPS, (w, h))
        return ("cv2", vw)

    def _run(self) -> None:
        cv2, np = video.cv2, video.np
        writer, size, frame, last_id = None, None, None, -1
        tables: list[tuple[str, str]] = []
        tables_at = 0.0
        next_t = time.time()
        try:
            while not self._stop.is_set():
                now = time.time()
                if now - self.started_at > MAX_MINUTES * 60:
                    self.message = f"Stopped after {MAX_MINUTES} min (limit)"
                    break
                if self.relay.frame_id != last_id and self.relay.frame is not None:
                    last_id = self.relay.frame_id
                    img = cv2.imdecode(np.frombuffer(self.relay.frame, np.uint8), cv2.IMREAD_COLOR)
                    if img is not None:
                        if now - tables_at >= 1.0:
                            try:
                                tables = self._get_tables()
                            except Exception:
                                pass
                            tables_at = now
                        try:
                            people = self._get_people()
                        except Exception:
                            people = []
                        frame = self.compose(img, now, tables, people)
                if frame is None:
                    if now - self.started_at > 20:
                        self.message = "No camera picture: nothing recorded"
                        break
                    time.sleep(0.2)
                    next_t = time.time()
                    continue
                if writer is None:
                    h, w = frame.shape[:2]
                    size = (w - w % 2, h - h % 2)
                    writer = self._open_writer(*size)
                    self.message = "Recording"
                if (frame.shape[1], frame.shape[0]) != size:
                    frame = cv2.resize(frame, size)
                # Keep real time: one picture per 1/FPS s, repeating the last one if the camera is slower.
                while next_t <= time.time():
                    self._write(writer, frame)
                    next_t += 1.0 / FPS
                if self.frames % (FPS * 30) == 0 and shutil.disk_usage(self.folder).free < MIN_FREE_GB * 0.5e9:
                    self.message = "Stopped: the disk is almost full"
                    break
                self._stop.wait(max(0.0, next_t - time.time()))
        except Exception as exc:  # never take the server down
            self.message = f"Recording stopped: {exc}"
        finally:
            self._close(writer)
            self.relay.release()
            if self.frames == 0 and self.file and self.file.exists():
                self.file.unlink()
            elif self.message in ("Recording", "Waiting for the camera picture"):
                self.message = f"Saved {self.file.name}"

    def _write(self, writer, frame) -> None:
        kind, w = writer
        if kind == "ffmpeg":
            w.stdin.write(frame.tobytes())
        else:
            w.write(frame)
        self.frames += 1

    def _close(self, writer) -> None:
        if writer is None:
            return
        kind, w = writer
        if kind == "ffmpeg":
            try:
                w.stdin.close()
                w.wait(30)
            except Exception:
                w.kill()
        else:
            w.release()
