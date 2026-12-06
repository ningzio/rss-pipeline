# Workflow delete completion report

Branch: `feature-workflow-delete`
Date: 2026-12-06

## What changed

- Changed the detail view's 「删除工作流」 control from quiet styling to a danger-colored outlined button with the existing trash icon. It uses the existing `--danger` / `--danger-bg` palette; mobile detail controls have a 44px minimum height.
- Added an always-visible outlined trash button to every workflow list item, with a descriptive accessible name and tooltip. Its 40×44px target is available without hover, including on touch screens. It is a sibling of the workflow-selection button, so opening or cancelling deletion cannot switch the selected workflow. Selection text reserves space for the delete control.
- Both entry points share one confirmation handler using the existing page `dialog` component pattern. The message is exactly: `确认删除工作流「X」？保存配置后生效，其订阅地址将失效。` The name is inserted as literal text, falling back to the workflow ID when no title is set.
- The dialog starts with focus on 「取消」. Cancel, Escape, the close control, and Enter on the initial focus leave the draft intact. Confirmation removes only the intended draft object. Removing an earlier list row preserves the currently selected workflow; removing the current or final row selects a valid remaining workflow or the existing empty state. Focus returns to a usable control.
- Added a warning banner inside the sticky toolbar: `有未保存的更改，请点击「保存配置」后生效。` It follows the existing dirty-state calculation, survives navigation and validation, remains visible while scrolling, and clears when changes are saved or discarded. The desktop list's sticky offset accommodates it. The existing enabled primary Save button remains the persistence action.
- Bumped CSS, the admin entry module, and its visual-editor import to cache version `20261206.4`; preserved the existing no-store asset behavior.
- Added `tests/browser_workflow_delete.py` and updated existing browser walkthroughs to confirm workflow deletion and to distinguish selection buttons from the new accessible delete buttons.

The backend, config-saving contracts, hot application, ETags, secret handling, and scheduling were not changed. Confirming deletion does not send a config write, change the saved file, or revoke the feed. Those effects still occur only after 「保存配置」.

## Verification and results

- `.venv/bin/pytest -q`: **205 passed, 1 failed**, in 12.29s. The only failure is the documented existing `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl` (its redacted-token request returns 404). It was left unchanged. Log: `/home/ubuntu/agent/ux/delete-shots/pytest.log`.
- `.venv/bin/ruff check rss_pipeline tests`: **passed**.
- `git diff --check`: **passed**.
- `/home/ubuntu/agent/browser-venv/bin/python tests/browser_workflow_delete.py`: **passed**, real Chromium **159.0.8154.6**, **1440×1100** desktop and **390×844** mobile with touch enabled.
- New browser coverage verifies both entry points and exact confirmation text; visible danger styling before hover; touch targets; cancel/Escape/close/Enter and focus behavior; non-current-row deletion without selection changes; deletion before the current selection; title escaping and ID fallback; deleting the final draft and a newly added unsaved workflow; persistent unsaved warning across validation, tabs and scrolling; and a valid empty state.
- Persistence checks compare the saved config bytes, API workflow list and ETag before Save, and verify all original feeds still return 200. Only the existing Save action issues a PUT; afterward the config reflects deletion, deleted feeds return 404, the surviving feed returns 200, the warning clears, and Save is disabled.
- Both new-check viewports recorded **zero JavaScript/console errors**, **zero native confirmation dialogs**, **zero external browser requests**, and **no horizontal overflow**. Desktop and mobile entry-point, dialog and unsaved-state screenshots were visually reviewed.
- All four existing fixture/browser regressions also **passed** using the browser virtualenv: `tests/browser_ui_redesign.py`, `tests/browser_action_canvas.py`, `tests/browser_ai_translate.py`, and `tests/browser_source_labels.py`. Their logs and artifacts are under `delete-shots/regression/`, `canvas-regression/`, `translate-regression/`, and `labels-regression/`, with corresponding `.log` files beside those directories.

All browser checks use ephemeral local FastAPI instances bound to `127.0.0.1`, temporary fixture config/SQLite state, stubbed feeds or model boundaries, and fixture credentials. Each fixture process is stopped and temporary state removed at completion. No production configuration or data was accessed. Nothing was deployed, and `main` was not merged or modified.

## Screenshot inventory

All paths below are relative to `/home/ubuntu/agent/ux/delete-shots/`.

| Evidence | Desktop 1440px | Mobile 390px |
| --- | --- | --- |
| Both always-visible delete entries | `entry-points-1440.png` | `entry-points-390.png` |
| Detail-entry confirmation | `detail-dialog-1440.png` | `detail-dialog-390.png` |
| Non-current list-entry confirmation | `list-dialog-1440.png` | `list-dialog-390.png` |
| List deletion: draft removed, warning visible | `list-deleted-unsaved-1440.png` | `list-deleted-unsaved-390.png` |
| Detail deletion: draft removed, warning visible | `detail-deleted-unsaved-1440.png` | `detail-deleted-unsaved-390.png` |
| Saved configuration: warning cleared | `saved-1440.png` | `saved-390.png` |
| Final workflow removed from draft | `empty-draft-1440.png` | `empty-draft-390.png` |

`results.json` contains the per-viewport checks, screenshot filenames, browser version and error counts; `browser.log` contains the successful check output, and `server.log` contains the local fixture-server output (only the existing optional SOCKS dependency warning).
