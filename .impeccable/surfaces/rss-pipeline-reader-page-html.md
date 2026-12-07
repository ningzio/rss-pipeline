---
version: 1
slug: "rss-pipeline-reader-page-html"
primary_target: "rss_pipeline/reader_page.html"
related_targets: ["rss_pipeline/reader_assets/reader.css","rss_pipeline/reader_assets/reader.js"]
---

# Reader

## Scope and visitor mode

Target: `rss_pipeline/reader_page.html`, `/reader`, reader assets. **Read**, with Operate controls for the queue. Single owner, frequent phone and desktop use. Preserve existing content, information architecture, filtering, selection, read state, navigation, history and source artifact ordering.

## Direction contract

**THESIS:** A flat reading workspace: the queue is easy to scan and the article is the main surface. Visual hierarchy comes from type, alignment and space. Remove the incumbent indigo wash, blurred masthead and inset paper-card frame.

**OWN-WORLD:** Neutral white and charcoal surfaces, quieter gray list ground, high-contrast ink and metadata, opaque sticky bars, small consistent control radii. Local system sans for UI and reading, monospace only for code. Selection combines a neutral fill and a narrow edge; unread combines a dot and title weight.

**STORY:** Choose a workflow, scan provenance/title/preview, open an article, distinguish the existing AI/original blocks, and continue with the existing controls. No new capability or new disclosure model.

**FIRST VIEWPORT:** From 1200px, a 224px workflow sidebar, 360px queue and independent right reading pane form three columns. Sidebar rows wrap workflow names and show total articles, unread badges and selected fill; each column scrolls independently. From 768px to 1199px, workflow navigation becomes a horizontal row above the two reading columns. A compact header sits above the workspace. At 390px the existing single-pane list/detail transition remains; article body uses the available width with one 20px gutter instead of two nested insets. Article navigation stays sticky, with 44px targets and visible focus. The article title leads, provenance supports, then comfortable prose. Signature interaction is the existing selection moving between list and article without rebuilding the queue or losing scroll. No new motion; pending refresh retains text feedback with reduced-motion support.

**FORM:** `seed: none (pinned)` — the briefs pin both world and surface: “简洁现代（Linear/Vercel 气质）”, wide desktop three columns, medium two columns and mobile single pane. Preserve reading behavior and implement directly in code; no comp or outside visual assets.

**FINISH:** unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

## Verification

Before/after 1440×1000 and 390×844, both system themes; existing browser regressions; focused contrast, keyboard focus, 44px targets, text/viewport scaling, touch-scroll and no-external-resource checks. All evidence belongs in task attachments or scratch, never git.
