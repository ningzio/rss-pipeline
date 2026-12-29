"""AI artifact lookup, identity and transactional preprocessing writes."""

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass
from typing import Literal

from ..items import Artifact

# Bump the corresponding version when the generation prompt/contract changes.
PROMPT_VERSIONS = {"summary": "summary-v1", "translation": "translation-v1"}
REALTIME_PROMPT_VERSIONS = {**PROMPT_VERSIONS, "translation": "translation-v2"}


@dataclass(frozen=True)
class CachedArtifact:
    artifact_id: str
    kind: str
    language: str
    origin: Literal["preprocess", "realtime"]
    body: str


def find_preferred(
    db: sqlite3.Connection, *, feed_id: str, guid: str, kind: str, language: str,
) -> CachedArtifact | None:
    """Read only after article authorization; caches are shared across users/models."""
    row = db.execute(
        "SELECT artifact_id,kind,language,origin,body FROM entry_ai_artifacts "
        "WHERE feed_id=? AND guid=? AND kind=? AND language=? "
        "ORDER BY CASE origin WHEN 'preprocess' THEN 0 ELSE 1 END, "
        "CASE WHEN origin='preprocess' AND action_index IS NULL THEN 1 ELSE 0 END, "
        "CASE WHEN origin='preprocess' THEN action_index END, "
        "CASE WHEN origin='preprocess' THEN created_at END, "
        "created_at DESC,artifact_id LIMIT 1",
        (feed_id, guid, kind, language),
    ).fetchone()
    return CachedArtifact(**dict(row)) if row else None


def normalize_language(value: object) -> str:
    if not isinstance(value, str):
        return ""
    language = value.strip().replace("_", "-").casefold()
    # Share these explicit aliases with the legacy migration; never infer from
    # generated prose or assume a default for an unaudited custom producer.
    return {
        "简体中文": "zh", "zh-cn": "zh", "zh-hans": "zh",
        "繁体中文": "zh-hant", "繁體中文": "zh-hant", "zh-tw": "zh-hant",
        "english": "en", "英语": "en",
    }.get(language, language)


def save_realtime_artifact(
    db: sqlite3.Connection, *, feed_id: str, guid: str, kind: str, language: str,
    body: str, provider_id: str, model_id: str,
) -> CachedArtifact:
    """One shared result per language/prompt version, in the caller's transaction."""
    version = REALTIME_PROMPT_VERSIONS[kind]
    variant = "realtime:" + _digest([kind, language, version])
    identity = [feed_id, guid, kind, variant]
    db.execute(
        "INSERT INTO entry_ai_artifacts (artifact_id,feed_id,guid,kind,language,variant_key,"
        "origin,format,body,provider_id,model_id,prompt_version,created_at) "
        "VALUES(?,?,?,?,?,?,'realtime',?,?,?,?,?,?) "
        "ON CONFLICT(feed_id,guid,kind,variant_key) DO NOTHING",
        ("realtime-" + _digest(identity), feed_id, guid, kind, language, variant,
         "html" if kind == "translation" else "text", body, provider_id, model_id,
         version, int(time.time())),
    )
    row = db.execute(
        "SELECT artifact_id,kind,language,origin,body FROM entry_ai_artifacts "
        "WHERE feed_id=? AND guid=? AND kind=? AND variant_key=?",
        (feed_id, guid, kind, variant),
    ).fetchone()
    result = CachedArtifact(**dict(row))
    if result.body != body:
        # This would require another writer outside our single-process registry.
        # Do not acknowledge an artifact different from the streamed result.
        raise ValueError("conflicting realtime artifact")
    return result


def _digest(value: object) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def save_preprocess_artifacts(
    db: sqlite3.Connection, *, feed_id: str, guid: str, action_index: int, action: str,
    params: dict, metadata: dict, artifacts: list[Artifact], created_at: float,
) -> None:
    """Use the caller's connection; never commit independently of its audit."""
    # Audited defaults are part of the effective parameters even when omitted
    # from the saved plan. Model/provider describe provenance, not cache shards.
    parameters = {**{key: value for key, value in params.items() if key != "model"}, **{
        key: metadata[key] for key in ("lang", "max_input_chars", "target_language", "mode")
        if key in metadata
    }}
    for output_index, artifact in enumerate(artifacts):
        if artifact.kind not in PROMPT_VERSIONS:
            continue
        key = "lang" if artifact.kind == "summary" else "target_language"
        language = normalize_language(parameters.get(key))
        variant_params = {**parameters, key: language}
        version = PROMPT_VERSIONS[artifact.kind]
        variant = "preprocess:" + _digest([
            action, action_index, language, variant_params, version, output_index,
        ])
        identity = [feed_id, guid, artifact.kind, variant]
        db.execute(
            "INSERT INTO entry_ai_artifacts (artifact_id,feed_id,guid,kind,language,variant_key,"
            "origin,format,body,provider_id,model_id,action_index,prompt_version,created_at) "
            "VALUES(?,?,?,?,?,?,'preprocess',?,?,?,?,?,?,?) "
            "ON CONFLICT(feed_id,guid,kind,variant_key) DO UPDATE SET "
            "format=excluded.format,body=excluded.body,provider_id=excluded.provider_id,"
            "model_id=excluded.model_id,created_at=excluded.created_at",
            ("preprocess-" + _digest(identity), feed_id, guid, artifact.kind, language, variant,
             artifact.format, artifact.body, metadata.get("provider"), metadata.get("model"),
             action_index, version, int(created_at)),
        )
