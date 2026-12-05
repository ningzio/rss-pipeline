# Workflow action canvas

Implemented on `feature-action-canvas`, based on `9124111` (also the latest
`origin/main`, confirmed with `git fetch origin` before implementation). No merge
into `main`, deployment, or production/shared-staging data/config changes.

## Changes

- Added a **流程** section before the existing workflow sections: one merged
  **订阅来源** node, each action in chain order, and **RSS 输出**. Inline SVG
  straight arrows connect them. Desktop chains scroll inside the panel; at
  widths up to 660px they run vertically. Zero-action workflows show two nodes.
- Added `admin_assets/canvas.js` using native DOM/SVG and the existing flat gray
  styling. No framework or dependency was added. Names/descriptions reuse the
  display registry; a shared formatter reads scalar parameter values/defaults
  from action schemas and provider/model references from current configuration.
  Full-text nodes use the registry's source-flag description; long rules remain
  in the existing action forms.
- Structure-mode source details show source IDs/URLs and full-text flags.
  Clicking an action focuses, scrolls to, and highlights its existing edit card.
  Parameter edits update the canvas immediately. No canvas editing, drag/drop,
  ordering, or connection tools were introduced.
- Expanding a history round selects it for the canvas. A timestamped status bar
  and **退出** control identify the round. Source/action/output badges show its
  recorded counts. Failed nodes use neutral dashed borders and the existing
  bold failure-badge treatment; no extra status palette was added.
- Node details show per-item original links, pass/filter/failure outcomes,
  recorded probability/threshold, and failure reasons. Source details show HTTP
  status, fetched count, and error; output details list published items. All
  node detail lists initially show at most **50** records, with **显示更多**
  adding 50 at a time.
- Canvas selection shares the existing history detail promise. Node clicks and
  reopening a loaded round make **no additional detail request**. History
  disclosures, full details, keyboard toggling, refresh, pagination, and retry
  remain available. Exit leaves disclosures open. Delayed responses cannot
  override a newer selection, reenter run mode after exit, or affect another
  workflow. Node clicks preserve focus and horizontal scroll position.
- Text uses DOM text nodes; article links allow only HTTP(S), with
  `noopener noreferrer`. Anonymous sources are matched to current URLs using
  the same SHA-256 key as `SourceConfig`; removed sources retain their recorded
  key instead of receiving another source's name.
- Run records have no historical configuration snapshot. The UI explicitly
  labels parameters as **current configuration**; recorded action positions/types
  absent from the current chain remain visible as historical nodes. Configured
  steps with no audit show execution zero. Running rounds are marked as recorded
  snapshots; refresh history and reopen to update them.
- **No backend API, storage, migration, scheduler, or pipeline changes.** Existing
  source results, `new_count`, item `state`, and indexed action audits suffice.
  Updated README and bumped HTML/CSS/JS/module references consistently to
  **`20261205.10`**.

## Count definitions

- **抓取**: sum of `sources[].item_count`, before source/item deduplication. A 304,
  failed HTTP fetch, or source error contributes zero.
- **新增**: existing round `new_count`, counting new database inserts, including
  first-success baseline items that intentionally bypass actions.
- **执行**: distinct `entry_id` values with an audit matching both `action_index`
  and action type. Repeated action types at different positions are independent.
- **过滤**: distinct items at that step with `outcome='dropped'`, the actual stored
  filter outcome. The view also recognizes the `filtered` spelling.
- **失败**: distinct items at that step with `outcome='failed'` or `'interrupted'`,
  consistent with existing round failure semantics. Zero filter/failure badges
  are omitted; execution zero stays visible.
- **发布**: count of the selected round's items with recorded `state='published'`.
  This includes items finishing the chain after failures, resumed items completed
  this round, zero-action items, and intentional first-success direct publication.
  Filtered/pending items and previously published duplicates do not count. This
  is neither `new_count-filtered_count` nor the current RSS retention total.

## Verification

- `.venv/bin/pytest -q`: **150 passed, 1 failed**. The only failure is the
  documented pre-existing
  `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl` (its redacted
  fixture URL token returns 404). The test was not changed or investigated.
- `.venv/bin/ruff check rss_pipeline tests`: **passed**.
- `git diff --check`: **passed**.
- Added the reproducible browser regression harness
  `~/agent/browser-venv/bin/python tests/browser_action_canvas.py`. It creates a
  temporary local config/data directory and ephemeral loopback port, stubs all
  source and AI calls, and shuts down/removes temporary state on completion.
  It never deploys or contacts real sources/providers. Committed fixtures use
  example endpoints and a fixture admin token, with no real config or keys.
- Real **Chromium 159.0.8154.6**, Playwright, **1440×1100** and **390×844**:
  **passed at both widths**, zero JavaScript/page-console errors, no page
  horizontal overflow. Rendered desktop/mobile screenshots were inspected.
- Mixed fixture: an already-published duplicate, three new processed items
  (one filtered; one summary timeout that still publishes), one first-success
  baseline item, an HTTP 503 source, and an anonymous 304 source. Assertions verify
  **5 fetched / 4 new / 3 published**, filter **3 executed / 1 filtered**,
  summary **2 executed / 1 failed**, and repeated filter **2 executed**. All
  seven action audits and four new items remain visible in history.
- Further assertions cover source identities/status/errors; scores and failure
  reasons; current parameter/default updates; edit-card navigation/focus; repeated
  action step isolation; safe untrusted titles and JavaScript-URL rejection;
  empty rounds; zero-action publication; 55-item action/output pagination;
  60-source pagination; 12-action horizontal/vertical layout; historical steps;
  cached reselection; exit/out-of-order races; workflow switching during a pending
  request; failure/retry through history; history paging/refresh/keyboard
  disclosure toggling; and output-node visibility.
- Local ignored evidence: `.venv/action-canvas-check/browser-results.json`,
  `server.log`, `canvas-run-{1440,390}.png`, `canvas-long-{1440,390}.png`.
  Browser tests run separately from pytest because Playwright is supplied by
  the server browser venv, not a project dependency.

The supplied brief itself ends mid-sentence with a literal
`...[truncated 390 chars]`. All available text was read; the stated verification
and exit/switching/history regressions were covered. Existing optional-SOCKS,
deprecation, and root-owned pytest-cache permission warnings remain unchanged.
