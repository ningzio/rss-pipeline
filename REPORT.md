# Admin UI redesign

Implemented on `feature-ui-redesign`, based on `1b65f64`, on December 5, 2026.
Read the repository `AGENTS.md`, the complete task brief, and the installed
`frontend-design/SKILL.md` before designing. The brief's design direction takes
precedence over the old gray-only style guidance. No merge or deployment was
performed; production and shared staging configuration/data were not accessed.

## Design direction

**Feed operations workspace:** make the source → action chain → RSS output the
visual center of the product, with a quiet index for switching workflows and a
persistent rail for switching configuration domains. This replaces the old
centered form and horizontal top tabs with an application shell that gives
navigation, editing, and execution evidence distinct levels of hierarchy.

The compact design plan used these core tokens:

| Role | Value |
| --- | --- |
| Workspace canvas | `#F5F7FB` |
| Surface | `#FFFFFF` |
| Primary ink | `#20293C` |
| Secondary text | `#69758C` |
| Navigation/action accent | `#5148D7` |
| Structural edge | `#DCE2ED` |

Aptos / Segoe UI Variable / Segoe UI form the Latin UI stack; PingFang SC,
Microsoft YaHei and Noto Sans CJK SC provide local Chinese fallbacks. Headings
use a deliberate 23–26 px scale, section labels 14 px, controls 13 px on desktop,
and readable 16 px text inputs on mobile. Numbers use tabular alignment; IDs,
URLs, numeric inputs and YAML use the local monospace stack. No remote fonts,
assets or font downloads are required.

Layout alternatives were a denser version of the previous top-tab form and a
persistent product rail. The rail was selected to separate global navigation
from the source/action/feed sequence:

```text
Desktop: [product rail] [workflow/provider index] [overview + canvas + forms]
Mobile:  [brand + lock]
         [heading + save tools + horizontal navigation]
         [two-column index]
         [overview + vertical canvas + single-column forms]
```

The review against the brief removed decorative metrics, promotional labels,
and uniform shadows on every panel. The canvas is the one emphasized surface:
a subtle drafting grid, connected nodes, and a clear run-mode selection state.
Controls have 7–8 px corners, panels 12 px, and dialogs 16 px; elevation is
reserved chiefly for dialogs and sign-in. Indigo denotes interaction/selection;
green, amber and red distinguish recorded outcomes, always alongside text.
Spacing follows a 4 px rhythm with 16–20 px form padding and 20–28 px section
separation. One complete light theme is used even under an OS dark preference.

## Changed files

| File | Change |
| --- | --- |
| `rss_pipeline/admin_page.html` | Application header/navigation/save-tool structure, active-domain heading, sign-in emblem, asset version bump. Existing functional Chinese copy is retained. |
| `rss_pipeline/admin_assets/admin.css` | Complete light-theme component system: shell, index, forms, sources, ordered actions, output, history rows, canvas/run overlay/node details, provider/model dialogs, YAML, sign-in, responsive layout, focus/hover/disabled/invalid states and reduced-motion support. |
| `rss_pipeline/admin_assets/admin.js` | Active heading and authenticated shell state; vertical/horizontal tab orientation and keyboard arrows; guard feed-URL lookups for unsaved workflows. Existing save/auth/ETag/secrets flows remain in place. |
| `rss_pipeline/admin_assets/visual.js` | Reuse existing SVG icons in section headings; remember saved workflow IDs for draft handling; forward saved state to feed/history views; versioned module references. |
| `rss_pipeline/admin_assets/runs.js` | For an unsaved workflow, show the existing save-first message and disabled history controls instead of sending a request that must return 404. After save, normal history loading resumes. |
| `tests/browser_ui_redesign.py` | Reproducible real-Chromium walkthrough and full-page screenshot archive using a temporary local fixture app. |
| `REPORT.md` | This completion report replaces the previous task's report. |

All HTML and module asset references now use **`?v=20261205.11`**. The stack is
still native HTML/CSS/JS: no framework, runtime dependency, build step or backend
code/API/schema change. `canvas.js` was not rewritten; its existing interaction
and audit-count behavior receives the shared CSS treatment.

The only incidental behavior adjustment is the frontend draft guard. The broader
walkthrough discovered that creating an unsaved workflow generated two handled
404s in the console (feed URL and history). Using the last loaded/saved IDs avoids
those requests, keeps the existing save-first copy, and re-enables the original
endpoints immediately after saving. This is covered by the new browser test.

## Verification

- `.venv/bin/pytest -q`: **150 passed, 1 failed**, in 10.62 seconds. The only
  failure is the documented, pre-existing
  `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl`. It was not
  modified or investigated. Full log:
  `/home/ubuntu/agent/ux/redesign-pytest.log`.
- `.venv/bin/ruff check rss_pipeline tests`: **passed**.
- `git diff --check`: **passed**.
- `~/agent/browser-venv/bin/python tests/browser_ui_redesign.py`: **passed** in
  real **Chromium 159.0.8154.6**, at **1440×1100** and **390×844**. At both widths:
  **zero JavaScript/page-console errors, zero external requests, no page or
  visible form/panel overflow**. Screenshots were visually inspected for layout,
  hierarchy, clipping and mobile dialog fit.
- Additional responsive checks at **760, 820, 1024 and 1280 px** passed without
  page overflow, including navigation orientation changes.
- Walkthrough exercises remembered-token restoration after reload, lock clearing
  remembered credentials, keyboard arrows/Home and visible focus, light theme
  under dark OS preference, and reduced-motion settings.
- Workflow coverage: create/save/delete; source add/remove; action add/reorder/
  remove; draft preservation across tabs; validate; structured hot-save notice;
  output URL availability and the browser's select-for-copy fallback; draft
  save-first states followed by live URL/history after save; empty draft state.
- Provider coverage: builtin/custom add dialog; custom provider creation; actual
  admin model-catalog endpoint with a stubbed upstream; search/select/confirm;
  manual model add/remove; provider save/delete; referenced-provider protection.
  Saving a fixture key clears its input, reports configured status and does not
  expose the key through config, YAML or secret-status API responses.
- Advanced coverage: YAML rendering/line numbers, edit/save/hot apply, reload,
  and structured view reflecting YAML changes. Secret management remains in the
  existing AI-provider forms; the advanced page retains the existing redacted
  YAML editor and environment-reference behavior.
- `~/agent/browser-venv/bin/python tests/browser_action_canvas.py --artifacts
  /home/ubuntu/agent/ux/redesign-shots/canvas-regression`: **passed again after
  the final CSS/JS changes**, at both widths, with zero JavaScript errors and
  no page overflow. Covers structure/run modes, node details, recorded counts,
  historical steps, zero actions, long-chain horizontal/vertical layout,
  50-item pagination, safe untrusted text/links, cached reselection, out-of-order
  requests, exit/switch races, history pagination/refresh and failure/retry.

Both browser harnesses launch an ephemeral loopback port with a temporary
config/SQLite directory, stub RSS/AI calls, and terminate the local subprocess
and remove temporary state when finished. The new harness additionally stubs
model discovery and uses explicitly fake environment/stored keys. No live
provider/source calls, production files, deployment commands or real keys were
used. Browser tooling comes from the existing server browser venv and was not
added as a project dependency.

Machine-readable evidence:

- `/home/ubuntu/agent/ux/redesign-shots/ui-results.json`
- `/home/ubuntu/agent/ux/redesign-shots/canvas-regression/browser-results.json`
- `/home/ubuntu/agent/ux/redesign-ui.log`
- `/home/ubuntu/agent/ux/redesign-canvas.log`

## Full-page PNG archive

All requested review screens are archived outside the repo, with English names.
The workflow list is the existing index/detail split view; no new list-only
route was introduced.

| Screen | Desktop path | Mobile path |
| --- | --- | --- |
| Sign-in | `/home/ubuntu/agent/ux/redesign-shots/sign-in-1440.png` | `/home/ubuntu/agent/ux/redesign-shots/sign-in-390.png` |
| Workflow list/index | `/home/ubuntu/agent/ux/redesign-shots/workflows-1440.png` | `/home/ubuntu/agent/ux/redesign-shots/workflows-390.png` |
| Workflow structure canvas + source details | `/home/ubuntu/agent/ux/redesign-shots/workflow-structure-1440.png` | `/home/ubuntu/agent/ux/redesign-shots/workflow-structure-390.png` |
| Run overlay + selected summary-node details | `/home/ubuntu/agent/ux/redesign-shots/workflow-run-1440.png` | `/home/ubuntu/agent/ux/redesign-shots/workflow-run-390.png` |
| AI configuration / write-only key form | `/home/ubuntu/agent/ux/redesign-shots/ai-1440.png` | `/home/ubuntu/agent/ux/redesign-shots/ai-390.png` |
| Add-provider dialog | `/home/ubuntu/agent/ux/redesign-shots/provider-dialog-1440.png` | `/home/ubuntu/agent/ux/redesign-shots/provider-dialog-390.png` |
| Model chooser | `/home/ubuntu/agent/ux/redesign-shots/model-dialog-1440.png` | `/home/ubuntu/agent/ux/redesign-shots/model-dialog-390.png` |
| Advanced / YAML | `/home/ubuntu/agent/ux/redesign-shots/advanced-1440.png` | `/home/ubuntu/agent/ux/redesign-shots/advanced-390.png` |
| Empty workflow draft | `/home/ubuntu/agent/ux/redesign-shots/empty-workflows-1440.png` | `/home/ubuntu/agent/ux/redesign-shots/empty-workflows-390.png` |

Additional canvas regression screenshots are in
`/home/ubuntu/agent/ux/redesign-shots/canvas-regression/`.

## Known remaining issues / limits

- The single known TTL unit-test failure remains, as instructed.
- Existing optional PySocks, telemetry deprecation and root-owned pytest-cache
  warnings remain unchanged.
- No new UI defects were found in the required Chromium walkthrough. Browser
  validation was local fixture validation, not a production deployment or a
  cross-browser certification. Long action chains intentionally scroll within
  the desktop canvas and stack vertically on narrow screens; YAML and URL
  inputs retain their native internal scrolling.
