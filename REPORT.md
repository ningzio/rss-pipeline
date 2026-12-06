# ai_translate completion report

Date: 2026-12-06. Branch: `feature-ai-translate`.

Implemented the task brief on the existing UI redesign branch. Verification used only ephemeral local fixture instances, temporary databases/configuration, example feed URLs, and stubbed AI transport with fixture credentials. Production configuration/data were not accessed. Nothing was merged into main or deployed.

## Implementation and parameters

- Added registry-discovered `rss_pipeline/actions/ai_translate.py`. Its Pydantic schema declares its display title, description, `target_language`, and `mode`; `requires="chat"` provides the same registry-backed `{provider, model}` selection as `ai_summary`.
- `target_language` defaults to `简体中文`; it is a nonblank text parameter, at most 80 characters. No source-language detection or same-language bypass is performed.
- `mode: replace` is the default: translated title and translated body replace their originals. `mode: bilingual` also replaces the title, but emits the complete original body followed by `<hr>` and the complete translation. RSS descriptions follow the resulting body so an untranslated source summary does not leak into replace-mode output. Empty content falls back to the item's summary.
- Translation consumes the item at its current position in the chain. README documents `full_text → ai_translate` and `ai_translate → ai_summary`, the parameters, both modes, and an example configuration.
- Added `AIClients.translate` and shared text-generation plumbing with summaries. Requests use in-process LiteLLM `acompletion` or `aresponses`, depending on the configured provider protocol. The prompt requires faithful, complete translation, consistent proper names/technical terminology, unchanged HTML/links/images/code, and translation-only output.
- The UI uses schema titles/descriptions as its generic fallback for action labels, including canvas labels. No `ai_translate` branch or dedicated translation controls were added to JavaScript. Existing action layouts and provider/model dropdowns are reused.

## Long bodies, failure handling, caching, and audit

`rss_pipeline/actions/_translation.py` parses the HTML fragment while retaining original tags and attributes. Complete sibling elements are grouped into model inputs of at most **4000 characters**. Oversized containers keep their opening/closing tags locally while their children are translated in order. Oversized text is split at sentence/whitespace boundaries, with a hard split only when necessary; HTML entities remain intact. Large protected code blocks are retained locally without model calls. There is no article prefix slice or discarded tail.

Each translated fragment is checked against its source for element structure, attributes, text-node presence, and unchanged protected code. Original tag spelling and whitespace are restored during assembly. Changed links, code, malformed markup, missing text, empty output, and provider-reported truncated/incomplete output fail the action. Tests also cover entity boundaries and Unicode/newline offsets.

All translated title/body pieces remain local until every piece succeeds. If any piece fails, the existing poller records `failed`, preserves the complete item as it entered this action, and continues processing/publishing. Exception messages are not persisted. Generic `Action.audit_params` retains `target_language`/`mode`, including defaults, alongside the provider/model reference on completed, failed, and interrupted records.

The existing SQLite item/action checkpoints provide result caching and billing idempotency. Repolling or reopening the database does not call the model again or append a second bilingual body. An uncertain in-flight attempt follows the existing interrupted-action policy: skip the uncertain call on restart, keep the original item, and record `interrupted`.

Generic `Action.timeout` retains the existing 30-second default for other actions. Translation opts out of the whole-action deadline so many successful chunks can finish; each real LiteLLM request retains the existing 20-second timeout and zero retries. A virtual-clock test verifies a multi-request translation can succeed after more than 30 seconds in total. First successful source fetches still publish existing items without running the action chain.

## Tests

| Command | Result |
| --- | --- |
| `.venv/bin/pytest -q tests/test_ai_translate.py` | **32 passed** |
| `.venv/bin/pytest -q` | **182 passed, 1 failed** |
| `.venv/bin/ruff check rss_pipeline tests` | **All checks passed** |
| `git diff --check` | Passed |
| `/home/ubuntu/agent/browser-venv/bin/python tests/browser_ai_translate.py` | Passed at both viewport sizes |

The sole full-suite failure is the documented, pre-existing `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl`. It was left unchanged. The suite also reports existing dependency warnings and a warning that the pre-existing pytest cache directory is not writable; these do not affect the test results. Full pytest output is saved locally at `.venv/ai-translate-check/pytest.txt`.

New unit coverage includes both modes; HTML, links, images, and code; both LiteLLM protocols; defaults/reference validation; long blocks and long unbroken text; complete reconstruction and bounded requests; atomic failure/pass-through and failed run metadata; invalid/truncated output; same-language calls; empty-content fallback; first-fetch bypass; cached results after restart; interrupted billing behavior; and chain ordering.

## End-to-end evidence

The committed, repeatable harness is [tests/browser_ai_translate.py](tests/browser_ai_translate.py). It launches the real FastAPI application on a temporary loopback port with temporary state, uses the actual `AIClients` request/response path with a stub at the LiteLLM SDK boundary, drives real Chromium, and removes the temporary application state/process afterward.

Chromium **159.0.8154.6**, desktop **1440×1100** (`replace`) and mobile **390×844** (`bilingual`), both passed:

1. Discovered `AI 翻译` from the registry schema and added it to an initially empty action chain.
2. Edited target language and mode, switched providers, and verified the model dropdown changed with the provider.
3. Verified the canvas node label, language/mode summary, and navigation to the action editor.
4. Saved through the real admin API and confirmed hot application plus persisted `{provider, model}` and translation parameters.
5. Read the generated RSS: title `夹具译文标题`, all **350** translated paragraphs, intact image/link/code, and translated description. Bilingual output additionally retained all **350** original paragraphs before `<hr>`.
6. Opened the successful run and canvas overlay; verified `completed` plus the four required metadata fields.
7. Saved another workflow edit to trigger a second real poll of the same GUID: the feed body remained identical and the AI call count did not increase.
8. Recorded **zero JavaScript/console errors**, **zero external browser requests**, and no horizontal page overflow.

The two translations used **six** stubbed SDK calls total: one title call and two body calls per workflow. Request sizes were **13, 3982, 3891** characters for each workflow, demonstrating actual body chunking below the 4000-character budget.

Generated evidence is in the ignored local directory `.venv/ai-translate-check/` and can be recreated with the harness command above:

- [Browser results and request sizes](.venv/ai-translate-check/results.json)
- [Desktop action editor](.venv/ai-translate-check/editor-1440.png), [mobile action editor](.venv/ai-translate-check/editor-390.png)
- [Desktop canvas/run](.venv/ai-translate-check/canvas-run-1440.png), [mobile canvas/run](.venv/ai-translate-check/canvas-run-390.png)
- [Replace-mode RSS](.venv/ai-translate-check/feed-1440.xml), [bilingual RSS](.venv/ai-translate-check/feed-390.xml)
- [Replace-mode run metadata](.venv/ai-translate-check/run-1440.json), [bilingual run metadata](.venv/ai-translate-check/run-390.json)
- Saved fixture workflow drafts: `config-1440.json`, `config-390.json`; fixture server log: `server.log`.

These are fixture verification results; no live provider translation quality or staging/production deployment was exercised.

## Resource version

Admin asset references and module imports were bumped consistently from **`20261205.11` to `20261206.1`** in `admin_page.html`, `admin.js`, and `visual.js`. Existing `Cache-Control: no-store` behavior remains covered by the full test suite.
