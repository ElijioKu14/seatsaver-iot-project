# Setting up a room (any room)

The camera finds the tables by itself. No measuring is needed.

1. **Mount the camera** high on a wall (about 2–2.5 m), centred if you can, tilted down so **every table and
   chair is in view**, including someone leaning back. Lens level (not rotated). Power the board from a USB wall
   adapter (5 V, 1 A+). Avoid pointing it at a bright window.
2. **Start the server** on the laptop or PC (`scripts\start_all.bat`), same Wi-Fi as the board.
3. **Check the view:** staff view (`/#/staff`, admin login) → *Live camera*. Adjust the angle until all tables fit.
4. **Room setup:** staff view → *Set up tables from the camera*. Empty the room, lights on, press **Scan room**
   (~10 s). Each table gets a coloured box covering the table and its chairs, and a seat count from the chairs found.
   - Wrong or missing? Drag a box to move it, drag its corner to resize, **Add table**, **Remove**, rename,
     change seats.
   - Press **Save layout**. The board downloads the new layout within a minute (no re-upload) and the
     website's seat map follows the room.
5. **Print the QR cards:** `start_all` regenerates `qr\table-cards.pdf` for the saved tables. Place one on each table.
6. Put a small sign at the door: *"A camera counts occupied seats. It does not record video or recognise faces."*

Moving the camera or the furniture? Run **Scan room** again and save.

Optional: `python scripts\plan_room.py` with measured numbers in `room-measurements.json` still estimates the
best mounting height and tilt for a planned room before you drill anything.
