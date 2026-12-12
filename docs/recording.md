# Recording the camera (proof of concept for the presentation)

Staff view (`/#/staff`, on the laptop or a phone on the café Wi-Fi) → **Live camera** → **● Record**.
Press **■ Stop recording** when done. Recordings are listed under the video: **Play**, **Download**, **Delete**.

## What the recording shows

![A recorded frame](screenshots/recording-frame.png)

- **The camera picture with the board's own drawing:** table outlines coloured by the board's seat state
  (green free, red occupied, yellow away) and a white box with an ID for each person it tracks.
  The virtual test above has no board, so these aren't in that picture.
- **Added by the laptop:**
  - an orange **Waiter @ T3** box around anyone the orange-shirt check marks as a waiter;
  - a bar under the picture: **REC**, date and time, and each table's state as the website shows it.
    A table where only a waiter stands stays *Free* there, which the board alone can't tell.

## Where the files go

- `backend\data\recordings\seatsaver-YYYYMMDD-HHMMSS.mp4`: H.264, 10 pictures a second, about the size of the
  live view (960 px wide). They play in the browser, in PowerPoint and in Keynote.
- The encoder comes from the `imageio-ffmpeg` package, which `start_all` installs. Without it, recordings are saved
  as `.avi`; VLC and PowerPoint play those, browsers don't.
- Roughly 1–8 MB a minute; more when the picture is busy or grainy.

## Limits and safety

- Recording runs on the laptop, so closing the staff page doesn't stop it. Press Stop, or it stops by itself:
  - after **30 min**;
  - when the disk has under 1 GB free;
  - when the server window is closed (the file is finished properly).
- Only on the café's own network. Record, play and download are refused through the public (Tailscale) address,
  like the live video.
- Nothing is saved unless someone presses Record. **Tell the people in the room before recording** (testers,
  waiters), and delete clips you don't need.
- The board itself never records: its microSD card only holds unsent seat events.
