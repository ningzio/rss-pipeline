const STORAGE_PREFIX = "rss-reader:read:v1:";
const ALLOWED_TAGS = new Set([
  "a", "abbr", "b", "blockquote", "br", "caption", "code", "dd", "del", "details",
  "div", "dl", "dt", "em", "figcaption", "figure", "h1", "h2", "h3", "h4", "h5",
  "h6", "hr", "i", "img", "kbd", "li", "mark", "ol", "p", "pre", "s", "samp",
  "small", "span", "strong", "sub", "summary", "sup", "table", "tbody", "td", "th",
  "thead", "tr", "u", "ul", "var",
]);
const DROP_CONTENT = new Set(["iframe", "object", "script", "style", "svg", "template"]);

const $ = (id) => document.getElementById(id);
const desktop = window.matchMedia("(min-width: 1024px)");
const state = {
  feeds: [],
  entries: [],
  activeFeed: "*",
  activeArticle: null,
  loading: false,
  failures: 0,
};

function readKey(entry) {
  const identity = entry.guid || entry.link || entry.title + ":" + (entry.published || "");
  return STORAGE_PREFIX + encodeURIComponent(entry.workflowId) + ":" + encodeURIComponent(identity);
}

function isRead(entry) {
  try { return localStorage.getItem(entry.readKey) === "1"; }
  catch { return false; }
}

function markRead(entry) {
  try { localStorage.setItem(entry.readKey, "1"); }
  catch { /* The timeline remains usable when browser storage is unavailable. */ }
}

function safeWebURL(value, base = window.location.href) {
  if (!value?.trim()) return "";
  try {
    const url = new URL(value, base);
    return ["http:", "https:"].includes(url.protocol) ? url.href : "";
  } catch { return ""; }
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
      };
      entry.key = JSON.stringify([feed.id, guid || link || entry.title + ":" + published]);
      entry.readKey = readKey(entry);
      return entry;
    });
}

function allowAttribute(name, value, base) {
  if (name === "href" || name === "src") return safeWebURL(value, base) || null;
  if (["alt", "title", "width", "height", "colspan", "rowspan"].includes(name)) return value;
  return null;
}

function setExternalLink(anchor) {
  anchor.setAttribute("target", "_blank");
  anchor.setAttribute("rel", "noopener noreferrer");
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
    anchor.textContent = label;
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
  }
  const linkifyChildren = linkify && !["a", "pre", "code", "kbd", "samp"].includes(tag);
  for (const child of node.childNodes) safe.append(copySafeNode(child, outputDocument, base, linkifyChildren));
  return safe;
}

function safeArticleFragment(markup, base) {
  const parsed = new DOMParser().parseFromString(markup || "", "text/html");
  const fragment = document.createDocumentFragment();
  for (const child of parsed.body.childNodes) fragment.append(copySafeNode(child, document, base));
  return fragment;
}

function getExcerpt(markup) {
  const parsed = new DOMParser().parseFromString(markup || "", "text/html");
  return (parsed.body.textContent || "").replace(/\s+/g, " ").trim();
}

function relativeTime(value) {
  const timestamp = Date.parse(value);
  if (!Number.isFinite(timestamp)) return "时间未知";
  const delta = timestamp - Date.now();
  const abs = Math.abs(delta);
  if (abs < 60_000) return "刚刚";
  const suffix = delta > 0 ? "后" : "前";
  if (abs < 3_600_000) return Math.floor(abs / 60_000) + "分钟" + suffix;
  if (abs < 86_400_000) return Math.floor(abs / 3_600_000) + "小时" + suffix;
  if (abs < 604_800_000) return Math.floor(abs / 86_400_000) + "天" + suffix;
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
  nav.replaceChildren();
  nav.append(makeFilter("*", "全部", unreadCount(state.entries)));
  for (const feed of state.feeds) {
    const entries = state.entries.filter((entry) => entry.workflowId === feed.id);
    nav.append(makeFilter(feed.id, feed.title, unreadCount(entries)));
  }
}

function makeFilter(id, label, unread) {
  const button = document.createElement("button");
  button.className = "filter-tab";
  button.type = "button";
  button.dataset.feed = id;
  button.setAttribute("aria-pressed", String(state.activeFeed === id));
  const name = document.createElement("span");
  name.textContent = label;
  const count = document.createElement("span");
  count.className = "filter-count" + (unread ? " has-unread" : "");
  count.textContent = String(unread);
  count.setAttribute("aria-label", unread + " 篇未读");
  button.append(name, count);
  return button;
}

function renderTimeline() {
  renderFilters();
  const entries = filteredEntries();
  const unread = unreadCount(entries);
  const active = state.feeds.find((feed) => feed.id === state.activeFeed);
  $("list-title").textContent = active ? active.title : "全部文章";
  $("unread-summary").textContent = unread + " 篇未读";
  $("mark-workflow-read").hidden = !active || unread === 0;
  const list = $("article-list");
  list.replaceChildren();
  for (const entry of entries) list.append(renderEntry(entry));
  list.setAttribute("aria-busy", String(state.loading));
  const empty = entries.length === 0 && !state.loading;
  $("empty-state").hidden = !empty;
  $("empty-title").textContent = state.failures && state.entries.length === 0 ? "订阅暂时不可用" : "暂时没有文章";
  $("empty-copy").textContent = state.failures && state.entries.length === 0
    ? "请稍后刷新；受保护的订阅无法从公开阅读页读取。"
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
    const count = tab.querySelector(".filter-count");
    count.textContent = String(unread);
    count.setAttribute("aria-label", unread + " 篇未读");
    count.classList.toggle("has-unread", unread > 0);
  }
  const unread = unreadCount(filteredEntries());
  $("unread-summary").textContent = unread + " 篇未读";
  $("mark-workflow-read").hidden = state.activeFeed === "*" || unread === 0;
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

  const excerpt = getExcerpt(entry.html);
  if (excerpt) {
    const summary = document.createElement("span");
    summary.className = "entry-excerpt";
    summary.textContent = excerpt;
    button.append(summary);
  }
  return button;
}

function showArticle(entry) {
  if (!entry) return showTimeline();
  state.activeArticle = entry;
  markRead(entry);
  $("article-source").textContent = sourceLabel(entry);
  const date = $("article-date");
  date.textContent = exactTime(entry.published);
  date.dateTime = Number.isFinite(Date.parse(entry.published)) ? new Date(entry.published).toISOString() : "";
  date.title = exactTime(entry.published);
  $("article-title").textContent = entry.title;
  $("article-content").replaceChildren(safeArticleFragment(entry.html, entry.baseURL));
  const original = $("original-link");
  if (entry.link) {
    original.href = entry.link;
    original.hidden = false;
  } else {
    original.removeAttribute("href");
    original.hidden = true;
  }
  syncViews();
  document.title = entry.title + " · RSS 阅读";
  updateReadState();
  $("article-view").scrollTop = 0;
  if (!desktop.matches) window.scrollTo(0, 0);
}

function syncViews() {
  $("timeline-view").hidden = !desktop.matches && Boolean(state.activeArticle);
  $("article-view").hidden = !state.activeArticle;
  $("detail-empty").hidden = !desktop.matches || Boolean(state.activeArticle);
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
  state.activeArticle = null;
  syncViews();
  document.title = "阅读 · RSS Pipeline";
  updateReadState();
}

function routeFromHash() {
  const match = window.location.hash.match(/^#entry=(.*)$/);
  if (!match) return showTimeline();
  let key;
  try { key = decodeURIComponent(match[1]); }
  catch { return showTimeline(); }
  const entry = state.entries.find((candidate) => candidate.key === key);
  return entry ? showArticle(entry) : showTimeline();
}

function openEntry(entry) {
  const method = desktop.matches ? "replaceState" : "pushState";
  window.history[method]({ entry: entry.key, readerBack: !desktop.matches }, "", "#entry=" + encodeURIComponent(entry.key));
  showArticle(entry);
}

async function refreshFeeds() {
  if (state.loading) return;
  state.loading = true;
  $("refresh").disabled = true;
  $("refresh").setAttribute("aria-busy", "true");
  $("sync-status").textContent = "正在刷新";
  renderTimeline();
  try {
    const directoryResponse = await fetch("/reader/api/feeds", { cache: "no-store", credentials: "omit" });
    if (!directoryResponse.ok) throw new Error("工作流列表暂不可用");
    const feeds = await directoryResponse.json();
    if (!Array.isArray(feeds)) throw new Error("工作流列表暂不可用");
    state.feeds = feeds.filter((feed) => typeof feed.id === "string" && typeof feed.title === "string");
    state.entries = [];
    state.failures = 0;
    for (const feed of state.feeds) {
      try {
        const response = await fetch("/feeds/" + encodeURIComponent(feed.id) + ".xml", {
          cache: "no-store", credentials: "omit",
        });
        if (!response.ok) throw new Error("订阅暂不可用");
        state.entries.push(...parseFeed(await response.text(), feed));
      } catch {
        state.failures += 1;
      }
    }
    $("sync-status").textContent = state.failures
      ? "部分订阅未能读取"
      : "已更新 · " + new Date().toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
    state.loading = false;
    renderTimeline();
    if (window.location.hash.startsWith("#entry=")) routeFromHash();
  } catch {
    $("sync-status").textContent = "工作流列表暂不可用";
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
  if (state.activeArticle && !filteredEntries().some((entry) => entry.key === state.activeArticle.key)) {
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
    showTimeline();
  }
  renderTimeline();
  $("timeline-scroll").scrollTop = 0;
});

$("article-list").addEventListener("click", (event) => {
  const row = event.target.closest("[data-entry]");
  if (!row) return;
  const entry = state.entries.find((candidate) => candidate.key === row.dataset.entry);
  if (entry) openEntry(entry);
});

$("mark-workflow-read").addEventListener("click", () => {
  if (state.activeFeed === "*") return;
  for (const entry of state.entries) if (entry.workflowId === state.activeFeed) markRead(entry);
  updateReadState();
});

$("back-to-list").addEventListener("click", () => {
  if (window.location.hash.startsWith("#entry=") && window.history.state?.readerBack) {
    window.history.back();
  } else {
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
    showTimeline();
  }
});

$("refresh").addEventListener("click", refreshFeeds);
$("previous-article").addEventListener("click", () => switchArticle(-1));
$("next-article").addEventListener("click", () => switchArticle(1));
document.addEventListener("keydown", (event) => {
  if (!desktop.matches || !state.activeArticle || event.defaultPrevented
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

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => navigator.serviceWorker.register("/reader/sw.js?v=20261206.8", { scope: "/reader" }).catch(() => {}));
}

syncViews();
refreshFeeds();
