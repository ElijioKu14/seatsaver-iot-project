"""Waiter detection for the tip system (step 15): orange shirts in the board's camera video.

Why here and not on the board: the AMB82-mini Arduino SDK gives a sketch the NPU's boxes but not the camera
pixels (only JPEG snapshots), so the shoulder-colour check runs on the computer that runs the server, on the
same live video the staff view already uses. Nothing is stored: each picture is looked at and dropped.

Per picture:
  1. YOLO11n finds people (same model as the room scan).
  2. For each person box, the shoulder area (upper-middle of the box, what an overhead camera sees best) is
     checked for orange: hue 5-22 (OpenCV 0-180 scale), saturation >= 160, brightness >= 120. Skin, tan,
     beige and dark brown fail the saturation/brightness test (tests/test_waiters.py).
  3. A small tracker keeps one anonymous ID per person. A track is a waiter when the median orange share of
     its last pictures is at least ORANGE_MIN_SHARE (40%).
  4. A waiter who stops at a table zone for WAITER_VISIT_MIN_S (10 s) makes one visit. Walking past doesn't.
     Someone "orange" who stays more than WAITER_MAX_STAY_S (5 min) is treated as a seated customer.
  5. PRESENCE tells the seat logic which tables have only waiters at them right now, so a waiter wiping an
     empty table doesn't make it look taken (see tips.hold_device_event).

All coordinates are fractions of the picture (0..1), x right, y down. Times are epoch seconds.
"""
from __future__ import annotations

import statistics
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

from .config import settings

try:  # optional dependency (start_all installs it)
    import cv2  # type: ignore
    import numpy as np  # type: ignore
except Exception:  # pragma: no cover
    cv2 = None
    np = None

Box = tuple[float, float, float, float]
GAP_S = 2.5            # a track not seen this long is dropped; a zone gap this long ends a visit
MATCH_IOU = 0.2
MIN_SAMPLES = 3        # colour samples before a track can count as a waiter


# --------------------------------------------------------------------------- colour check

def shoulder_box(box: Box) -> Box:
    """Upper-middle of a person box: shoulders and upper chest from a tilted overhead camera."""
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    return (x0 + 0.2 * w, y0 + 0.12 * h, x1 - 0.2 * w, y0 + 0.5 * h)


def orange_share(img, box: Box) -> float:
    """Share (0..1) of orange pixels in the shoulder area of `box` in a BGR picture."""
    if cv2 is None or img is None:
        return 0.0
    H, W = img.shape[:2]
    sx0, sy0, sx1, sy1 = shoulder_box(box)
    a, b = int(max(0, sx0) * W), int(max(0, sy0) * H)
    c, d = int(min(1, sx1) * W), int(min(1, sy1) * H)
    if c - a < 3 or d - b < 3:
        return 0.0
    hsv = cv2.cvtColor(img[b:d, a:c], cv2.COLOR_BGR2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    mask = ((h >= settings.orange_h_lo) & (h <= settings.orange_h_hi)
            & (s >= settings.orange_s_min) & (v >= settings.orange_v_min))
    return float(mask.mean())


# --------------------------------------------------------------------------- zones

def anchor(box: Box) -> tuple[float, float]:
    """Same point the board uses to place a person at a table: lower-middle of the box."""
    return ((box[0] + box[2]) / 2, box[1] + 0.75 * (box[3] - box[1]))


def inside(p: tuple[float, float], poly: list) -> bool:
    x, y = p
    res = False
    n = len(poly)
    for i in range(n):
        ax, ay = poly[i]
        bx, by = poly[i - 1]
        if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
            res = not res
    return res


def _iou(a: Box, b: Box) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


# --------------------------------------------------------------------------- tracker + visits

@dataclass
class PTrack:
    id: int
    box: Box
    first: float
    last: float
    shares: deque = field(default_factory=lambda: deque(maxlen=15))
    zone: Optional[str] = None
    zone_since: Optional[float] = None
    zone_last: Optional[float] = None
    visit_uid: Optional[str] = None
    customer: bool = False     # stayed too long: a seated customer in orange

    def share(self) -> float:
        return statistics.median(self.shares) if self.shares else 0.0

    def is_waiter(self) -> bool:
        return (not self.customer and len(self.shares) >= MIN_SAMPLES
                and self.share() >= settings.orange_min_share)


@dataclass
class Event:
    kind: str                  # visit_start | visit_end | visit_cancel
    uid: str
    table_id: str
    started: float
    ended: Optional[float] = None


class WaiterTracker:
    def __init__(self, run_id: str = "w"):
        self.tracks: list[PTrack] = []
        self.next_id = 1
        self.zones: list[tuple[str, list]] = []
        self.run_id = run_id
        self.last_people: list[dict] = []

    def set_zones(self, zones: list[tuple[str, list]]) -> None:
        self.zones = zones

    def zone_of(self, box: Box) -> Optional[str]:
        p = anchor(box)
        for tid, poly in self.zones:
            if inside(p, poly):
                return tid
        return None

    def update(self, people: list[tuple[Box, float]], t: float) -> list[Event]:
        """people: (box, orange share) for every person in this picture, taken at time t."""
        events: list[Event] = []
        used = [False] * len(people)
        # greedy IoU matching, best pair first
        while True:
            best, bt, bd = MATCH_IOU, -1, -1
            for i, tr in enumerate(self.tracks):
                if tr.last == t:
                    continue
                for j, (box, _) in enumerate(people):
                    if used[j]:
                        continue
                    v = _iou(tr.box, box)
                    if v > best:
                        best, bt, bd = v, i, j
            if bt < 0:
                break
            tr = self.tracks[bt]
            tr.box, tr.last = people[bd][0], t
            tr.shares.append(people[bd][1])
            used[bd] = True
        for j, (box, share) in enumerate(people):
            if not used[j]:
                tr = PTrack(self.next_id, box, t, t)
                tr.shares.append(share)
                self.next_id += 1
                self.tracks.append(tr)
        # zones and visits
        for tr in self.tracks:
            if tr.last != t:
                continue
            z = self.zone_of(tr.box)
            if z != tr.zone:
                if tr.zone is not None and tr.zone_last is not None and t - tr.zone_last <= GAP_S and z is None:
                    continue   # a short step out of the zone (or a missed anchor) doesn't end the stop
                events += self._end_visit(tr)
                tr.zone, tr.zone_since = z, (t if z else None)
            if z:
                tr.zone_last = t
                stay = t - (tr.zone_since or t)
                if stay > settings.waiter_max_stay_s and not tr.customer:
                    tr.customer = True             # seated customer in orange: not a waiter, no visit
                    if tr.visit_uid:
                        events.append(Event("visit_cancel", tr.visit_uid, z, tr.zone_since or t))
                        tr.visit_uid = None
                if tr.is_waiter() and not tr.visit_uid and stay >= settings.waiter_visit_min_s:
                    tr.visit_uid = f"{self.run_id}-{tr.id}-{int(tr.zone_since or t)}"
                    events.append(Event("visit_start", tr.visit_uid, z, tr.zone_since or t))
        # lost tracks and zone gaps
        for tr in list(self.tracks):
            if t - tr.last > GAP_S:
                events += self._end_visit(tr)
                self.tracks.remove(tr)
            elif tr.zone and tr.zone_last is not None and t - tr.zone_last > GAP_S:
                events += self._end_visit(tr)
                tr.zone = tr.zone_since = None
        self._presence(t)
        return events

    def _end_visit(self, tr: PTrack) -> list[Event]:
        if not tr.visit_uid:
            return []
        ev = Event("visit_end", tr.visit_uid, tr.zone or "", tr.zone_since or tr.first, tr.zone_last or tr.last)
        tr.visit_uid = None
        return [ev]

    def _presence(self, t: float) -> None:
        people = []
        for tr in self.tracks:
            if tr.last != t:
                continue
            waiter = tr.is_waiter()
            known = len(tr.shares) >= MIN_SAMPLES or tr.customer   # too new to tell: not counted either way
            people.append({"id": tr.id, "box": [round(v, 4) for v in tr.box], "share": round(tr.share(), 2),
                           "waiter": waiter, "table": tr.zone, "visit": bool(tr.visit_uid)})
            if tr.zone and known:
                p = PRESENCE.setdefault(tr.zone, {"waiter_t": None, "other_t": None, "other_since": None})
                if waiter:
                    p["waiter_t"] = t
                else:
                    if p["other_t"] is None or t - p["other_t"] > GAP_S:
                        p["other_since"] = t
                    p["other_t"] = t
        self.last_people = people


# Which tables have whom right now. table id -> {"waiter_t", "other_t", "other_since"} (epoch seconds).
PRESENCE: dict[str, dict] = {}


def waiter_only(table_id: str, t: float, recent_s: float = 8.0) -> bool:
    """True when a waiter was at the table in the last few seconds and nobody else was."""
    p = PRESENCE.get(table_id)
    if not p or p["waiter_t"] is None or t - p["waiter_t"] > recent_s:
        return False
    return p["other_t"] is None or t - p["other_t"] > 4.0


def others_settled(table_id: str, t: float, for_s: float = 5.0) -> bool:
    """True when someone who isn't a waiter has been at the table for a few seconds (a customer sat down)."""
    p = PRESENCE.get(table_id)
    return bool(p and p["other_t"] is not None and t - p["other_t"] <= GAP_S
                and p["other_since"] is not None and t - p["other_since"] >= for_s)


def reset_presence() -> None:
    PRESENCE.clear()
