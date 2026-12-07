# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

A single owner uses this personal RSS reader frequently on both a phone and a desktop. The owner scans published items, chooses what to read, and returns to the reading queue across visits. This audience and usage context are confirmed by the T-26 brief.

## Product Purpose

rss-pipeline polls RSS/Atom sources, applies configured action chains to new items, and publishes a feed for each workflow. `/reader` is the owner's reading surface for those published feeds; `/admin` configures workflows, AI providers, and secrets.

## Operating Context

FastAPI serves static HTML, CSS, and browser JavaScript. The reader fetches the published feed directory and RSS feeds. Wide desktop uses workflow navigation, an article list, and a reading pane in three columns; medium widths use two columns with workflow navigation above them. Phone uses a single pane with return navigation. Read state lives in localStorage. The system color scheme determines light or dark appearance.

## Capabilities and Constraints

- Preserve workflow filters, unread counts, opening an item marking it read, workflow-wide mark-as-read, previous/next controls, j/k shortcuts, history/deep links, scroll restoration, refresh, and cross-tab read synchronization.
- Preserve distinct original, AI summary, and AI translation labels and artifact blocks. Do not change feed rendering or artifact ordering in a visual redesign. The reader preserves published order, including summary → original → translation and existing translation-at-lead arrangements; source artifact positions remain authoritative.
- Keep plain static resources and browser rendering: no frameworks, remotely fetched fonts, decorative image resources, or new runtime dependencies. The reader uses bundled, self-hosted Noto Serif SC and Literata for reading, with system fonts for controls and code. Keep the existing PWA shell and system dark mode.
- Keep functionality and information architecture fixed. This task changes visual presentation and usability only.
- Never read or change production configuration/data while verifying. Use the isolated fixture in `tests/reader_audit_fixture.py`.
- Bump reader asset and service-worker versions together when shipping static changes. Maintain no-store response policy.

## Brand Commitments

The reader follows 书间: warm paper in light mode, dark ink and warm white for system night reading, serif titles and prose, a quiet directory, and centered focused reading. Published photographs keep their natural proportions and color. The admin keeps its simple, modern, flat interface in the quiet gray character of Linear/Vercel. Both surfaces avoid gradients, glassmorphism, nested decorative cards, and decorative AI styling. Existing Chinese product and control labels remain product truth.

## Evidence on Hand

`rss_pipeline/reader_page.html`, `rss_pipeline/reader_assets/`, the published-feed rendering implementation, and reader browser regressions. The isolated fixture includes Chinese/English prose, long titles, summary and translation artifacts, images, wide code/tables, an empty workflow, and title-only items. It is test content, not a claim about the owner's actual subscriptions.

## Product Principles

1. Let reading and scanning take precedence over decoration.
2. Keep the owner's place, selection, and read state reliable.
3. Make workflow provenance and original/AI content distinguishable.
4. Support frequent use on phone and desktop with the same capabilities.
5. Keep the reader lightweight and independent of outside visual resources.

## Open Decisions

No open product decisions are recorded.
