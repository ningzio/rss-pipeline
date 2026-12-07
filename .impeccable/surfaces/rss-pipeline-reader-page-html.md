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

**THESIS:** C「书间」, the approved T-47 reading prototype. Preserve the queue and published feed behavior; replace the cool tool surface with warm paper and ink. This is implementation of the selected code prototype, not a new direction round.

**OWN-WORLD:** Warm paper #f5f1e8, preview #faf7ef, shelf #eee9df, ink #37392f. System night reading uses #252821, warm white #e2dece and shelf #20231d. Noto Serif SC / Songti for Chinese titles and prose, Literata for Latin prose; quiet sans controls. No gradients, glass, shadows, decorative cards, or content recoloring in the image viewer.

**STORY:** Select a subscription, scan the quiet directory, preview an article in three columns, enter 专注阅读, and return to the same directory and scroll position. Source, relative time, read state, summary/translation artifacts, sharing, original links and photography remain available. Refresh feedback stays visible during focused and phone reading; failures offer 可点击刷新重试. 返回目录 keeps its accessible name when its label is hidden. At 768–959px focused reading keeps 看原文 centered in the footer, moving it to the side from 960px. All feed text remains genuine published content; no fabricated subtitle or reading-time data.

**FIRST VIEWPORT:** At 1440, 77px masthead over 190px subscription / 330px directory / remaining preview. The queue leads with 留待慢读 and serif titles; photographs keep small previews. Article preview is at most 650px. Desktop focus puts 660px of prose at the center of the viewport, with 47px centered serif heading, 18px / 2.15 prose, and navigation at the edges. Phone at 390 has a 75px masthead, 27px gutters, 32px directory heading, 23px item titles, collapsible subscription navigation and single-pane reading. Article body is 17px / 2.15. Keep 44px controls and inset focus. Hover changes paper tint; refresh alone rotates, respecting reduced motion.

**FORM:** `seed: none (pinned)` — the user's T-48 brief explicitly selects T-47 C-01 through C-04 and c-reading.html. Use the supplied HTML/CSS, colors, typography and screenshots as visual authority; keep the live application's data and behavior. No new image generation or concept selection.

**FINISH:** Compare four required captures to T-47; verify both system themes, all functional regressions and photography; finish review and critique, then document the implemented book reading system in DESIGN.md. Evidence and critique reports belong to T-48 output, never git.

## Verification

Before/after 1440×1000 and 390×844, both system themes; existing browser regressions; focused contrast, keyboard focus, 44px targets, text/viewport scaling, touch-scroll and no-external-resource checks. All evidence belongs in task attachments or scratch, never git.
