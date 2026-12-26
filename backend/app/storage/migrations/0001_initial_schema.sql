-- Initial Wombat Watcher schema (v1 baseline).
-- Columns added in later versions (realized_pnl, category, news_enabled)
-- live in subsequent numbered migrations so fresh DBs run the full chain.

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tickers (
    symbol TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'watching',
    sector TEXT NOT NULL DEFAULT '',
    default_strategy_id TEXT NOT NULL DEFAULT 'fundamental-core',
    cost_basis REAL,
    shares REAL,
    target_weight_pct REAL,
    thesis TEXT NOT NULL DEFAULT '',
    kill_switch TEXT NOT NULL DEFAULT '',
    metrics_json TEXT NOT NULL DEFAULT '{}',
    last_price REAL,
    prev_close REAL,
    intraday_change_pct REAL,
    price_updated_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entity_links (
    id TEXT PRIMARY KEY,
    source_symbol TEXT NOT NULL,
    target_entity TEXT NOT NULL,
    relation_type TEXT NOT NULL,
    direction_note TEXT NOT NULL DEFAULT '',
    weight REAL NOT NULL DEFAULT 0.8,
    FOREIGN KEY (source_symbol) REFERENCES tickers(symbol) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_entity_links_source ON entity_links(source_symbol);
CREATE INDEX IF NOT EXISTS idx_entity_links_target ON entity_links(target_entity);

CREATE TABLE IF NOT EXISTS macro_subscriptions (
    macro_id TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    name TEXT NOT NULL,
    frequency TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0,
    importance TEXT NOT NULL DEFAULT 'high',
    next_release_at TEXT,
    previous_value TEXT NOT NULL DEFAULT '',
    consensus_value TEXT NOT NULL DEFAULT '',
    actual_value TEXT NOT NULL DEFAULT '',
    unit TEXT NOT NULL DEFAULT '',
    sensitivity_symbols_json TEXT NOT NULL DEFAULT '[]',
    fred_series TEXT,
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS price_triggers (
    trigger_id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    rule_type TEXT NOT NULL,
    threshold REAL NOT NULL,
    strategy_id TEXT,
    cooldown_minutes INTEGER NOT NULL DEFAULT 120,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_triggered_at TEXT,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (symbol) REFERENCES tickers(symbol) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_triggers_symbol ON price_triggers(symbol);

CREATE TABLE IF NOT EXISTS raw_events (
    event_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    symbols_json TEXT NOT NULL DEFAULT '[]',
    industries_json TEXT NOT NULL DEFAULT '[]',
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    published_at TEXT NOT NULL,
    raw_meta_json TEXT NOT NULL DEFAULT '{}',
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_raw_events_pub ON raw_events(published_at DESC);

CREATE TABLE IF NOT EXISTS signals (
    signal_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    impact_score INTEGER NOT NULL,
    direction TEXT NOT NULL DEFAULT 'neutral',
    horizon TEXT NOT NULL DEFAULT 'quarter',
    transmission_path TEXT NOT NULL DEFAULT '',
    thesis_collision INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL,
    analysis_md TEXT NOT NULL,
    valuation_json TEXT,
    pushed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (event_id) REFERENCES raw_events(event_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_signals_symbol_time ON signals(symbol, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_signals_impact ON signals(impact_score DESC, created_at DESC);

CREATE TABLE IF NOT EXISTS analysis_facts (
    fact_id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    signal_id TEXT,
    event_id TEXT,
    fact_type TEXT NOT NULL,
    label TEXT NOT NULL,
    value_text TEXT NOT NULL,
    numeric_value REAL,
    direction TEXT NOT NULL DEFAULT 'neutral',
    observed_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_facts_symbol_time ON analysis_facts(symbol, observed_at DESC);

CREATE TABLE IF NOT EXISTS thought_notes (
    note_id TEXT PRIMARY KEY,
    symbol TEXT,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    tags_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_notes_symbol_time ON thought_notes(symbol, created_at DESC);

CREATE TABLE IF NOT EXISTS action_journal (
    action_id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    action_type TEXT NOT NULL,
    price REAL NOT NULL,
    shares REAL NOT NULL,
    rationale TEXT NOT NULL DEFAULT '',
    checklist_json TEXT NOT NULL DEFAULT '[]',
    valuation_snapshot_json TEXT NOT NULL DEFAULT '{}',
    executed_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_actions_symbol_time ON action_journal(symbol, executed_at DESC);

CREATE TABLE IF NOT EXISTS behavior_insights (
    insight_id TEXT PRIMARY KEY,
    scope TEXT NOT NULL DEFAULT 'portfolio',
    title TEXT NOT NULL,
    pattern_type TEXT NOT NULL DEFAULT 'discipline',
    evidence_summary TEXT NOT NULL,
    guidance TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS event_queue (
    queue_id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    job_type TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending',
    priority INTEGER NOT NULL DEFAULT 50,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    last_error TEXT,
    available_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_queue_status_prio ON event_queue(status, priority DESC, available_at ASC);

CREATE TABLE IF NOT EXISTS trajectory_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    symbol TEXT,
    summary TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trajectory_time ON trajectory_log(seq DESC);

CREATE TABLE IF NOT EXISTS chat_messages (
    msg_id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    strategy_id TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_symbol_time ON chat_messages(symbol, created_at ASC);

CREATE TABLE IF NOT EXISTS embeddings (
    doc_id TEXT PRIMARY KEY,
    model TEXT NOT NULL,
    vector_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(
    doc_id UNINDEXED,
    doc_type UNINDEXED,
    symbol UNINDEXED,
    title,
    content,
    tokenize='unicode61'
);
