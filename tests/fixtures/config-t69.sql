-- Frozen T-69 configuration schema for upgrade tests. No data or credentials.

BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS config_state (
    id INTEGER PRIMARY KEY CHECK (id=1),
    revision INTEGER NOT NULL CHECK (revision > 0)
);
CREATE TABLE IF NOT EXISTS config_workflows (
    id TEXT PRIMARY KEY,
    position INTEGER NOT NULL,
    title TEXT,
    interval TEXT NOT NULL,
    keep_latest INTEGER NOT NULL CHECK (keep_latest BETWEEN 1 AND 1000),
    actions_json TEXT NOT NULL,
    source_title_prefix INTEGER NOT NULL CHECK (source_title_prefix IN (0, 1)),
    token_env TEXT,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    version INTEGER NOT NULL,
    fields_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS config_sources (
    workflow_id TEXT NOT NULL REFERENCES config_workflows(id) ON DELETE CASCADE,
    source_key TEXT NOT NULL,
    position INTEGER NOT NULL,
    id TEXT,
    url TEXT NOT NULL,
    label TEXT,
    view TEXT NOT NULL CHECK (view IN ('article','social','picture','video','notification')),
    full_text TEXT NOT NULL CHECK (full_text IN ('off','on','auto')),
    pubdate_offset_hours REAL NOT NULL CHECK (pubdate_offset_hours BETWEEN -24 AND 24),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    version INTEGER NOT NULL,
    fields_json TEXT NOT NULL,
    PRIMARY KEY (workflow_id, source_key)
);
CREATE TABLE IF NOT EXISTS config_ai_providers (
    id TEXT PRIMARY KEY,
    position INTEGER NOT NULL,
    name TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('builtin','custom')),
    builtin_id TEXT,
    api_base TEXT,
    protocol TEXT,
    models_json TEXT NOT NULL,
    secret_name TEXT NOT NULL,
    legacy_api_key_env TEXT,
    legacy_id TEXT,
    version INTEGER NOT NULL,
    fields_json TEXT NOT NULL
);
COMMIT;
