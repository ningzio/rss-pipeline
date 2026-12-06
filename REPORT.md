# Source labels completion report

Branch: `feature-source-labels`
Date: 2026-12-06

## What changed

- Added optional source `label` (trimmed; blank means unset) and workflow `source_title_prefix` (default `false`) to the existing configuration models.
- Output RSS always includes the standard, unnamespaced RSS 2.0 `<source url="…">…</source>` element when the stored source key resolves to a configured source. The URL is the configured feed URL. Display-name priority is `label` → cached upstream feed title → source ID (or the existing generated source key when no ID is configured).
- Enabling the workflow switch renders titles as `[display name] original title`. Both the prefix and current label are resolved when assembling the feed, so saved changes apply to cached items immediately. The stored item JSON, original title/body, action plan, and AI input are unchanged. XML text is escaped and invalid XML characters are removed through the existing rendering helper; output ETags change with the rendered content.
- Added the optional 「显示名」 input to each admin source row and 「标题标注来源」 checkbox under 「RSS 输出」 using the existing input/field/config-path and checkbox rendering patterns. Shared the checkbox helper with the existing full-text control, adjusted only source-row grid placement for the extra field, and kept the canvas unchanged.
- Bumped the CSS, admin module, and imported visual module cache version to `20261206.3`. Added README documentation and a reproducible fixture/browser check.

## Where source attribution comes from

`Poller._ingest` already receives the exact `SourceConfig` being fetched. Its `source.key` is the same stable key used by per-source validators and source-scoped GUID generation. `Store.ingest` now writes that key to `entries.source_key`, outside the item JSON, so action results cannot overwrite attribution. Output reads it with a workflow-scoped join to `source_state.feed_title` and resolves the current source configuration by key; it does not infer attribution from potentially ambiguous human-readable `Item.source` strings.

The feed parser now returns normalized feed-title metadata alongside its entries in one parse. Successful normal fetches cache that title in `source_state`, including empty feeds. A missing title preserves a previously cached title; 304 or invalid responses do not replace metadata. There are no extra feed requests for labels or rendering.

Existing SQLite databases receive nullable `entries.source_key` and `source_state.feed_title` columns automatically. Before any schema changes, SQLite's backup API snapshots the original database, including committed WAL pages, to `<database>.pre-source-labels.bak` with mode `0600`. Startup is idempotent and does not overwrite that backup. The previous run-history migration retains its backup behavior.

Legacy entries without a source key are left unchanged until a normal successful refetch encounters their existing source-scoped GUID; only the missing attribution is then filled, with no new-item count, content overwrite, or reprocessing. Until attribution is known (or if its source is no longer configured), the item remains publishable with its original title and no guessed source annotation. No one-off refetch or production-data backfill was performed.

## Verification and test results

- `.venv/bin/pytest -q`: **205 passed, 1 failed**. The sole failure is the documented existing `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl` (its request uses the redacted token and returns 404). It was left unchanged. The local fixture independently verifies the generated channel TTL is `1440` for a one-day workflow.
- `.venv/bin/pytest -q tests/test_source_labels.py tests/test_admin.py`: **55 passed**.
- New coverage: 22 source-label cases plus one admin hot-apply integration case. Includes single/multiple sources; prefix on/off; label/feed-title/ID priority; sources without IDs; identical upstream GUIDs across sources; XML escaping; cached-item toggling and ETag changes; unchanged stored titles/content and AI title input; empty/renamed feeds; missing-title/304/error behavior; restart persistence; per-workflow isolation; WAL-inclusive migration backups, mode `0600`, idempotence, queue/validator preservation, and safe legacy GUID attribution.
- `.venv/bin/ruff check rss_pipeline tests`: **passed**.
- `git diff --check`: **passed**.
- `/home/ubuntu/agent/browser-venv/bin/python tests/browser_source_labels.py`: **passed** using real Chromium **159.0.8154.6**, desktop **1440×1100** and mobile **390×844**.
- Browser checks cover editing source labels, the output checkbox, save/reload persistence, immediate hot application, prefix on/off, clearing a label to restore the cached-title fallback, standard XML source elements/URLs, conditional ETags, and unchanged fixture database entry rows with zero action executions. Both widths had **zero JavaScript/console errors**, **zero external browser requests**, and **no horizontal overflow**. Both screenshots were visually inspected.
- The browser harness starts an ephemeral local FastAPI instance on `127.0.0.1` with two multi-source workflows, stubbed feed transport, a fixture admin token, and a temporary SQLite/config directory. Subsequent source requests return 304, proving changes work without re-ingesting articles. No real provider key or external feed/model traffic is needed. The fixture process is stopped and its temporary state removed when the check ends.

## Evidence and screenshots

Artifacts are outside the repository in `/home/ubuntu/agent/ux/labels-shots/`:

- `labels-1440.png` — desktop admin, source label filled and output prefix enabled.
- `labels-390.png` — mobile admin, source label filled and output prefix enabled.
- `feed-1440.xml`, `feed-390.xml` — parsed/validated two-source RSS with standard source metadata and prefixes enabled.
- `feed-prefix-off-1440.xml`, `feed-prefix-off-390.xml` — the same stored items with prefixes disabled; source metadata remains present.
- `config-1440.json`, `config-390.json` — saved fixture workflow configuration.
- `results.json` — per-viewport checks, Chromium version, zero errors and overflow results.
- `fetches.json` — stub source-fetch requests and conditional headers.
- `server.log` — fixture server output (an existing optional SOCKS dependency warning; no application error).

The initial browser harness run exposed a synchronization issue in the check: matching a hidden old success notice could race a later save. The harness now waits for the actual PUT response, a visible success notice, and save completion. The rerun passed at both widths.

No production data/configuration was accessed, no deployment was performed, and `main` was not merged or modified.
