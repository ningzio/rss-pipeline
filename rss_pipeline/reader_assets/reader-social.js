// Social previews are projections of sanitized, already published content.
const QUOTES = ".rsshub-quote, .rsshub-reply-context > blockquote, .quote";
const LABELS = new Set(["AI 摘要", "AI 翻译", "原文"]);
const BLOCKS = new Set(["P", "DIV", "LI", "UL", "OL", "BR", "HR", "PRE", "BLOCKQUOTE", "FIGURE", "TR", "H1", "H2", "H3", "H4", "H5", "H6"]);

function element(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text) node.textContent = text;
  return node;
}

function smallIcon(path) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 20 20");
  svg.setAttribute("aria-hidden", "true");
  const shape = document.createElementNS(svg.namespaceURI, "path");
  shape.setAttribute("d", path);
  svg.append(shape);
  return svg;
}

function normalizeWhitespace(fragment) {
  const walker = document.createTreeWalker(fragment, NodeFilter.SHOW_TEXT);
  const nodes = [];
  let newlines = 0;
  while (walker.nextNode()) {
    const node = walker.currentNode;
    nodes.push(node);
    let value = "";
    for (const char of node.nodeValue.replace(/\r\n?/gu, "\n").replace(/[\t\f ]+/gu, " ")) {
      if (char === "\n") { if (newlines < 2) value += char; newlines++; }
      else if (char !== " " || !newlines) { value += char; newlines = 0; }
    }
    node.nodeValue = value;
  }
  for (const node of nodes) {
    node.nodeValue = node.nodeValue.trimStart();
    if (node.nodeValue) break;
  }
  for (const node of nodes.reverse()) {
    node.nodeValue = node.nodeValue.trimEnd();
    if (node.nodeValue) break;
  }
}

function compactQuote(node) {
  const fragment = document.createDocumentFragment();
  for (const child of node.childNodes) {
    if (child.nodeType === Node.TEXT_NODE) fragment.append(child.nodeValue.replace(/\s+/gu, " "));
    else if (child.nodeType === Node.ELEMENT_NODE) {
      if (BLOCKS.has(child.tagName)) fragment.append(" ", compactQuote(child), " ");
      else {
        const inline = child.cloneNode();
        inline.append(compactQuote(child));
        fragment.append(inline);
      }
    }
  }
  return fragment;
}

function platform(entry) {
  const host = new URL(entry.baseURL).hostname;
  if (entry.workflowId === "x-subscriptions" || /(^|\.)(x|twitter)\.com$/iu.test(host)) return "X";
  if (/(^|\.)linux\.do$/iu.test(host) || /^LINUX\s*DO\b/iu.test(entry.sourceTitle)) return "LINUX DO";
  if (/(^|\.)v2ex\.com$/iu.test(host) || /^V2EX\b/iu.test(entry.sourceTitle)) return "V2EX";
  if (/(^|\.)(bilibili\.com|b23\.tv)$/iu.test(host) || /^B站/u.test(entry.sourceTitle)) return "B站";
  return entry.sourceTitle || "社媒";
}

function label(node) {
  return node.nodeType === Node.ELEMENT_NODE && node.matches("p")
    && node.children.length === 1 && node.firstElementChild.matches("strong")
    && LABELS.has(node.textContent.trim()) ? node.textContent.trim() : "";
}

function originalSection(fragment) {
  const nodes = Array.from(fragment.childNodes);
  const start = nodes.findLastIndex((node) => label(node) === "原文");
  if (start < 0) return { fragment, fallback: nodes.some((node) => label(node)) };
  const original = document.createDocumentFragment();
  for (const node of nodes.slice(start + 1)) {
    if (label(node)) break;
    original.append(node);
  }
  // The separator belongs to the next published artifact, not the post.
  while (original.lastChild && (!original.lastChild.textContent.trim()
    && (original.lastChild.nodeType === Node.TEXT_NODE || original.lastChild.nodeName === "HR"))) original.lastChild.remove();
  return { fragment: original, fallback: false };
}

export function createSocialRenderer({ safeFragment, displayTitle, relativeTime, exactTime }) {
  const models = new WeakMap();

  function model(entry) {
    if (models.has(entry)) return models.get(entry);
    const origin = platform(entry);
    const isX = origin === "X";
    const prefix = entry.title.match(/^\[([^\]]+)\]\s*/u);
    const author = entry.author || (isX && prefix ? prefix[1] : "");
    const title = isX ? "" : displayTitle(entry);
    const selected = originalSection(safeFragment(entry.html, entry.baseURL));
    const images = [];
    const imageByURL = new Map();
    const addImage = (image) => {
      const src = image.dataset.readerFullSrc || image.getAttribute("src");
      if (!src) return null;
      if (!imageByURL.has(src)) {
        const value = { src, preview: image.getAttribute("src") || src, alt: image.getAttribute("alt") || "", index: images.length,
          width: Number(image.getAttribute("width")), height: Number(image.getAttribute("height")) };
        imageByURL.set(src, value);
        images.push(value);
      }
      return imageByURL.get(src);
    };
    for (const image of selected.fragment.querySelectorAll("img")) addImage(image);
    const segments = [];
    const outsideImages = [];
    let text = document.createDocumentFragment();
    const flush = () => {
      normalizeWhitespace(text);
      if (text.textContent.trim()) segments.push({ type: "text", fragment: text });
      text = document.createDocumentFragment();
    };
    const visit = (node) => {
      if (node.nodeType === Node.TEXT_NODE) { text.append(node.cloneNode()); return; }
      if (node.nodeType !== Node.ELEMENT_NODE) return;
      if (node.matches(QUOTES)) {
        flush();
        const quote = node.cloneNode(true);
        const authorNode = Array.from(quote.querySelectorAll(".rsshub-quote-author"))
          .find((author) => author.parentElement.closest("blockquote, .rsshub-quote, .quote") === quote)
          || (node.parentElement?.matches(".rsshub-reply-context") ? quote.querySelector(":scope > a:first-child") : null);
        const quoteAuthor = authorNode?.textContent.trim() || "";
        authorNode?.remove();
        const media = Array.from(quote.querySelectorAll("img"), addImage).filter(Boolean);
        const videos = Array.from(quote.querySelectorAll("video[poster]"), (v) => v.poster);
        const nested = quote.querySelectorAll(QUOTES).length > 0;
        quote.querySelectorAll(QUOTES).forEach((q) => q.remove());
        quote.querySelectorAll("img, video, figcaption, .image-caption").forEach((m) => m.remove());
        const body = compactQuote(quote);
        normalizeWhitespace(body);
        segments.push({ type: "quote", author: quoteAuthor, fragment: body, media, videos, nested });
        return;
      }
      if (node.matches("img")) {
        flush();
        const image = addImage(node);
        if (image && !outsideImages.includes(image)) {
          outsideImages.push(image);
          const previous = segments.at(-1);
          if (previous?.type === "images") previous.images.push(image);
          else segments.push({ type: "images", images: [image] });
        }
        return;
      }
      if (node.matches("video")) {
        flush();
        segments.push({ type: "video", poster: node.getAttribute("poster") ? node.poster : "" });
        return;
      }
      if (node.matches("figcaption, .image-caption, source")) return;
      if (node.tagName === "BR") { text.append("\n"); return; }
      if (node.matches("blockquote") && !node.querySelector("img, video, " + QUOTES)) {
        text.append(node.cloneNode(true));
        return;
      }
      if (!node.querySelector("img, video, " + QUOTES) && !BLOCKS.has(node.tagName)) {
        text.append(node.cloneNode(true));
        return;
      }
      if (BLOCKS.has(node.tagName)) text.append("\n");
      for (const child of node.childNodes) visit(child);
      if (BLOCKS.has(node.tagName)) text.append("\n");
    };
    for (const node of selected.fragment.childNodes) visit(node);
    flush();
    // Some community feeds repeat the real title verbatim as their whole body.
    const bodyText = segments.filter((s) => s.type === "text").map((s) => s.fragment.textContent.trim()).join(" ");
    if (title && bodyText === title) {
      for (let i = segments.length - 1; i >= 0; i--) if (segments[i].type === "text") segments.splice(i, 1);
    }
    const result = { origin, isX, author, title, segments, images, outsideImages, fallback: selected.fallback };
    models.set(entry, result);
    return result;
  }

  function byline(entry, reading = false) {
    const info = model(entry);
    const line = element("div", "social-byline" + (reading ? " reader-byline" : ""));
    const initials = info.author ? info.author.split(/\s+/u).map((s) => Array.from(s)[0]).slice(0, 2).join("").toUpperCase()
      : Array.from(info.origin)[0];
    const avatar = element("span", "social-avatar" + (info.author ? "" : " source-fallback"), initials);
    avatar.setAttribute("aria-hidden", "true");
    if (entry.sourceImageURL) {
      const image = element("img", "");
      image.alt = "";
      image.referrerPolicy = "no-referrer";
      image.loading = reading ? "eager" : "lazy";
      image.decoding = "async";
      avatar.append(image);
      image.addEventListener("load", () => avatar.classList.add("has-image"), { once: true });
      image.addEventListener("error", () => { image.remove(); avatar.classList.remove("has-image"); }, { once: true });
      image.src = entry.sourceImageURL;
    }
    const identity = element("span", "social-identity" + (info.author ? "" : " unknown"), info.author || "作者未提供");
    identity.title = identity.textContent;
    const separator = element("span", "social-time-separator", "·");
    separator.setAttribute("aria-hidden", "true");
    const time = element("time", "social-time", entry.published && Number.isFinite(Date.parse(entry.published)) ? relativeTime(entry.published) : "时间未提供");
    if (Number.isFinite(Date.parse(entry.published))) time.dateTime = new Date(entry.published).toISOString();
    time.title = exactTime(entry.published);
    const origin = element("span", "social-origin", info.origin);
    origin.title = entry.sourceTitle || info.origin;
    origin.setAttribute("aria-label", "来源 " + origin.title);
    const meta = element("div", "social-post-meta");
    meta.append(separator, time, origin);
    line.append(avatar, identity, meta);
    if (reading) line.append(element("span", "social-read-label", "已读"));
    else {
      const slot = element("span", "social-unread-slot");
      const dot = element("span", "dot");
      slot.setAttribute("aria-hidden", "true");
      slot.append(dot);
      line.append(slot, element("span", "read-label social-read-state"));
    }
    return line;
  }

  function moreButton(className, text) {
    const button = element("button", className, text);
    button.append(smallIcon("m8 4 6 6-6 6"));
    button.type = "button";
    button.hidden = true;
    return button;
  }

  function imageButton(image, count) {
    const button = element("button", "social-image");
    button.type = "button";
    button.dataset.socialImage = image.index;
    const { width, height } = image;
    if (Number.isSafeInteger(width) && width > 0 && width <= 2147483647
      && Number.isSafeInteger(height) && height > 0 && height <= 2147483647) {
      button.classList.add("known-size");
    }
    button.setAttribute("aria-haspopup", "dialog");
    button.setAttribute("aria-label", (image.alt || "帖子图片，第 " + (image.index + 1) + " 张") + "，查看大图，共 " + count + " 张");
    const img = element("img", "");
    img.src = image.preview;
    img.alt = image.alt;
    img.loading = "lazy";
    img.decoding = "async";
    img.addEventListener("error", () => {
      img.hidden = true;
      button.classList.add("image-failed");
      button.append(element("span", "social-image-error", "图片未能加载"));
    }, { once: true });
    button.append(img);
    return button;
  }

  function cover(entry, poster) {
    const link = element("a", "social-cover");
    link.href = entry.link || poster;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.setAttribute("aria-label", "视频封面，前往原文（新窗口）");
    const image = element("img", "");
    image.src = poster;
    image.alt = "视频封面";
    image.loading = "lazy";
    image.addEventListener("error", () => {
      image.hidden = true;
      link.prepend(element("span", "social-image-error", "图片未能加载"));
    }, { once: true });
    const caption = element("span", "social-cover-caption", "前往原文");
    caption.append(smallIcon("M11 3h6v6m0-6-9 9M8 4H3v13h13v-5"));
    link.append(image, caption);
    return link;
  }

  function render(entry) {
    const info = model(entry);
    const row = element("article", "entry social-entry");
    row.dataset.entry = entry.key;
    row.tabIndex = 0;
    const content = element("div", "social-post-content");
    if (info.title) content.append(element("h2", "social-title", info.title));
    let quoteIndex = 0;
    for (const segment of info.segments) {
      if (segment.type === "text") {
        const body = element("div", "social-body");
        body.append(segment.fragment.cloneNode(true));
        // Trim structural whitespace without losing the post's own paragraphs.
        while (body.firstChild?.nodeType === Node.TEXT_NODE && !body.firstChild.textContent.trim()) body.firstChild.remove();
        while (body.lastChild?.nodeType === Node.TEXT_NODE && !body.lastChild.textContent.trim()) body.lastChild.remove();
        content.append(body);
      } else if (segment.type === "images") {
        const visible = segment.images.filter((image) => info.outsideImages.indexOf(image) < 4);
        if (!visible.length) continue;
        if (info.origin === "B站" && info.outsideImages.length === 1) {
          content.append(cover(entry, info.outsideImages[0].preview));
          continue;
        }
        const grid = element("div", "social-media count-" + visible.length);
        for (const image of visible) {
          const button = imageButton(image, info.images.length);
          if (info.outsideImages.indexOf(image) === 3 && info.outsideImages.length > 4) button.append(element("span", "social-more-images", "+" + (info.outsideImages.length - 4)));
          grid.append(button);
        }
        content.append(grid);
      } else if (segment.type === "video") {
        if (segment.poster) content.append(cover(entry, segment.poster));
        else if (entry.link) {
          const original = element("a", "social-original-link", "前往原文查看视频");
          original.href = entry.link;
          original.target = "_blank";
          original.rel = "noopener noreferrer";
          content.append(original);
        }
      }
      else if (segment.type === "quote") {
        const quote = element("blockquote", "social-quote");
        const head = element("div", "social-quote-head");
        head.append(smallIcon("M8 4H3v7h5V4ZM3 11v3l3-3M17 4h-5v7h5V4Zm-5 7v3l3-3"), element("span", "social-quote-author", segment.author || "引用内容"));
        const layout = element("div", "social-quote-layout");
        const copy = element("div", "social-quote-copy");
        const body = element("div", "social-quote-body");
        body.append(segment.fragment.cloneNode(true));
        const expand = moreButton("social-more-quote", "查看引用");
        expand.dataset.quoteIndex = quoteIndex++;
        expand.dataset.nested = String(segment.nested);
        copy.append(body, expand);
        layout.append(copy);
        let posterLink;
        if (segment.videos.length) {
          const poster = cover(entry, segment.videos[0]);
          const caption = poster.querySelector(".social-cover-caption");
          posterLink = poster.cloneNode();
          posterLink.className = "social-poster-link";
          posterLink.append(caption);
          layout.append(poster);
        }
        else if (segment.media.length) layout.append(imageButton(segment.media[0], info.images.length));
        quote.append(head, layout);
        if (posterLink) quote.append(posterLink);
        content.append(quote);
      }
    }
    if (!info.segments.length) content.append(element("div", "social-body-empty", "这条帖子没有正文，可以前往原文继续阅读。"));
    const footer = element("footer", "social-post-footer");
    if (entry.link) {
      const original = element("a", "social-post-link", "查看原帖");
      original.href = entry.link;
      original.target = "_blank";
      original.rel = "noopener noreferrer";
      original.append(smallIcon("M11 3h6v6m0-6-9 9M8 4H3v13h13v-5"));
      footer.append(original);
    }
    footer.append(moreButton("social-more", "阅读全文"));
    content.append(footer);
    row.append(byline(entry), content);
    return row;
  }

  function updateClamps(list) {
    for (const row of list.querySelectorAll(".social-entry")) {
      let remaining = row.querySelector(".social-title") ? 3 : 6;
      let truncated = false;
      const title = row.querySelector(".social-title");
      if (title?.scrollHeight > title?.clientHeight + 2) truncated = true;
      for (const body of row.querySelectorAll(".social-body")) {
        body.hidden = false;
        body.style.setProperty("--social-lines", Math.max(1, remaining));
        const lineHeight = parseFloat(getComputedStyle(body).lineHeight);
        const fullHeight = body.scrollHeight;
        body.hidden = remaining <= 0;
        if (remaining <= 0 || fullHeight > body.clientHeight + 2) truncated = true;
        // clientHeight rounds fractional line boxes (29.75px becomes 30px),
        // which would charge two lines for each one-line text segment.
        remaining -= Math.round(body.getBoundingClientRect().height / lineHeight);
      }
      row.querySelector(".social-more").hidden = !truncated && !row.dataset.socialFallback;
      for (const body of row.querySelectorAll(".social-quote-body")) {
        const expand = body.nextElementSibling;
        expand.hidden = expand.dataset.nested !== "true" && body.scrollHeight <= body.clientHeight + 2;
      }
      // Overflow must not leave invisible links in the keyboard sequence.
      for (const body of row.querySelectorAll(".social-body, .social-quote-body")) {
        const bounds = body.getBoundingClientRect();
        for (const anchor of body.querySelectorAll("a[href]")) {
          const box = anchor.getBoundingClientRect();
          anchor.tabIndex = body.hidden || box.top >= bounds.bottom || box.bottom <= bounds.top ? -1 : 0;
        }
      }
    }
  }

  function prepareReader(entry, container) {
    for (const quote of container.querySelectorAll(QUOTES)) quote.classList.add("social-reader-quote");
    for (const video of container.querySelectorAll("video")) {
      const link = entry.link || video.getAttribute("src") || video.querySelector("source[src]")?.src;
      if (video.getAttribute("poster")) video.replaceWith(cover({ link }, video.poster));
      else if (link) {
        const original = element("a", "social-original-link", "前往原文查看视频");
        original.href = link;
        original.target = "_blank";
        original.rel = "noopener noreferrer";
        video.replaceWith(original);
      }
    }
    for (const image of container.querySelectorAll("img")) {
      image.addEventListener("error", () => {
        if (image.nextElementSibling?.classList.contains("social-image-error")) return;
        image.hidden = true;
        image.after(element("span", "social-image-error", "图片未能加载，可前往原文查看。"));
      }, { once: true });
    }
  }

  return { model, byline, render, updateClamps, prepareReader };
}
