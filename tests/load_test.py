"""Load test: many phones on the live stream + customers checking in/out + a busy camera, at once.

  python tests/load_test.py --url http://127.0.0.1:8000 --phones 60 --customers 20 --seconds 60

Measures API response times and how long a camera change takes to reach every open phone (SSE).
Uses only the backend's own packages (httpx). Writes tests/load_results.json.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import time
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]


def pct(values, p):
    if not values:
        return None
    s = sorted(values)
    return round(s[min(len(s) - 1, int(len(s) * p / 100))] * 1000, 1)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--phones", type=int, default=60)
    ap.add_argument("--customers", type=int, default=20)
    ap.add_argument("--seconds", type=int, default=60)
    ap.add_argument("--key", default="dev-device-key-change-me")
    args = ap.parse_args()
    api_times: dict[str, list[float]] = {}
    errors: list[str] = []
    sent_at: dict[str, float] = {}
    delivery: list[float] = []
    stop = time.time() + args.seconds

    def rec(name, t0):
        api_times.setdefault(name, []).append(time.perf_counter() - t0)

    async def phone(i: int, client: httpx.AsyncClient):
        try:
            async with client.stream("GET", f"{args.url}/api/stream", timeout=None) as r:
                async for line in r.aiter_lines():
                    if time.time() > stop + 3:
                        break
                    if line.startswith("data:"):
                        msg = json.loads(line[5:])
                        uid = (msg.get("data") or {}).get("uid")
                        if uid and uid in sent_at:
                            delivery.append(time.perf_counter() - sent_at[uid])
        except Exception as exc:
            errors.append(f"phone {i}: {exc!r}")

    async def camera(client: httpx.AsyncClient):
        states = ["occupied", "away", "abandoned", "free"]
        while time.time() < stop:
            uid = str(uuid.uuid4())
            body = {"table_id": random.choice(["T1", "T2", "T3", "T4"]), "state": random.choice(states),
                    "people": 1, "device_id": "load-cam", "event_uid": uid}
            t0 = time.perf_counter()
            sent_at[uid] = t0
            try:
                r = await client.post(f"{args.url}/api/device/state", json=body, headers={"X-Device-Key": args.key})
                rec("device_state", t0)
                if r.status_code != 200:
                    errors.append(f"device {r.status_code}")
            except Exception as exc:
                errors.append(f"device: {exc!r}")
            await asyncio.sleep(0.2)  # 5 events per second (a real camera sends a few per minute)

    async def customer(i: int, client: httpx.AsyncClient):
        contact = f"load{i}-{uuid.uuid4().hex[:6]}@test"
        try:
            code = (await client.post(f"{args.url}/api/auth/request-code", json={"contact": contact})).json()["dev_code"]
            tok = (await client.post(f"{args.url}/api/auth/verify", json={"contact": contact, "code": code})).json()["token"]
        except Exception as exc:
            errors.append(f"login {i}: {exc!r}")
            return
        h = {"Authorization": f"Bearer {tok}"}
        while time.time() < stop:
            for name, method, path, body in (
                ("tables", "GET", "/api/tables", None),
                ("availability", "GET", "/api/availability?party=2", None),
                ("me", "GET", "/api/me", None),
                ("checkin", "POST", "/api/checkin", {"table_id": random.choice(["T1", "T2", "T3", "T4"])}),
            ):
                t0 = time.perf_counter()
                try:
                    r = await client.request(method, args.url + path, json=body, headers=h)
                    rec(name, t0)
                    if r.status_code >= 500:
                        errors.append(f"{name} {r.status_code}")
                    if name == "checkin" and r.status_code == 200:
                        sid = r.json()["session"]["id"]
                        await asyncio.sleep(random.uniform(0.5, 2))
                        t1 = time.perf_counter()
                        r2 = await client.post(f"{args.url}/api/sessions/{sid}/leave", headers=h)
                        rec("leave", t1)
                        if r2.status_code >= 500:
                            errors.append(f"leave {r2.status_code}")
                except Exception as exc:
                    errors.append(f"{name}: {exc!r}")
            await asyncio.sleep(random.uniform(0.5, 1.5))

    limits = httpx.Limits(max_connections=args.phones + args.customers + 20)
    async with httpx.AsyncClient(limits=limits, timeout=15) as client:
        phones = [asyncio.create_task(phone(i, client)) for i in range(args.phones)]
        await asyncio.sleep(1)
        work = [asyncio.create_task(camera(client))] + [asyncio.create_task(customer(i, client))
                                                         for i in range(args.customers)]
        await asyncio.gather(*work)
        await asyncio.sleep(2)
        for t in phones:
            t.cancel()
    result = {
        "phones": args.phones, "customers": args.customers, "seconds": args.seconds,
        "requests": {k: {"n": len(v), "p50_ms": pct(v, 50), "p95_ms": pct(v, 95), "max_ms": pct(v, 100)}
                     for k, v in sorted(api_times.items())},
        "errors": len(errors), "error_samples": errors[:10],
    }
    if delivery:
        result["sse_delivery"] = {"n": len(delivery), "p50_ms": pct(delivery, 50), "p95_ms": pct(delivery, 95)}
    (ROOT / "tests" / "load_results.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
