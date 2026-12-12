-- SeatSaver database schema (SQLite). All timestamps are UTC ISO-8601 strings.

CREATE TABLE IF NOT EXISTS devices (
    id          TEXT PRIMARY KEY,
    name        TEXT,
    last_seen   TEXT,
    firmware    TEXT,
    ip          TEXT
);

CREATE TABLE IF NOT EXISTS tables (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    seats       INTEGER NOT NULL DEFAULT 2,
    features    TEXT NOT NULL DEFAULT '[]',   -- JSON list, e.g. ["window","outlet"]
    map_json    TEXT NOT NULL DEFAULT '{}',   -- position on the website seat map
    device_id   TEXT,
    active      INTEGER NOT NULL DEFAULT 1    -- 0 = removed from the room layout (kept for history)
);

-- Latest camera view of each table (one row per table).
CREATE TABLE IF NOT EXISTS seat_states (
    table_id    TEXT PRIMARY KEY REFERENCES tables(id),
    state       TEXT NOT NULL DEFAULT 'free',  -- free | occupied | away | abandoned
    people      INTEGER NOT NULL DEFAULT 0,
    objects     INTEGER NOT NULL DEFAULT 0,    -- 1 = bag/laptop seen in the zone
    since       TEXT NOT NULL,                 -- when this state began
    updated_at  TEXT NOT NULL
);

-- Every state change the camera reported. event_uid makes offline replays idempotent.
CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    event_uid   TEXT UNIQUE,
    device_id   TEXT,
    table_id    TEXT NOT NULL,
    state       TEXT NOT NULL,
    prev_state  TEXT,
    people      INTEGER NOT NULL DEFAULT 0,
    objects     INTEGER NOT NULL DEFAULT 0,
    device_ts   TEXT,
    received_at TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'device'  -- device | replay | fake | sim
);
CREATE INDEX IF NOT EXISTS idx_events_table ON events(table_id, id);

CREATE TABLE IF NOT EXISTS customers (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    contact      TEXT UNIQUE NOT NULL,         -- email or phone
    display_name TEXT,
    points       INTEGER NOT NULL DEFAULT 0,
    streak       INTEGER NOT NULL DEFAULT 0,   -- consecutive fair sessions
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS login_codes (
    contact     TEXT PRIMARY KEY,
    code        TEXT NOT NULL,
    expires_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS auth_tokens (
    token       TEXT PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bookings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    table_id    TEXT NOT NULL REFERENCES tables(id),
    party_size  INTEGER NOT NULL DEFAULT 1,
    start_at    TEXT NOT NULL,
    hold_until  TEXT NOT NULL,                 -- no-show after this time
    status      TEXT NOT NULL DEFAULT 'held',  -- held | checked_in | no_show | cancelled
    camera_confirmed INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_bookings_table ON bookings(table_id, status, start_at);

-- A customer's stay at a table (also serves as visit history).
CREATE TABLE IF NOT EXISTS sessions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    table_id        TEXT NOT NULL REFERENCES tables(id),
    customer_id     INTEGER NOT NULL REFERENCES customers(id),
    booking_id      INTEGER REFERENCES bookings(id),
    party_size      INTEGER NOT NULL DEFAULT 1,
    started_at      TEXT NOT NULL,
    ends_at         TEXT NOT NULL,
    extended_count  INTEGER NOT NULL DEFAULT 0,
    ended_at        TEXT,
    end_reason      TEXT,          -- left | abandoned | expired
    last_reminder   TEXT,          -- '' | soon | due | overdue
    reminded_at     TEXT,
    fair            INTEGER        -- 1 = released fairly, 0 = not, NULL = active
);
CREATE INDEX IF NOT EXISTS idx_sessions_active ON sessions(table_id, ended_at);

CREATE VIEW IF NOT EXISTS visits AS
    SELECT s.id, s.customer_id, s.table_id, t.features, s.party_size, s.started_at, s.ended_at,
           s.end_reason, s.fair
    FROM sessions s JOIN tables t ON t.id = s.table_id
    WHERE s.ended_at IS NOT NULL;

CREATE TABLE IF NOT EXISTS purchases (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  INTEGER NOT NULL REFERENCES sessions(id),
    item        TEXT NOT NULL,
    amount_twd  INTEGER NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS points_ledger (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    delta       INTEGER NOT NULL,
    reason      TEXT NOT NULL,
    session_id  INTEGER,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    kind        TEXT NOT NULL,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL,
    session_id  INTEGER,
    booking_id  INTEGER,
    created_at  TEXT NOT NULL,
    seen        INTEGER NOT NULL DEFAULT 0,
    pushed      INTEGER NOT NULL DEFAULT 0
);

-- Browser push subscriptions (Web Push), one per phone/browser.
CREATE TABLE IF NOT EXISTS push_subscriptions (
    endpoint    TEXT PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    p256dh      TEXT NOT NULL,
    auth        TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
