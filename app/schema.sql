-- Command Center schema. Idempotent (CREATE ... IF NOT EXISTS).

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS login_attempts (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    ok INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_login_attempts_ts ON login_attempts(ts);

CREATE TABLE IF NOT EXISTS enrollments (
    id               TEXT PRIMARY KEY,
    institution      TEXT,
    provider         TEXT NOT NULL DEFAULT 'teller' CHECK (provider IN ('plaid','teller')),
    access_token_enc BLOB NOT NULL,
    sync_cursor      TEXT,  -- Plaid /transactions/sync cursor (not a secret)
    status           TEXT NOT NULL DEFAULT 'ok' CHECK (status IN ('ok','reconnect')),
    last_sync_at     TEXT,
    last_error       TEXT  -- error class/code only, never response bodies
);

CREATE TABLE IF NOT EXISTS accounts (
    id                TEXT PRIMARY KEY,
    enrollment_id     TEXT REFERENCES enrollments(id) ON DELETE CASCADE,
    name              TEXT,
    type              TEXT,
    subtype           TEXT,
    last_four         TEXT,
    institution       TEXT,
    ledger            REAL,
    available         REAL,
    limit_override    REAL,
    credit_limit      REAL,     -- provider-reported card limit
    apr_auto          REAL,     -- provider-reported (Plaid Liabilities); owner fields override
    min_payment_auto  REAL,
    due_day_auto      INTEGER,
    role              TEXT CHECK (role IN ('checking','savings','emergency_fund','card','ignore')),
    include_in_budget INTEGER NOT NULL DEFAULT 1,
    payoff_order      INTEGER,
    apr               REAL,
    min_payment       REAL,
    due_day           INTEGER CHECK (due_day BETWEEN 1 AND 31),
    updated_at        TEXT
);

CREATE TABLE IF NOT EXISTS transactions (
    id              TEXT PRIMARY KEY,
    account_id      TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    date            TEXT NOT NULL,
    description     TEXT,
    counterparty    TEXT,
    amount          REAL NOT NULL,  -- negative = money leaving the owner
    provider_category TEXT,
    category        TEXT,
    category_source TEXT NOT NULL DEFAULT 'auto' CHECK (category_source IN ('auto','rule','manual')),
    status          TEXT NOT NULL CHECK (status IN ('pending','posted'))
);
CREATE INDEX IF NOT EXISTS idx_txn_date ON transactions(date);
CREATE INDEX IF NOT EXISTS idx_txn_account_date ON transactions(account_id, date);
CREATE INDEX IF NOT EXISTS idx_txn_category ON transactions(category);

CREATE TABLE IF NOT EXISTS merchant_rules (
    id       INTEGER PRIMARY KEY,
    pattern  TEXT NOT NULL UNIQUE,  -- lowercased substring
    category TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bills (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL,
    amount          REAL NOT NULL DEFAULT 0,
    due_day         INTEGER NOT NULL CHECK (due_day BETWEEN 1 AND 31),
    category        TEXT,
    remind_days     INTEGER NOT NULL DEFAULT 2,
    active          INTEGER NOT NULL DEFAULT 1,
    last_paid_month TEXT  -- YYYY-MM
);

CREATE TABLE IF NOT EXISTS upcoming_costs (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    due_date      TEXT NOT NULL,
    amount_needed REAL NOT NULL DEFAULT 0,
    saved         REAL NOT NULL DEFAULT 0,
    status        TEXT NOT NULL DEFAULT 'saving' CHECK (status IN ('saving','ready','paid'))
);

CREATE TABLE IF NOT EXISTS credit_scores (
    id     INTEGER PRIMARY KEY,
    date   TEXT NOT NULL,
    score  INTEGER NOT NULL CHECK (score BETWEEN 300 AND 900),
    source TEXT
);

CREATE TABLE IF NOT EXISTS areas (
    id   INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    tier INTEGER NOT NULL CHECK (tier BETWEEN 1 AND 4),
    sort INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS tasks (
    id           INTEGER PRIMARY KEY,
    title        TEXT NOT NULL,
    notes        TEXT,
    area_id      INTEGER REFERENCES areas(id) ON DELETE SET NULL,
    priority     INTEGER CHECK (priority BETWEEN 1 AND 4),
    status       TEXT NOT NULL DEFAULT 'inbox' CHECK (status IN ('inbox','next','doing','waiting','done')),
    due_date     TEXT,
    recur        TEXT CHECK (recur IN ('daily','weekdays','weekly','monthly')),
    recur_day    INTEGER CHECK (recur_day BETWEEN 1 AND 31),  -- anchor day for monthly (no drift)
    created_at   TEXT NOT NULL,
    completed_at TEXT,
    source       TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('manual','bill','notion')),
    bill_id      INTEGER REFERENCES bills(id) ON DELETE SET NULL,
    bill_month   TEXT,
    UNIQUE (bill_id, bill_month)
);
CREATE INDEX IF NOT EXISTS idx_tasks_status_due ON tasks(status, due_date);

CREATE TABLE IF NOT EXISTS gmail_messages (
    id           TEXT PRIMARY KEY,
    thread_id    TEXT,
    received_at  TEXT,
    sender_name  TEXT,
    sender_email TEXT,
    subject      TEXT,
    snippet      TEXT,
    labels       TEXT,
    bucket       TEXT
);
CREATE INDEX IF NOT EXISTS idx_gmail_received ON gmail_messages(received_at);

CREATE TABLE IF NOT EXISTS briefs (
    date         TEXT PRIMARY KEY,
    generated_at TEXT NOT NULL,
    content_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_log (
    id          INTEGER PRIMARY KEY,
    job         TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    ok          INTEGER,
    message     TEXT  -- counts and error codes only
);
