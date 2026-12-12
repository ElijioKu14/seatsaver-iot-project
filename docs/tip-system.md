# Tip system (step 15) — how to use it

The tip recommendation system sits on top of SeatSaver. Waiters wear an **orange shirt** and log what they do
on their phone with **duty numbers 1–9**. The camera confirms that a waiter really stopped at the table. At
checkout the customer sees who served them, what was done and a **suggested tip**, then leaves a tip and a
short **review**. Every checkout becomes training data, so suggestions learn from what customers really tip.

Animated walkthrough: [`tip-system-walkthrough.mp4`](tip-system-walkthrough.mp4) (4:33, for slides).

## Pages

| Who | Address | What |
|---|---|---|
| Admin | `/#/tips` (staff login) | Add waiters (name + PIN), suggested tip per table, waiter cards, flagged logs (Count it / Dismiss), the camera check, the model, recent checkouts, training data CSV |
| Waiter | `/#/waiter` (the full link is on the staff view's *Phone address* card) | Log in with name + PIN. Tap the table (or scan the table's QR card with the phone camera), tap duty numbers, **Save**. Works without Wi-Fi (sent later). See which logs the camera confirmed, and your own card |
| Customer | My table → **Check out: tip and review** | Who served you, duties in words, bill, suggested tip and options, stars, tags, comment. Checking out also releases the table (seat points as usual). After **Just leave**, the Points page offers the tip for 3 hours |

## Duty numbers

| # | Duty | # | Duty | # | Duty |
|---|---|---|---|---|---|
| 1 | Serve water | 4 | Refill drink | 7 | Bring bill / payment |
| 2 | Take order | 5 | Clear plates | 8 | Special request |
| 3 | Serve food / drinks | 6 | Clean / reset table | 9 | Fix a problem / complaint |

## How it decides

1. **Waiter or customer?** The server looks at the board's live video about twice a second. For every person,
   it checks the shoulder area: **40% or more orange pixels = waiter**. (This runs on the laptop, not the
   board: the AMB82-mini's Arduino SDK doesn't give a sketch the camera pixels. No firmware upload needed.)
2. **Visit:** a waiter stopping at a table zone for **10 s or more**. Walking past doesn't count. Someone
   "orange" who stays more than 5 min is a seated customer, not a waiter.
3. **Match:** a phone log counts when a camera visit at the same table is within **±3 minutes**. That's also how
   the system knows *which* waiter was there. A log with no camera visit is **flagged** and doesn't count.
4. **Suggested tip:** base **10%** · **+1%** per confirmed refill (4), special request (8) or fixed problem (9),
   at most +5% · **+2%** if the first visit came within 3 min of check-in, **−2%** if over 10 min · kept
   between **5% and 20%**, rounded. The customer also sees the nearest round options below and above
   (e.g. 10% · **13%** · 15%), Other (NT$) and No tip. Tipping is always optional.
   **Nothing logged** (the waiter forgot, or no orange shirt so no log was confirmed): the checkout still
   suggests the standard **10%**, as a tip **for the team**. It appears on the Tips page under *Tips for the
   team*, where the admin gives it to the waiter who served; it then counts on that waiter's card, but isn't
   used for learning (no duties were recorded). Added after the Nov 21 room test.
5. **Learning:** from **30 checkouts** on, a linear regression re-weights the four numbers above from the tips
   customers really leave (pulled toward the formula so a few odd tips can't swing it). The admin page shows
   the learned weights and how much closer the suggestions got.
6. **Reminder:** while a checked-in table has no duty logged since check-in, every waiter's phone shows it under
   *Nothing logged yet* (with the minutes since check-in); tapping it picks that table on the number pad.
7. **Seats:** waiters are left out of seat tracking. If the board turns a table "occupied" while the server sees
   only a waiter there, the website keeps showing the old state until the board says free again, or a
   customer sits down.

## Before a test

1. Staff view → **Tips and waiters** → add each waiter (name + 4-6 digit PIN).
2. Each waiter wears an **orange** shirt or top that covers the shoulders, and logs in at `/#/waiter`.
3. Check the camera: on `/#/tips`, **Waiter camera check** lists each person in view with their orange %.
   Stand in view in the orange shirt: you should read 60%+ and "Waiter"; others should read under 20%.
   If not, adjust in `backend\.env` and restart: `ORANGE_MIN_SHARE` (0.40), `ORANGE_S_MIN` (160, lower it if
   the shirt reads low in dim light), `ORANGE_V_MIN` (120).

Without the board, `scripts\start_all.bat fake` runs the fake camera, which also sends waiter visits now and
then; or send one: `python scripts\fake_device.py --visit T3`.

## Settings (`backend\.env`)

| Setting | Default | Meaning |
|---|---|---|
| `WAITER_DETECT` | 1 | 0 = no camera check (logs stay unconfirmed) |
| `WAITER_FPS` | 2 | pictures checked per second |
| `ORANGE_MIN_SHARE` | 0.40 | share of orange shoulder pixels for a waiter |
| `ORANGE_H_LO` / `ORANGE_H_HI` | 5 / 22 | orange hue range (OpenCV 0-180) |
| `ORANGE_S_MIN` / `ORANGE_V_MIN` | 160 / 120 | minimum saturation / brightness |
| `WAITER_VISIT_MIN_S` | 10 | stop this long = one visit |
| `WAITER_MAX_STAY_S` | 300 | longer = a seated customer in orange |
| `TIP_MATCH_MINUTES` | 3 | phone log ↔ camera visit window (±) |
| `TIP_MODEL_MIN_ROWS` | 30 | checkouts before learning starts |

## Privacy

Pictures are looked at and dropped (unless staff press Record in the staff view). Waiter visits store only table, start and end time.
Waiters agree to the logging and can see their own card. Customer reviews are tied to the website login.
For the report: tipping isn't customary in Taiwan (a 10% service charge is common), so present this as
optional "service appreciation", or for a tipping market.
