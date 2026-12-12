"""Step 15: the orange-shirt check and the waiter tracker (no camera needed: synthetic pictures and boxes)."""
from __future__ import annotations

import pytest

from app import waiters

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

ZONES = [("T1", [[0.0, 0.0], [0.5, 0.0], [0.5, 0.6], [0.0, 0.6]]),
         ("T2", [[0.5, 0.0], [1.0, 0.0], [1.0, 0.6], [0.5, 0.6]])]
BOX_T1 = (0.15, 0.1, 0.3, 0.6)    # anchor (0.225, 0.475) -> T1
BOX_AISLE = (0.4, 0.55, 0.55, 0.95)   # anchor in the aisle (y 0.85)


def person_img(shirt_bgr, skin=(140, 170, 220)):
    """A 640x360 picture with one person at BOX_T1: head (skin) on top, shirt below."""
    img = np.full((360, 640, 3), (60, 60, 60), np.uint8)
    x0, y0, x1, y1 = (int(BOX_T1[0] * 640), int(BOX_T1[1] * 360), int(BOX_T1[2] * 640), int(BOX_T1[3] * 360))
    h = y1 - y0
    img[y0:y0 + int(0.2 * h), x0:x1] = skin
    img[y0 + int(0.2 * h):y1, x0:x1] = shirt_bgr
    return img


def test_orange_shirt_scores_high():
    assert waiters.orange_share(person_img((20, 120, 245)), BOX_T1) > 0.6        # orange (BGR)


@pytest.mark.parametrize("shirt", [(255, 255, 255), (180, 120, 60), (90, 140, 200), (40, 70, 110), (60, 60, 200)])
def test_other_shirts_score_low(shirt):
    # white, blue, beige/skin-like, dark brown, red
    assert waiters.orange_share(person_img(shirt), BOX_T1) < 0.4


def test_tiny_box_is_zero():
    assert waiters.orange_share(person_img((20, 120, 245)), (0.1, 0.1, 0.101, 0.101)) == 0.0


def run(tr, frames, start=1000.0, step=0.5):
    out = []
    for i, people in enumerate(frames):
        out += tr.update(people, start + i * step)
    return out


def test_waiter_stop_makes_one_visit_and_ends():
    tr = waiters.WaiterTracker("t")
    tr.set_zones(ZONES)
    stay = [[(BOX_T1, 0.7)]] * 30           # 15 s at T1
    gone = [[]] * 8                          # 4 s with nobody
    ev = run(tr, stay + gone)
    kinds = [(e.kind, e.table_id) for e in ev]
    assert kinds == [("visit_start", "T1"), ("visit_end", "T1")]
    assert ev[0].started == 1000.0 and ev[1].ended - ev[1].started == pytest.approx(14.5)


def test_short_stop_and_walk_past_make_no_visit():
    tr = waiters.WaiterTracker("t")
    tr.set_zones(ZONES)
    assert run(tr, [[(BOX_T1, 0.7)]] * 12 + [[]] * 8) == []       # 6 s only
    assert run(tr, [[(BOX_AISLE, 0.7)]] * 40, start=2000) == []    # not at a table


def test_customer_not_orange_makes_no_visit():
    tr = waiters.WaiterTracker("t")
    tr.set_zones(ZONES)
    assert run(tr, [[(BOX_T1, 0.05)]] * 40) == []
    assert waiters.waiter_only("T1", 1019.5) is False
    assert waiters.others_settled("T1", 1019.5) is True


def test_orange_customer_sitting_for_minutes_is_cancelled(monkeypatch):
    monkeypatch.setattr(waiters.settings, "waiter_max_stay_s", 30)
    tr = waiters.WaiterTracker("t")
    tr.set_zones(ZONES)
    ev = run(tr, [[(BOX_T1, 0.8)]] * 80)    # 40 s
    assert [e.kind for e in ev] == ["visit_start", "visit_cancel"]
    assert tr.last_people[0]["waiter"] is False


def test_waiter_only_presence():
    waiters.reset_presence()
    tr = waiters.WaiterTracker("t")
    tr.set_zones(ZONES)
    run(tr, [[(BOX_T1, 0.7)]] * 6)
    assert waiters.waiter_only("T1", 1003.0) is True
    assert waiters.waiter_only("T2", 1003.0) is False
    assert waiters.waiter_only("T1", 1020.0) is False             # not recent any more
