"""Reader AI schema and one-time, evidence-based legacy artifact migration.

An empty language is deliberately outside the reader request contract. Historical
summaries often have no audited language; they must not satisfy a language cache
lookup merely because today's action happens to default to Chinese.
"""

import hashlib
import json
import secrets
import sqlite3
import time

from .artifacts import normalize_language

MIGRATION = "reader-ai-v1"
BACKUP_SUFFIX = ".pre-ai-schema.bak"
LIMITS_MIGRATION = "reader-ai-generation-limits-v1"
LIMITS_BACKUP_SUFFIX = ".pre-reader-ai-limits.bak"

# Keep each DDL statement in the caller's explicit transaction. executescript()
# implicitly commits pending work and would leave a half-migrated database.
SCHEMA = """
CREATE TABLE IF NOT EXISTS entry_ai_artifacts (
    artifact_id TEXT PRIMARY KEY,
    feed_id TEXT NOT NULL,
    guid TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('summary', 'translation')),
    language TEXT NOT NULL,
    variant_key TEXT NOT NULL,
    origin TEXT NOT NULL CHECK (origin IN ('preprocess', 'realtime')),
    format TEXT NOT NULL CHECK (format IN ('text', 'html')),
    body TEXT NOT NULL,
    provider_id TEXT,
    model_id TEXT,
    action_index INTEGER,
    prompt_version TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    UNIQUE (feed_id, guid, kind, variant_key),
    FOREIGN KEY (feed_id, guid)
        REFERENCES entries(workflow_id, guid) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS entry_ai_artifacts_lookup
    ON entry_ai_artifacts(feed_id, guid, kind, language, created_at);
CREATE INDEX IF NOT EXISTS action_runs_entry ON action_runs(entry_id, action_index, id);
CREATE TABLE IF NOT EXISTS ai_usage (
    usage_id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    call_index INTEGER NOT NULL DEFAULT 0,
    actor_kind TEXT NOT NULL CHECK (actor_kind IN ('user', 'workflow', 'system')),
    user_id TEXT,
    workflow_id TEXT,
    feed_id TEXT,
    guid TEXT,
    kind TEXT NOT NULL,
    session_id TEXT,
    provider_id TEXT NOT NULL,
    model_id TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
    output_tokens INTEGER NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
    cache_read_tokens INTEGER NOT NULL DEFAULT 0 CHECK (cache_read_tokens >= 0),
    cache_write_tokens INTEGER NOT NULL DEFAULT 0 CHECK (cache_write_tokens >= 0),
    cache_detail_known INTEGER NOT NULL DEFAULT 0 CHECK (cache_detail_known IN (0, 1)),
    usage_quality TEXT NOT NULL CHECK
        (usage_quality IN ('provider', 'estimated', 'partial_estimated')),
    price_version_id TEXT,
    price_source TEXT,
    price_currency TEXT,
    input_usd_per_million TEXT,
    output_usd_per_million TEXT,
    cache_read_usd_per_million TEXT,
    cache_write_usd_per_million TEXT,
    cost_usd TEXT,
    status TEXT NOT NULL CHECK (status IN ('completed', 'aborted', 'failed')),
    started_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    error_code TEXT,
    UNIQUE (request_id, call_index)
);
CREATE INDEX IF NOT EXISTS ai_usage_user_created ON ai_usage(user_id, created_at);
CREATE INDEX IF NOT EXISTS ai_usage_document ON ai_usage(feed_id, guid, created_at);
CREATE INDEX IF NOT EXISTS ai_usage_request ON ai_usage(request_id, call_index);
CREATE TABLE IF NOT EXISTS ai_price_versions (
    price_version_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_revision TEXT,
    fetched_at INTEGER NOT NULL,
    effective_at INTEGER,
    payload_sha256 TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('staged', 'active', 'superseded', 'failed')),
    error_code TEXT
);
CREATE TABLE IF NOT EXISTS ai_model_prices (
    price_version_id TEXT NOT NULL,
    provider_id TEXT NOT NULL,
    model_id TEXT NOT NULL,
    source_model_id TEXT NOT NULL,
    currency TEXT NOT NULL,
    input_usd_per_million TEXT,
    output_usd_per_million TEXT,
    cache_read_usd_per_million TEXT,
    cache_write_usd_per_million TEXT,
    context_tokens INTEGER,
    output_tokens INTEGER,
    PRIMARY KEY (price_version_id, provider_id, model_id),
    FOREIGN KEY (price_version_id) REFERENCES ai_price_versions(price_version_id)
);
CREATE TABLE IF NOT EXISTS ai_price_state (
    name TEXT PRIMARY KEY,
    price_version_id TEXT NOT NULL REFERENCES ai_price_versions(price_version_id)
);
CREATE TABLE IF NOT EXISTS schema_migrations (
    name TEXT PRIMARY KEY,
    applied_at INTEGER NOT NULL,
    details TEXT NOT NULL
);
"""


def migration_pending(db: sqlite3.Connection) -> bool:
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone():
        return True
    return db.execute("SELECT 1 FROM schema_migrations WHERE name=?", (MIGRATION,)).fetchone() is None


def limits_migration_pending(db: sqlite3.Connection) -> bool:
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone():
        return True
    return db.execute(
        "SELECT 1 FROM schema_migrations WHERE name=?", (LIMITS_MIGRATION,),
    ).fetchone() is None


def _digest(value: object) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _step(plan: list, index: int, action: str) -> dict:
    if 0 <= index < len(plan) and plan[index].get("type") == action:
        return plan[index]
    return {}


def _artifact_audit(artifact: dict, actions: list[dict]) -> dict | None:
    candidates = [
        row for row in actions if row["action_index"] == artifact["action_index"]
        and row["action"] == artifact["action"]
    ]
    # Retry history may contain several completed attempts. Prefer the audit
    # that actually produced this checkpoint output, ignoring failed attempts.
    for row in reversed(candidates):
        if artifact in row["artifacts"]:
            return row
    # Pre-artifact audits have no output to compare. A nonempty, conflicting
    # output is evidence for a different attempt, even if it is the only retained
    # audit. Never use its language/model to relabel this artifact.
    if len(candidates) == 1 and not candidates[0]["artifacts"]:
        return candidates[0]
    return None


def _backfill(db: sqlite3.Connection, applied_at: int) -> dict[str, int]:
    inserted = exceptions = 0
    for entry in db.execute("SELECT id,workflow_id,guid,item,plan FROM entries ORDER BY id"):
        payload = json.loads(entry["item"])
        plan = json.loads(entry["plan"])
        actions = [
            {**dict(row), "metadata": json.loads(row["metadata"]),
             "artifacts": json.loads(row["artifacts"])}
            for row in db.execute(
                "SELECT action_index,action,metadata,artifacts,created_at FROM action_runs "
                "WHERE entry_id=? AND outcome='completed' ORDER BY id", (entry["id"],),
            )
        ]
        for action in actions:
            if action["action"] != "ai_translate":
                continue
            step = _step(plan, action["action_index"], action["action"])
            mode = action["metadata"].get("mode", step.get("params", {}).get("mode"))
            if mode == "replace" and action["metadata"].get("body_rewritten") is not False:
                # No pre-replace snapshot exists in the old schema. Preserve
                # the body/title as stored, and retain this fact after audits
                # are pruned. A configured but unsuccessful step is no evidence.
                exceptions += db.execute(
                    "UPDATE entries SET ai_legacy_replace=1 WHERE id=? AND ai_legacy_replace=0",
                    (entry["id"],),
                ).rowcount
                break
        for artifact in payload.get("artifacts", []):
            kind = artifact["kind"]
            if kind not in {"summary", "translation"}:
                continue
            index, action = artifact["action_index"], artifact["action"]
            step = _step(plan, index, action)
            params = step.get("params", {})
            audit = _artifact_audit(artifact, actions)
            metadata = audit["metadata"] if audit else {}
            key = "lang" if kind == "summary" else "target_language"
            language = normalize_language(metadata.get(key, params.get(key)))
            reference = step.get("ai_config")
            reference = reference if isinstance(reference, dict) else {}
            variant = "legacy:" + _digest([
                action, index, language, params, artifact["format"], artifact["body"],
            ])
            identity = [entry["workflow_id"], entry["guid"], kind, variant]
            inserted += db.execute(
                "INSERT INTO entry_ai_artifacts (artifact_id,feed_id,guid,kind,language,variant_key,"
                "origin,format,body,provider_id,model_id,action_index,prompt_version,created_at) "
                "VALUES(?,?,?,?,?,?,'preprocess',?,?,?,?,?,'legacy-v1',?) "
                "ON CONFLICT(feed_id,guid,kind,variant_key) DO NOTHING",
                ("legacy-" + _digest(identity), entry["workflow_id"], entry["guid"], kind,
                 language, variant, artifact["format"], artifact["body"],
                 metadata.get("provider", reference.get("provider")),
                 metadata.get("model", reference.get("model", params.get("model"))), index,
                 int(audit["created_at"]) if audit else applied_at),
            ).rowcount
    return {"artifacts_backfilled": inserted, "legacy_replace_entries": exceptions}


def migrate(db: sqlite3.Connection) -> None:
    """Run after older artifact recovery migrations, backed up by Database first."""
    if not migration_pending(db):
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        # Recheck after acquiring the write lock if two startups raced.
        if not migration_pending(db):
            return
        for statement in SCHEMA.split(";"):
            if statement.strip():
                db.execute(statement)
        columns = {row["name"] for row in db.execute("PRAGMA table_info(entries)")}
        if "ai_legacy_replace" not in columns:
            db.execute("ALTER TABLE entries ADD COLUMN ai_legacy_replace INTEGER NOT NULL "
                       "DEFAULT 0 CHECK (ai_legacy_replace IN (0, 1))")
        applied_at = int(time.time())
        details = _backfill(db, applied_at)
        db.execute("INSERT INTO schema_migrations(name,applied_at,details) VALUES(?,?,?)",
                   (MIGRATION, applied_at, json.dumps(details, sort_keys=True)))


def migrate_limits(db: sqlite3.Connection) -> None:
    """Create durable anonymous-generation quotas, backed up by Database first."""
    if not limits_migration_pending(db):
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not limits_migration_pending(db):
            return
        db.execute(
            "CREATE TABLE IF NOT EXISTS reader_ai_limit_state ("
            "name TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS reader_ai_generations ("
            "generation_id TEXT PRIMARY KEY, ip_hash TEXT NOT NULL, day TEXT NOT NULL, "
            "status TEXT NOT NULL CHECK(status IN ('active','finished')), "
            "started_at INTEGER NOT NULL, finished_at INTEGER)"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS reader_ai_generations_daily "
            "ON reader_ai_generations(day,ip_hash)"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS reader_ai_generations_active "
            "ON reader_ai_generations(status,started_at,ip_hash)"
        )
        db.execute(
            "INSERT INTO reader_ai_limit_state(name,value) VALUES('ip_hash_key',?) "
            "ON CONFLICT(name) DO NOTHING", (secrets.token_hex(32),),
        )
        db.execute(
            "INSERT INTO schema_migrations(name,applied_at,details) VALUES(?,?,?)",
            (LIMITS_MIGRATION, int(time.time()), "{}"),
        )
