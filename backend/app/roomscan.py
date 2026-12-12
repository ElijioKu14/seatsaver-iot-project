"""Room scan: find the tables (and the chairs around them) in the camera picture and propose table zones.

Runs on the computer that runs the server (PC or laptop), not on the board: a stronger detector (YOLO11n,
COCO classes, ~11 MB, downloaded once) looks at ~15 frames of the live video, keeps what it sees in most of
them, and turns each table + its chairs into a seat zone. Staff review the proposal before it is saved.

All coordinates here are fractions of the picture (0..1), x to the right, y down.
"""
from __future__ import annotations

import threading
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .config import BACKEND_DIR

try:
    import cv2  # type: ignore
    import numpy as np  # type: ignore
except Exception:  # pragma: no cover
    cv2 = None
    np = None

MODEL_URL = "https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11n.onnx"
MODEL_PATH = BACKEND_DIR / "data" / "models" / "yolo11n.onnx"
MODEL_BYTES = 10_930_182

# COCO class ids
PERSON, CHAIR, COUCH, DINING_TABLE, BENCH = 0, 56, 57, 60, 13
TABLE_CLASSES = {DINING_TABLE}
SEAT_CLASSES = {CHAIR, COUCH, BENCH}

Box = tuple[float, float, float, float]  # x0, y0, x1, y1


@dataclass
class Det:
    cls: int
    score: float
    box: Box


@dataclass
class Cluster:
    box: Box
    score: float
    hits: int
    boxes: list = field(default_factory=list)


# --------------------------------------------------------------------------- model

def ensure_model(log: Callable[[str], None] = print) -> Path:
    if MODEL_PATH.exists() and MODEL_PATH.stat().st_size == MODEL_BYTES:
        return MODEL_PATH
    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = MODEL_PATH.with_suffix(".part")
    log("Downloading the room-scan model (11 MB, one time)...")
    with urllib.request.urlopen(MODEL_URL, timeout=60) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 16):
            f.write(chunk)
    if tmp.stat().st_size != MODEL_BYTES:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("Room-scan model download was incomplete; try again.")
    tmp.replace(MODEL_PATH)
    return MODEL_PATH


_net = None
_net_lock = threading.Lock()   # the room scan and the waiter detector share one network


def _load_net():
    global _net
    if _net is None:
        if cv2 is None:
            raise RuntimeError("Room scan needs OpenCV: pip install opencv-python-headless")
        _net = cv2.dnn.readNetFromONNX(str(ensure_model()))
    return _net


def detect(img, conf: float = 0.25, size: int = 640, classes: Optional[set] = None) -> list[Det]:
    """Run YOLO11n on one BGR picture. Returns tables/seats (or `classes`), boxes as fractions of the picture."""
    net = _load_net()
    h, w = img.shape[:2]
    s = size / max(w, h)
    nw, nh = int(round(w * s)), int(round(h * s))
    canvas = np.full((size, size, 3), 114, np.uint8)
    canvas[:nh, :nw] = cv2.resize(img, (nw, nh))
    blob = cv2.dnn.blobFromImage(canvas, 1 / 255.0, (size, size), swapRB=True)
    with _net_lock:
        net.setInput(blob)
        out = net.forward()
    return decode(out, s, w, h, conf, classes=classes)


def decode(out, scale: float, w: int, h: int, conf: float = 0.25, nms: float = 0.45,
           classes: Optional[set] = None) -> list[Det]:
    """YOLO11 output (1, 84, N): cx, cy, bw, bh, then 80 class scores."""
    pred = np.asarray(out)[0].T  # (N, 84)
    scores = pred[:, 4:]
    cls = scores.argmax(1)
    best = scores[np.arange(len(cls)), cls]
    keep = (best >= conf) & np.isin(cls, list(classes if classes is not None else TABLE_CLASSES | SEAT_CLASSES))
    pred, cls, best = pred[keep], cls[keep], best[keep]
    dets: list[Det] = []
    if not len(pred):
        return dets
    cx, cy, bw, bh = (pred[:, i] / scale for i in range(4))
    x0, y0 = cx - bw / 2, cy - bh / 2
    rects = [[float(a), float(b), float(c), float(d)] for a, b, c, d in zip(x0, y0, bw, bh)]
    for c in set(cls.tolist()):
        idx = [i for i in range(len(cls)) if cls[i] == c]
        kept = cv2.dnn.NMSBoxes([rects[i] for i in idx], [float(best[i]) for i in idx], conf, nms)
        for k in np.array(kept).flatten():
            i = idx[int(k)]
            x, y, bw_, bh_ = rects[i]
            box = (max(0.0, x / w), max(0.0, y / h), min(1.0, (x + bw_) / w), min(1.0, (y + bh_) / h))
            dets.append(Det(int(c), float(best[i]), box))
    return dets


# --------------------------------------------------------------------------- merging frames

def iou(a: Box, b: Box) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def cluster(boxes: list[tuple[Box, float]], frames: int, min_share: float = 0.4, thr: float = 0.4) -> list[Cluster]:
    """Group boxes seen in different frames; keep groups seen in at least min_share of the frames."""
    groups: list[Cluster] = []
    for box, score in sorted(boxes, key=lambda b: -b[1]):
        g = next((g for g in groups if iou(g.box, box) >= thr), None)
        if g is None:
            groups.append(Cluster(box, score, 1, [box]))
        else:
            g.boxes.append(box)
            g.hits += 1
            g.score = max(g.score, score)
            g.box = tuple(float(np.median([b[i] for b in g.boxes])) for i in range(4)) if np is not None else box
    need = max(1, int(round(frames * min_share)))
    return [g for g in groups if g.hits >= need]


def _center(b: Box) -> tuple[float, float]:
    return ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)


def _grow(b: Box, fx: float, fy_up: float, fy_down: float) -> Box:
    w, h = b[2] - b[0], b[3] - b[1]
    return (max(0.0, b[0] - w * fx), max(0.0, b[1] - h * fy_up), min(1.0, b[2] + w * fx), min(1.0, b[3] + h * fy_down))


def _inside(p: tuple[float, float], b: Box) -> bool:
    return b[0] <= p[0] <= b[2] and b[1] <= p[1] <= b[3]


def build_tables(tables: list[Cluster], seats: list[Cluster]) -> list[dict]:
    """Each table gets the chairs whose centre is near it; its zone covers table + chairs, where people sit."""
    out = []
    owner: dict[int, int] = {}
    for si, s in enumerate(seats):
        c = _center(s.box)
        best, best_d = None, 9.0
        for ti, t in enumerate(tables):
            if _inside(c, _grow(t.box, 0.6, 0.6, 0.6)):
                tc = _center(t.box)
                d = (c[0] - tc[0]) ** 2 + (c[1] - tc[1]) ** 2
                if d < best_d:
                    best, best_d = ti, d
        if best is not None:
            owner[si] = best
    for ti, t in enumerate(tables):
        mine = [seats[si] for si, o in owner.items() if o == ti]
        boxes = [t.box] + [s.box for s in mine]
        u = (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))
        # People sitting are taller than the table: extend up; the tracker's anchor sits low on the body.
        zone = _grow(u, 0.08, 0.35, 0.10)
        n_seats = sum(3 if s_cls == COUCH else 1 for s_cls in [getattr(s, "cls", CHAIR) for s in mine])
        out.append({
            "table_box": [round(v, 4) for v in t.box],
            "zone_box": list(zone),
            "seats": max(2, n_seats) if mine else 2,
            "chairs_found": len(mine),
            "score": round(t.score, 2),
            "seen": t.hits,
        })
    _split_overlaps(out)
    out.sort(key=lambda r: (round(_center(r["table_box"])[1] * 3), _center(r["table_box"])[0]))
    for i, r in enumerate(out, 1):
        r["id"] = f"T{i}"
        r["name"] = f"Table {i}"
        r["zone"] = rect_poly(r.pop("zone_box"))
    return out


def _split_overlaps(rows: list[dict]) -> None:
    """Zones of neighbouring tables must not overlap: cut the overlap at the middle between the two tables."""
    for _ in range(3):
        for i in range(len(rows)):
            for j in range(i + 1, len(rows)):
                a, b = list(rows[i]["zone_box"]), list(rows[j]["zone_box"])
                ox = min(a[2], b[2]) - max(a[0], b[0])
                oy = min(a[3], b[3]) - max(a[1], b[1])
                if ox <= 0 or oy <= 0:
                    continue
                ca, cb = _center(rows[i]["table_box"]), _center(rows[j]["table_box"])
                if abs(ca[0] - cb[0]) >= abs(ca[1] - cb[1]):
                    mid = (rows[i]["table_box"][2] + rows[j]["table_box"][0]) / 2 if ca[0] < cb[0] else \
                          (rows[j]["table_box"][2] + rows[i]["table_box"][0]) / 2
                    if ca[0] < cb[0]:
                        a[2], b[0] = min(a[2], mid), max(b[0], mid)
                    else:
                        b[2], a[0] = min(b[2], mid), max(a[0], mid)
                else:
                    mid = (rows[i]["table_box"][3] + rows[j]["table_box"][1]) / 2 if ca[1] < cb[1] else \
                          (rows[j]["table_box"][3] + rows[i]["table_box"][1]) / 2
                    if ca[1] < cb[1]:
                        a[3], b[1] = min(a[3], mid), max(b[1], mid)
                    else:
                        b[3], a[1] = min(b[3], mid), max(a[1], mid)
                rows[i]["zone_box"], rows[j]["zone_box"] = tuple(a), tuple(b)


def rect_poly(b) -> list[list[float]]:
    x0, y0, x1, y1 = (round(float(v), 4) for v in b)
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


# --------------------------------------------------------------------------- one scan

def scan(frames: list, detector: Callable = detect) -> dict:
    """frames: BGR pictures of the (ideally empty) room. Returns the proposed tables."""
    table_boxes, seat_boxes = [], []
    seat_cls: dict[Box, int] = {}
    for img in frames:
        for d in detector(img):
            if d.cls in TABLE_CLASSES:
                table_boxes.append((d.box, d.score))
            elif d.cls in SEAT_CLASSES:
                seat_boxes.append((d.box, d.score))
                seat_cls[d.box] = d.cls
    n = max(1, len(frames))
    tables = cluster(table_boxes, n)
    seats = cluster(seat_boxes, n)
    for s in seats:  # remember whether it's a chair or a couch
        s.cls = max((seat_cls.get(b, CHAIR) for b in s.boxes), key=lambda c: c == COUCH)
    rows = build_tables(tables, seats)
    return {
        "frames": len(frames),
        "tables": rows,
        "chairs": [[round(v, 4) for v in s.box] for s in seats],
        "notes": _notes(rows, len(frames)),
    }


def _notes(rows: list[dict], frames: int) -> list[str]:
    notes = []
    if frames < 5:
        notes.append("Few camera pictures were available; scan again if tables are missing.")
    if not rows:
        notes.append("No tables found. Empty the room, turn the lights on, and make sure the camera sees the tables; "
                     "or draw the tables by hand.")
    return notes


def grab_frames(get_jpeg: Callable[[], tuple[int, Optional[bytes]]], seconds: float = 6.0, every: float = 0.4) -> list:
    """Collect pictures from the live relay: get_jpeg() -> (frame_id, jpeg bytes)."""
    frames, last = [], -1
    end = time.time() + seconds
    while time.time() < end:
        fid, jpg = get_jpeg()
        if jpg and fid != last:
            last = fid
            img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
            if img is not None:
                frames.append(img)
        time.sleep(every)
    return frames
