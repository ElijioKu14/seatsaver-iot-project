"""SeatSaver API server.

Run (from the backend folder):  python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import os
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import clock, db, finder, layout, push, recorder, roomscan, roomtest, services, staff, tips, video, waiters
from .config import settings
from .services import RuleError
from .tips import TipError


# --------------------------------------------------------------------------- live updates (SSE)

class Broadcaster:
    def __init__(self) -> None:
        self.queues: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        self.queues.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.queues.discard(q)

    def publish(self, kind: str, data: dict | None = None) -> None:
        msg = {"type": kind, "data": data or {}, "at": clock.iso(clock.now())}
        for q in list(self.queues):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass


bus = Broadcaster()


async def _ticker() -> None:
    while True:
        try:
            with db.tx() as conn:
                changes = services.tick(conn)
            if changes:
                bus.publish("tables", {"reason": "tick", "changes": changes})
        except Exception as exc:  # keep the loop alive; errors are printed to the console
            print("tick error:", exc)
        await asyncio.sleep(settings.tick_seconds)


def _push_once() -> int:
    with db.tx() as conn:
        return push.send_pending(conn)


async def _pusher() -> None:
    while True:
        try:
            await asyncio.to_thread(_push_once)
        except Exception as exc:
            print("push error:", exc)
        await asyncio.sleep(settings.push_seconds)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    push.vapid_keys()
    tasks = [asyncio.create_task(_ticker()), asyncio.create_task(_pusher()), asyncio.create_task(_auto_scanner()),
             asyncio.create_task(_waiter_watch())]
    find = None
    if settings.finder:
        find = finder.Finder(settings.http_port)
        find.start()
    yield
    if recordings.recording:          # closing the server window mid-recording: finish the file so it plays
        await run_in_threadpool(recordings.stop)
    for t in tasks:
        t.cancel()
    if find:
        find.stop()
    await run_in_threadpool(relay.shutdown)


app = FastAPI(title="SeatSaver API", version="0.1.0", lifespan=lifespan)


@app.exception_handler(RuleError)
async def rule_error_handler(request: Request, exc: RuleError):
    return JSONResponse(status_code=exc.status, content={"detail": exc.message})


@app.exception_handler(TipError)
async def tip_error_handler(request: Request, exc: TipError):
    return JSONResponse(status_code=exc.status, content={"detail": exc.message})


# --------------------------------------------------------------------------- helpers

def current_customer(authorization: Optional[str] = Header(default=None)) -> dict:
    token = authorization.split(" ", 1)[1] if authorization and " " in authorization else authorization
    with db.tx() as conn:
        c = services.customer_by_token(conn, token)
    if not c:
        raise HTTPException(401, "Log in first.")
    return c


def optional_customer(authorization: Optional[str] = Header(default=None)) -> Optional[dict]:
    if not authorization:
        return None
    try:
        return current_customer(authorization)
    except HTTPException:
        return None


def staff_auth(x_staff_token: Optional[str] = Header(default=None)) -> None:
    if not staff.valid_token(x_staff_token):
        raise HTTPException(401, "Staff login required.")


DEFAULT_STAFF_PASSWORDS = ("admin", "change-me", "")
PROXY_HEADERS = ("cf-connecting-ip", "x-forwarded-for", "x-forwarded-host", "tailscale-funnel-request")


def _host_is_local(host: str) -> bool:
    """The address the browser typed: an IP on this PC / the café network, or localhost. A name like
    laptop.tail1234.ts.net or *.trycloudflare.com is the public address."""
    host = host.strip().lower()
    if host.startswith("["):                      # [::1]:8000
        host = host[1:].split("]")[0]
    elif host.count(":") == 1:                    # 172.20.10.14:8000
        host = host.split(":")[0]
    if host in ("localhost", "testserver", ""):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


def is_local_request(request: Request) -> bool:
    """True for browsers on this PC or the café network; False through a public address (Tailscale Funnel
    or the https tunnel). Funnel traffic reaches us from 127.0.0.1, so the address the browser used counts too."""
    if any(request.headers.get(h) for h in PROXY_HEADERS):
        return False
    if not _host_is_local(request.headers.get("host", "")):
        return False
    try:
        ip = ipaddress.ip_address(request.client.host if request.client else "")
    except ValueError:
        return request.client is not None and request.client.host == "testclient"
    return ip.is_private or ip.is_loopback or ip.is_link_local


# Wrong logins: at most LOGIN_MAX_FAILS per name per LOGIN_WINDOW_S (staff and waiter PINs are short).
LOGIN_MAX_FAILS, LOGIN_WINDOW_S = 8, 600
_login_fails: dict[str, list[float]] = {}


def _login_guard(kind: str, name: str) -> str:
    key = f"{kind}:{name.strip().lower()}"
    now = time.time()
    fails = [t for t in _login_fails.get(key, []) if now - t < LOGIN_WINDOW_S]
    _login_fails[key] = fails
    if len(fails) >= LOGIN_MAX_FAILS:
        wait = int(LOGIN_WINDOW_S - (now - fails[0])) // 60 + 1
        raise HTTPException(429, f"Too many wrong tries. Wait {wait} min and try again.")
    return key


def _login_failed(key: str) -> None:
    _login_fails.setdefault(key, []).append(time.time())


def device_auth(x_device_key: Optional[str] = Header(default=None)) -> None:
    if x_device_key != settings.device_key:
        raise HTTPException(401, "Bad or missing X-Device-Key.")


# --------------------------------------------------------------------------- models

class DeviceEvent(BaseModel):
    table_id: str
    state: str
    people: int = 0
    objects: int = 0
    device_id: Optional[str] = None
    device_ts: Optional[str] = None
    event_uid: Optional[str] = None


class DeviceBatch(BaseModel):
    events: list[DeviceEvent]


class Heartbeat(BaseModel):
    device_id: str
    firmware: Optional[str] = None
    ip: Optional[str] = None
    fps: Optional[float] = None


class StaffLogin(BaseModel):
    username: str
    password: str


class CodeRequest(BaseModel):
    contact: str


class CodeVerify(BaseModel):
    contact: str
    code: str
    name: Optional[str] = None


class CheckinRequest(BaseModel):
    table_id: str
    party_size: int = Field(default=1, ge=1, le=12)


class ExtendRequest(BaseModel):
    item: str = "drink"


class PushKeys(BaseModel):
    p256dh: str
    auth: str


class PushSubscription(BaseModel):
    endpoint: str
    keys: PushKeys


class BookingRequest(BaseModel):
    table_id: str
    start_at: str
    party_size: int = Field(default=1, ge=1, le=12)


# --------------------------------------------------------------------------- device API

@app.post("/api/device/state", dependencies=[Depends(device_auth)])
def device_state(ev: DeviceEvent):
    with db.tx() as conn:
        result = services.apply_device_event(conn, ev.model_dump(), source="device")
    if result["changed"] or result.get("effects"):
        bus.publish("tables", {"reason": "camera", "uid": ev.event_uid, **result})
    return result


def _batch_source(device_ts: Optional[str], now: datetime) -> str:
    if not device_ts:
        return "device"
    try:
        t = clock.parse(device_ts)
    except ValueError:
        return "device"
    return "replay" if t and (now - t).total_seconds() > 15 else "device"


@app.post("/api/device/batch", dependencies=[Depends(device_auth)])
def device_batch(batch: DeviceBatch):
    """Events in the order they happened (the board sends live events and its offline backlog this way).
    Duplicates (same event_uid) are skipped. An event that reaches us more than 15 s after it happened is
    labelled "replay" (it waited in the board's backlog); the rest are labelled "device" (live)."""
    results = []
    now = clock.now()
    with db.tx() as conn:
        for ev in batch.events:
            results.append(services.apply_device_event(conn, ev.model_dump(), source=_batch_source(ev.device_ts, now)))
    bus.publish("tables", {"reason": "replay", "count": len(results)})
    return {"received": len(results), "duplicates": sum(r["duplicate"] for r in results), "results": results}


@app.post("/api/device/heartbeat", dependencies=[Depends(device_auth)])
def device_heartbeat(hb: Heartbeat):
    with db.tx() as conn:
        conn.execute(
            """INSERT INTO devices (id, last_seen, firmware, ip) VALUES (?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET last_seen = excluded.last_seen,
                 firmware = COALESCE(excluded.firmware, firmware), ip = COALESCE(excluded.ip, ip)""",
            (hb.device_id, clock.iso(clock.now()), hb.firmware, hb.ip),
        )
    return {"ok": True, "server_time": clock.iso(clock.now()), "zones_version": layout.normalized()["version"]}


@app.get("/api/device/zones.txt", dependencies=[Depends(device_auth)], response_class=PlainTextResponse)
def device_zones():
    """Table zones for the board, as plain text (easy to read on a microcontroller).
    The board asks for this only when it loads a layout (boot, or after Room setup is saved) and then starts every
    table at FREE, so the server does the same (Nov 21 room test: T1 stayed 'occupied' here after a re-save)."""
    with db.tx() as conn:
        reset = services.reset_after_board_layout(conn)
    if reset:
        bus.publish("tables", {"reason": "layout", "reset": reset})
    return layout.zones_txt()


@app.get("/api/time")
def server_time():
    """The device can sync its clock from here if NTP is blocked."""
    now = clock.now()
    return {"utc": clock.iso(now), "epoch": int(now.timestamp())}


# --------------------------------------------------------------------------- public seat data

@app.get("/api/tables")
def get_tables(customer: Optional[dict] = Depends(optional_customer)):
    with db.tx() as conn:
        return {"tables": services.table_view(conn, customer["id"] if customer else None),
                "camera": services.camera_health(conn), "server_time": clock.iso(clock.now())}


@app.get("/api/stream")
async def stream(request: Request):
    q = bus.subscribe()

    async def gen():
        try:
            yield "retry: 3000\n\n"
            yield f"data: {json.dumps({'type': 'hello'})}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"data: {json.dumps(msg)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            bus.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/availability")
def get_availability(at: Optional[str] = None, party: int = Query(default=1, ge=1, le=12),
                     customer: Optional[dict] = Depends(optional_customer)):
    with db.tx() as conn:
        return services.availability(conn, clock.parse(at) if at else None, party,
                                     customer["id"] if customer else None)


# --------------------------------------------------------------------------- login

class SignUp(BaseModel):
    email: str
    password: str
    name: Optional[str] = None


class PasswordLogin(BaseModel):
    email: str
    password: str


def _account_out(res: dict) -> dict:
    c = res["customer"]
    return {"token": res["token"], "customer": {"id": c["id"], "name": c["display_name"], "email": c["contact"]}}


@app.post("/api/auth/signup")
def signup(body: SignUp):
    with db.tx() as conn:
        return _account_out(services.create_account(conn, body.email, body.password, body.name))


@app.post("/api/auth/login")
def customer_login(body: PasswordLogin):
    key = _login_guard("customer", body.email)
    try:
        with db.tx() as conn:
            return _account_out(services.password_login(conn, body.email, body.password))
    except services.RuleError:
        _login_failed(key)
        raise


@app.post("/api/auth/request-code")
def request_code(body: CodeRequest):
    if not settings.code_login:
        raise HTTPException(410, "Log in with your email and password.")
    with db.tx() as conn:
        code = services.request_login_code(conn, body.contact)
    out = {"sent": True, "message": "Code created. (Prototype: no email/SMS is sent.)"}
    if settings.dev_show_codes:
        out["dev_code"] = code
    return out


@app.post("/api/auth/verify")
def verify_code(body: CodeVerify):
    if not settings.code_login:
        raise HTTPException(410, "Log in with your email and password.")
    with db.tx() as conn:
        res = services.verify_login_code(conn, body.contact, body.code, body.name)
    return {"token": res["token"], "customer": {"id": res["customer"]["id"], "name": res["customer"]["display_name"]}}


# --------------------------------------------------------------------------- customer actions

@app.get("/api/me")
def get_me(customer: dict = Depends(current_customer)):
    with db.tx() as conn:
        out = services.me(conn, customer)
        # A visit that ended in the last 3 hours without a checkout: offer "Tip and review" (step 15).
        last = db.row(conn, """SELECT s.id, s.table_id, s.ended_at FROM sessions s
                                LEFT JOIN tip_checkouts c ON c.session_id = s.id
                                WHERE s.customer_id = ? AND s.ended_at IS NOT NULL AND s.ended_at >= ?
                                  AND c.id IS NULL ORDER BY s.id DESC LIMIT 1""",
                      (customer["id"], clock.iso(clock.now() - timedelta(hours=3))))
        out["tip_pending"] = last
        return out


@app.get("/api/me/notifications")
def get_notifications(after: int = 0, customer: dict = Depends(current_customer)):
    with db.tx() as conn:
        items = db.rows(conn, """SELECT * FROM notifications WHERE customer_id = ? AND id > ?
                                 ORDER BY id LIMIT 20""", (customer["id"], after))
    return {"notifications": items}


@app.get("/api/push/key")
def push_key():
    return {"public_key": push.vapid_keys()[1]}


@app.post("/api/push/subscribe")
def push_subscribe(sub: PushSubscription, customer: dict = Depends(current_customer)):
    if not sub.endpoint.startswith("https://"):
        raise HTTPException(400, "Push endpoint must be https.")
    with db.tx() as conn:
        conn.execute(
            """INSERT INTO push_subscriptions (endpoint, customer_id, p256dh, auth, created_at) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(endpoint) DO UPDATE SET customer_id = excluded.customer_id, p256dh = excluded.p256dh,
                 auth = excluded.auth""",
            (sub.endpoint, customer["id"], sub.keys.p256dh, sub.keys.auth, clock.iso(clock.now())))
    return {"ok": True}


@app.post("/api/push/unsubscribe")
def push_unsubscribe(sub: PushSubscription, customer: dict = Depends(current_customer)):
    with db.tx() as conn:
        conn.execute("DELETE FROM push_subscriptions WHERE endpoint = ? AND customer_id = ?",
                     (sub.endpoint, customer["id"]))
    return {"ok": True}


@app.post("/api/checkin")
def post_checkin(body: CheckinRequest, customer: dict = Depends(current_customer)):
    with db.tx() as conn:
        s = services.checkin(conn, customer, body.table_id, body.party_size)
    bus.publish("tables", {"reason": "checkin", "table_id": body.table_id})
    return {"session": s}


@app.get("/api/sessions/{session_id}")
def get_session(session_id: int, customer: dict = Depends(current_customer)):
    with db.tx() as conn:
        s = db.row(conn, "SELECT * FROM sessions WHERE id = ? AND customer_id = ?", (session_id, customer["id"]))
    if not s:
        raise HTTPException(404, "Session not found.")
    return {"session": s}


@app.post("/api/sessions/{session_id}/extend")
def post_extend(session_id: int, body: ExtendRequest, customer: dict = Depends(current_customer)):
    with db.tx() as conn:
        s = services.extend(conn, customer, session_id, body.item)
    bus.publish("tables", {"reason": "extend", "table_id": s["table_id"]})
    return {"session": s}


@app.post("/api/sessions/{session_id}/leave")
def post_leave(session_id: int, customer: dict = Depends(current_customer)):
    with db.tx() as conn:
        res = services.leave(conn, customer, session_id)
    bus.publish("tables", {"reason": "leave", "session_id": session_id})
    return res


@app.post("/api/bookings")
def post_booking(body: BookingRequest, customer: dict = Depends(current_customer)):
    start = clock.parse(body.start_at)
    if start is None:
        raise HTTPException(400, "start_at must be an ISO date-time.")
    with db.tx() as conn:
        b = services.create_booking(conn, customer, body.table_id, start, body.party_size)
    bus.publish("tables", {"reason": "booking", "table_id": body.table_id})
    return {"booking": b}


@app.delete("/api/bookings/{booking_id}")
def delete_booking(booking_id: int, customer: dict = Depends(current_customer)):
    with db.tx() as conn:
        b = services.cancel_booking(conn, customer, booking_id)
    bus.publish("tables", {"reason": "booking_cancel", "table_id": b["table_id"]})
    return {"booking": b}


# --------------------------------------------------------------------------- staff / admin

@app.post("/api/staff/login")
def staff_login(body: StaffLogin, request: Request):
    if not is_local_request(request) and settings.staff_password in DEFAULT_STAFF_PASSWORDS:
        raise HTTPException(403, "Staff login over the public address is off while the password is the default. "
                                 "Change STAFF_PASSWORD in backend\\.env and restart, or log in on the café Wi-Fi.")
    key = _login_guard("staff", body.username)
    if not staff.check_login(body.username, body.password):
        _login_failed(key)
        raise HTTPException(401, "Wrong username or password.")
    return {"token": staff.make_token(), "user": settings.staff_user, "hours": settings.staff_token_hours}


@app.post("/api/staff/check")
def staff_check(_: None = Depends(staff_auth)):
    return {"ok": True}


# ---- room setup: scan the room with the camera, review, save

class RoomTable(BaseModel):
    id: Optional[str] = None
    name: str
    seats: int = 2
    zone: list[list[float]]
    features: list[str] = []
    table_box: Optional[list[float]] = None


class RoomLayout(BaseModel):
    tables: list[RoomTable]
    source: str = "room-scan"


_last_scan: dict = {}


def _frame_jpeg():
    return relay.frame_id, relay.frame


@app.get("/api/staff/room", dependencies=[Depends(staff_auth)])
def room_get():
    return layout.normalized()


_scan_lock = asyncio.Lock()


class ScanError(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status, self.msg = status, msg


async def _do_scan(auto: bool = False) -> dict:
    """Look at ~15 live frames, find tables + chairs, keep the result as the current proposal."""
    if video.cv2 is None:
        raise ScanError(503, "Room scan needs OpenCV on this computer: pip install opencv-python-headless")
    async with _scan_lock:
        relay.acquire()
        try:
            for _ in range(50):  # wait up to 10 s for live pictures from the camera
                if relay.frame is not None and relay.info()["streaming"]:
                    break
                await asyncio.sleep(0.2)
            if relay.frame is None or not relay.info()["streaming"]:
                raise ScanError(409, f"No camera picture yet ({relay.status}). Check the live view first.")
            try:
                await run_in_threadpool(roomscan.ensure_model)
            except Exception as exc:
                raise ScanError(503, f"Couldn't download the room-scan model: {exc}")
            frames = await run_in_threadpool(roomscan.grab_frames, _frame_jpeg, 6.0, 0.4)
            snapshot = relay.frame
        finally:
            relay.release()
        if not frames:
            raise ScanError(409, "The camera video stopped during the scan. Try again.")
        result = await run_in_threadpool(roomscan.scan, frames)
        scan_id = f"{int(clock.now().timestamp())}"
        h, w = frames[-1].shape[:2]
        out = {"scan_id": scan_id, "image": f"/api/staff/room/scan/{scan_id}.jpg", "width": w, "height": h,
               "auto": auto, "created": clock.iso(clock.now()), **result}
        _last_scan.clear()
        _last_scan.update({"id": scan_id, "jpeg": snapshot, "result": out, "at": time.time()})
        return out


async def _auto_scanner() -> None:
    """No tables set up yet? Scan the room as soon as the camera is reachable, and every 10 min until saved."""
    await asyncio.sleep(15)
    while True:
        try:
            fresh = _last_scan.get("at") and time.time() - _last_scan["at"] < 600
            if (settings.auto_scan and video.cv2 is not None and not layout.normalized()["tables"]
                    and not fresh and _camera_source()):
                r = await _do_scan(auto=True)
                print(f"auto room scan: found {len(r['tables'])} tables (staff view > Room setup to review)")
                bus.publish("room_proposal", {"tables": len(r["tables"])})
        except ScanError:
            pass
        except Exception as exc:  # never let the scanner stop the server
            print("auto room scan error:", exc)
        await asyncio.sleep(20)


@app.get("/api/staff/room/proposal", dependencies=[Depends(staff_auth)])
def room_proposal():
    if not _last_scan.get("result"):
        raise HTTPException(404, "No scan yet.")
    return _last_scan["result"]


@app.post("/api/staff/room/scan", dependencies=[Depends(staff_auth)])
async def room_scan(request: Request):
    _video_allowed(request)
    try:
        return await _do_scan()
    except ScanError as exc:
        raise HTTPException(exc.status, exc.msg)


@app.get("/api/staff/room/scan/{scan_id}.jpg")
def room_scan_image(scan_id: str, token: str = ""):
    if not staff.valid_token(token):
        raise HTTPException(401, "Staff login required.")
    if _last_scan.get("id") != scan_id or not _last_scan.get("jpeg"):
        raise HTTPException(404, "That scan picture is gone; scan again.")
    return Response(_last_scan["jpeg"], media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/api/staff/room/snapshot.jpg")
async def room_snapshot(request: Request, token: str = ""):
    """One current camera picture, for editing the layout without a new scan."""
    if not staff.valid_token(token):
        raise HTTPException(401, "Staff login required.")
    _video_allowed(request)
    if video.cv2 is None:
        raise HTTPException(503, "Needs OpenCV on this computer.")
    relay.acquire()
    try:
        for _ in range(50):
            if relay.frame is not None and relay.info()["streaming"]:
                break
            await asyncio.sleep(0.2)
        jpg = relay.frame
    finally:
        relay.release()
    if jpg is None:
        raise HTTPException(409, f"No camera picture yet ({relay.status}).")
    return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.post("/api/staff/room", dependencies=[Depends(staff_auth)])
def room_save(body: RoomLayout):
    try:
        saved = layout.save([t.model_dump() for t in body.tables], source=body.source)
    except layout.LayoutError as exc:
        raise HTTPException(400, str(exc))
    db.seed_tables()
    with db.tx() as conn:
        effects = services.apply_layout(conn, [t["id"] for t in saved["tables"]])
    bus.publish("tables", {"reason": "layout", "version": saved["version"]})
    # The table QR cards are static (one per table in the room layout: T1); the staff view says if a table has no card.
    return {**saved, **effects}


# ---- the address phones use, and the static table QR cards (staff view)

def _qr_dir():
    return settings.zones_file.parent / "qr"


def _is_loopback_base(base: str) -> bool:
    host = base.split("//")[-1].split("/")[0].rsplit(":", 1)[0].strip("[]")
    return host in ("localhost", "0.0.0.0", "::1") or host.startswith("127.")


def _phone_address() -> dict:
    """What phones on the café Wi-Fi type or scan. start_all passes LAN_BASE (and PUBLIC_BASE for -Https)."""
    port = os.environ.get("PORT", "8000")
    lan = os.environ.get("LAN_BASE")
    if not lan or _is_loopback_base(lan):
        # start_all ran before the laptop joined the Wi-Fi (it then passes 127.0.0.1): look again now
        ip = finder.primary_ipv4()
        lan = f"http://{ip}:{port}" if ip and not ip.startswith("127.") else None
    public = os.environ.get("PUBLIC_BASE") or os.environ.get("PUBLIC_URL") or ""
    https = public if public.startswith("https://") else None
    fixed = bool(https and https.endswith(".ts.net"))          # Tailscale Funnel: same address every start
    phones = https or lan or f"http://127.0.0.1:{port}"
    qr_target = os.environ.get("QR_TARGET") or (https if fixed else lan) or ""
    if _is_loopback_base(qr_target):
        qr_target = (https if fixed else lan) or ""
    qr_target = qr_target.rstrip("/") or None          # None: no Wi-Fi address, so no cards can be made
    return {"phones": phones, "lan": lan, "https": https, "public_fixed": fixed, "qr_target": qr_target,
            "all_ips": finder.local_ipv4(), "port": int(port),
            "waiter": phones + "/#/waiter", "staff": phones + "/#/staff"}


def _qr_info(target: Optional[str]) -> dict:
    d = _qr_dir()
    meta = {}
    try:
        meta = json.loads((d / "qr.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    base = meta.get("base")
    if not base and (d / "url.txt").exists():
        base = (d / "url.txt").read_text(encoding="utf-8").strip() or None
    tables = meta.get("tables") or sorted(p.stem for p in d.glob("*.png")) if d.exists() else []
    layout_ids = [t["id"] for t in layout.normalized()["tables"]]
    return {"base": base, "tables": tables, "made_at": meta.get("made_at"),
            "pdf": (d / "table-cards.pdf").exists(),
            "matches": bool(base and target and base.rstrip("/") == target.rstrip("/")),
            "missing": [t for t in layout_ids if t not in tables],
            "extra": [t for t in tables if layout_ids and t not in layout_ids]}


@app.get("/api/staff/address", dependencies=[Depends(staff_auth)])
def staff_address():
    addr = _phone_address()
    return {**addr, "qr": _qr_info(addr["qr_target"])}


class QrRemake(BaseModel):
    base: Optional[str] = None


@app.post("/api/staff/qr/remake", dependencies=[Depends(staff_auth)])
def staff_qr_remake(body: QrRemake):
    """Make the table QR cards again for this laptop's current Wi-Fi address (only when staff ask)."""
    addr = _phone_address()
    base = (body.base or addr["qr_target"] or "").strip().rstrip("/")
    if not base:
        raise HTTPException(409, "This laptop has no Wi-Fi address yet. Connect it to the Wi-Fi, then press again.")
    if not re.match(r"^https?://[A-Za-z0-9.\-]+(:\d+)?$", base):
        raise HTTPException(400, "The address must look like http://192.168.1.20:8000")
    if _is_loopback_base(base):
        raise HTTPException(400, f"{base} only works on this laptop, not on phones. Connect the laptop to the Wi-Fi first.")
    script = Path(__file__).resolve().parents[2] / "scripts" / "make_qr.py"
    if not script.exists():
        raise HTTPException(500, "scripts/make_qr.py is missing.")
    # One card per table in the room layout (T1 in the one-table room); T1 if no layout is saved yet.
    tables = [t["id"] for t in layout.normalized()["tables"]] or ["T1"]
    r = subprocess.run([sys.executable, str(script), "--base", base, "--tables", ",".join(tables),
                        "--out", str(_qr_dir())], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise HTTPException(500, "Making the QR cards failed: " + (r.stderr.strip().splitlines() or ["?"])[-1])
    return {**addr, "qr": _qr_info(addr["qr_target"])}


@app.get("/api/staff/qr/{name}")
def staff_qr_file(name: str, token: str = ""):
    """The QR card files for printing (token in the link, like the CSV downloads)."""
    if not staff.valid_token(token):
        raise HTTPException(401, "Staff login required.")
    if not re.match(r"^([A-Za-z0-9]{1,7}\.png|table-cards\.pdf)$", name):
        raise HTTPException(404, "No such file.")
    f = _qr_dir() / name
    if not f.exists():
        raise HTTPException(404, "No such file.")
    media = "application/pdf" if name.endswith(".pdf") else "image/png"
    return Response(f.read_bytes(), media_type=media, headers={"Cache-Control": "no-store"})


# ---- live camera video (staff only, local network only)

def _camera_source() -> Optional[str]:
    if settings.camera_source:
        return settings.camera_source
    with db.tx() as conn:
        r = db.row(conn, """SELECT ip FROM devices WHERE id != 'fake-cam' AND ip IS NOT NULL AND ip != ''
                            ORDER BY last_seen DESC LIMIT 1""")
    return f"rtsp://{r['ip']}:{settings.camera_rtsp_port}" if r else None


relay = video.VideoRelay(_camera_source)


def _video_allowed(request: Request) -> None:
    if not settings.allow_remote_video and not is_local_request(request):
        raise HTTPException(403, "Live video is only shown on the café's own network.")


@app.get("/api/staff/video/status", dependencies=[Depends(staff_auth)])
def video_status(request: Request):
    info = relay.info()
    info["local"] = is_local_request(request)
    info["allowed"] = settings.allow_remote_video or info["local"]
    return info


@app.get("/api/staff/video.mjpg")
async def video_mjpeg(request: Request, token: str = ""):
    if not staff.valid_token(token):
        raise HTTPException(401, "Staff login required.")
    _video_allowed(request)
    if video.cv2 is None:
        raise HTTPException(503, "Live video needs OpenCV on the server: pip install opencv-python-headless")
    relay.acquire()

    async def gen():
        last = -1
        try:
            while not await request.is_disconnected():
                if relay.frame is not None and relay.frame_id != last:
                    last = relay.frame_id
                    jpg = relay.frame
                    yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                           + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
                await asyncio.sleep(0.03)
        finally:
            relay.release()

    return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=frame",
                             headers={"Cache-Control": "no-store"})


# ---- recording (staff only, café network only; nothing is saved unless staff press Record)

def _rec_tables() -> list[tuple[str, str]]:
    with db.tx() as conn:
        return [(t["id"], t["state"]) for t in services.table_view(conn)]


def _rec_people() -> list[dict]:
    if time.time() - tips.STATUS.get("last_frame", 0) > 2:
        return []
    return list(tips.STATUS.get("people") or [])


recordings = recorder.Recorder(relay, Path(os.environ.get("RECORDINGS_DIR", settings.db_path.parent / "recordings")),
                               _rec_tables, _rec_people)


@app.get("/api/staff/recordings", dependencies=[Depends(staff_auth)])
def recordings_list(request: Request):
    return {**recordings.status(), "files": recordings.files(), "allowed": settings.allow_remote_video or is_local_request(request)}


@app.post("/api/staff/recordings/start", dependencies=[Depends(staff_auth)])
def recordings_start(request: Request):
    _video_allowed(request)
    try:
        st = recordings.start()
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    bus.publish("recording", {"recording": True})
    return st


@app.post("/api/staff/recordings/stop", dependencies=[Depends(staff_auth)])
async def recordings_stop(request: Request):
    _video_allowed(request)
    st = await run_in_threadpool(recordings.stop)
    bus.publish("recording", {"recording": False})
    return {**st, "files": recordings.files()}


@app.get("/api/staff/recordings/{name}")
def recordings_file(name: str, request: Request, token: str = "", download: int = 0):
    if not staff.valid_token(token):
        raise HTTPException(401, "Staff login required.")
    _video_allowed(request)
    p = recordings.path(name)
    if p is None:
        raise HTTPException(404, "No such recording.")
    media = "video/mp4" if p.suffix == ".mp4" else "video/x-msvideo"
    return FileResponse(p, media_type=media, filename=name if download else None,
                        headers={"Cache-Control": "no-store"})


@app.delete("/api/staff/recordings/{name}", dependencies=[Depends(staff_auth)])
def recordings_delete(name: str, request: Request):
    _video_allowed(request)
    if not recordings.delete(name):
        raise HTTPException(404, "No such recording (or it is still recording).")
    return {"ok": True, "files": recordings.files()}


@app.post("/api/staff/tables/{table_id}/clear", dependencies=[Depends(staff_auth)])
def staff_clear(table_id: str):
    with db.tx() as conn:
        res = services.staff_clear_table(conn, table_id)
    bus.publish("tables", {"reason": "staff_clear", "table_id": table_id})
    return res


@app.post("/api/staff/sessions/{session_id}/end", dependencies=[Depends(staff_auth)])
def staff_end(session_id: int):
    with db.tx() as conn:
        res = services.staff_end_session(conn, session_id)
    bus.publish("tables", {"reason": "staff_end", "table_id": res["table_id"]})
    return res


@app.get("/api/admin/summary", dependencies=[Depends(staff_auth)])
def admin_summary():
    with db.tx() as conn:
        return {
            "camera": services.camera_health(conn),
            "tables": services.table_view(conn),
            "devices": db.rows(conn, "SELECT * FROM devices"),
            "active_sessions": db.rows(conn, "SELECT * FROM sessions WHERE ended_at IS NULL"),
            "held_bookings": db.rows(conn, "SELECT * FROM bookings WHERE status = 'held'"),
            "recent_events": db.rows(conn, "SELECT * FROM events ORDER BY id DESC LIMIT 30"),
        }


@app.post("/api/admin/tick", dependencies=[Depends(staff_auth)])
def admin_tick():
    with db.tx() as conn:
        changes = services.tick(conn)
    if changes:
        bus.publish("tables", {"reason": "tick", "changes": changes})
    return {"changes": changes}


# --------------------------------------------------------------------------- room-test scoring (steps 8, 11)

class TestStart(BaseModel):
    scenario: str = "free"
    notes: str = ""
    initial: dict[str, str] = {}   # table id -> empty | person | bag when the run starts


class TestMark(BaseModel):
    table_id: str
    truth: str
    at: Optional[str] = None         # when it happened, by the phone's (server-corrected) clock
    client_id: Optional[str] = None  # makes retried taps safe


def _run_or_404(conn, run_id: int) -> dict:
    run = roomtest.get_run(conn, run_id)
    if not run:
        raise HTTPException(404, "No such test run.")
    return run


@app.get("/api/staff/test", dependencies=[Depends(staff_auth)])
def test_overview():
    with db.tx() as conn:
        active = roomtest.active_run(conn)
        return {"scenarios": roomtest.SCENARIOS, "timers": roomtest.firmware_timers().__dict__,
                "tolerance_s": roomtest.TOLERANCE_S,
                "active": roomtest.score_run(conn, active) if active else None,
                "runs": roomtest.list_runs(conn)}


@app.post("/api/staff/test/runs", dependencies=[Depends(staff_auth)])
def test_start(body: TestStart):
    if body.scenario not in roomtest.SCENARIO_NAMES:
        raise HTTPException(400, "Unknown scenario.")
    with db.tx() as conn:
        if roomtest.active_run(conn):
            raise HTTPException(409, "A test run is already going. Stop it first.")
        ids = {r["id"] for r in db.rows(conn, "SELECT id FROM tables WHERE active = 1")}
        if not ids:
            raise HTTPException(409, "No tables are set up yet. Do Room setup first.")
        initial = {t: body.initial.get(t, "empty") for t in sorted(ids)}
        if any(v not in roomtest.TRUTHS for v in initial.values()):
            raise HTTPException(400, "Each table must be empty, person or bag.")
        run = roomtest.start_run(conn, body.scenario, body.notes.strip()[:500], initial)
    bus.publish("test", {"run": run["id"]})
    return run


@app.post("/api/staff/test/runs/{run_id}/marks", dependencies=[Depends(staff_auth)])
def test_mark(run_id: int, body: TestMark):
    if body.truth not in roomtest.TRUTHS:
        raise HTTPException(400, "truth must be empty, person or bag.")
    with db.tx() as conn:
        run = _run_or_404(conn, run_id)
        if not db.row(conn, "SELECT id FROM tables WHERE id = ?", (body.table_id,)):
            raise HTTPException(400, "Unknown table.")
        when = clock.parse(body.at) if body.at else None
        if run["ended_at"] and not body.client_id:
            raise HTTPException(409, "This run has ended.")
        mark = roomtest.add_mark(conn, run, body.table_id, body.truth, when, body.client_id)
    return mark


@app.post("/api/staff/test/runs/{run_id}/undo", dependencies=[Depends(staff_auth)])
def test_undo(run_id: int):
    with db.tx() as conn:
        removed = roomtest.undo_last(conn, _run_or_404(conn, run_id))
    if not removed:
        raise HTTPException(409, "Nothing to undo.")
    return removed


@app.post("/api/staff/test/runs/{run_id}/stop", dependencies=[Depends(staff_auth)])
def test_stop(run_id: int):
    with db.tx() as conn:
        run = _run_or_404(conn, run_id)
        if not run["ended_at"]:
            run = roomtest.stop_run(conn, run)
        return roomtest.score_run(conn, run)


@app.post("/api/staff/test/runs/{run_id}/discard", dependencies=[Depends(staff_auth)])
def test_discard(run_id: int):
    with db.tx() as conn:
        roomtest.discard_run(conn, _run_or_404(conn, run_id))
    return {"ok": True}


@app.get("/api/staff/test/runs/{run_id}.csv")
def test_run_csv(run_id: int, token: str = ""):
    if not staff.valid_token(token):
        raise HTTPException(401, "Staff login required.")
    with db.tx() as conn:
        text = roomtest.run_csv(conn, _run_or_404(conn, run_id))
    return Response("\ufeff" + text, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="seatsaver-run-{run_id}.csv"'})


@app.get("/api/staff/test/summary.csv")
def test_summary_csv(token: str = ""):
    if not staff.valid_token(token):
        raise HTTPException(401, "Staff login required.")
    with db.tx() as conn:
        text = roomtest.summary_csv(conn)
    return Response("\ufeff" + text, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="seatsaver-room-tests.csv"'})


@app.get("/api/staff/test/runs/{run_id}", dependencies=[Depends(staff_auth)])
def test_result(run_id: int):
    with db.tx() as conn:
        return roomtest.score_run(conn, _run_or_404(conn, run_id))


# --------------------------------------------------------------------------- tip system (step 15)

class WaiterLogin(BaseModel):
    name: str
    pin: str


class WaiterCreate(BaseModel):
    name: str
    pin: str


class WaiterActive(BaseModel):
    active: bool


class DutyLog(BaseModel):
    table_id: str
    duties: list[int]
    at: Optional[str] = None           # when it was tapped (the phone keeps taps while offline)
    client_id: Optional[str] = None    # makes a retried tap safe


class VisitIn(BaseModel):
    table_id: str
    started_at: str
    ended_at: Optional[str] = None
    uid: str
    source: str = "fake"


class CheckoutIn(BaseModel):
    bill_twd: Optional[int] = None
    tip_pct: Optional[float] = None
    tip_twd: Optional[int] = None
    stars: Optional[int] = None
    tags: list[str] = []
    comment: str = ""


def current_waiter(x_waiter_token: Optional[str] = Header(default=None)) -> dict:
    with db.tx() as conn:
        w = tips.waiter_by_token(conn, x_waiter_token)
    if not w:
        raise HTTPException(401, "Waiter login required.")
    return w


@app.post("/api/device/waiter-visit", dependencies=[Depends(device_auth)])
def device_waiter_visit(v: VisitIn):
    """A waiter visit from another source (the fake camera, or a future board firmware)."""
    start, end = clock.parse(v.started_at), clock.parse(v.ended_at) if v.ended_at else None
    if start is None:
        raise HTTPException(400, "started_at must be an ISO date-time.")
    with db.tx() as conn:
        visit = tips.add_visit(conn, v.table_id, start, end, v.uid, v.source[:10])
    bus.publish("tips", {"reason": "visit", "table_id": v.table_id})
    return {"visit": visit}


@app.post("/api/waiter/login")
def waiter_login(body: WaiterLogin):
    key = _login_guard("waiter", body.name)
    try:
        with db.tx() as conn:
            return tips.waiter_login(conn, body.name, body.pin)
    except TipError:
        _login_failed(key)
        raise


@app.get("/api/waiter/me")
def waiter_me(waiter: dict = Depends(current_waiter)):
    with db.tx() as conn:
        return tips.waiter_me(conn, waiter, services.table_view(conn))


@app.post("/api/waiter/logs")
def waiter_log(body: DutyLog, waiter: dict = Depends(current_waiter)):
    with db.tx() as conn:
        lg = tips.add_log(conn, waiter, body.table_id, body.duties, clock.parse(body.at) if body.at else None,
                          body.client_id)
    bus.publish("tips", {"reason": "log", "table_id": body.table_id})
    return lg


def _own_session_any(conn, customer: dict, session_id: int) -> dict:
    s = db.row(conn, "SELECT * FROM sessions WHERE id = ? AND customer_id = ?", (session_id, customer["id"]))
    if not s:
        raise HTTPException(404, "Session not found.")
    return s


@app.get("/api/sessions/{session_id}/tip")
def session_tip(session_id: int, customer: dict = Depends(current_customer)):
    with db.tx() as conn:
        s = _own_session_any(conn, customer, session_id)
        done = db.row(conn, "SELECT id FROM tip_checkouts WHERE session_id = ?", (session_id,))
        return {**tips.suggestion(conn, s), "tags": list(tips.TAGS), "checked_out": bool(done),
                "session": {"id": s["id"], "table_id": s["table_id"], "started_at": s["started_at"],
                            "ended_at": s["ended_at"]}}


@app.post("/api/sessions/{session_id}/checkout")
def session_checkout(session_id: int, body: CheckoutIn, customer: dict = Depends(current_customer)):
    with db.tx() as conn:
        res = tips.checkout(conn, customer, session_id, body.bill_twd, body.tip_pct, body.tip_twd, body.stars,
                            body.tags, body.comment)
    bus.publish("tables", {"reason": "checkout", "session_id": session_id})
    bus.publish("tips", {"reason": "checkout"})
    return res


@app.get("/api/staff/tips", dependencies=[Depends(staff_auth)])
def staff_tips():
    with db.tx() as conn:
        tips.match_logs(conn)
        return tips.admin_overview(conn)


@app.post("/api/staff/tips/logs/{log_id}/{action}", dependencies=[Depends(staff_auth)])
def staff_review_log(log_id: int, action: str):
    if action not in ("count", "dismiss"):
        raise HTTPException(404, "Use count or dismiss.")
    with db.tx() as conn:
        lg = tips.review_log(conn, log_id, action == "count")
    bus.publish("tips", {"reason": "review"})
    return lg


@app.get("/api/staff/waiters", dependencies=[Depends(staff_auth)])
def staff_waiters():
    with db.tx() as conn:
        return {"waiters": tips.list_waiters(conn)}


@app.post("/api/staff/waiters", dependencies=[Depends(staff_auth)])
def staff_add_waiter(body: WaiterCreate):
    with db.tx() as conn:
        return tips.create_waiter(conn, body.name, body.pin)


@app.post("/api/staff/waiters/{waiter_id}/active", dependencies=[Depends(staff_auth)])
def staff_waiter_active(waiter_id: int, body: WaiterActive):
    with db.tx() as conn:
        return tips.set_waiter_active(conn, waiter_id, body.active)


@app.get("/api/staff/waiters/live", dependencies=[Depends(staff_auth)])
def staff_waiters_live():
    """What the waiter detector sees right now: each person, their orange share, waiter or not, table."""
    with db.tx() as conn:
        held = tips.holds(conn)
    return {**{k: tips.STATUS[k] for k in ("running", "message", "fps", "people")},
            "active": tips.camera_active(), "threshold": settings.orange_min_share, "holds": held,
            "enabled": settings.waiter_detect, "opencv": video.cv2 is not None}


class AssignTip(BaseModel):
    waiter_id: int


@app.post("/api/staff/tips/checkouts/{checkout_id}/assign", dependencies=[Depends(staff_auth)])
def assign_team_tip(checkout_id: int, body: AssignTip):
    with db.tx() as conn:
        return tips.assign_team_tip(conn, checkout_id, body.waiter_id)


@app.get("/api/staff/tips/training.csv")
def staff_training_csv(token: str = ""):
    if not staff.valid_token(token):
        raise HTTPException(401, "Staff login required.")
    with db.tx() as conn:
        text = tips.training_csv(conn)
    return Response("\ufeff" + text, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="seatsaver-tips.csv"'})


def _people_in(jpg: bytes) -> list[tuple]:
    """People in one live picture, each with the orange share of their shoulder area."""
    img = video.cv2.imdecode(video.np.frombuffer(jpg, video.np.uint8), video.cv2.IMREAD_COLOR)
    if img is None:
        return []
    roomscan.ensure_model()
    dets = roomscan.detect(img, conf=0.35, classes={roomscan.PERSON})
    return [(d.box, waiters.orange_share(img, d.box)) for d in dets]


async def _waiter_watch() -> None:
    """Look at the live video a few times a second: orange shirts -> waiter visits; waiter-only tables."""
    await asyncio.sleep(5)
    tracker = waiters.WaiterTracker(run_id=f"w{int(time.time())}")
    acquired, zones_version, last_id = False, None, -1
    while True:
        started = time.time()
        try:
            src = _camera_source() if settings.waiter_detect else None
            lay = layout.normalized() if src else {"tables": []}
            if not (settings.waiter_detect and video.cv2 is not None and src and lay["tables"]):
                if acquired:
                    relay.release()
                    acquired = False
                tips.STATUS.update(running=False, fps=0.0, people=[], message=(
                    "Turned off (WAITER_DETECT=0)" if not settings.waiter_detect else
                    "Needs OpenCV on this computer" if video.cv2 is None else
                    "Waiting for the camera" if not src else "Waiting for Room setup (no tables yet)"))
                await asyncio.sleep(5)
                continue
            if not acquired:
                relay.acquire()
                acquired = True
            if zones_version != lay["version"]:
                tracker.set_zones([(t["id"], t["zone"]) for t in lay["tables"]])
                zones_version = lay["version"]
            fid, jpg = relay.frame_id, relay.frame
            if jpg is None or fid == last_id or not relay.info()["streaming"]:
                tips.STATUS.update(running=False, message=relay.status)
                await asyncio.sleep(0.5)
                continue
            last_id = fid
            people = await run_in_threadpool(_people_in, jpg)
            now = clock.now()
            events = tracker.update(people, now.timestamp())
            with db.tx() as conn:
                for ev in events:
                    t0 = datetime.fromtimestamp(ev.started, timezone.utc)
                    if ev.kind == "visit_start":
                        tips.visit_start(conn, ev.table_id, t0, ev.uid)
                    elif ev.kind == "visit_end":
                        tips.visit_end(conn, ev.uid, datetime.fromtimestamp(ev.ended or ev.started, timezone.utc))
                    elif ev.kind == "visit_cancel":
                        tips.visit_cancel(conn, ev.uid)
                released = tips.release_holds(conn, now)
            if events:
                bus.publish("tips", {"reason": "visit"})
            if released:
                bus.publish("tables", {"reason": "waiter_hold_released", "tables": released})
            took = time.time() - started
            tips.STATUS.update(running=True, last_frame=time.time(), people=tracker.last_people,
                               fps=round(1 / max(took, 1 / settings.waiter_fps), 1),
                               message=f"Watching for orange shirts · {len(people)} people in view")
        except Exception as exc:   # never let the detector stop the server
            tips.STATUS.update(running=False, message=f"Error: {exc}")
            print("waiter watch error:", exc)
            await asyncio.sleep(5)
        await asyncio.sleep(max(0.05, 1 / max(settings.waiter_fps, 0.2) - (time.time() - started)))


# --------------------------------------------------------------------------- website

@app.get("/checkin")
def checkin_redirect(table: str):
    """Target of the table QR codes: /checkin?table=T1 -> the website's check-in page."""
    return RedirectResponse(url=f"/#/checkin?table={table}")


@app.get("/api/health")
def health():
    return {"ok": True}


class _WebsiteFiles(StaticFiles):
    """Phones must pick up a new app.js/style.css right after an update (e.g. the new login), so the browser checks
    with the server on every load ("no-cache"); unchanged files come back as a cheap 304."""

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


if settings.website_dir.exists():
    app.mount("/", _WebsiteFiles(directory=settings.website_dir, html=True), name="website")
