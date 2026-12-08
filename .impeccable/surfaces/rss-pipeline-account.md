---
version: 1
slug: rss-pipeline-account
primary_target: rss_pipeline/reader_assets/account.js
related_targets: [rss_pipeline/reader_assets/account.css]
---
# Account and access

Operate surface for invited readers and administrators on desktop and phone. Implements the approved T-96 responsive HTML design (approval 2026-12-08, AgentTodo 7921); no new concept round. Public reading remains available.

## Direction contract

THESIS: Authentication appears at an intentional account action, while public reading retains its place.

OWN-WORLD: Quiet gray account surfaces, system sans, flat separators, 3px control corners, solid light and dark themes. Preserve the existing paper reader around the account task.

STORY: Choose a configured provider, recover from cancellation or denied admission, manage linked identities and sessions. Administrators edit first-login access separately from disabling existing users. Reauthentication never replays a sensitive action.

FIRST VIEWPORT: Desktop login is a centered 460px dialog; phone fills the screen. Account uses a 900px workspace with a short section navigation and vertical identity/session rows. Google, GitHub, Linux.do buttons appear in that order, at least 48px tall. Context stays behind the dialog.

FORM: seed: none (pinned), “Match the existing admin UI: quiet grays, flat, Linear/Vercel-like.” Approved source: T-96-portable-preview.zip.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
