# AGENTS.md — rss-pipeline

## What this is

rss-pipeline polls RSS/Atom sources per workflow, runs new items through an
action chain (AI filter, full-text extraction, AI summary, …) and republishes
one RSS feed per workflow. FastAPI + SQLite, single uvicorn worker, Docker.
The admin web UI under `/admin` edits workflows, AI providers and secrets.

## Working rules

- Work on the branch named in your task brief; commit and push that branch.
  Do not merge into `main` yourself — the maintainer reviews, merges, deploys.
- Write your completion report into the AgentTodo task result (full text):
  what changed, how you verified it, test results. Never commit reports or
  screenshots/evidence images to this repo — deliver them as task
  attachments instead (until attachment support lands, leave them in the
  task scratch/output dir and reference their paths in the result).
- Never commit real configuration or secrets. Configs in this repo are
  examples/fixtures only. Config references secrets by `*_env` names only;
  values live in the server-side secret store or the environment. The admin
  API never returns secret values (write-only; blank means unchanged).
- Do not touch production data or the production config. Verify on the
  staging instance with fixtures and staging keys.

## Architecture notes (do not relearn these the hard way)

- All LLM traffic goes through LiteLLM, in-process: chat via `acompletion`,
  the OpenAI Responses protocol via `aresponses`, decision/filter models via
  `adecisions` (the returned predicate probability is compared against the
  action threshold). Providers form a registry (`ai.providers`): builtin
  catalog entries or custom ones (`api_base` + protocol). Actions reference
  `{provider, model}` only. Requires `litellm>=1.111.0` (Decisions support).
- Config saves hot-apply: after a successful save the runtime reloads and
  rebuilds affected workflow runners without a restart. When a save changes
  both secrets and config, secrets are staged first.
- Admin config saving uses ETag / If-Match optimistic concurrency. Behind
  Cloudflare, ETags arrive weak (`W/"..."`) whenever the response is
  compressed; the server strips the `W/` prefix before comparing. Do not
  remove that normalization, and do not strip ETags in proxy configuration.
- The app runs behind a reverse proxy: uvicorn must keep `--proxy-headers`
  so generated URLs (e.g. feed URLs) come out as https.
- Admin static assets are served with `Cache-Control: no-store` and are
  referenced with a `?v=` version parameter — bump the version whenever you
  change them, or Cloudflare may keep serving the old file.
- Scheduling is per-workflow asyncio loops: run once, then sleep the
  workflow interval.

## Tests

- Before pushing: `.venv/bin/pytest -q` and `.venv/bin/ruff check rss_pipeline tests`.
- Known failure — do not chase it:
  `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl` already
  fails on `main` (a brittle mock inside the test itself; the production TTL
  behavior is verified separately). Every other test must pass, and new
  behavior needs new tests.
- Admin UI changes: verify in a real Chromium at desktop and mobile widths,
  with no JavaScript errors.

## UI style

Match the existing admin UI: quiet grays, flat, Linear/Vercel-like. No
gradients, glassmorphism or decorative AI styling.

## Invariants

- Actions append supplemental output through `ActionResult.artifacts`; never
  splice presentation headings or separators into `content`. Only body-rewriting
  actions write `content`. Artifact consumers must declare `consumes_artifacts`.
- An action failure never silently drops an item: filter errors pass the
  item through, and per-action outcomes are recorded in `action_runs`.
- The first successful fetch of a source publishes its existing items as-is;
  the action chain applies to new items only. This is intentional and
  tested — do not fix it.
- Stored-config migrations are automatic and idempotent, and write a backup
  of the original file (mode 0600) before rewriting it.

## Deployment & verification lessons (learned the hard way)

- The reader asset version string lives in many files at once (sw.js
  CACHE_NAME, reader_page.html, manifest.webmanifest, CSS `@import ?v=`,
  admin assets, several tests). Bump by grepping the whole tree for the old
  string and replacing everywhere. Task branches often already carry their
  own bump — check the current string before running sed. Note:
  tests/test_pipeline.py contains *intentional* negative assertions about
  old versions; do not 'fix' those.
- Feed XML renders as a single-line document. Count items with
  `grep -o '<item>' | wc -l`; `grep -c` counts lines and will report 1.
- Production deploy (maintainer): syncing the production directory with
  rsync --delete from a clean clone MUST exclude `.env` and
  `compose.override.yaml` — neither is in git. Losing .env stops the
  container from starting; losing the override silently drops the
  cpa_default network, so AI actions fail while every page still looks
  healthy.
- Merge conflicts in the browser test files: prefer the side with the more
  complete behavioral assertions, then actually re-run that browser suite
  before calling the merge done (T-97).
- Browser regression fixtures must seed data in the subscription/view
  model (post-T-68) and stub `/reader/api/subscriptions`, not the retired
  `/reader/api/feeds` endpoint (T-95).
