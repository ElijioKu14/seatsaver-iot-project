"""Drive the room-test page on an emulated phone and save screenshots (needs: pip install playwright).

  python tests/rehearsal/room_test_ui.py --url http://127.0.0.1:8000 --out shots/
Uses the fake camera API, so run it against a scratch server, never during a real test.
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ap = argparse.ArgumentParser()
ap.add_argument("--url", default="http://127.0.0.1:8000")
ap.add_argument("--out", default="shots")
ap.add_argument("--key", default="dev-device-key-change-me")
a = ap.parse_args()
out = Path(a.out); out.mkdir(parents=True, exist_ok=True)


def cam(table, state, people=0, objects=0):
    body = json.dumps({"table_id": table, "state": state, "people": people, "objects": objects, "device_id": "cam-01"}).encode()
    req = urllib.request.Request(a.url + "/api/device/state", body, {"Content-Type": "application/json", "X-Device-Key": a.key})
    urllib.request.urlopen(req).read()


problems = []
with sync_playwright() as p:
    b = p.chromium.launch()
    ctx = b.new_context(**p.devices["iPhone 13"])
    pg = ctx.new_page()
    pg.on("pageerror", lambda e: problems.append(f"page error: {e}"))
    pg.on("console", lambda m: problems.append(f"console {m.type}: {m.text}") if m.type == "error" else None)
    pg.goto(a.url + "/#/staff")
    pg.fill("#su", "admin"); pg.fill("#sp", "admin"); pg.click("#staffLogin button")
    pg.wait_for_selector("#staffShell")
    pg.goto(a.url + "/#/test"); pg.wait_for_selector("#testStart")
    pg.screenshot(path=out / "test-1-start.png", full_page=True)
    runs = pg.locator("table.runs a").count()
    if runs:
        pg.click("table.runs a >> nth=0"); pg.wait_for_selector(".tiles")
        pg.screenshot(path=out / "test-2-result-demo.png", full_page=True)
        pg.goto(a.url + "/#/test"); pg.wait_for_selector("#testStart")
    pg.select_option("#scen", "normal"); pg.fill("#notes", "Rehearsal on an emulated iPhone")
    pg.click("#testStart button[type=submit]"); pg.wait_for_selector("#testLive")
    pg.click('.ttable[data-t="T1"] .tb[data-truth="person"]')
    time.sleep(6); cam("T1", "occupied", 1)
    pg.wait_for_function("document.querySelector('.ttable[data-t=\"T1\"] .agree').textContent.includes('agrees')", timeout=8000)
    pg.screenshot(path=out / "test-3-live.png", full_page=True)
    # Wi-Fi drops on the observer's phone: the tap waits on the phone and is sent afterwards.
    ctx.set_offline(True)
    pg.click('.ttable[data-t="T2"] .tb[data-truth="bag"]')
    pg.wait_for_function("document.getElementById('tQueue').textContent.includes('waiting')", timeout=5000)
    pg.screenshot(path=out / "test-4-offline.png")
    ctx.set_offline(False)
    pg.wait_for_function("document.getElementById('tQueue').textContent === ''", timeout=15000)
    pressed = pg.get_attribute('.ttable[data-t="T2"] .tb[data-truth="bag"]', "aria-pressed")
    if pressed != "true":
        problems.append("T2 bag tap not shown after reconnect")
    pg.on("dialog", lambda d: d.accept())
    pg.click("#tUndo"); time.sleep(1)
    if pg.get_attribute('.ttable[data-t="T2"] .tb[data-truth="empty"]', "aria-pressed") != "true":
        problems.append("undo did not put T2 back to empty")
    time.sleep(3)
    pg.click("#tStop"); pg.wait_for_selector(".tiles", timeout=10000)
    pg.screenshot(path=out / "test-5-result-live.png", full_page=True)
    b.close()
print("problems:", problems or "none")
