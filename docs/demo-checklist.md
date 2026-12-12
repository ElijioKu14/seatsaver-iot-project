# Demo checklist (step 13)

## The day before
- [ ] `git pull` / copy the latest folder; `backend\.venv\Scripts\python -m pytest -q` in `backend` → all pass
- [ ] Firmware 0.5.1 on the board; serial shows `fps=` and `[seat] new table layout v…: 1 tables` (T1)
- [ ] Demo room's Wi-Fi in `backend\.env` (the board finds the laptop by itself); keep `ENABLE_RTSP 1` (live video,
      Record, orange-shirt check)
- [ ] T1's QR card made for the demo laptop's Wi-Fi address: staff view → *Phone address* shows Match
      (`start_all` never changes the cards; never make them while the laptop has no Wi-Fi)
- [ ] Windows Firewall allows Python on Private networks; phones load the site
- [ ] Fresh database: stop the server, delete `backend\data\seatsaver.db` (keeps `vapid.json`)
- [ ] Two phones logged in (one Android, one iPhone added to the home screen) with notifications allowed
- [ ] For background reminders: run `scripts\start_all.bat https` and use the printed https:// address

## Short-timer demo settings (`backend\.env`, restart the server)
```
SESSION_MINUTES=4
REMINDER_BEFORE_MINUTES=2
AWAY_TO_ABANDON_MINUTES=2
BOOKING_HOLD_MINUTES=2
```
and in `config.h`: `AWAY_AFTER_MS 10000UL`, `LEAVE_NO_ITEMS_MS 60000UL`, `ABANDON_AFTER_MS 120000UL`.
Put the normal values back afterwards.

## Fallbacks
- Camera fails → `scripts\start_all.bat fake` (fake camera) and say so.
- Wi-Fi fails → phone hotspot for PC + phones + camera (update `SERVER_HOST`).
- Push doesn't arrive → in-page reminders still show while the site is open.

## Demo order (~5 min)
1. Staff view on the projector: live map, camera online.
2. Person A scans T1's QR → occupied; shows countdown on the phone.
3. Person B drops a bag on T2 and walks off → "Away"; later "Items left" in Needs attention → staff "Mark free".
4. A's reminder arrives → A taps Leave → +15 points, T1 free immediately.
5. Book tab on the second phone: "free soon" table with a reason ("Your usual table") → hold it.
6. Unplug the router for 30 s → events replay, no gaps (serial `backlog=`).
