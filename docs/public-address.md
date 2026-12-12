# Phones on any network (fixed public address)

Customers and waiters can use SeatSaver from **any network** (mobile data, other Wi-Fi). The **laptop and the
camera board stay on the same Wi-Fi** (the iPhone hotspot): the laptop pulls the board's live video for the staff
view, the orange-shirt waiter check and Room setup, and that only works on the same network.

The public address comes from **Tailscale Funnel** (free plan): `https://<laptop-name>.<tailnet>.ts.net`. It is the
same every time, so the table QR cards are made once and keep working.

## One-time setup

1. **Change the staff password**: in `backend\.env`, set `STAFF_PASSWORD=` to something only the team knows.
   (While it is the default, staff login over the public address is refused.)
2. Double-click **`scripts\public_url.bat`** and allow it to run as administrator. It:
   - installs Tailscale if needed,
   - opens a browser to sign in: create a free Tailscale account there,
   - turns on Funnel for port 8000. The first time, Tailscale prints a link to approve HTTPS/Funnel for your
     account: open it, approve, then run `public_url.bat` again,
   - saves the address in `backend\.env` as `PUBLIC_URL`.
3. Start SeatSaver (`scripts\start_all.bat`). It prints `Phones (any network): https://…ts.net`.
4. Staff view → **Phone address** → **Make new QR cards** → **Open cards to print (PDF)**, and print them.

After that, nothing to do: the address and the cards stay the same. Tailscale keeps running in the background.

## On test day

- Laptop + board on the iPhone hotspot (the laptop's fixed IP 172.20.10.14 stays useful for the board and the
  staff view on the laptop).
- The laptop needs internet (the hotspot's mobile data): every phone request goes through it.
- Customers scan the cards; waiters open `https://…ts.net/#/waiter` (shown on the staff view's Phone address card).
- The staff view with live video: on the laptop (`http://127.0.0.1:8000/#/staff`). Over the public address the
  staff view works but without live video.

## Turn it off

`scripts\public_url.bat off` turns the public address off and removes `PUBLIC_URL`; start_all goes back to the
Wi-Fi address (the staff view then offers to remake the cards for it).

## Safety notes

- Anyone with the address can open the website. Live video is never sent over the public address.
- Staff, waiter and customer logins: 8 wrong tries per name/email → wait 10 minutes.
- Customers create an account with an email and their own password (stored only as a salted hash). Emails aren't
  verified and there's no "forgot password" yet: fine for team tests, needed before real customers.
