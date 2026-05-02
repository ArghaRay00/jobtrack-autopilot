-- Normalized view: what shows on the dashboard
CREATE TABLE IF NOT EXISTS threads (
    id              TEXT PRIMARY KEY,          -- slug or gmail_thread_id
    company         TEXT NOT NULL,
    unit            TEXT,
    role            TEXT,
    priority        TEXT NOT NULL CHECK (priority IN ('P0','P1','P2','P3')),
    stage           TEXT NOT NULL CHECK (stage IN (
                        'OUTREACH','SHORTLIST','ASSESSMENT',
                        'INTERVIEW_SCHEDULED','INTERVIEW_DONE',
                        'OFFER','REJECTED','GHOSTED','PASSIVE')),
    source_name     TEXT,
    source_email    TEXT,
    source_type     TEXT CHECK (source_type IN ('corporate','staffing','ats','internal') OR source_type IS NULL),
    first_contact   TEXT,
    last_activity   TEXT,
    next_action     TEXT,
    next_due        TEXT,
    prep_file       TEXT,
    notes           TEXT,
    origin          TEXT DEFAULT 'seed'        -- 'seed' | 'autopilot'
);

CREATE TABLE IF NOT EXISTS links (
    thread_id       TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
    label           TEXT NOT NULL,
    gmail_id        TEXT NOT NULL
);

-- Raw ingestion from Gmail (append/update on every sync)
CREATE TABLE IF NOT EXISTS raw_threads (
    gmail_thread_id     TEXT PRIMARY KEY,
    subject             TEXT,
    senders             TEXT,                  -- JSON array
    recipients          TEXT,                  -- JSON array
    first_seen          TEXT NOT NULL,         -- when WE first fetched it
    first_message_at    TEXT,
    last_message_at     TEXT,
    message_count       INTEGER DEFAULT 0,
    labels              TEXT,                  -- JSON array of Gmail labels
    snippet             TEXT,
    plaintext_body      TEXT,                  -- concatenated
    classified_at       TEXT,                  -- NULL = pending classification
    classification      TEXT                   -- JSON blob with company/role/stage/priority/rationale
);

-- Stage transition history
CREATE TABLE IF NOT EXISTS stage_history (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id       TEXT NOT NULL,
    at              TEXT NOT NULL,
    from_stage      TEXT,
    to_stage        TEXT NOT NULL,
    reason          TEXT                       -- 'new_mail' | 'manual' | 'classifier_revised'
);

-- Audit log of every autopilot action
CREATE TABLE IF NOT EXISTS action_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    at              TEXT NOT NULL,
    kind            TEXT NOT NULL,             -- 'ingest' | 'classify' | 'build' | 'alert' | 'draft'
    gmail_thread_id TEXT,
    thread_id       TEXT,
    payload         TEXT,                      -- JSON input
    result          TEXT,                      -- JSON output or error
    duration_ms     INTEGER
);

-- Extended fields (added Phase 6+)
-- These are added via ALTER TABLE in src/migrate.py for existing DBs

CREATE INDEX IF NOT EXISTS idx_threads_priority       ON threads(priority);
CREATE INDEX IF NOT EXISTS idx_threads_stage          ON threads(stage);
CREATE INDEX IF NOT EXISTS idx_raw_pending            ON raw_threads(classified_at);
CREATE INDEX IF NOT EXISTS idx_raw_last_message       ON raw_threads(last_message_at);
CREATE INDEX IF NOT EXISTS idx_stage_history_thread   ON stage_history(thread_id);
CREATE INDEX IF NOT EXISTS idx_action_log_at          ON action_log(at);
