r"""Tip system rehearsal (step 15) on emulated phones: staff adds a waiter, a customer checks in, the waiter logs
duties (also offline), the fake camera confirms visits, a log with no visit gets flagged, the customer checks out
with a tip and a review, the admin sees it all. 14 checks; screenshots in tests/rehearsal/out/tips/.

Start a server with a 1-minute match window first (no board needed), e.g. from backend/:
  set TIP_MATCH_MINUTES=1 & set WAITER_DETECT=0 & set SEATSAVER_ZONES=..\test-room\zones-demo.json
  set SEATSAVER_DB=data\rehearsal.db & python -m uvicorn app.main:app --port 8077
then:  pip install playwright & python -m playwright install chromium & python tests/rehearsal/tip_rehearsal.py
"""
import asyncio, json, os, subprocess, sys, time, urllib.request
from pathlib import Path
from playwright.async_api import async_playwright
ROOT = Path(__file__).resolve().parents[2]
BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8077"
S = str(ROOT / "tests" / "rehearsal" / "out" / "tips") + os.sep
FD = str(ROOT / "scripts" / "fake_device.py")
os.makedirs(S, exist_ok=True)
CHROME = os.environ.get("CHROME")   # optional path to Chrome; default: Playwright's Chromium
def visit(table):
    out = subprocess.run([sys.executable, FD, "--url", BASE, "--visit", table], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
checks = []
def check(name, ok):
    checks.append((name, bool(ok))); print(("PASS " if ok else "FAIL ") + name, flush=True)

async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(**({"executable_path": CHROME} if CHROME else {}))
        iphone = p.devices["iPhone 13"]
        errors = []
        def ctx_page(ctx):
            return ctx.new_page()
        staff_ctx = await b.new_context(**p.devices["Pixel 7"])
        cust_ctx = await b.new_context(**iphone)
        wait_ctx = await b.new_context(**p.devices["Pixel 7"])
        staff, cust, waiter = await staff_ctx.new_page(), await cust_ctx.new_page(), await wait_ctx.new_page()
        for pg in (staff, cust, waiter):
            pg.on("pageerror", lambda e: errors.append(str(e)))
        # staff adds a waiter
        await staff.goto(BASE + "/#/tips"); await staff.fill("#su", "admin"); await staff.fill("#sp", "admin")
        await staff.click("#staffLogin button[type=submit]"); await staff.wait_for_selector("#addWaiter")
        await staff.fill("#nwn", "Mei"); await staff.fill("#nwp", "1234"); await staff.click("#addWaiter button")
        await staff.wait_for_timeout(800)
        check("staff added waiter Mei", "Mei" in await staff.inner_text("main"))
        # customer checks in at T3
        await cust.goto(BASE + "/#/checkin?table=T3"); await cust.click("#modeLink"); await cust.wait_for_selector("#cname")
        await cust.fill("#cname", "Amy"); await cust.fill("#contact", "amy@example.com"); await cust.fill("#password", "amy-pass-1")
        await cust.click("#loginBtn")
        await cust.wait_for_selector("#startBtn"); await cust.click("#startBtn"); await cust.wait_for_selector("#countdown")
        check("customer checked in at T3", True)
        # waiter logs in and logs T3 1 2
        await waiter.goto(BASE + "/#/waiter"); await waiter.fill("#wn", "Mei"); await waiter.fill("#wp", "1234")
        await waiter.click("#wLogin button"); await waiter.wait_for_selector("#wKeys")
        await waiter.goto(BASE + "/checkin?table=T2"); await waiter.wait_for_selector("#wKeys")   # scan T2's QR card
        check("waiter scanning a table QR gets the duty pad with that table", "#/waiter" in waiter.url
              and await waiter.get_attribute('#wTables [data-t="T2"]', "aria-pressed") == "true")
        await waiter.click('#wTables [data-t="T3"]'); await waiter.click('#wKeys [data-n="1"]'); await waiter.click('#wKeys [data-n="2"]')
        await waiter.screenshot(path=S + "1_waiter_pad.png", full_page=True)
        await waiter.click("#wSave"); await waiter.wait_for_timeout(800)
        txt = await waiter.inner_text("main")
        check("waiter log saved, waiting for camera", "Checking" in txt)
        visit("T3"); await waiter.wait_for_timeout(1500)
        txt = await waiter.inner_text("main")
        check("camera visit confirms the log (live update)", "Camera confirmed" in txt)
        # refill + a log with no visit
        await waiter.click('#wTables [data-t="T3"]') if not await waiter.is_visible('#wTables .chip.on') else None
        await waiter.click('#wKeys [data-n="4"]'); await waiter.click("#wSave"); await waiter.wait_for_timeout(500)
        visit("T3"); await waiter.wait_for_timeout(800)
        await waiter.click('#wTables [data-t="T1"]'); await waiter.click('#wKeys [data-n="9"]'); await waiter.click("#wSave"); await waiter.wait_for_timeout(500)
        await waiter.click('#wTables [data-t="T3"]')
        # offline log: go offline, tap, come back
        await wait_ctx.set_offline(True)
        await waiter.click('#wKeys [data-n="3"]'); await waiter.click("#wSave"); await waiter.wait_for_timeout(500)
        check("offline log is queued on the phone", "waiting to send" in await waiter.inner_text("main"))
        check("waiter stays logged in while offline", await waiter.is_visible("#wKeys"))
        await waiter.screenshot(path=S + "1b_waiter_offline.png", full_page=True)
        await wait_ctx.set_offline(False); await waiter.wait_for_timeout(300)
        await waiter.evaluate("flushDutyQueue().then(viewWaiter)"); await waiter.wait_for_timeout(1000)
        visit("T3"); await waiter.wait_for_timeout(1000)
        check("queued log sent after reconnect", "waiting to send" not in await waiter.inner_text("main"))
        print("waiting 70 s for the 1-minute match window to pass...", flush=True)
        await waiter.wait_for_timeout(70000)
        urllib.request.urlopen(urllib.request.Request(BASE + "/api/admin/tick", method="POST",
            headers={"X-Staff-Token": await staff.evaluate("localStorage.getItem('staffToken')")})).read()
        await waiter.evaluate("viewWaiter()"); await waiter.wait_for_timeout(800)
        txt = await waiter.inner_text("main")
        check("log with no visit is flagged on the waiter page", "No camera visit" in txt)
        await waiter.screenshot(path=S + "2_waiter_log.png", full_page=True)
        # admin tips page
        await staff.goto(BASE + "/#/tips"); await staff.wait_for_timeout(1200)
        txt = await staff.inner_text("main")
        check("admin sees suggestion and flagged log", "Suggested" in txt and "Count it" in txt)
        await staff.screenshot(path=S + "3_admin_tips.png", full_page=True)
        # customer checkout
        await cust.goto(BASE + "/#/session"); await cust.wait_for_timeout(800)
        await cust.click("text=Check out: tip and review"); await cust.wait_for_selector("#coSend")
        txt = await cust.inner_text("main")
        check("checkout shows Mei and duties in words", "Mei" in txt and "Refilled your drink" in txt)
        sug = await cust.inner_text(".tipopts .topt.sug b")
        await cust.fill("#bill", "420")
        await cust.screenshot(path=S + "4_checkout.png", full_page=True)
        opts = await cust.locator(".tipopts .topt b").all_inner_texts()
        higher = [o for o in opts if o.endswith("%")][-1]
        await cust.click(f'.tipopts .topt[data-p="{higher[:-1]}"]')
        await cust.click('#stars [data-s="5"]'); await cust.click('#tags [data-g="Friendly"]'); await cust.click('#tags [data-g="Fast"]')
        await cust.fill("#comment", "Quick refill, very kind")
        await cust.screenshot(path=S + "5_checkout_filled.png", full_page=True)
        await cust.click("#coSend"); await cust.wait_for_selector(".thanks")
        txt = await cust.inner_text("main")
        check(f"thank-you shows the tip (suggested {sug}, chose {higher})", "NT$" in txt and "Mei" in txt)
        await cust.screenshot(path=S + "6_thanks.png", full_page=True)
        await staff.evaluate("viewTips()"); await staff.wait_for_timeout(1200)
        txt = await staff.inner_text("main")
        check("admin: checkout and review listed, waiter card has tips", "Quick refill" in txt and "NT$" in txt)
        await staff.screenshot(path=S + "7_admin_after.png", full_page=True)
        check("no page errors", not errors)
        if errors: print(errors)
        await b.close()
    print(f"{sum(ok for _, ok in checks)}/{len(checks)} checks passed")
asyncio.run(main())
