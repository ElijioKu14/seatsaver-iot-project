# Scenario tests (step 11) — plan, simulated results, real-room sheet

## Simulated results (2026-10-14, before the real room)

`device/tests/sim_scenarios.cpp` runs the real seat logic on synthetic, noisy detections: 15% of person
detections missed (45% for "lights dimmed"), burst drop-outs, box jitter, 25% of bag detections missed,
occasional false person boxes. 100 runs per scenario. Raw numbers: `tests/sim_results.json`.

| Scenario | State accuracy | Wrong releases | Never released | Leave → Away | Leave → released |
|---|---|---|---|---|---|
| Normal stay, then leave (takes everything) | 100.0% | 0 | 0 | 29.7 s | 5.5 min |
| Restroom break, back within 4 min (bag stays) | 99.9% | 0 | 0 | 29.8 s | not released |
| Bag left, nobody returns | 99.9% | 0 | 0 | 29.8 s | 10.5 min |
| Seat "saved" with a bag only | 98.5% | 0 | 0 | — | — |
| Group of 3 at one table | 100.0% | 0 | 0 | 29.9 s | 5.5 min |
| Lights dimmed (45% missed detections) | 99.9% | 0 | 0 | 29.6 s | — |
| Noisy false person detections (1% of frames) | 98.3% | 0 | 0 | 41.3 s | 5.7 min |

**Takeaways:** no seat was wrongly released in 700 runs, and leaving is noticed ~30 s after the person goes.
Simulated numbers are a sanity check, **not** the step 11 result.

## Tuning sweeps (simulation) — settings changed on 2026-10-14

`device/tests/sim_sweep.cpp` → `tests/sim_sweep.json`, charts in `docs/charts/` (`python scripts/plot_tuning.py`).

| Setting | Tried | Finding | Now |
|---|---|---|---|
| Occupied after (`OCCUPY_CONFIRM_MS`) | 1, 2, 3, 5, 8 s | 3 s: 59% of people walking past a table made it "occupied"; 5 s: 3%, and a seated customer shows in 5.7 s | **5 s** (was 3 s) |
| Release with no belongings (`LEAVE_NO_ITEMS_MS`) | 2, 3, 5, 8, 10 min | 5 min wrongly releases anyone who steps out without their bag for longer (56% of 1–10 min step-outs) | Camera keeps **5 min** for tables nobody checked in to; the backend gives **checked-in customers the full 10 min** (notice: "come back by HH:MM") |

The 5 s setting also removed the "never released" runs in the noisy-detection scenario (6 → 0 of 100).

## Real-room procedure

Run `scripts\start_all.bat`, the camera with firmware 0.5.1 (`LOG_DETECTIONS 1`), and `scripts\device.ps1 -Monitor`.
One person (the observer) taps what is really at each table on the **room-test page** (`/#/test`), which scores
the camera automatically. Full guide: `docs/room-test.md`.

| # | Scenario | Actors do | Expected | Pass if |
|---|---|---|---|---|
| 1 | Normal stay | Sit 5 min, leave with everything | Occupied → Away (30 s) → released (5 min) → Free | Each change within ±10 s |
| 2 | Restroom | Sit, leave bag, return after 4 min | Occupied → Away → Occupied | Never released |
| 3 | Bag left | Sit, leave bag, don't return | Away → released at 10 min, "items left" | Released 10 min ± 15 s |
| 4 | Overstay | Check in with `SESSION_MINUTES=5` | Reminders at 4 and 5 min → extend or leave | Notifications appear on phone |
| 5 | Booking no-show | Book T3 for now, don't check in | Reserved → released after hold | Released at hold time |
| 6 | Group | 3–4 people at T4 | p=3/4 on serial, one table occupied | Count right ≥ 90% of seconds |
| 7 | Wi-Fi off | Unplug router 5 min mid-session | backlog grows, then replays | No missing / duplicate events |
| 8 | Lights dimmed | Repeat 1 with lights half off | Same as 1 | Note accuracy drop |

The results page gives per run: **state accuracy** (% of seconds right), **wrong releases** (count), **time to
detect** sitting down and leaving (s); "All runs (CSV)" is the table for the report. Then tune `config.h` / `backend/.env`, repeat, and keep before/after numbers for the slides.
