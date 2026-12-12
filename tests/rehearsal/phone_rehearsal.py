"""Phone rehearsal: two emulated phones (iPhone 13, Pixel 7) go through every customer flow against a scratch
server with a fake camera, with short timers so reminders and no-shows happen within minutes.

  pip install playwright && python -m playwright install chromium
  python tests/rehearsal/phone_rehearsal.py            # ~4 min; screenshots + report in tests/rehearsal/out/

It starts its own server (port 8010, throw-away database), so it never touches the real data. What it can't
check: scanning the QR with a real camera app, and notifications while the site is closed (needs HTTPS + a
real phone). Those stay on the real-phone checklist.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).resolve().parent / "out"
PORT = 8010
URL = f"http://127.0.0.1:{PORT}"
KEY = "rehearsal-device-key"
results: list[tuple[str, bool, str]] = []
problems: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""), flush=True)
    return ok


def cam(table: str, state: str, people: int = 0, objects: int = 0) -> None:
    body = json.dumps({"table_id": table, "state": state, "people": people, "objects": objects,
                       "device_id": "cam-01"}).encode()
    req = urllib.request.Request(URL + "/api/device/state", body,
                                 {"Content-Type": "application/json", "X-Device-Key": KEY})
    urllib.request.urlopen(req, timeout=5).read()


def get(path: str, token: str | None = None) -> dict:
    req = urllib.request.Request(URL + path, headers={"Authorization": f"Bearer {token}"} if token else {})
    return json.loads(urllib.request.urlopen(req, timeout=5).read())


def wait_for(fn, timeout: float, every: float = 1.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            v = fn()
            if v:
                return v
        except Exception:
            pass
        time.sleep(every)
    return None


def start_server(tmp: Path) -> subprocess.Popen:
    shutil.copy(ROOT / "test-room" / "zones-demo.json", tmp / "zones.json")
    env = {**os.environ, "SEATSAVER_DB": str(tmp / "rehearsal.db"), "SEATSAVER_ZONES": str(tmp / "zones.json"),
           "DEVICE_API_KEY": KEY, "SERVER_FINDER": "0", "AUTO_SCAN": "0", "CAMERA_SOURCE": "test",
           "DEV_SHOW_CODES": "1", "SESSION_MINUTES": "3", "REMINDER_BEFORE_MINUTES": "2", "TICK_SECONDS": "3",
           "PUSH_SECONDS": "3", "BOOKING_HOLD_MINUTES": "1", "BOOKING_HOLD_MINUTES_TRUSTED": "1", "PORT": str(PORT)}
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(PORT)],
                         cwd=ROOT / "backend", env=env, stdout=open(tmp / "server.log", "w"), stderr=subprocess.STDOUT)
    if not wait_for(lambda: get("/api/health")["ok"], 20, 0.5):
        raise SystemExit("server didn't start; see " + str(tmp / "server.log"))
    return p


def phone(p, browser, device: str, label: str):
    ctx = browser.new_context(**p.devices[device], permissions=["notifications"])
    pg = ctx.new_page()
    pg.on("pageerror", lambda e: problems.append(f"{label} page error: {e}"))
    pg.on("console", lambda m: problems.append(f"{label} console: {m.text}") if m.type == "error" else None)
    return ctx, pg


def shot(pg, name: str) -> None:
    pg.screenshot(path=OUT / f"{name}.png")
    overflow = pg.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    if overflow > 1:
        problems.append(f"{name}: page is {overflow}px wider than the screen (sideways scrolling)")


def login(pg, contact: str, password: str = "test-pass-1") -> None:
    """First visit on this phone: create an account (email + own password)."""
    pg.click("#modeLink")                       # "New here? Create an account"
    pg.wait_for_selector("#cname")
    pg.fill("#cname", contact.split("@")[0].capitalize())
    pg.fill("#contact", contact)
    pg.fill("#password", password)
    pg.click("#loginBtn")


def tile_text(pg, table: str) -> str:
    return pg.inner_text(f'a.tbl[href*="table={table}"]')


def toasts(pg) -> str:
    return pg.inner_text("#toasts")


def main() -> None:
    OUT.mkdir(exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="seatsaver-rehearsal-"))
    server = start_server(tmp)
    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            ctx_a, a = phone(p, b, "iPhone 13", "iPhone")
            ctx_b, bb = phone(p, b, "Pixel 7", "Pixel")

            # 1. Scan the table QR (its link is /checkin?table=T1), log in, check in.
            a.goto(URL + "/checkin?table=T1")
            a.wait_for_selector("#loginBtn")
            check("QR link opens the check-in page", "#/checkin?table=T1" in a.url, a.url)
            shot(a, "01-iphone-qr-login")
            login(a, "ann@example.com")
            a.wait_for_selector("#startBtn", timeout=10000)
            a.select_option("#party", "2")
            a.click("#startBtn")
            a.wait_for_selector("#countdown", timeout=10000)
            left = a.inner_text("#countdown")
            check("Check in starts a session with the timer", left.endswith("min"), left)
            shot(a, "02-iphone-session")

            # 2. Second phone sees it live, without reloading.
            bb.goto(URL + "/")
            bb.wait_for_selector('a.tbl[href*="table=T1"]')
            cam("T1", "occupied", people=2)
            ok = wait_for(lambda: tile_text(bb, "T1").split("\n")[1:2] == ["Occupied"], 6, 0.3)
            check("Other phones see the table taken live (no refresh)", ok, tile_text(bb, "T1").replace("\n", " · "))
            shot(bb, "03-pixel-map-live")

            # 3. Camera: nobody at the table -> 'away' notice on the customer's phone.
            cam("T1", "away")
            ok = wait_for(lambda: "away" in toasts(a).lower(), 8, 0.3)
            check("Away notice reaches the customer's phone", ok, toasts(a).replace("\n", " · ")[:120])
            shot(a, "04-iphone-away-notice")
            cam("T1", "occupied", people=2)

            # 4. Reminder before time is up (session 3 min, reminder 2 min before).
            def reminded():
                notes = get("/api/me/notifications?after=0", a.evaluate("localStorage.getItem('token')"))["notifications"]
                return [n for n in notes if n["kind"].startswith("reminder_")]
            got = wait_for(reminded, 90, 2)
            check("Time reminder is sent before the session ends", got, got[0]["title"] if got else "none in 90 s")
            ok = wait_for(lambda: got and got[0]["title"][:12] in toasts(a), 25, 1)
            check("Reminder shows on the phone while the site is open", ok, toasts(a).replace("\n", " · ")[:120])
            shot(a, "05-iphone-reminder")

            # 5. Extend with a purchase.
            a.goto(URL + "/#/session"); a.wait_for_selector("#extendBtn")
            before = int(a.inner_text("#countdown").split()[0]) if a.inner_text("#countdown")[0].isdigit() else 0
            a.select_option("#item", "pastry"); a.click("#extendBtn")
            ok = wait_for(lambda: a.inner_text("#countdown")[0].isdigit() and int(a.inner_text("#countdown").split()[0]) >= before + 55, 8, 0.5)
            check("+60 min extension with a purchase", ok, f"{before} min → {a.inner_text('#countdown')}")
            shot(a, "06-iphone-extended")

            # 6. Leave on time -> points, table released for everyone.
            a.click("#leaveBtn")
            a.wait_for_function("location.hash === '#/me' && document.querySelector('.big')", timeout=8000)
            pts = a.inner_text(".big")
            check("Leave releases the table and gives seat points", pts.isdigit() and int(pts) > 0, f"{pts} points")
            shot(a, "07-iphone-points")
            cam("T1", "away"); time.sleep(1)
            ok = wait_for(lambda: tile_text(bb, "T1").split("\n")[1:2] in (["Free"], ["Away"]), 6, 0.3)
            check("Released table no longer shows as in use on other phones", ok, tile_text(bb, "T1").replace("\n", " · "))
            cam("T1", "abandoned"); cam("T1", "free")

            # 7. Book a table on the second phone ("Hold it" for now), first phone sees it reserved.
            bb.goto(URL + "/#/book"); bb.wait_for_selector("#searchBtn")
            bb.wait_for_selector("[data-book]", timeout=8000)
            booked_id = bb.get_attribute("[data-book]", "data-book")
            bb.click("[data-book]")
            bb.wait_for_selector("#loginBtn"); login(bb, "ben@example.com")
            bb.wait_for_selector("[data-book]", timeout=10000)
            booked_id = bb.get_attribute("[data-book]", "data-book")
            bb.click("[data-book]")
            ok = wait_for(lambda: "check in by" in bb.inner_text("#view"), 8, 0.5)
            check("Booking a table (hold it now)", ok, f"table {booked_id}")
            shot(bb, "08-pixel-booked")
            a.goto(URL + "/"); a.wait_for_selector(f'a.tbl[href*="table={booked_id}"]')
            ok = wait_for(lambda: "Reserved" in tile_text(a, booked_id), 8, 0.5)
            check("Other phones see the booked table as Reserved", ok, tile_text(a, booked_id).replace("\n", " · "))
            shot(a, "09-iphone-map-reserved")

            # 8. No-show: nobody checks in -> released after the hold (1 min here).
            def released():
                t = [x for x in get("/api/tables")["tables"] if x["id"] == booked_id][0]
                return t["state"] != "reserved"
            ok = wait_for(released, 100, 2)
            check("No-show: booking released after the hold", ok, "within 100 s" if ok else "still reserved")
            ok2 = wait_for(lambda: "Reserved" not in tile_text(a, booked_id), 15, 1)
            check("Released booking disappears from the map live", ok2, tile_text(a, booked_id).replace("\n", " · "))
            shot(a, "10-iphone-map-after-noshow")

            # 9. Pages on the Pixel too (layout check), and the staff view on a laptop-sized screen.
            for route_, name in (("#/", "11-pixel-map"), ("#/me", "12-pixel-points"), ("#/session", "13-pixel-my-table")):
                bb.goto(URL + "/" + route_); bb.wait_for_timeout(800); shot(bb, name)
            desk = b.new_context(viewport={"width": 1280, "height": 860}).new_page()
            desk.goto(URL + "/#/staff"); desk.fill("#su", "admin"); desk.fill("#sp", "admin"); desk.click("#staffLogin button")
            desk.wait_for_selector("#staffShell"); desk.wait_for_timeout(1000)
            shot(desk, "14-laptop-staff")
            b.close()
    finally:
        server.terminate()
    ignorable = ("favicon", "net::ERR_", "Failed to load resource")
    real = [x for x in problems if not any(s in x for s in ignorable)]
    for x in real:
        check("No page errors", False, x)
    lines = ["# Phone rehearsal", "", f"Date: {time.strftime('%Y-%m-%d %H:%M')} · iPhone 13 + Pixel 7 (emulated) · fake camera",
             "", "| Check | Result | Detail |", "|---|---|---|"]
    lines += [f"| {n} | {'pass' if ok else 'FAIL'} | {d.replace('|', '/')} |" for n, ok, d in results]
    lines += ["", "Still needs a real phone: scanning the printed QR with the camera app, notifications with the site closed",
              "(start_all.bat https), and how it feels on the café Wi-Fi."]
    (OUT / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    passed = sum(ok for _, ok, _ in results)
    print(f"\n{passed}/{len(results)} checks passed. Report: {OUT / 'report.md'}")
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
