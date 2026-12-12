# Seat points and fair-share rules (no fines)

Implemented in `backend/app/services.py` (`leave`, `fair_share`, `tick`) and tested in `backend/tests/test_api.py`.

| Customer action | Result |
|---|---|
| Tap **Leave** before the time is up (or within 10 min after) | **+10 points**, fair-share streak +1 |
| …and it was within 15 min of a reminder | **+5 bonus** |
| Tap Leave more than 10 min late | +2 points, streak resets |
| Camera releases the table (away past the grace period) | 0 points, streak resets. Checked-in customers always get 10 min and a "come back by HH:MM" notice |
| Staff resets the table or ends the session | No points, streak unchanged |
| Booking no-show (didn't check in during the hold) | 0 points, streak resets, table released |
| Cancel a booking | no effect |

| Fair-share level | Unlocks |
|---|---|
| Streak of 5 on-time releases | Book up to **7 days** ahead (normally 2) |
| "Trusted": ≥5 sessions, ≥80% fair, no no-show in last 5 bookings | Booked table held **20 min** (normally 10) |

Rewards (redeemed at the counter): 30 points NT$30 off · 60 points pastry · 100 points drink.

Reminders (on the website, as browser notifications): 10 minutes before the end, at the end, and 15 minutes
after. Each says how many points leaving now earns. A purchase extends the stay by 60 minutes.
All numbers are settings in `backend/.env`.
