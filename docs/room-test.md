# Room test day: how to run and score it

For the first full test (step 8, by **Nov 15**) and the scenario tests (step 11). You need the camera mounted,
the tables saved in Room setup, the laptop running `start_all`, and 3–4 people.

## Before you start (10 min)

1. **Firmware 0.5.1** (turns on the detection log). On the laptop: `scripts\flash_and_watch.bat` and press the board's
   buttons when asked (hold UART_DOWNLOAD, press and release RESET, release UART_DOWNLOAD).
   The serial window should show `seatsaver-cam 0.5.1` and lines starting with `LOG,`.
2. Start `scripts\start_all.bat`, then the log: `scripts\device.ps1 -Monitor` (leave that window open; it writes
   `tests\logs\tracks-*.csv` and `objects-*.csv`).
3. **Observer:** one person who doesn't act. On their phone (same Wi-Fi) open `http://<laptop IP>:8000/#/test`,
   log in as staff (`admin` / `admin` unless you changed it).

## Each run

1. On the observer's phone: pick the **scenario**, set what is at each table right now (usually Empty), write who
   is acting in Notes, and tap **Start run**.
2. Actors follow the scenario (`tests/scenarios.md`, or `tests/prototype-test-script.md` for step 8).
3. The observer taps the moment something changes at a table:
   - **Person**: someone sits down (or comes back).
   - **Bag only**: everyone leaves, but a bag or laptop stays.
   - **Empty**: nobody and nothing is left.
   The camera's state is shown beside each table. "Camera disagrees" is a hint to watch, not a failure by itself.
   Tapped the wrong button? **Undo last tap**. If the Wi-Fi drops, keep tapping: taps wait on the phone and are
   sent with their real times when it's back.
4. When the scenario is over and the camera has caught up (released seats need 5–10 min), tap **Stop run & score**.

## The results page

- **State accuracy**: % of seconds the camera showed the right state. "Right" = what a camera with no detection
  mistakes would show with our own timers (5 s to occupied, 30 s to away, 5 or 10 min to released), allowing
  10 s of lag.
- **Wrong releases**: a seat released while someone still had it (sitting there, or their bag within the 10 min).
  This must be 0.
- **Missed releases**: the camera should have released the seat but didn't.
- **Sit → occupied, Leave → away, Leave → released**: measured times, next to the expected ones.
- A timeline per table: what was really there, the perfect camera, and the camera, with wrong stretches in red.

Download **All runs (CSV)** for the report table, and **This run, second by second (CSV)** to dig into one run.

## After the runs: what the camera saw

    python scripts\summarize_tracks.py --run Downloads\seatsaver-run-3.csv

This reads the newest detection log and writes `tests\logs\summary-*.md`: how many person IDs there were, likely
ID breaks (same person given a new ID), seconds people and bags were seen per table, and with `--run` how often
the camera found a person or bag when the observer said one was there. Use it to tune `config.h`
(CONF_THRESHOLD, timers) and the zone boxes in Room setup, then repeat the run and keep before/after numbers.

## Rehearsal tools (no room needed)

- `python tests\rehearsal\phone_rehearsal.py`: two emulated phones go through check-in, live map, away notice,
  reminder, +60 min, leave and points, booking and no-show against a throw-away server (~4 min). Report and
  screenshots in `tests\rehearsal\out\`. Needs `pip install playwright` and `python -m playwright install chromium`.
- `python tests\rehearsal\room_test_ui.py`: the room-test page on an emulated phone, including a Wi-Fi drop.
- `tests\rehearsal\seed_demo_run.py`: puts one made-up run into a **scratch** database, for trying the results page.
