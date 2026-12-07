const STORAGE_PREFIX = "rss-reader:read:v1:";
const READ_UNDO_MS = 6000;
let pendingReadUndo = null;
let readUndoTimer;
let readUndoTicker;
let readUndoAnimation;
let readChannel;
try { readChannel = new BroadcastChannel("rss-reader:opened"); }
catch { /* Cross-tab read-state storage sync remains available. */ }
const ALLOWED_TAGS = new Set([
  "a", "abbr", "b", "blockquote", "br", "caption", "code", "dd", "del", "details",
  "div", "dl", "dt", "em", "figcaption", "figure", "h1", "h2", "h3", "h4", "h5",
  "h6", "hr", "i", "img", "kbd", "li", "mark", "ol", "p", "pre", "s", "samp",
  "small", "source", "span", "strong", "sub", "summary", "sup", "table", "tbody", "td", "th",
  "thead", "tr", "u", "ul", "var", "video",
]);
const DROP_CONTENT = new Set(["iframe", "object", "script", "style", "svg", "template"]);
const STRUCTURAL_CLASSES = {
  div: new Set(["rsshub-quote", "rsshub-reply-context", "quote", "quoted"]),
  blockquote: new Set(["rsshub-quote"]),
  p: new Set(["rsshub-quote-author", "image-caption"]),
};
const FULL_IMAGE_ATTRIBUTES = [
  "data-orig-file", "data-original", "data-full-url", "data-full-src", "data-full",
  "data-zoom-image",
];
const LARGE_IMAGE_ATTRIBUTES = ["data-large-file", "data-large-src", "data-large", "data-src", "data-lazy-src"];

const $ = (id) => document.getElementById(id);
const desktop = window.matchMedia("(min-width: 768px)");
const state = {
  feeds: [],
  entries: [],
  activeFeed: "*",
  activeArticle: null,
  loading: false,
  failures: 0,
  feedErrors: new Set(),
  pendingFeeds: new Set(),
  directoryError: false,
  listScrollY: 0,
  focusMode: false,
  filtersOpen: false,
};
const lightbox = { images: [], index: 0, trigger: null, fallback: false };

function readKey(entry) {
  const identity = entry.guid || entry.link || entry.title + ":" + (entry.published || "");
  return STORAGE_PREFIX + encodeURIComponent(entry.workflowId) + ":" + encodeURIComponent(identity);
}

function isRead(entry) {
  try { return localStorage.getItem(entry.readKey) === "1"; }
  catch { return false; }
}

function markRead(entry) {
  try {
    localStorage.setItem(entry.readKey, "1");
    // An explicit read during the undo window supersedes the bulk operation.
    pendingReadUndo?.snapshot.delete(entry.readKey);
    // Writing an existing "1" emits no storage event, so tell other open tabs.
    readChannel?.postMessage(entry.readKey);
  }
  catch { /* The timeline remains usable when browser storage is unavailable. */ }
}

function restoreReadUndoFocus() {
  const target = state.activeArticle && $("workflow-navigation").hidden ? $("article-title")
    : !$("mark-workflow-read").hidden ? $("mark-workflow-read")
      : desktop.matches ? $("feed-filters").querySelector('[aria-pressed="true"]') : $("toggle-workflows");
  target?.focus({ preventScroll: true });
}

function dismissReadUndo() {
  const hadFocus = $("read-undo-toast").contains(document.activeElement);
  clearTimeout(readUndoTimer);
  clearInterval(readUndoTicker);
  readUndoAnimation?.cancel();
  readUndoAnimation = null;
  pendingReadUndo = null;
  $("read-undo-toast").hidden = true;
  if (hadFocus) restoreReadUndoFocus();
}

function updateReadUndoCountdown() {
  if (!pendingReadUndo) return;
  const remaining = pendingReadUndo.expiresAt - Date.now();
  if (remaining <= 0) return dismissReadUndo();
  $("read-undo-seconds").textContent = String(Math.ceil(remaining / 1000));
}

function markWorkflowRead(event) {
  // Only the latest bulk operation can be undone. Never replace all storage.
  dismissReadUndo();
  const snapshot = new Map();
  for (const entry of filteredEntries()) {
    try {
      const previous = localStorage.getItem(entry.readKey);
      if (previous === "1" || snapshot.has(entry.readKey)) continue;
      localStorage.setItem(entry.readKey, "1");
      snapshot.set(entry.readKey, previous);
    } catch { /* Do not offer undo for a write that failed. */ }
  }
  updateReadState();
  if (!snapshot.size) return;
  pendingReadUndo = { snapshot, expiresAt: Date.now() + READ_UNDO_MS };
  $("read-undo-message").textContent = "已将 " + snapshot.size + " 篇文章标为已读";
  $("read-undo-toast").hidden = false;
  updateReadUndoCountdown();
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  readUndoAnimation = $("read-undo-progress").animate(
    [{ strokeDashoffset: 0 }, { strokeDashoffset: 1 }],
    { duration: READ_UNDO_MS, easing: reduced ? "steps(6, end)" : "linear", fill: "forwards" },
  );
  readUndoTicker = setInterval(updateReadUndoCountdown, 100);
  readUndoTimer = setTimeout(dismissReadUndo, READ_UNDO_MS);
  if (event.detail === 0) $("undo-read").focus({ preventScroll: true });
}

function undoWorkflowRead() {
  if (!pendingReadUndo) return;
  // Check the deadline even if a background tab's timer was throttled.
  if (Date.now() >= pendingReadUndo.expiresAt) return dismissReadUndo();
  for (const [key, previous] of pendingReadUndo.snapshot) {
    try {
      if (localStorage.getItem(key) !== "1") continue;
      if (previous === null) localStorage.removeItem(key);
      else localStorage.setItem(key, previous);
    } catch { /* Storage can become unavailable while the toast is open. */ }
  }
  updateReadState();
  dismissReadUndo();
}

function safeWebURL(value, base = window.location.href) {
  if (!value?.trim()) return "";
  try {
    const url = new URL(value, base);
    return ["http:", "https:"].includes(url.protocol) ? url.href : "";
  } catch { return ""; }
}

function largestImageCandidate(value, base) {
  // Tokenize URLs before descriptors: a CDN URL may itself contain commas.
  let remaining = value || "";
  let largest = null;
  while (remaining) {
    remaining = remaining.replace(/^[\s,]+/u, "");
    const token = remaining.match(/^(\S+)([\s\S]*)$/u);
    if (!token) break;
    let url = token[1];
    remaining = token[2];
    let descriptor = "";
    if (url.endsWith(",")) url = url.replace(/,+$/u, "");
    else {
      const comma = remaining.indexOf(",");
      descriptor = (comma < 0 ? remaining : remaining.slice(0, comma)).trim();
      remaining = comma < 0 ? "" : remaining.slice(comma + 1);
    }
    if (descriptor && !/^(?:[0-9]+w|(?:[0-9]*\.)?[0-9]+x)$/u.test(descriptor)) continue;
    const size = descriptor ? Number(descriptor.slice(0, -1)) : 1;
    const src = safeWebURL(url, base);
    if (src && Number.isFinite(size) && size > 0 && (!largest || size > largest.size)) largest = { src, size };
  }
  return largest;
}

function fullImageSource(image, base) {
  for (const name of FULL_IMAGE_ATTRIBUTES) {
    const src = safeWebURL(image.getAttribute(name), base);
    if (src) return src;
  }
  const candidates = ["srcset", "data-srcset", "data-lazy-srcset"]
    .map((name) => largestImageCandidate(image.getAttribute(name), base))
    .filter(Boolean).sort((a, b) => b.size - a.size);
  if (candidates.length) return candidates[0].src;
  for (const name of LARGE_IMAGE_ATTRIBUTES) {
    const src = safeWebURL(image.getAttribute(name), base);
    if (src) return src;
  }
  return safeWebURL(image.getAttribute("src"), base);
}

function imageFileURL(value) {
  const url = safeWebURL(value);
  return url && /\.(?:avif|bmp|gif|ico|jpe?g|png|svg|tiff?|webp)$/iu.test(new URL(url).pathname) ? url : "";
}

function directChild(element, name) {
  const normalizedName = name.toLowerCase();
  return Array.from(element.children).find((child) => child.localName.toLowerCase() === normalizedName) || null;
}

function childText(element, name) {
  return directChild(element, name)?.textContent?.trim() || "";
}

function firstChildText(element, names) {
  for (const name of names) {
    const value = childText(element, name);
    if (value) return value;
  }
  return "";
}

function parseFeed(xmlText, feed) {
  const xml = new DOMParser().parseFromString(xmlText, "application/xml");
  if (xml.querySelector("parsererror")) throw new Error("订阅格式无法解析");
  const channel = xml.getElementsByTagName("channel")[0];
  if (!channel) throw new Error("订阅格式无法解析");
  return Array.from(channel.children)
    .filter((node) => node.localName.toLowerCase() === "item")
    .map((item) => {
      const sourceNode = directChild(item, "source");
      const sourceURL = safeWebURL(sourceNode?.getAttribute("url"))
        || safeWebURL(childText(channel, "link")) || window.location.href;
      const guid = childText(item, "guid");
      const link = safeWebURL(childText(item, "link"), sourceURL);
      const published = childText(item, "pubDate");
      const content = firstChildText(item, ["encoded", "description"]);
      const entry = {
        workflowId: feed.id,
        workflowTitle: feed.title,
        sourceTitle: sourceNode?.textContent?.trim() || "",
        title: childText(item, "title") || "未命名文章",
        link,
        baseURL: link || sourceURL,
        guid,
        published,
        timestamp: Date.parse(published) || 0,
        html: content,
        excerpt: getExcerpt(content),
        thumbnail: getThumbnail(content, link || sourceURL),
      };
      entry.key = JSON.stringify([feed.id, guid || link || entry.title + ":" + published]);
      entry.readKey = readKey(entry);
      return entry;
    });
}

// A content preview is supplementary: reject declared avatars and keep unsafe URLs out.
function getThumbnail(markup, base) {
  const parsed = new DOMParser().parseFromString(markup || "", "text/html");
  for (const image of parsed.querySelectorAll("img")) {
    const width = Number(image.getAttribute("width"));
    const height = Number(image.getAttribute("height"));
    if ((width > 0 && width <= 96) || (height > 0 && height <= 96)) continue;
    const src = safeWebURL(image.getAttribute("src"), base) || fullImageSource(image, base);
    if (src && !/(?:^|[\/_.-])(?:avatar|emoji|icon)(?:[\/_.-]|$)/iu.test(new URL(src).pathname)) return src;
  }
  return "";
}

function allowAttribute(name, value, base) {
  if (["href", "src", "poster"].includes(name)) return safeWebURL(value, base) || null;
  if (["alt", "title", "type", "width", "height", "colspan", "rowspan"].includes(name)) return value;
  return null;
}

function setExternalLink(anchor) {
  anchor.setAttribute("target", "_blank");
  anchor.setAttribute("rel", "noopener noreferrer");
}

function readableURLLabel(label, href) {
  const url = new URL(href);
  // Long signed/tracking queries can fill a phone screen with opaque text.
  // Only the visible label changes; opening or copying the link keeps it all.
  return url.search.length > 80 ? label.split("?")[0] + "?…" + url.hash : label;
}

function linkedText(value, outputDocument) {
  const fragment = outputDocument.createDocumentFragment();
  // Feeds and text artifacts often contain bare URLs rather than HTML anchors.
  const pattern = /https?:\/\/[^\s<>"'\u0000-\u001f\u3000-\u303f\uff00-\uff65]+/giu;
  let offset = 0;
  for (const match of value.matchAll(pattern)) {
    let label = match[0].replace(/[.,!?;:]+$/u, "");
    for (const [open, close] of [["(", ")"], ["[", "]"], ["{", "}"]]) {
      while (label.endsWith(close) && label.split(close).length > label.split(open).length) {
        label = label.slice(0, -1);
      }
    }
    const href = safeWebURL(label);
    if (!href) continue;
    fragment.append(outputDocument.createTextNode(value.slice(offset, match.index)));
    const anchor = outputDocument.createElement("a");
    anchor.setAttribute("href", href);
    setExternalLink(anchor);
    anchor.textContent = readableURLLabel(label, href);
    if (anchor.textContent !== label) anchor.setAttribute("title", label);
    fragment.append(anchor);
    offset = match.index + label.length;
  }
  fragment.append(outputDocument.createTextNode(value.slice(offset)));
  return fragment;
}

function copySafeNode(node, outputDocument, base, linkify = true) {
  if (node.nodeType === Node.TEXT_NODE) {
    const value = node.nodeValue || "";
    return linkify ? linkedText(value, outputDocument) : outputDocument.createTextNode(value);
  }
  if (node.nodeType !== Node.ELEMENT_NODE) return outputDocument.createDocumentFragment();
  const tag = node.localName.toLowerCase();
  if (DROP_CONTENT.has(tag)) return outputDocument.createDocumentFragment();
  if (!ALLOWED_TAGS.has(tag)) {
    const fragment = outputDocument.createDocumentFragment();
    for (const child of node.childNodes) fragment.append(copySafeNode(child, outputDocument, base, linkify));
    return fragment;
  }
  const safe = outputDocument.createElement(tag);
  for (const name of node.classList) {
    if (STRUCTURAL_CLASSES[tag]?.has(name)) safe.classList.add(name);
  }
  for (const attr of node.attributes) {
    const value = allowAttribute(attr.name.toLowerCase(), attr.value, base);
    if (value !== null) safe.setAttribute(attr.name.toLowerCase(), value);
  }
  if (tag === "a") {
    setExternalLink(safe);
  }
  if (tag === "img") {
    safe.setAttribute("loading", "lazy");
    safe.setAttribute("decoding", "async");
    const fullSource = fullImageSource(node, base);
    if (fullSource) safe.dataset.readerFullSrc = fullSource;
    if (!safe.hasAttribute("src") && fullSource) safe.src = fullSource;
  }
  if (tag === "video") {
    safe.setAttribute("controls", "");
    safe.setAttribute("preload", "none");
  }
  const linkifyChildren = linkify && !["a", "pre", "code", "kbd", "samp"].includes(tag);
  for (const child of node.childNodes) safe.append(copySafeNode(child, outputDocument, base, linkifyChildren));
  if (tag === "a" && linkify && safe.href && node.childNodes.length === 1
      && node.firstChild.nodeType === Node.TEXT_NODE
      && safe.textContent.trim() === node.getAttribute("href")) {
    const label = safe.textContent.trim();
    safe.textContent = readableURLLabel(label, safe.href);
    if (safe.textContent !== label && !safe.hasAttribute("title")) safe.setAttribute("title", label);
  }
  return safe;
}

function safeArticleFragment(markup, base) {
  const parsed = new DOMParser().parseFromString(markup || "", "text/html");
  const fragment = document.createDocumentFragment();
  for (const child of parsed.body.childNodes) fragment.append(copySafeNode(child, document, base));
  return fragment;
}

function prepareArticleImages() {
  for (const image of $("article-content").querySelectorAll("img")) {
    const anchor = image.closest("a[href]");
    // An image that links to a web page remains an ordinary external link.
    if (anchor && !imageFileURL(anchor.href)) continue;
    if (!image.dataset.readerFullSrc && !imageFileURL(anchor?.href)) continue;
    image.classList.add("image-preview");
    const trigger = anchor || image;
    trigger.setAttribute("aria-haspopup", "dialog");
    if (!anchor) {
      trigger.tabIndex = 0;
      trigger.setAttribute("role", "button");
      trigger.setAttribute("aria-label", image.alt ? image.alt + "，查看大图" : "查看大图");
    }
  }
}

function showLightboxImage(index) {
  lightbox.index = (index + lightbox.images.length) % lightbox.images.length;
  lightbox.fallback = false;
  const item = lightbox.images[lightbox.index];
  const image = $("lightbox-image");
  image.hidden = true;
  image.alt = item.image.alt;
  $("lightbox-position").textContent = (lightbox.index + 1) + " / " + lightbox.images.length;
  $("lightbox-caption").textContent = item.image.alt;
  $("lightbox-navigation").hidden = lightbox.images.length < 2;
  $("lightbox-status").hidden = false;
  $("lightbox-status").textContent = "正在载入图片…";
  image.src = item.src;
}

function openLightbox(image) {
  lightbox.images = Array.from($("article-content").querySelectorAll("img.image-preview"), (image) => ({
    image,
    src: imageFileURL(image.closest("a[href]")?.href) || image.dataset.readerFullSrc,
  }));
  const index = lightbox.images.findIndex((item) => item.image === image);
  if (index < 0) return;
  lightbox.trigger = image.closest("a[href]") || image;
  showLightboxImage(index);
  document.documentElement.classList.add("image-lightbox-open");
  $("image-lightbox").showModal();
}

function closeLightbox() {
  if (!$("image-lightbox").open) return;
  $("image-lightbox").close();
  document.documentElement.classList.remove("image-lightbox-open");
  $("lightbox-image").removeAttribute("src");
  if (lightbox.trigger?.isConnected) lightbox.trigger.focus({ preventScroll: true });
  lightbox.images = [];
  lightbox.trigger = null;
}

function getExcerpt(markup) {
  const parsed = new DOMParser().parseFromString(markup || "", "text/html");
  parsed.querySelectorAll("script, style, template").forEach((node) => node.remove());
  parsed.querySelectorAll("p, div, h1, h2, h3, h4, h5, h6, li, br, hr, pre, tr, blockquote, figure, figcaption")
    .forEach((node) => { node.before(" "); node.after(" "); });
  return (parsed.body.textContent || "").replace(/\s+/g, " ").trim();
}

function relativeTime(value) {
  const timestamp = Date.parse(value);
  if (!Number.isFinite(timestamp)) return "时间未知";
  // Normalize once: the difference, thresholds and divisors below are seconds.
  const delta = (timestamp - Date.now()) / 1000;
  const abs = Math.abs(delta);
  if (abs < 60) return "刚刚";
  const suffix = delta > 0 ? "后" : "前";
  if (abs < 3600) return Math.floor(abs / 60) + "分钟" + suffix;
  if (abs < 86400) return Math.floor(abs / 3600) + "小时" + suffix;
  if (abs < 604800) return Math.floor(abs / 86400) + "天" + suffix;
  const date = new Date(timestamp);
  const day = (date.getMonth() + 1) + "月" + date.getDate() + "日";
  return date.getFullYear() === new Date().getFullYear()
    ? day + " " + clockTime(date) : date.getFullYear() + "年" + day;
}

function clockTime(date) {
  return String(date.getHours()).padStart(2, "0") + ":" + String(date.getMinutes()).padStart(2, "0");
}

function exactTime(value) {
  const timestamp = Date.parse(value);
  if (!Number.isFinite(timestamp)) return "时间未知";
  const date = new Date(timestamp);
  return date.getFullYear() + "年" + (date.getMonth() + 1) + "月" + date.getDate() + "日 "
    + clockTime(date) + ":" + String(date.getSeconds()).padStart(2, "0");
}

function unreadCount(entries) {
  return entries.reduce((count, entry) => count + (isRead(entry) ? 0 : 1), 0);
}

function filteredEntries() {
  const selected = state.activeFeed === "*"
    ? state.entries
    : state.entries.filter((entry) => entry.workflowId === state.activeFeed);
  return [...selected].sort((a, b) => b.timestamp - a.timestamp || a.title.localeCompare(b.title, "zh-CN"));
}

function sourceLabel(entry) {
  return entry.sourceTitle ? entry.workflowTitle + " / " + entry.sourceTitle : entry.workflowTitle;
}

function renderFilters() {
  const nav = $("feed-filters");
  const existing = new Map(Array.from(nav.children, (tab) => [tab.dataset.feed, tab]));
  const feeds = [{ id: "*", title: "全部" }, ...state.feeds];
  for (const [index, feed] of feeds.entries()) {
    const entries = feed.id === "*" ? state.entries : state.entries.filter((entry) => entry.workflowId === feed.id);
    const unread = unreadCount(entries);
    const tab = existing.get(feed.id) || makeFilter(feed.id, feed.title);
    tab.firstElementChild.textContent = feed.title;
    tab.setAttribute("aria-pressed", String(state.activeFeed === feed.id));
    updateFilterCount(tab, entries.length, unread);
    if (nav.children[index] !== tab) nav.insertBefore(tab, nav.children[index] || null);
  }
  for (const [id, tab] of existing) if (!feeds.some((feed) => feed.id === id)) tab.remove();
  updateFilterOverflow();
}

function updateFilterOverflow() {
  const nav = $("feed-filters");
  nav.classList.toggle("has-more", nav.scrollWidth - nav.clientWidth - nav.scrollLeft > 2);
}

function updateFilterCount(tab, total, unread) {
  const totalCount = tab.querySelector(".filter-total");
  totalCount.textContent = String(total);
  totalCount.title = total + " 篇文章";
  tab.setAttribute("aria-label", tab.firstElementChild.textContent + "，" + total + " 篇文章，" + unread + " 篇未读");
  const count = tab.querySelector(".filter-count");
  count.textContent = String(unread);
  count.title = unread + " 篇未读";
  count.setAttribute("aria-label", unread + " 篇未读");
  count.classList.toggle("has-unread", unread > 0);
}

function makeFilter(id, label) {
  const button = document.createElement("button");
  button.className = "filter-tab";
  button.type = "button";
  button.dataset.feed = id;
  button.setAttribute("aria-pressed", String(state.activeFeed === id));
  const name = document.createElement("span");
  name.className = "filter-name";
  name.textContent = label;
  const total = document.createElement("span");
  total.className = "filter-total";
  const count = document.createElement("span");
  count.className = "filter-count";
  button.append(name, total, count);
  return button;
}

function renderTimeline() {
  renderFilters();
  const entries = filteredEntries();
  const unread = unreadCount(entries);
  const active = state.feeds.find((feed) => feed.id === state.activeFeed);
  $("list-title").textContent = active ? active.title : "全部文章";
  $("unread-summary").textContent = state.loading && !state.entries.length ? "正在读取" : unread + " 篇未读";
  $("mark-workflow-read").hidden = unread === 0;
  $("mark-workflow-read").textContent = active ? "此订阅全部已读" : "全部标为已读";
  $("workflow-label").textContent = active ? active.title : "全部订阅";
  $("queue-unread").textContent = $("unread-summary").textContent;
  const list = $("article-list");
  const focusedKey = document.activeElement?.closest("[data-entry]")?.dataset.entry;
  const scrollTop = $("timeline-scroll").scrollTop;
  list.replaceChildren();
  for (const entry of entries) list.append(renderEntry(entry));
  if (focusedKey) Array.from(list.children).find((row) => row.dataset.entry === focusedKey)?.focus({ preventScroll: true });
  $("timeline-scroll").scrollTop = scrollTop;
  list.setAttribute("aria-busy", String(state.loading));
  const pending = state.activeFeed === "*" ? state.loading : state.pendingFeeds.has(state.activeFeed);
  const failed = state.directoryError || (state.activeFeed === "*"
    ? state.failures > 0 : state.feedErrors.has(state.activeFeed));
  $("loading-state").hidden = entries.length > 0 || !pending;
  const status = $("feed-status");
  status.hidden = !failed && !(pending && entries.length);
  const retained = state.directoryError || state.entries.some((entry) =>
    state.feedErrors.has(entry.workflowId) && (state.activeFeed === "*" || entry.workflowId === state.activeFeed));
  status.textContent = failed
    ? (entries.length
      ? (retained ? "部分订阅读取失败，已保留上次读取的文章。可点击刷新重试。" : "部分订阅读取失败，其他文章仍可阅读。可点击刷新重试。")
      : "订阅读取失败，请点击刷新重试。")
    : "正在刷新，已显示的文章可以继续阅读。";
  const empty = entries.length === 0 && !pending;
  $("empty-state").hidden = !empty;
  $("empty-title").textContent = failed ? "订阅暂时不可用" : "暂时没有文章";
  $("empty-copy").textContent = failed
    ? "请点击刷新重试；受保护的订阅无法从公开阅读页读取。"
    : "刷新订阅后，新文章会显示在这里。";
  updateArticleNavigation();
}

function updateEntryState(button, entry) {
  const read = isRead(entry);
  button.classList.toggle("read", read);
  button.classList.toggle("unread", !read);
  button.setAttribute("aria-label", (read ? "已读：" : "未读：") + sourceLabel(entry) + "，" + entry.title);
  if (state.activeArticle?.key === entry.key) button.setAttribute("aria-current", "true");
  else button.removeAttribute("aria-current");
}

function updateReadState() {
  // Keep list nodes, focus and scroll position intact while switching articles.
  const entriesByKey = new Map(state.entries.map((entry) => [entry.key, entry]));
  for (const button of $("article-list").children) {
    const entry = entriesByKey.get(button.dataset.entry);
    if (entry) updateEntryState(button, entry);
  }
  for (const tab of $("feed-filters").children) {
    const entries = tab.dataset.feed === "*" ? state.entries
      : state.entries.filter((entry) => entry.workflowId === tab.dataset.feed);
    const unread = unreadCount(entries);
    updateFilterCount(tab, entries.length, unread);
  }
  const unread = unreadCount(filteredEntries());
  $("unread-summary").textContent = unread + " 篇未读";
  $("mark-workflow-read").hidden = unread === 0;
  $("queue-unread").textContent = unread + " 篇未读";
  updateArticleNavigation();
}

function renderEntry(entry) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "entry";
  button.dataset.entry = entry.key;
  updateEntryState(button, entry);

  const source = document.createElement("span");
  source.className = "entry-source";
  const workflow = document.createElement("span");
  workflow.className = "source-workflow";
  workflow.textContent = entry.workflowTitle;
  source.append(workflow);
  if (entry.sourceTitle) {
    const divider = document.createElement("span");
    divider.className = "source-divider";
    divider.textContent = "/";
    const name = document.createElement("span");
    name.className = "source-name";
    name.textContent = entry.sourceTitle;
    source.append(divider, name);
  }

  const time = document.createElement("time");
  time.className = "entry-time";
  time.dateTime = Number.isFinite(Date.parse(entry.published)) ? new Date(entry.published).toISOString() : "";
  time.textContent = relativeTime(entry.published);
  if (entry.published) time.title = exactTime(entry.published);
  const title = document.createElement("span");
  title.className = "entry-title";
  title.textContent = entry.title;
  button.append(source, time, title);

  const excerpt = entry.excerpt;
  if (excerpt) {
    const summary = document.createElement("span");
    summary.className = "entry-excerpt";
    summary.textContent = excerpt;
    button.append(summary);
  }
  if (entry.sourceTitle) {
    const origin = document.createElement("span");
    origin.className = "entry-origin";
    origin.textContent = entry.sourceTitle;
    button.append(origin);
  }
  if (entry.thumbnail) {
    button.classList.add("has-thumbnail");
    const image = document.createElement("img");
    image.className = "entry-thumbnail";
    image.src = entry.thumbnail;
    image.alt = "";
    image.loading = "lazy";
    image.decoding = "async";
    image.addEventListener("error", () => {
      image.remove();
      button.classList.remove("has-thumbnail");
    }, { once: true });
    button.append(image);
  }
  return button;
}

let shareToastTimer;

function showShareToast(message) {
  const toast = $("share-toast");
  clearTimeout(shareToastTimer);
  toast.textContent = message;
  toast.hidden = false;
  shareToastTimer = setTimeout(() => { toast.hidden = true; }, 5000);
}

async function copyOriginalLink(url) {
  try {
    await navigator.clipboard.writeText(url);
    return;
  } catch { /* Older browsers or denied clipboard access can still allow selection copying. */ }
  const previousFocus = document.activeElement;
  const input = document.createElement("textarea");
  input.value = url;
  input.className = "clipboard-copy";
  input.readOnly = true;
  input.tabIndex = -1;
  input.setAttribute("aria-hidden", "true");
  document.body.append(input);
  try {
    input.focus({ preventScroll: true });
    input.select();
    input.setSelectionRange(0, url.length);
    if (!document.execCommand("copy")) throw new Error("复制失败");
  } finally {
    input.remove();
    if (previousFocus?.isConnected) previousFocus.focus({ preventScroll: true });
  }
}

async function shareArticle() {
  // Capture the current article before awaiting the system share sheet.
  const entry = state.activeArticle;
  const button = $("share-article");
  if (!entry?.link || button.disabled) return;
  const hadFocus = document.activeElement === button;
  button.disabled = true;
  $("share-toast").hidden = true;
  try {
    if (typeof navigator.share === "function") {
      try {
        await navigator.share({ title: entry.title, url: entry.link });
        return;
      } catch { /* All share failures, including cancellation, fall back to copying. */ }
    }
    try {
      await copyOriginalLink(entry.link);
      showShareToast("链接已复制，可粘贴到 Karakeep");
    } catch {
      showShareToast("复制失败，请从「看原文」复制链接");
    }
  } finally {
    button.disabled = false;
    if (hadFocus && state.activeArticle?.key === entry.key && document.activeElement === document.body) {
      button.focus({ preventScroll: true });
    }
  }
}

function showArticle(entry) {
  if (!entry) return showTimeline();
  const changed = state.activeArticle?.key !== entry.key;
  const contentChanged = state.activeArticle?.html !== entry.html;
  if (changed || contentChanged) closeLightbox();
  const scrollTop = $("article-view").scrollTop;
  const scrollY = window.scrollY;
  state.activeArticle = entry;
  $("reader-notice").hidden = true;
  markRead(entry);
  $("article-source").textContent = sourceLabel(entry);
  const date = $("article-date");
  date.textContent = exactTime(entry.published);
  date.dateTime = Number.isFinite(Date.parse(entry.published)) ? new Date(entry.published).toISOString() : "";
  date.title = exactTime(entry.published);
  $("article-title").textContent = entry.title;
  if (contentChanged) {
    $("article-content").replaceChildren(safeArticleFragment(entry.html, entry.baseURL));
    prepareArticleImages();
    for (const paragraph of $("article-content").querySelectorAll(":scope > p")) {
      if (paragraph.children.length === 1 && paragraph.firstElementChild.tagName === "STRONG"
          && ["AI 摘要", "AI 翻译", "原文"].includes(paragraph.textContent.trim())) {
        paragraph.classList.add("content-label");
      }
    }
  }
  const content = $("article-content");
  $("article-body-empty").hidden = Boolean(content.textContent.trim()
    || content.querySelector("img[src]:not([src='']), video[src]:not([src='']), video source[src]:not([src=''])"));
  $("article-body-empty").textContent = entry.link
    ? "这篇文章未提供正文。可点击「看原文」继续阅读。" : "这篇文章未提供正文，也未提供原文链接。";
  const original = $("original-link");
  if (entry.link) {
    original.href = entry.link;
    original.hidden = false;
  } else {
    original.removeAttribute("href");
    original.hidden = true;
  }
  $("share-article").hidden = !entry.link;
  if (changed) $("share-toast").hidden = true;
  syncViews();
  document.title = entry.title + " · RSS 阅读";
  updateReadState();
  $("article-view").scrollTop = changed ? 0 : scrollTop;
  if (!desktop.matches) {
    window.scrollTo(0, changed ? 0 : scrollY);
    if (changed) $("article-title").focus({ preventScroll: true });
  }
}

function syncViews() {
  const reading = Boolean(state.activeArticle);
  const focused = desktop.matches && reading && state.focusMode;
  document.body.classList.toggle("reading-active", reading);
  document.body.classList.toggle("focus-mode", focused);
  $("workflow-navigation").hidden = reading && (!desktop.matches || focused);
  $("timeline-view").hidden = reading && (!desktop.matches || focused);
  $("feed-filters").hidden = !desktop.matches && !state.filtersOpen;
  $("toggle-workflows").setAttribute("aria-expanded", String(state.filtersOpen));
  $("article-view").hidden = !reading;
  $("detail-empty").hidden = !desktop.matches || reading;
  $("focus-article").setAttribute("aria-pressed", String(focused));
}

function setFocusMode(focused) {
  // Retain the visible paragraph while its measure changes between preview and focus.
  const scroller = $("article-view");
  const anchor = Array.from($("article-content").children).find((node) =>
    node.getBoundingClientRect().bottom > scroller.getBoundingClientRect().top + 90);
  const top = anchor?.getBoundingClientRect().top;
  const scrollTop = scroller.scrollTop;
  state.focusMode = focused;
  window.history.replaceState({ ...window.history.state, readerFocus: focused }, "");
  syncViews();
  scroller.scrollTop = scrollTop;
  if (anchor && scrollTop > 0) scroller.scrollTop += anchor.getBoundingClientRect().top - top;
  (focused ? $("back-to-list") : $("focus-article")).focus({ preventScroll: true });
}

function updateArticleNavigation() {
  const entries = filteredEntries();
  const index = entries.findIndex((entry) => entry.key === state.activeArticle?.key);
  $("previous-article").disabled = index <= 0;
  $("next-article").disabled = index < 0 || index >= entries.length - 1;
}

function switchArticle(offset) {
  const entries = filteredEntries();
  const index = entries.findIndex((entry) => entry.key === state.activeArticle?.key);
  if (index >= 0 && entries[index + offset]) openEntry(entries[index + offset]);
}

function showTimeline() {
  closeLightbox();
  const previous = state.activeArticle;
  state.activeArticle = null;
  state.focusMode = false;
  $("share-toast").hidden = true;
  $("reader-notice").hidden = true;
  syncViews();
  document.title = "阅读 · RSS Pipeline";
  updateReadState();
  if (previous && !desktop.matches) {
    window.scrollTo(0, state.listScrollY);
    Array.from($("article-list").children).find((row) => row.dataset.entry === previous.key)?.focus({ preventScroll: true });
  }
}

function routeFromHash() {
  const match = window.location.hash.match(/^#entry=(.*)$/);
  if (!match) return showTimeline();
  let key;
  try { key = decodeURIComponent(match[1]); }
  catch { return showUnavailableArticle(); }
  const entry = state.entries.find((candidate) => candidate.key === key);
  if (entry) {
    state.focusMode = Boolean(window.history.state?.readerFocus);
    return showArticle(entry);
  }
  showUnavailableArticle();
}

function showUnavailableArticle() {
  showTimeline();
  if (!state.loading) {
    $("reader-notice").textContent = "这篇文章暂时无法打开，可能已不在订阅中。请刷新重试，或从列表选择其他文章。";
    $("reader-notice").hidden = false;
  }
}

function openEntry(entry) {
  const reading = Boolean(state.activeArticle);
  if (!reading && !desktop.matches) state.listScrollY = window.scrollY;
  const method = desktop.matches || reading ? "replaceState" : "pushState";
  const readerBack = reading ? Boolean(window.history.state?.readerBack) : !desktop.matches;
  window.history[method]({ entry: entry.key, readerBack, readerFocus: state.focusMode }, "", "#entry=" + encodeURIComponent(entry.key));
  showArticle(entry);
}

async function fetchReader(url) {
  const response = await fetch(url, {
    cache: "no-store", credentials: "omit", signal: AbortSignal.timeout(12000),
  });
  if (!response.ok) throw new Error("订阅暂不可用");
  return response;
}

async function refreshFeeds() {
  if (state.loading) return;
  state.loading = true;
  $("refresh").disabled = true;
  $("refresh").setAttribute("aria-busy", "true");
  $("sync-status").textContent = "正在刷新";
  renderTimeline();
  try {
    const directoryResponse = await fetchReader("/reader/api/feeds");
    const feeds = await directoryResponse.json();
    if (!Array.isArray(feeds)) throw new Error("工作流列表暂不可用");
    state.feeds = feeds.filter((feed) => typeof feed.id === "string" && typeof feed.title === "string");
    state.directoryError = false;
    if (!state.feeds.some((feed) => feed.id === state.activeFeed)) state.activeFeed = "*";
    state.entries = state.entries.filter((entry) => state.feeds.some((feed) => feed.id === entry.workflowId));
    state.failures = 0;
    state.feedErrors.clear();
    state.pendingFeeds = new Set(state.feeds.map((feed) => feed.id));
    renderTimeline();
    // Independent subscriptions become readable as soon as they arrive. A stalled
    // source has a deadline and cannot keep the whole reader waiting indefinitely.
    const queue = [...state.feeds];
    const worker = async () => {
      while (queue.length) {
        const feed = queue.shift();
        try {
          const response = await fetchReader("/feeds/" + encodeURIComponent(feed.id) + ".xml");
          const entries = parseFeed(await response.text(), feed);
          state.entries = state.entries.filter((entry) => entry.workflowId !== feed.id).concat(entries);
        } catch {
          state.failures += 1;
          state.feedErrors.add(feed.id);
        } finally {
          state.pendingFeeds.delete(feed.id);
          renderTimeline();
        }
      }
    };
    await Promise.all(Array.from({ length: Math.min(4, queue.length) }, worker));
    $("sync-status").textContent = state.failures
      ? "部分订阅未能读取，可点击刷新重试"
      : "已更新 · " + new Date().toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
    state.loading = false;
    renderTimeline();
    if (window.location.hash.startsWith("#entry=")) routeFromHash();
  } catch {
    state.directoryError = true;
    $("sync-status").textContent = "工作流列表暂不可用，可点击刷新重试";
    if (state.entries.length === 0) state.failures += 1;
    state.loading = false;
    renderTimeline();
  } finally {
    state.loading = false;
    $("refresh").disabled = false;
    $("refresh").setAttribute("aria-busy", "false");
    $("article-list").setAttribute("aria-busy", "false");
  }
}

$("feed-filters").addEventListener("click", (event) => {
  const tab = event.target.closest("[data-feed]");
  if (!tab) return;
  state.activeFeed = tab.dataset.feed;
  state.filtersOpen = false;
  syncViews();
  $("reader-notice").hidden = true;
  if (state.activeArticle && !filteredEntries().some((entry) => entry.key === state.activeArticle.key)) {
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
    showTimeline();
  }
  renderTimeline();
  $("timeline-scroll").scrollTop = 0;
  if (!desktop.matches) $("toggle-workflows").focus({ preventScroll: true });
});

$("article-list").addEventListener("click", (event) => {
  const row = event.target.closest("[data-entry]");
  if (!row) return;
  const entry = state.entries.find((candidate) => candidate.key === row.dataset.entry);
  if (entry) openEntry(entry);
});

$("mark-workflow-read").addEventListener("click", markWorkflowRead);
$("undo-read").addEventListener("click", undoWorkflowRead);
$("undo-read-countdown").addEventListener("click", undoWorkflowRead);
document.addEventListener("visibilitychange", updateReadUndoCountdown);
window.addEventListener("pageshow", updateReadUndoCountdown);

$("back-to-list").addEventListener("click", () => {
  if (desktop.matches && state.focusMode) return setFocusMode(false);
  if (window.location.hash.startsWith("#entry=") && window.history.state?.readerBack) {
    window.history.back();
  } else {
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
    showTimeline();
  }
});

$("focus-article").addEventListener("click", () => setFocusMode(!state.focusMode));
$("toggle-workflows").addEventListener("click", () => {
  state.filtersOpen = !state.filtersOpen;
  syncViews();
});
$("refresh").addEventListener("click", refreshFeeds);
$("article-content").addEventListener("click", (event) => {
  const image = event.target.closest("img.image-preview")
    || event.target.closest("a[href]")?.querySelector("img.image-preview");
  if (!image || event.button || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  event.preventDefault();
  openLightbox(image);
});
$("article-content").addEventListener("keydown", (event) => {
  if (!event.target.matches("img.image-preview") || !["Enter", " "].includes(event.key)
      || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  event.preventDefault();
  openLightbox(event.target);
});
$("lightbox-close").addEventListener("click", closeLightbox);
$("image-lightbox").addEventListener("cancel", (event) => {
  event.preventDefault();
  closeLightbox();
});
$("image-lightbox").addEventListener("click", (event) => {
  if (!event.target.closest("button, #lightbox-image, #lightbox-caption")) closeLightbox();
});
$("lightbox-previous").addEventListener("click", () => showLightboxImage(lightbox.index - 1));
$("lightbox-next").addEventListener("click", () => showLightboxImage(lightbox.index + 1));
$("image-lightbox").addEventListener("keydown", (event) => {
  if (event.key === "Tab") {
    const buttons = Array.from($("image-lightbox").querySelectorAll("button"))
      .filter((button) => !button.disabled && button.getClientRects().length);
    const index = buttons.indexOf(document.activeElement);
    if (event.shiftKey ? index <= 0 : index === buttons.length - 1) {
      event.preventDefault();
      buttons[event.shiftKey ? buttons.length - 1 : 0].focus();
    }
    return;
  }
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  if (["ArrowLeft", "ArrowRight"].includes(event.key)) {
    event.preventDefault();
    showLightboxImage(lightbox.index + (event.key === "ArrowLeft" ? -1 : 1));
  }
});
$("lightbox-image").addEventListener("load", () => {
  if (!$("image-lightbox").open) return;
  $("lightbox-image").hidden = false;
  $("lightbox-status").hidden = true;
});
$("lightbox-image").addEventListener("error", () => {
  if (!$("image-lightbox").open) return;
  const original = lightbox.images[lightbox.index].image;
  const fallback = safeWebURL(original.currentSrc) || safeWebURL(original.getAttribute("src"));
  if (!lightbox.fallback && fallback && fallback !== $("lightbox-image").src) {
    lightbox.fallback = true;
    $("lightbox-image").src = fallback;
    return;
  }
  $("lightbox-image").hidden = true;
  $("lightbox-status").hidden = false;
  $("lightbox-status").textContent = "图片暂时无法加载，可切换其他图片或关闭后重试。";
});
$("share-article").addEventListener("click", shareArticle);
$("previous-article").addEventListener("click", () => switchArticle(-1));
$("next-article").addEventListener("click", () => switchArticle(1));
document.addEventListener("keydown", (event) => {
  if ($("image-lightbox").open || !desktop.matches || !state.activeArticle || event.defaultPrevented
      || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey
      || event.target.closest("input, textarea, select, [contenteditable], [role='textbox']")) return;
  const offset = event.key === "j" ? 1 : event.key === "k" ? -1 : 0;
  if (offset) {
    event.preventDefault();
    switchArticle(offset);
  }
});
desktop.addEventListener("change", syncViews);
window.addEventListener("popstate", routeFromHash);
window.addEventListener("hashchange", routeFromHash);
window.addEventListener("storage", (event) => {
  if (event.storageArea !== localStorage) return;
  if (event.key === null) pendingReadUndo?.snapshot.clear();
  else pendingReadUndo?.snapshot.delete(event.key);
  if (event.key === null || event.key.startsWith(STORAGE_PREFIX)) updateReadState();
});
readChannel?.addEventListener("message", (event) => {
  if (typeof event.data === "string") pendingReadUndo?.snapshot.delete(event.data);
});

$("feed-filters").addEventListener("scroll", updateFilterOverflow, { passive: true });
new ResizeObserver(updateFilterOverflow).observe($("feed-filters"));
new ResizeObserver(() => {
  document.documentElement.style.setProperty("--read-undo-height", $("read-undo-toast").getBoundingClientRect().height + "px");
}).observe($("read-undo-toast"));

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => navigator.serviceWorker.register("/reader/sw.js?v=20261207.10", { scope: "/reader" }).catch(() => {}));
}

syncViews();
refreshFeeds();
