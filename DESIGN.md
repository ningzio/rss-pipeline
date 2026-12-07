---
name: RSS Pipeline
description: A flat, neutral workspace for a personal RSS reading queue
colors:
  page: "#fafafa"
  paper: "#fff"
  ink: "#242427"
  muted: "#62626a"
  faint: "#6c6c74"
  line: "#e4e4e7"
  line-strong: "#d4d4d8"
  selected: "#ebebee"
  hover: "#f0f0f2"
  read: "#686870"
  focus: "#2563eb"
  page-dark: "#18181b"
  paper-dark: "#1e1e21"
  ink-dark: "#ededf0"
  muted-dark: "#b0b0b8"
  faint-dark: "#a0a0aa"
  line-dark: "#323237"
  line-strong-dark: "#494951"
  selected-dark: "#303035"
  hover-dark: "#29292e"
  read-dark: "#b0b0b8"
  focus-dark: "#a3bfff"
typography:
  title:
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Arial, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif'
    fontSize: "clamp(1.625rem, 2.3vw, 2rem)"
    fontWeight: 650
    lineHeight: 1.4
    letterSpacing: "-0.025em"
  intro:
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Arial, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif'
    fontSize: "1.5rem"
    fontWeight: 650
    lineHeight: 1.4
    letterSpacing: "-0.03em"
  intro-wide:
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Arial, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif'
    fontSize: "1.375rem"
    fontWeight: 650
    lineHeight: 1.4
    letterSpacing: "-0.03em"
  body:
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Arial, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif'
    fontSize: "1.0625rem"
    fontWeight: 400
    lineHeight: 1.9
  body-wide:
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Arial, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif'
    fontSize: "1.125rem"
    fontWeight: 400
    lineHeight: 1.9
  body-dark:
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Arial, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif'
    fontSize: "1.0625rem"
    fontWeight: 400
    lineHeight: 1.95
    letterSpacing: "0.005em"
  body-wide-dark:
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Arial, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif'
    fontSize: "1.125rem"
    fontWeight: 400
    lineHeight: 1.95
    letterSpacing: "0.005em"
  list-title:
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Arial, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif'
    fontSize: "0.9375rem"
    fontWeight: 500
    lineHeight: 1.55
  section-title:
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Arial, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif'
    fontSize: "0.875rem"
    fontWeight: 600
    lineHeight: 1.5
  preview:
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Arial, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif'
    fontSize: "0.8125rem"
    fontWeight: 400
    lineHeight: 1.6
  control:
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Arial, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif'
    fontSize: "0.8125rem"
    fontWeight: 400
    lineHeight: 1.5
  metadata:
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Arial, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif'
    fontSize: "0.75rem"
    fontWeight: 400
    lineHeight: 1.5
  empty-title:
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Arial, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif'
    fontSize: "1rem"
    fontWeight: 600
    lineHeight: 1.5
  key-hint:
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Arial, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif'
    fontSize: "0.6875rem"
    fontWeight: 400
    lineHeight: 1.4
  code:
    fontFamily: "ui-monospace, SFMono-Regular, Consolas, monospace"
    fontSize: "0.8125rem"
    fontWeight: 400
    lineHeight: 1.7
rounded:
  flat: "0"
  scrollbar: "2px"
  code: "3px"
  media: "4px"
  control: "6px"
  circle: "50%"
spacing:
  tight: "4px"
  compact: "6px"
  small: "8px"
  control-inline: "10px"
  gap: "12px"
  medium: "16px"
  gutter: "20px"
  large: "24px"
  pane: "32px"
  section: "64px"
components:
  button-bordered:
    backgroundColor: "transparent"
    textColor: "{colors.ink}"
    typography: "{typography.control}"
    rounded: "{rounded.control}"
    height: "44px"
    padding: "6px 10px"
  button-ghost:
    backgroundColor: "transparent"
    textColor: "{colors.muted}"
    typography: "{typography.control}"
    rounded: "{rounded.control}"
    height: "44px"
    padding: "6px 10px"
  button-text:
    backgroundColor: "transparent"
    textColor: "{colors.muted}"
    typography: "{typography.metadata}"
    rounded: "{rounded.control}"
    height: "44px"
    padding: "6px"
  original-link:
    backgroundColor: "transparent"
    textColor: "{colors.ink}"
    rounded: "{rounded.control}"
    height: "44px"
    padding: "6px 10px"
  filter:
    backgroundColor: "transparent"
    textColor: "{colors.muted}"
    typography: "{typography.control}"
    rounded: "{rounded.flat}"
    height: "44px"
    padding: "6px 10px"
  filter-selected:
    backgroundColor: "transparent"
    textColor: "{colors.ink}"
    rounded: "{rounded.flat}"
    height: "44px"
    padding: "6px 10px"
  article-row:
    backgroundColor: "transparent"
    textColor: "{colors.ink}"
    rounded: "{rounded.flat}"
    width: "100%"
    padding: "18px 10px 18px 20px"
  article-row-current:
    backgroundColor: "{colors.selected}"
    textColor: "{colors.ink}"
    rounded: "{rounded.flat}"
    width: "100%"
    padding: "18px 10px 18px 20px"
  reading-surface:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
    rounded: "{rounded.flat}"
    padding: "0 0 64px"
---

# Design System: RSS Pipeline

## Overview

**Creative North Star: "A flat reading workspace"**

RSS Pipeline's reader is quiet, modern, and precise in the gray character of Linear/Vercel. Neutral surfaces, a shared local sans face, and restrained rules make the reading queue easy to scan while the article receives the widest, clearest surface. The visual system supports frequent personal reading on phone and desktop.

Type, alignment, spacing, and explicit state markers supply hierarchy. Sticky bars are opaque, list rows are flat, and the article sits directly on the reading surface. This document describes `/reader`; the admin's existing gray character is a visual reference rather than a claim that every admin component shares these exact tokens.

**Key Characteristics:**

- Neutral surfaces and strong text roles in both system themes.
- Local sans typography for interface and prose; local monospace for code.
- A square queue with separate unread and current-item markers.
- Opaque bars, fine dividers, and a reading surface without a card frame.
- Static HTML, CSS, and browser JavaScript with no added visual resources.

## Colors

The palette moves from white and near-white to charcoal, with gray text and boundary roles. Exact light and dark primitives are normative in the frontmatter; the runtime maps them to the same CSS role names when the system scheme changes.

### Primary

**Ink** anchors article titles, body text, unread dots, active filter underlines, current-row edges, brand geometry, and underlined article links. It is the main visual emphasis. **Focus** is the sole blue accent, reserved for keyboard outlines rather than workflow identity or AI content.

### Neutral

| Role | Application |
| --- | --- |
| `paper` / `paper-dark` | Body, reading area, sticky header, and article navigation. |
| `page` / `page-dark` | Desktop queue ground, code blocks, table headers, and the visual filter overflow chevron's backing. |
| `muted` / `muted-dark` | Provenance, timestamps, previews, secondary controls, status messages, and quotations. |
| `faint` / `faint-dark` | Zero unread counts, separators, and footer text. |
| `read` / `read-dark` | Read list titles; current items regain the main ink role. |
| `line` / `line-dark` | Row boundaries, pane boundary, toolbar rules, and article separators. |
| `line-strong` / `line-strong-dark` | Bordered controls, code/table boundaries, key hints, and scrollbars. |
| `selected` / `selected-dark` | Current article row, including its hover state. |
| `hover` / `hover-dark` | Pointer hover on controls and rows, plus inline code. |

**The State Has Structure Rule.** Selection combines a neutral fill with a narrow edge; unread combines a dot with title weight. Keep these structural signals alongside color.

## Typography

**UI and Body Font:** the local sans stack in frontmatter, including Arial and Chinese system fallbacks. **Code Font:** the local monospace stack. No font file or remote font service is loaded. There is no separate display face.

### Hierarchy

- **Article title:** fluid between 26px and 32px at the default root size, weight 650, balanced wrapping, and restrained negative tracking.
- **Queue introduction:** 24px in the single-pane layout and 22px in the desktop queue, weight 650.
- **Article body:** 17px in the single-pane layout and 18px in the desktop reading pane, regular weight, line-height 1.9. Dark mode uses line-height 1.95 and slightly open tracking.
- **Article headings:** body-relative sizes of 1.5, 1.3, and 1.15 for the first three heading levels; remaining levels retain body size. Weight is 650 and line-height is 1.45.
- **Queue heading:** 14px, weight 600. **List title:** 15px, line-height 1.55; weight 650 when unread, 500 ordinarily, and 600 for the current item.
- **Preview and controls:** 13px; previews use line-height 1.6 and stop at two lines. Most controls use line-height 1.5.
- **Compact metadata:** 12px for provenance, timestamps, counts, and secondary status. Reading metadata uses line-height 1.7. Numeric status and dates use tabular figures.
- **Code:** 13px in scrolling blocks; inline code is 0.85em of its surrounding text. Optional desktop key hints use 11px inside small keycaps.

**The Reading Measure Rule.** Keep article prose comfortable before increasing density: its maximum is 75ch within the available reading width. The smaller metadata, preview, list-title, and key-hint roles are scoped exceptions, not a body-text scale for new reading content.

## Layout

At a viewport width of 1200px and above, a fixed-height app shell uses a 60px header, a 224px workflow sidebar, a 360px queue, a flexible detail pane, and a compact footer with a 36px minimum height. The sidebar keeps the introduction above an independently scrolling vertical workflow list. The queue has 20px horizontal padding and a single right divider, with its toolbar above the independently scrolling article list. The detail pane scrolls independently, has 32px horizontal padding, and centers article navigation and reading content at a maximum width of 704px. The navigation bar is sticky at the top of that pane.

From 768px to 1199px, workflow navigation spans the top of two columns. The queue width is `clamp(260px, 32vw, 360px)` and the detail pane takes the remaining width with 20px horizontal padding. Workflow buttons return to a horizontally scrolling row so the navigation does not take width from the article.

Below 768px, the existing list/detail state selects a single visible pane and the document scrolls. Workflow navigation appears above the list and hides while reading. The centered main width is `min(100% - 40px, 808px)`. Below 560px, safe-area-aware 20px main gutters produce a 350px reading width at a 390px viewport; article content has no second inset. The header becomes 56px high with safe-area-aware 16px horizontal padding, and article navigation sticks below it. Body minimum width is 320px. The refresh label is visually hidden on phones while its accessible label remains available.

Spacing uses the extracted steps in frontmatter. Large sections breathe through 32px and 64px spaces; the queue uses smaller gaps without compressing control targets. Workflow headings and toolbars can wrap, article titles and prose can break long strings, and source labels truncate within the row. Code and tables scroll locally, while images and video retain aspect ratio and fit the reading width. Existing feed images are content; no decorative assets are added.

Below 1200px, workflow filters scroll horizontally with a visible scrollbar. A right-facing CSS chevron appears while more filters remain to the right; `has-more` is presentation state updated on render, scroll, and resize. It does not add a button or change filtering behavior. Wide-screen navigation scrolls vertically and wraps long workflow names while keeping both counts visible.

## Elevation & Depth

The reader has no shadows, gradients, blur, or translucent surface layers. Page/paper contrast, fine rules, and spacing separate areas. Header and article-navigation backgrounds are opaque in both themes. Current-row fill stays neutral and flat.

**The Opaque Surface Rule.** Sticky controls retain the paper role while content scrolls beneath them; depth does not depend on transparency or shadow.

The only repeating motion is the existing refresh icon's 900ms linear rotation while pending. Reduced-motion preference disables that animation while text status and busy state remain. Other visual state changes have no animated transition.

## Shapes

Rows, horizontal filters, and the reading surface have square corners. Controls, sidebar filters, unread badges and code blocks use the small control radius; inline code and keycaps use the smaller code radius. Feed media use the media radius. Unread dots are circular, while current article selection uses a narrow, straight edge. Fine one-pixel rules divide rows and content; active horizontal filters have a two-pixel underline. There are no nested decorative cards.

## Components

### Buttons

Compact text with generous targets. Bordered refresh, ghost navigation, and workflow text actions share a minimum target size of 44px by 44px; frontmatter component heights record this minimum rather than a fixed clipping height. Refresh has a strong neutral border and a local inline SVG. Navigation is borderless at rest. Pointer hover uses the hover surface and ink; disabled previous/next uses muted text at half opacity. The original-source link is ink, weight 500, with an underline on hover.

Global keyboard focus uses a two-pixel focus outline with a two-pixel outside offset. Filters, article rows, and the scrollable queue use the same outline inset by two pixels, keeping it visible inside clipped scroll regions. In forced colors, focus and active filter treatment use `Highlight`, and unread dots use `CanvasText`.

### Workflow filters

Flat native buttons. Wide-screen sidebar rows show a wrapping label, muted total count and an ink-filled unread badge; the selected row has neutral selected fill and weight 600. Below 1200px, the horizontal row retains its label and unboxed unread count, with an ink underline for selection. Zero unread counts use faint text. Accessible labels describe the workflow, total articles and unread count; pressed state remains expressed by `aria-pressed`. Scrolling and the horizontal overflow chevron preserve access to the existing workflow set.

### Article rows

A full-width native button arranged as source and time, title, then optional preview. Default padding is 18px vertically with 20px at the start and 10px at the end; phone padding becomes 18px at the start and 4px at the end. Rows share boundary rules rather than separate card frames.

Unread rows have a five-pixel ink dot and stronger title weight. The current row has selected fill and a two-pixel start edge, inset 12px from the top and bottom; its title regains ink even after opening marks it read. Read titles use the read role. Hover never replaces the current-row fill. Accessible labels retain source/title and explicit read state; `aria-current` identifies the current row.

### Article navigation

An opaque, ruled toolbar groups existing previous/next controls and the original-source link. Desktop hides return-to-list and exposes the optional j/k key hints. Single-pane layouts show return navigation and hide key hints. Controls can wrap; the toolbar does not impose a fixed height that clips enlarged text.

### Reading surface and artifact blocks

Metadata, title, and sanitized feed content sit on one flat paper surface with no container border, shadow, or inset card padding. Article links remain underlined; quotations use a start rule; code and tables retain their local overflow handling. Feed media preserve intrinsic size rather than filling the page automatically.

Original, AI summary, and AI translation labels remain the feed's existing strong paragraphs, with existing horizontal rules between blocks. Preserve emitted source order and positions: summary → original → translation is one supported arrangement; a translation positioned before the original remains there. Styling does not regroup artifacts or insert a new disclosure/card model.

### Status and empty content

Existing loading, feed-error, unavailable-link, and title-only messages use plain readable text. Feed notices take a top rule and wrap naturally. Empty workflows and the desktop detail placeholder use centered text and space rather than illustrations or promotional panels. The title-only fallback remains distinct from the article body.

## Do's and Don'ts

### Do:

- **Do** use the neutral role pairs and let the system scheme choose the theme.
- **Do** retain 44px minimum control targets and visible inset focus inside scrolling regions.
- **Do** give reading content one surface, comfortable prose, and the available phone width.
- **Do** preserve separate unread/current markers, source labels, artifact blocks, and emitted content order.
- **Do** use local fonts, inline SVG/CSS geometry, and existing feed media.

### Don't:

- **Don't** introduce gradients, glassmorphism, translucent sticky bars, shadows, or nested decorative cards.
- **Don't** tint workflow or AI panels or use gray text on colored backgrounds.
- **Don't** load outside fonts, decorative images, a UI framework, or new runtime dependencies for visual styling.
- **Don't** apply compact queue metadata sizes to article prose or invent a display font.
- **Don't** change filtering, read state, history, keyboard navigation, or artifact ordering as a styling choice.
