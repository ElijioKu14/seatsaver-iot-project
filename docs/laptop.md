# Running SeatSaver on another computer

The board finds the server by itself on whatever Wi-Fi it joins (firmware 0.3.0+), so the website, staff view
and live video work from any computer that runs the backend, with no firmware re-upload.

## One time
1. Copy the project to the computer (for example `git clone`). `backend/.env` is not in git: copy your own
   (Wi-Fi password, device key, staff password) or let `start_all` create one from `backend/.env.example`.
2. Install Python 3.10 or newer and the backend packages (`pip install -r backend/requirements.txt`).

## Each time
1. Put the computer and the board on the **same Wi-Fi**. The board joins the networks listed in `backend/.env`
   (`WIFI_SSID`, `WIFI_SSID2`, `WIFI_SSID3`; for a phone hotspot, turn on *Maximize Compatibility*). For another
   network, add it to `backend/.env` and re-upload the firmware.
2. Power the board (a USB phone charger is fine).
3. Start the server (`scripts/start_all.bat` on Windows, or the manual command in the main README). On Windows, when
   the firewall asks, allow Python; if the network is *Public*, tick Public or set the network to Private.
4. Open the staff view: `http://127.0.0.1:8000/#/staff`. Within about 10 s of the board finding the computer,
   the camera and table states appear. Phones on the same Wi-Fi use the address `start_all` prints.

## Uploading firmware from this computer
Plug the board in (data USB cable) and run `scripts/flash_and_watch.bat` (Windows). It finds the board's COM port
by itself. The first time it installs arduino-cli and the Realtek tools (about 270 MB, 5-10 min).

## Notes
- Data (bookings, points, events) lives in `backend/data/seatsaver.db` on whichever computer runs the server.
  Two computers don't sync.
- If two computers run the server on the same Wi-Fi, the board stays with the first one it reaches.
  Close the one you don't use.
