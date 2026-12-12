# Step 8 — first full test (milestone Nov 15): script for 3–4 teammates

**Setup (15 min):** camera mounted and calibrated, `config.h` has Wi-Fi + PC IP + device key, PC running
`scripts\start_all.bat`, QR cards on tables, each tester's phone on the same Wi-Fi with the site open.
Open the staff view on the PC: `http://<PC-IP>:8000/#/staff`. Start `scripts\device.ps1 -Monitor`.
A 4th person is the **observer**: on a phone, open `/#/test`, pick "Prototype test (step 8 script)" and tap what
really happens at each table (see `docs/room-test.md`). Stop & score at the end; the numbers go in the report.

| Time | Person A | Person B | Person C | Check on the staff view |
|---|---|---|---|---|
| 0:00 | Sit at T1, scan QR, check in | — | — | T1 occupied within ~5 s |
| 1:00 | — | Put a backpack on T2, walk away | — | T2 "away" at ~1:30 (bag-only) |
| 2:00 | — | — | Sit at T3, scan, check in | T3 occupied; A and C have different IDs (RTSP view) |
| 3:00 | Go out of view for 2 min, leave laptop | — | — | T1 away at ~3:30, back to occupied at ~5:00 |
| 5:30 | — | Take the backpack | — | T2 free within ~10 s |
| 6:00 | Tap **Leave** on the phone and walk away | — | — | +10 points; T1 shows free on the website (camera says away) |
| 6:30 | — | — | Leave with everything, don't tap Leave | T3 away at ~7:00, released at ~12:00, session ends |
| 8:00 | — | Sit at T4 with a 4th tester | — | T4 occupied, p=2 |
| 13:00 | — | — | — | Unplug the router 2 min, then plug back: backlog → 0, no gaps |

**Milestone passes when:** people at 3+ tables are tracked with separate IDs; the bag-only seat is flagged;
away/released timers fire; the website updates live (no refresh). Note anything that doesn't, then fix and
re-run. Record a 2-minute clip of the staff view + room for the demo (no customers on camera).
