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

**THESIS:** A quiet reading workspace for scanning a queue at a desk and reading longer bilingual articles on a phone. Type, provenance, explicit state and generous prose establish hierarchy in daylight and dim rooms. The article receives the clearest continuous surface.

**OWN-WORLD:** The quiet, flat Linear/Vercel gray character remains pinned: a pale navigation rail, neutral queue, white/charcoal paper, opaque sticky bars and fine dividers. Local system sans includes explicit Chinese fallbacks; code alone uses monospace. Selection combines a neutral fill and straight inset edge; unread combines a dot and stronger title weight. Controls have consistent 6px radii and visible 2px focus. Prose is 17px on phone and 18px from 768px, with 1.85 leading and a `min(72ch, 40em)` measure; dark mode preserves text geometry. No gradients, glass, shadows, decorative AI panels, nested cards or remote visual resources.

**STORY:** Choose a workflow, scan provenance/title/preview, open an article, distinguish the existing AI/original blocks, and continue with the existing controls. Keep filtering, unread counts, opening-as-read, bulk read, sharing, refresh, previous/next, j/k, deep links, history, cross-tab sync and scroll restoration. Published artifact order stays authoritative. Loading and errors preserve usable content; empty, title-only and unavailable-link states remain textual and reachable.

**FIRST VIEWPORT:** The fixed architecture remains: from 1200px, a 224px workflow sidebar, 360px queue and flexible reading pane scroll independently beneath a 60px header. Workflow names wrap beside total/unread counts; queue rows stay square and content-sized, with three-line titles and two-line previews. From 768px to 1199px, the workflow strip sits above a `clamp(260px, 32vw, 360px)` queue and reading pane. Below 768px, list/detail selection shows one pane with document scrolling. At 390px, one safe-area-aware 20px gutter leaves 350px for prose; the compact header is 56px at 560px and below. Article paper and sticky toolbar center at 704px maximum on desktop. Source/date and the visible share action sit above the title, then prose, without a separate share-only row. All chrome targets remain at least 44px; bars can wrap at 200% text size. Selection updates preserve queue nodes and scroll.

**MOTION:** Brief pointer feedback follows `cubic-bezier(0.23, 1, 0.32, 1)`: controls press to .97 over 160ms; first phone-detail opening brings paper from opacity .7 and y 6px over 180ms; image-viewer entry brings only the image stage from opacity .5 and scale .985 over 220ms; pointer close fades the dialog over 160ms. The existing polite toast fades in over 160ms and refresh rotates only its icon over 800ms linear while pending. Animate opacity and transform only, with cancellable entrances and no layout or theme animation. Desktop changes, repeated navigation, keyboard activation, Escape, history return and scroll restoration are immediate. Reduced motion removes movement and spinner rotation while retaining text, focus and busy state. Static hover is limited to fine pointers; article changes close the viewer immediately.

**FORM:** `seed: none (pinned)` — the briefs pin both world and surface: “简洁现代（Linear/Vercel 气质）”, wide desktop three columns, medium two columns and mobile single pane. This authorized refresh is code-led Read/Operate work. The normative `DESIGN.md` precedes implementation; `.impeccable/design.json` extends its primitives with metadata, motion, breakpoints and component specimens. Preserve reading behavior and use the existing feed media and local resources.

**FINISH:** Unreviewed and undocumented is unfinished. End with the finish review, its verdict, normative `DESIGN.md` and the refreshed sidecar. Every shipping raster retains its provenance; fixture screenshots and reports belong in task output.

## Verification

Before/after 1440×1000 and 390×844 in both system themes, plus 320px and responsive boundaries; real Chromium with no JavaScript errors; existing browser regressions. Check contrast, keyboard focus, 44px targets, 200% text/viewport scaling, touch-scroll, no external resources, pointer/keyboard motion paths, reduced motion, viewer focus/scroll restoration and repeated feedback. All evidence belongs in task attachments or scratch, never git.
