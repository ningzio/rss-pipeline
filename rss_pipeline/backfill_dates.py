"""Preview or apply configured publication offsets to stored entries, offline."""

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .config import Config
from .config_file import parse_config
from .publication import PUBLICATION_COLUMNS, as_utc, clamp_publication, shift_publication
from .store import Database


def _date(value: str | None) -> datetime | None:
    return as_utc(datetime.fromisoformat(value)) if value is not None else None


def backfill_dates(
    path: Path,
    config: Config,
    *,
    workflow_id: str | None = None,
    source_key: str | None = None,
    apply: bool = False,
    now: datetime | None = None,
) -> dict:
    """Recompute dates from originals, preserving entry content and action state.

    Stop the worker before applying: an in-flight action holds an Item snapshot.
    Legacy entries have no fetch timestamp; their first backfill uses ``now``
    as its upper bound and records that fallback in the result.
    """
    workflows = {workflow.id: workflow for workflow in config.workflows}
    if workflow_id is not None:
        if workflow_id not in workflows:
            raise ValueError("unknown workflow")
        workflows = {workflow_id: workflows[workflow_id]}
    if source_key is not None and (
        workflow_id is None or source_key not in {s.key for s in workflows[workflow_id].sources}
    ):
        raise ValueError("source selection requires a workflow and its exact configured source key")
    offsets = {
        (workflow.id, source.key): source.pubdate_offset_hours
        for workflow in workflows.values()
        for source in workflow.sources
    }
    now = as_utc(now or datetime.now(UTC))
    path = path.resolve(strict=True)
    report = {
        "mode": "apply" if apply else "dry-run",
        "scanned": 0,
        "updates": 0,
        "publication_changes": 0,
        "clamped": 0,
        "legacy_fetch_fallback": 0,
        "unconfigured_source": 0,
        "sources": [],
        "sample_dates": [],
        "backup": None,
    }
    mode = "rw" if apply else "ro"
    with closing(sqlite3.connect(path.as_uri() + f"?mode={mode}", uri=True)) as db, db:
        db.row_factory = sqlite3.Row
        # Hold the writer lock across planning, backup and all updates. A separate
        # read connection takes the backup before this transaction changes data.
        if apply:
            db.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in db.execute("PRAGMA table_info(entries)")}
        if not columns:
            raise ValueError("entries table is missing")
        if source_key is not None and "source_key" not in columns:
            raise ValueError("source attribution is missing; refetch with the current worker first")
        query = (
            "SELECT * FROM entries WHERE workflow_id IN (" + ",".join("?" for _ in workflows) + ")"
        )
        params = list(workflows)
        if source_key is not None:
            query += " AND source_key=?"
            params.append(source_key)
        query += " ORDER BY id"
        updates, sources = [], {}
        for record in db.execute(query, params):
            row = dict(record)
            key = (row["workflow_id"], row.get("source_key"))
            old_offset = row.get("pubdate_offset_hours", 0)
            # Removed/unknown sources retain the last applied correction.
            offset = offsets.get(key, old_offset)
            group = sources.setdefault(
                key,
                {
                    "workflow_id": key[0],
                    "source_key": key[1],
                    "offset_hours": offset,
                    "scanned": 0,
                    "updates": 0,
                    "publication_changes": 0,
                    "clamped": 0,
                    "legacy_fetch_fallback": 0,
                    "unconfigured_source": 0,
                },
            )
            payload = json.loads(row["item"])
            before = _date(payload.get("published"))
            legacy = row.get("fetched_at") is None
            fetched_at = now if legacy else datetime.fromtimestamp(row["fetched_at"], UTC)
            original = (
                shift_publication(before, -old_offset)
                if legacy
                else _date(row["original_published"])
            )
            shifted = shift_publication(original, offset)
            corrected = clamp_publication(shifted, fetched_at)
            original_text = original.isoformat() if original is not None else None
            sort_date = corrected.timestamp() if corrected is not None else row["sort_date"]
            changed = before != corrected
            if changed:
                payload["published"] = corrected.isoformat() if corrected is not None else None
            item_json = json.dumps(payload, ensure_ascii=False) if changed else row["item"]
            needs_update = (
                legacy
                or original_text != row.get("original_published")
                or old_offset != offset
                or changed
                or sort_date != row["sort_date"]
            )
            if needs_update:
                updates.append(
                    (
                        item_json,
                        sort_date,
                        fetched_at.timestamp(),
                        original_text,
                        offset,
                        row["id"],
                    )
                )
            for name, value in (
                ("scanned", 1),
                ("updates", int(needs_update)),
                ("publication_changes", int(changed)),
                ("clamped", int(shifted != corrected)),
                ("legacy_fetch_fallback", int(legacy)),
                ("unconfigured_source", int(key not in offsets)),
            ):
                report[name] += value
                group[name] += value
            if changed and len(report["sample_dates"]) < 3:
                report["sample_dates"].append(
                    {
                        "id": row["id"],
                        "workflow_id": key[0],
                        "source_key": key[1],
                        "before": before.isoformat() if before is not None else None,
                        "after": corrected.isoformat() if corrected is not None else None,
                        "fetched_at": fetched_at.isoformat(),
                        "legacy_fetch_fallback": legacy,
                    }
                )
        report["sources"] = list(sources.values())
        if apply and updates:
            suffix = f".pre-publication-backfill.{uuid4().hex}.bak"
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as original_db:
                Database._backup(original_db, path, suffix)
            report["backup"] = str(path.with_name(path.name + suffix))
            for column, definition in PUBLICATION_COLUMNS.items():
                if column not in columns:
                    db.execute(f"ALTER TABLE entries ADD COLUMN {column} {definition}")
            db.executemany(
                "UPDATE entries SET item=?, sort_date=?, fetched_at=?, original_published=?, "
                "pubdate_offset_hours=? WHERE id=?",
                updates,
            )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--workflow", help="limit to this configured workflow ID")
    parser.add_argument("--source", help="exact source key; requires --workflow")
    parser.add_argument("--apply", action="store_true", help="write changes; stop the worker first")
    args = parser.parse_args()
    try:
        report = backfill_dates(
            args.database,
            parse_config(args.config.read_text()),
            workflow_id=args.workflow,
            source_key=args.source,
            apply=args.apply,
        )
    except (OSError, ValueError, sqlite3.Error) as exc:
        # Configs and SQLite errors may quote private URLs or item contents.
        parser.exit(2, f"Backfill failed ({type(exc).__name__}); transaction rolled back.\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
