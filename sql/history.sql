-- Accounts and saved estimates for the website when it runs with  python python/app.py
-- python/app.py creates these tables in data/history.db on its first start
-- (and adds the user_id column to a database made by an older version).

-- Sign-in accounts. Passwords are never stored: only a salted hash
-- (werkzeug.security.generate_password_hash, scrypt).
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT    NOT NULL,
    email         TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT    NOT NULL,
    settings      TEXT,                     -- JSON: car, driving and prices last used
    created_at    TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- Saved estimates ("My history"). user_id is empty for estimates saved without signing in.
-- Prices and costs are in rupees.
CREATE TABLE IF NOT EXISTS estimates (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    saved_at     TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    user_id      INTEGER REFERENCES users(id) ON DELETE CASCADE,
    car_id       INTEGER NOT NULL,
    car          TEXT    NOT NULL,          -- e.g. "BMW X5 xDrive40i (2024–2026)"
    mode         TEXT    NOT NULL CHECK (mode IN ('distance', 'fuel')),
    km_month     REAL    NOT NULL,
    city_share   REAL    NOT NULL,
    fuel_price   REAL    NOT NULL,          -- rupees per litre
    total_kg     REAL    NOT NULL,          -- yearly CO2 at the time of saving
    fuel_cost    REAL    NOT NULL,          -- yearly fuel cost in rupees
    note         TEXT                        -- optional, e.g. "after switching to metro"
);
