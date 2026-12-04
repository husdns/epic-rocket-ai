-- EPIC ROCKET AI - SQLite schema (reference copy, v1.3.0).
-- You do NOT need to run this file: the application creates the database on first start and
-- migrates older databases automatically (app/db.py Database._migrate for v1.0 -> v1.1 round columns,
-- app/telegram_integration/sessions.py for v1.1 -> v1.2 oidc_sub / auth_method columns;
-- the v1.3 image_imports table is created on start). Screenshot images themselves are never stored.
-- Generated from a freshly created database.

CREATE TABLE app_kv (
    key   TEXT PRIMARY KEY,
    data  TEXT NOT NULL
);

CREATE TABLE estimates (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at        TEXT NOT NULL,
    based_on_pk       INTEGER NOT NULL,
    n_history         INTEGER NOT NULL,
    status            TEXT NOT NULL CHECK (status IN ('pending', 'resolved', 'void')),
    payload           TEXT NOT NULL,
    resolved_round_pk INTEGER,
    actual            REAL,
    evaluation        TEXT,
    resolved_at       TEXT,
    void_reason       TEXT
);

CREATE TABLE image_imports (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at     TEXT NOT NULL,
    image_hashes   TEXT NOT NULL,          -- JSON list of SHA-256 digests; the images themselves are never stored
    rounds_saved   INTEGER NOT NULL,
    rows_edited    INTEGER NOT NULL DEFAULT 0,
    rows_manual    INTEGER NOT NULL DEFAULT 0,
    rows_flagged   INTEGER NOT NULL DEFAULT 0,
    first_pk       INTEGER,
    last_pk        INTEGER
);

CREATE TABLE rounds (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    multiplier  REAL    NOT NULL CHECK (multiplier >= 1.0),
    source      TEXT    NOT NULL DEFAULT 'manual',
    created_at  TEXT    NOT NULL
, round_id TEXT, played_at TEXT, verified INTEGER NOT NULL DEFAULT 0);

CREATE TABLE settings (
    id    INTEGER PRIMARY KEY CHECK (id = 1),
    data  TEXT NOT NULL
);

CREATE TABLE simulation_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,
    label       TEXT NOT NULL,
    config      TEXT NOT NULL,
    summary     TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE sync_runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    trigger       TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    status        TEXT NOT NULL,
    fetched       INTEGER NOT NULL DEFAULT 0,
    new_rounds    INTEGER NOT NULL DEFAULT 0,
    bulk_rounds   INTEGER NOT NULL DEFAULT 0,
    skipped       INTEGER NOT NULL DEFAULT 0,
    estimates_scored INTEGER NOT NULL DEFAULT 0,
    verified      INTEGER NOT NULL DEFAULT 0,
    signature     TEXT,
    error         TEXT
);

CREATE TABLE telegram_oidc_states (
    state_hash     TEXT PRIMARY KEY,
    browser_hash   TEXT NOT NULL,
    code_verifier  TEXT NOT NULL,
    created_at     INTEGER NOT NULL
);

CREATE TABLE telegram_sessions (
    token_hash    TEXT PRIMARY KEY,
    telegram_id   INTEGER NOT NULL,
    csrf_token    TEXT NOT NULL,
    created_at    INTEGER NOT NULL,
    expires_at    INTEGER NOT NULL,
    last_seen     INTEGER NOT NULL
, auth_method TEXT NOT NULL DEFAULT 'legacy_widget');

CREATE TABLE telegram_used_logins (
    hash_digest   TEXT PRIMARY KEY,
    used_at       INTEGER NOT NULL
);

CREATE TABLE telegram_users (
    telegram_id   INTEGER PRIMARY KEY,
    first_name    TEXT NOT NULL,
    last_name     TEXT,
    username      TEXT,
    photo_url     TEXT,
    auth_date     INTEGER NOT NULL,
    connected_at  INTEGER NOT NULL
, oidc_sub TEXT);

CREATE INDEX idx_estimates_status ON estimates(status);

CREATE UNIQUE INDEX idx_rounds_round_id ON rounds(round_id) WHERE round_id IS NOT NULL;

CREATE INDEX idx_rounds_source ON rounds(source);

CREATE INDEX idx_tg_sessions_user ON telegram_sessions(telegram_id);
