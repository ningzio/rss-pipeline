import { configureAccount, initAccount, openLogin, showAccount, isAccountPath, takeReadingCheckpoint, finishReadingCheckpoint } from "./account.js?v=20261220.001";
import { createListMeta, createReaderChrome } from "./reader-chrome.js?v=20261220.001";
import { entryPath, parseReaderRoute, resolveEntry } from "./reader-routes.js?v=20261220.001";
import { createSocialRenderer } from "./reader-social.js?v=20261220.001";
import { createVideoPlayer, prepareVideoContent, readVideoDescriptor } from "./reader-video.js?v=20261220.001";
import { createAudioController } from "./reader-audio.js?v=20261220.001";
import { createMediaRenderer, setReaderImageSource } from "./reader-media.js?v=20261220.001";
import { createImageChrome } from "./reader-continuity.js?v=20261220.001";

import { readState } from "./read-state.js?v=20261220.001";
import { IdentityAdapter } from "./identity.js?v=20261220.001";
import { createReadScroll } from "./read-scroll.js?v=20261220.001";
import { mountReadChrome } from "./read-preferences.js?v=20261220.001";
import { mountReaderAI } from "./reader-ai.js?v=20261220.001";

const STORAGE_PREFIX = "rss-reader:read:v1:";
const NAV_PREFERENCE_KEY = "rss-reader:mobile-nav:v1";
const READ_UNDO_MS = 6000;
let pendingReadUndo = null;
let readUndoTimer;
let readUndoTicker;
let readUndoAnimation;
let readUndoStarting = false;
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
  img: new Set(["emoji", "wp-smiley"]),
};
const FULL_IMAGE_ATTRIBUTES = [
  "data-orig-file", "data-original", "data-full-url", "data-full-src", "data-full",
  "data-zoom-image",
];
const LARGE_IMAGE_ATTRIBUTES = ["data-large-file", "data-large-src", "data-large", "data-src", "data-lazy-src"];

const $ = (id) => document.getElementById(id);
const desktop = window.matchMedia("(min-width: 768px)");
const compactLandscapeRail = window.matchMedia("(min-width: 768px) and (max-height: 500px)");
const wide = window.matchMedia("(min-width: 1200px)");
const icon = (paths) => '<svg viewBox="0 0 20 20" aria-hidden="true">' + paths + '</svg>';
const VIEWS = [
  { id: "article", title: "文章", icon: icon('<path d="M10 4C7 2 4 2 2 3v13c3-1 5-1 8 1 3-2 5-2 8-1V3c-2-1-5-1-8 1Zm0 0v13"/>') },
  { id: "social", title: "社媒", icon: icon('<path d="M3 3h14v11H8l-5 4V3Zm3 4h8m-8 3h5"/>') },
  { id: "picture", title: "图片", icon: icon('<path d="M2 3h16v14H2zM2 14l5-5 4 4 3-3 4 4"/><circle cx="13" cy="7" r="1"/>') },
  { id: "video", title: "视频", icon: icon('<path d="M2 3h16v14H2zM8 6l5 4-5 4Z"/>') },
  { id: "podcast", title: "播客", icon: icon('<path d="M3 12V9a7 7 0 0 1 14 0v3M3 10H1v7h5v-7Zm14 0h2v7h-5v-7Z"/>') },
  { id: "notification", title: "通知", icon: icon('<path d="M8 17h4M10 2v2m-6 9 1-2V8a5 5 0 0 1 10 0v3l1 2v2H4Z"/>') },
];
const DEFAULT_MOBILE_VIEWS = VIEWS.map(view => view.id);
// Keep the local-calendar-day predicate consistent across all six reader views.
const TODAY_FILTER_VIEWS = new Set(["article", "social", "picture", "video", "podcast", "notification"]);
const state = {
  feeds: [],
  entries: [],
  renderedEntries: [],
  renderedTodayDay: "",
  activeView: "article",
  activeSource: "*",
  unreadOnly: false,
  todayOnly: false,
  sourceIndex: false,
  sourceQuery: "",
  navigationKeys: [],
  loaded: false,
  readerOpen: false,
  activeArticle: null,
  loading: false,
  failures: 0,
  feedErrors: new Set(),
  loadedFeeds: new Set(),
  pendingFeeds: new Set(),
  audioLoaded: false,
  directoryError: false,
  listScrollY: 0,
  baseSnapshot: null,
  exitPending: false,
  pendingSelection: null,
  restorePending: true,
  filtersOpen: false,
  mobileViews: [...DEFAULT_MOBILE_VIEWS],
};
let mobileNavDraft = null;
const lightbox = { images: [], index: 0, trigger: null, fallback: false, title: "" };
const social = createSocialRenderer({ safeFragment: safeArticleFragment, displayTitle, relativeTime, exactTime });
const media = createMediaRenderer({ safeFragment: safeArticleFragment, imageRoot: $("timeline-scroll"), title: displayTitle, source: sourceLabel, relativeTime, exactTime });
const imageChrome = createImageChrome($("image-lightbox"));
const audio = createAudioController({
  entries: () => state.entries,
  podcastActive: () => state.activeView === "podcast", isRead, title: displayTitle,
  source: sourceLabel, open: openEntry, login: () => openSettings(),
  makeEntry: (asset) => {
    const feed = state.feeds.find((feed) => feed.id === asset.workflow_id);
    if (!feed) return null;
    const entry = { workflowId: feed.id, workflowTitle: feed.title, sourceTitle: asset.source,
      sourceId: subscriptionIdentity(feed), view: normalizeView(feed.view), title: asset.title,
      guid: asset.guid, published: asset.published, timestamp: Date.parse(asset.published) || 0,
      link: safeWebURL(asset.link), baseURL: safeWebURL(asset.link) || location.href,
      html: "", excerpt: "", thumbnail: "", _audioOnly: true,
      key: JSON.stringify([feed.id, asset.guid]) };
    entry.readKey = readKey(entry);
    return entry;
  },
  changed: () => { renderTimeline(); },
});
const chrome = createReaderChrome({
  layer: $("reader-layer"), scroller: $("article-view"), tools: $("reader-tools"),
  backToTop: $("back-to-top"), close: $("close-reader"),
  isProtected: () => $("image-lightbox").open || $("audio-panel")?.open || !$("share-toast").hidden || shareBusy
    || !$("reader-ai-menu").hidden || !$("reader-ai-panel").hidden || !$("reader-ai-translation").hidden,
  isShort: () => !$("article-body-empty").hidden,
});
const listMeta = createListMeta({
  meta: $("list-meta"), scroller: $("timeline-scroll"), header: document.querySelector(".list-header"),
  isProtected: () => readUndoStarting || Boolean(pendingReadUndo) || state.filtersOpen,
});
let shareBusy = false;
let sidebarWidth = 248;
let settingsUI, settingsMount, settingsBookmark, settingsActive = false, settingsDepth = 0;
let preparationTimer;
let refreshAfterSettings = false, settingsReturnAuthorized = false, settingsDirtyBack = false;
let loadingScope = "", scopeController, scopeLoadPending = false;
let viewCounts = null, countRequest = null, countStatus = "idle", countErrorContext = null;
let countTimer, countIdle;
let countReadSignature;
let listRestore = null;

function createRequestController(parentSignal, timeoutMs) {
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (parentSignal?.aborted) abort();
  else parentSignal?.addEventListener("abort", abort, { once: true });
  const timeout = setTimeout(abort, timeoutMs);
  return {
    signal: controller.signal,
    dispose() {
      clearTimeout(timeout);
      parentSignal?.removeEventListener("abort", abort);
    },
  };
}

function countContext() {
  const identity = IdentityAdapter.current();
  return JSON.stringify([readState.namespace, identity.status === "authenticated" ? identity.subject : null]);
}

function menuCount(view, source = "*") {
  if (!countKnown(view)) return null;
  const value = viewCounts.views[view];
  const feed = source === "*" ? null : state.feeds.find(feed => subscriptionIdentity(feed) === source);
  const entries = source === "*" ? value.entries : value.entries.filter(item => item.feed_id === feed?.id);
  if (view === "podcast") return audio.navigationCount(entries);
  // Existing read-state owns anonymous reads, optimistic reads and the bulk
  // undo overlay. The server's canonical reads remain authoritative.
  const unread = entries.filter(item => !item.read && !isRead({
    workflowId: item.feed_id, guid: item.guid,
    readKey: readKey({ workflowId: item.feed_id, guid: item.guid }),
  })).length;
  return { total: entries.length, unread };
}

function localDateKey(value) {
  if (!(value instanceof Date) && typeof value !== "string") return "";
  if (typeof value === "string" && !value.trim()) return "";
  const date = value instanceof Date ? value : new Date(value);
  if (!Number.isFinite(date.getTime())) return "";
  return date.getFullYear() + "-" + String(date.getMonth() + 1).padStart(2, "0")
    + "-" + String(date.getDate()).padStart(2, "0");
}

function publishedOnLocalDay(entry, view, day) {
  if (viewCounts?.context !== countContext()) return false;
  const key = JSON.stringify([entry.workflowId, entry.guid]);
  const published = viewCounts.publicationByView[view]?.get(key);
  return typeof published === "string" && localDateKey(published) === day;
}

function countResult(view, source = "*", { today = false, unreadOnly = false } = {}) {
  if (!countKnown(view)) return null;
  const records = viewCounts.views[view].entries;
  const feed = source === "*" ? null : state.feeds.find(item => subscriptionIdentity(item) === source);
  const day = localDateKey(new Date());
  const scoped = records.filter(item => (source === "*" || item.feed_id === feed?.id)
    && (!today || !TODAY_FILTER_VIEWS.has(view) || localDateKey(item.published) === day));
  const unread = view === "podcast" ? audio.navigationCount(scoped).unread
    : scoped.filter(item => !item.read && !isRead({
      workflowId: item.feed_id, guid: item.guid,
      readKey: readKey({ workflowId: item.feed_id, guid: item.guid }),
    })).length;
  return { total: unreadOnly ? unread : scoped.length, unread };
}

function scheduleViewCounts(force = false) {
  if (!state.loaded || !force && viewCounts?.context === countContext() && countStatus === "ready") return;
  // A read may commit while an older snapshot is in flight. Invalidate that
  // request too. A previous failure remains visible until a snapshot succeeds.
  if (force) { countRequest?.controller.abort(); countRequest = null; }
  countStatus = "loading";
  renderFilters();
  if (countIdle !== undefined && window.cancelIdleCallback) window.cancelIdleCallback(countIdle);
  clearTimeout(countTimer);
  // Let the browser paint the current list first; never await counts in the
  // directory/XML loading path, or load another view to calculate them.
  if (window.requestIdleCallback) countIdle = window.requestIdleCallback(() => {
    countIdle = undefined;
    void refreshViewCounts(force);
  }, { timeout: 1800 });
  else countTimer = setTimeout(() => void refreshViewCounts(force), 0);
}

async function refreshViewCounts(force = false) {
  const context = countContext();
  if (!force && viewCounts?.context === context && countStatus === "ready") return;
  if (!force && countRequest?.context === context) return countRequest.promise;
  countRequest?.controller.abort();
  const controller = new AbortController();
  const identity = IdentityAdapter.current();
  const subject = identity.status === "authenticated" ? identity.subject : null;
  // Keep this lightweight snapshot ahead of the full-feed deadline. If both
  // requests time out together, feed completion can invalidate the visible
  // count error with a redundant refresh.
  const timedRequest = createRequestController(controller.signal, 10000);
  const request = { context, controller };
  countRequest = request;
  countStatus = "loading";
  renderFilters();
  request.promise = (async () => {
    try {
      const response = await fetch("/reader/api/view-counts", {
        credentials: "same-origin", cache: "no-store",
        headers: subject ? { "X-Reader-Subject": subject } : {},
        signal: timedRequest.signal,
      });
      if (!response.ok) throw new Error("计数暂不可用");
      const data = await response.json();
      if (data.subject !== subject || VIEWS.some(view => {
        const value = data.views?.[view.id];
        return !value || !Number.isInteger(value.total) || value.total < 0
          || !Number.isInteger(value.unread) || value.unread < 0 || value.unread > value.total
          || !Array.isArray(value.entries) || value.entries.length !== value.total
          || value.entries.some(item => typeof item.feed_id !== "string"
            || typeof item.guid !== "string" || typeof item.read !== "boolean");
      })) throw new Error("计数格式有误");
      if (countContext() !== context || countRequest !== request) return;
      const publicationByView = Object.fromEntries(VIEWS.map(view => [view.id,
        new Map(data.views[view.id].entries.map(item => [
          JSON.stringify([item.feed_id, item.guid]), item.published,
        ])),
      ]));
      viewCounts = { context, views: data.views, publicationByView };
      countStatus = "ready";
      countErrorContext = null;
    } catch {
      if (countContext() === context && countRequest === request) {
        countStatus = "error";
        countErrorContext = context;
      }
    } finally {
      timedRequest.dispose();
      if (countRequest === request) {
        countRequest = null;
        renderFilters();
        if (state.todayOnly && TODAY_FILTER_VIEWS.has(state.activeView)) renderTimeline();
      }
    }
  })();
  return request.promise;
}

async function openSettings(path = "/reader/settings", fromHistory = false) {
  if (!settingsActive) {
    readerAI.suspend();
    media.stop();
    clearTimeout(preparationTimer);
    settingsReturnAuthorized = false;
    saveReadingPosition();
    settingsBookmark = { url: location.href, history: history.state, list: snapshotList(),
      readerOpen: $("reader-layer").open, readTop: $("article-view").scrollTop,
      focus: document.activeElement };
    if ($("reader-layer").open) $("reader-layer").close();
    settingsActive = true;
    $("shell-root").inert = true;
    $("shell-root").hidden = true;
    $("settings-root").hidden = false;
    if (!fromHistory) {
      settingsDepth = 1;
      history.pushState({ settings: true, settingsDepth }, "", path);
    }
  }
  try {
    if (!settingsUI) {
      // Initial read-state readiness and history navigation can both reenter
      // while the settings module is loading. Mount its listeners only once.
      settingsMount ||= (async () => {
        const style = document.createElement("link");
        style.rel = "stylesheet";
        style.href = "/reader/assets/settings.css?v=20261220.001";
        document.head.append(style);
        const { mountSettings } = await import("./settings.js?v=20261220.001");
        if (!settingsActive) return;
        settingsUI = mountSettings($("settings-root"), {
          onReturn: (view) => {
            if (view && settingsBookmark) {
              settingsBookmark.readerOpen = false;
              settingsBookmark.list = { ...settingsBookmark.list, view, source:"*", sourceIndex:false, listTop:0, focusKey:null, anchor:null };
              state.readerOpen = false;
              state.activeArticle = null;
            }
            settingsReturnAuthorized = true;
            history.go(-Math.max(1, history.state?.settingsDepth || settingsDepth));
          },
          onNavigate: (next, { replace = false } = {}) => {
            if (!settingsActive || location.pathname + location.search + location.hash === next) return;
            if (replace) { history.replaceState(history.state, "", next); return; }
            settingsDepth = (history.state?.settingsDepth || settingsDepth) + 1;
            history.pushState({ settings: true, settingsDepth }, "", next);
          },
        });
      })().finally(() => { settingsMount = null; });
      await settingsMount;
      return;
    }
    await settingsUI.navigate(path);
  } catch {
    if (!settingsActive) return;
    $("settings-root").replaceChildren();
    const message = document.createElement("p");
    message.textContent = "设置暂时无法载入，请返回阅读后重试。";
    const back = document.createElement("button");
    back.textContent = "返回阅读";
    back.onclick = () => history.back();
    $("settings-root").append(message, back);
  }
}

function returnFromSettings() {
  settingsUI?.suspend?.();
  settingsActive = false;
  document.body.classList.remove("settings-active");
  $("settings-root").hidden = true;
  $("shell-root").hidden = false;
  $("shell-root").inert = false;
  const bookmark = settingsBookmark;
  if (bookmark) {
    if (!bookmark.readerOpen && state.readerOpen === false && location.pathname.startsWith("/reader/feeds/")) history.replaceState(history.state, "", baseURL());
    restoreList(bookmark.list);
    if (bookmark.readerOpen) {
      syncReaderPresentation();
      $("article-view").scrollTop = bookmark.readTop;
    }
    bookmark.focus?.focus({ preventScroll: true });
  }
  document.title = state.activeArticle && state.readerOpen
    ? state.activeArticle.title + " · 漫读" : "阅读 · 漫读";
  refreshAfterSettings = state.loading;
  void refreshFeeds();
}
let sidebarCollapsed = false;

function persistSidebar() {
  try { localStorage.setItem("rss-reader:sources:v1", JSON.stringify({ width: sidebarWidth, collapsed: sidebarCollapsed })); }
  catch { /* Navigation still works without persistence. */ }
}

function syncShell() {
  const continuity = true;
  document.body.dataset.view = state.activeView;
  document.body.classList.toggle("continuity", continuity);
  document.body.classList.toggle("source-index-open", continuity && state.sourceIndex);
  for (const meta of document.querySelectorAll('meta[name="theme-color"]')) {
    meta.content = meta.media ? (continuity ? "#1c1e1f" : "#252821") : (continuity ? "#f5f5f4" : "#f5f1e8");
  }
  const header = document.querySelector(".list-header");
  if (continuity && header.parentElement !== $("timeline-scroll")) $("timeline-scroll").prepend(header);
  if (!continuity && header.parentElement === $("timeline-scroll")) $("timeline-view").prepend(header);
  const overlay = !continuity && !wide.matches && state.filtersOpen;
  if (overlay) listMeta.show();
  document.body.classList.toggle("sources-collapsed", wide.matches ? sidebarCollapsed : !overlay);
  document.body.classList.toggle("sources-open", overlay);
  $("source-scrim").hidden = !overlay;
  $("expand-sources").setAttribute("aria-expanded", String(wide.matches ? !sidebarCollapsed : overlay));
  $("toggle-workflows").setAttribute("aria-expanded", String(overlay));
  const panel = $("workflow-navigation");
  if (overlay) {
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-modal", "true");
  } else {
    panel.removeAttribute("role");
    panel.removeAttribute("aria-modal");
  }
  for (const node of [$("timeline-view"), $("view-bottom"), document.querySelector(".rail"), $("toggle-workflows")]) {
    node.inert = overlay
      || (document.body.classList.contains("views-open") && node === $("timeline-view"))
      || (state.readerOpen && node === $("timeline-view"));
  }
  $("reader-layer").inert = overlay;
  $("reader-expand-sources").setAttribute("aria-expanded", String(wide.matches ? !sidebarCollapsed : overlay));
}

function selectList(view, source, resetSources = false) {
  readScroll.reset();
  if (state.readerOpen) {
    if (state.exitPending) return;
    state.pendingSelection = { view, source, resetSources };
    if (state.filtersOpen) syncSourceDrawer(false);
    closeReader();
    return;
  }
  listRestore = null;
  state.activeView = normalizeView(view);
  state.activeSource = source;
  state.sourceIndex = false;
  state.sourceQuery = "";
  $("continuity-source-search").value = "";
  closeViewPicker();
  $("reader-notice").hidden = true;
  renderTimeline();
  $("timeline-scroll").scrollTop = 0;
  listMeta.reset();
  if (resetSources) $("feed-filters").scrollTop = 0;
  history.replaceState({ ...history.state, readerVersion: 2, list: snapshotList() }, "");
  ensureScope();
}

function selectView(view) {
  selectList(view, "*", true);
}

function syncSourceDrawer(open) {
  const changed = state.filtersOpen !== open;
  state.filtersOpen = open;
  syncShell();
  if (!changed) return;
  if (open) $("feed-filters").querySelector('[aria-pressed="true"]')?.focus({ preventScroll: true });
  else (state.readerOpen ? $("reader-expand-sources") : desktop.matches ? $("expand-sources") : $("toggle-workflows")).focus({ preventScroll: true });
}

function openSources() {
  if (document.body.classList.contains("continuity") && !state.readerOpen) {
    if (state.sourceIndex) return history.back();
    listRestore = null;
    history.replaceState({ ...history.state, list: snapshotList() }, "");
    state.sourceIndex = true;
    state.sourceQuery = "";
    $("continuity-source-search").value = "";
    renderTimeline();
    $("timeline-scroll").scrollTop = 0;
    history.pushState({ readerVersion: 2, list: snapshotList() }, "");
    $("continuity-source-back").focus({ preventScroll: true });
    return;
  }
  if (state.filtersOpen || (state.readerOpen && !desktop.matches)) return;
  // The desktop reader already owns a history entry. Its temporary source
  // drawer closes locally so selecting a source needs just one history back.
  if (!state.readerOpen) history.pushState({ ...history.state, drawer: true }, "");
  syncSourceDrawer(true);
}

function closeSources() {
  if (!state.readerOpen && history.state?.drawer) history.back();
  else syncSourceDrawer(false);
}

function expandSources() {
  if (!wide.matches) return openSources();
  sidebarCollapsed = false;
  persistSidebar();
  syncShell();
  $("collapse-sources").focus({ preventScroll: true });
}

function collapseSources() {
  if (!wide.matches) return closeSources();
  sidebarCollapsed = true;
  persistSidebar();
  syncShell();
  (state.readerOpen ? $("reader-expand-sources") : $("expand-sources")).focus({ preventScroll: true });
}

function setSidebarWidth(width) {
  sidebarWidth = Math.max(200, Math.min(360, width));
  document.documentElement.style.setProperty("--source-width", sidebarWidth + "px");
  $("source-resizer").setAttribute("aria-valuenow", String(sidebarWidth));
}

function initializeShell() {
  try {
    const saved = JSON.parse(localStorage.getItem("rss-reader:sources:v1"));
    sidebarCollapsed = saved?.collapsed === true;
    if (Number.isFinite(saved?.width)) sidebarWidth = saved.width;
  } catch { /* Ignore unavailable or malformed preferences. */ }
  try {
    const saved = JSON.parse(localStorage.getItem(NAV_PREFERENCE_KEY));
    if (Array.isArray(saved?.views) && saved.views.length === VIEWS.length
        && new Set(saved.views).size === VIEWS.length
        && saved.views.every(id => VIEWS.some(view => view.id === id))) state.mobileViews = saved.views;
  } catch { /* Use the approved four-view defaults. */ }
  if (history.state?.list) {
    state.unreadOnly = Boolean(history.state.list.unreadOnly);
    state.todayOnly = Boolean(history.state.list.todayOnly);
    state.sourceIndex = Boolean(history.state.list.sourceIndex);
    state.sourceQuery = history.state.list.sourceQuery || "";
    $("continuity-source-search").value = state.sourceQuery;
    state.activeView = normalizeView(history.state.list.view);
    state.activeSource = history.state.list.source || "*";
  }
  setSidebarWidth(sidebarWidth);
  syncShell();
  const resizer = $("source-resizer");
  let drag = null;
  resizer.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    drag = { x: event.clientX, width: sidebarWidth };
    resizer.setPointerCapture(event.pointerId);
    document.body.classList.add("resizing-sources");
    event.preventDefault();
  });
  resizer.addEventListener("pointermove", (event) => {
    if (drag) setSidebarWidth(drag.width + event.clientX - drag.x);
  });
  for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) resizer.addEventListener(name, () => {
    if (!drag) return;
    drag = null;
    document.body.classList.remove("resizing-sources");
    persistSidebar();
  });
  resizer.addEventListener("keydown", (event) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    setSidebarWidth(event.key === "Home" ? 200 : event.key === "End" ? 360 : sidebarWidth + (event.key === "ArrowLeft" ? -8 : 8));
    persistSidebar();
  });
  document.addEventListener("keydown", (event) => {
    if (!state.filtersOpen || wide.matches) return;
    if (event.key === "Escape") { event.preventDefault(); closeSources(); }
    if (event.key === "Tab") {
      const buttons = Array.from($("workflow-navigation").querySelectorAll("button"));
      const current = buttons.indexOf(document.activeElement);
      if (event.shiftKey ? current <= 0 : current === buttons.length - 1) {
        event.preventDefault();
        buttons[event.shiftKey ? buttons.length - 1 : 0]?.focus();
      }
    }
  });
}

function readKey(entry) {
  const identity = entry.guid || entry.link || entry.title + ":" + (entry.published || "");
  return STORAGE_PREFIX + encodeURIComponent(entry.workflowId) + ":" + encodeURIComponent(identity);
}

function isRead(entry) { return readState.isRead(entry); }
function markRead(entry) { void readState.mark(entry); }

function restoreReadUndoFocus() {
  const markRead = $("mark-workflow-read");
  const target = $("image-lightbox").open ? $("lightbox-close") : state.readerOpen ? $("article-title")
    : !markRead.hidden && !markRead.disabled ? markRead
      : !$("toggle-workflows").hidden ? $("toggle-workflows") : $("timeline-heading");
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
  const remaining = readState.remaining(pendingReadUndo);
  if (remaining <= 0) { void readState.finishBulk(); return; }
  $("read-undo-seconds").textContent = String(Math.ceil(remaining / 1000));
}

function syncReadUndo() {
  if (readUndoStarting) return;
  const batch = readState.pending;
  if (!batch) { if (!$("read-undo-toast").hidden) { dismissReadUndo(); readScroll.reset(); } return; }
  if (pendingReadUndo?.id === batch.id) return;
  dismissReadUndo(); pendingReadUndo = batch; listMeta.show(); readScroll.reset();
  const countLabel = entryCountUnit(state.activeView);
  $("read-undo-message").textContent = "已将 " + batch.keys.length + " " + countLabel + "标为已读";
  moveUndoToast(); $("read-undo-toast").hidden = false;
  updateReadUndoCountdown();
  const remaining = readState.remaining(batch);
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
  readUndoAnimation = $("read-undo-progress").animate(
    [{ strokeDashoffset: 1 - remaining / READ_UNDO_MS }, { strokeDashoffset: 1 }],
    { duration: remaining, easing: reduced ? "steps(6, end)" : "linear", fill: "forwards" });
  readUndoTicker = setInterval(updateReadUndoCountdown, 100);
}

async function markWorkflowRead(event) {
  if (readUndoStarting) return;
  // Never apply a newly computed date filter to an older list. Refresh first
  // and require a fresh click when the rendered local day is stale.
  if (ensureCurrentTodayResults()) return;
  const entries = state.renderedEntries;
  readUndoStarting = true;
  dismissReadUndo();
  // The batch is durable only after asynchronous storage finishes. Show the
  // operation immediately so a hidden toast cannot imply it already expired.
  $("read-undo-message").textContent = "正在标记已读…";
  $("read-undo-seconds").textContent = "…";
  $("read-undo-toast").setAttribute("aria-busy", "true");
  for (const id of ["mark-workflow-read", "undo-read", "undo-read-countdown"]) $(id).disabled = true;
  listMeta.show(); moveUndoToast(); $("read-undo-toast").hidden = false;
  try {
    await readState.bulk(entries);
  } finally {
    readUndoStarting = false;
    $("read-undo-toast").removeAttribute("aria-busy");
    for (const id of ["undo-read", "undo-read-countdown"]) $(id).disabled = false;
    $("mark-workflow-read").disabled = !!readState.pendingSubject;
    syncReadUndo(); updateReadState();
  }
  if (event.detail === 0 && pendingReadUndo) $("undo-read").focus({ preventScroll: true });
}
async function undoWorkflowRead() { await readState.undo(); }

function safeWebURL(value, base = window.location.href) {
  if (!value?.trim()) return "";
  try {
    const url = new URL(value, base);
    return ["http:", "https:"].includes(url.protocol) ? url.href : "";
  } catch { return ""; }
}

function isWordPressEmojiURL(value) {
  if (!value) return false;
  const url = new URL(value);
  // Read-time compatibility for stored HTML whose emoji class was stripped.
  // Only WordPress's official PNG endpoint is identifiable without a marker;
  // size, alt text, arbitrary hosts and source styles never imply an emoji.
  return url.protocol === "https:" && url.host === "s.w.org" && !url.username && !url.password
    && !url.search && !url.hash
    && /^\/images\/core\/emoji\/[0-9]+(?:\.[0-9]+){1,2}\/72x72\/[0-9a-f]{2,6}(?:-[0-9a-f]{2,6})*\.png$/u.test(url.pathname);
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

function sourceImageURL(feed, sourceId) {
  const value = feed.source_images?.[sourceId];
  return typeof value === "string" ? safeWebURL(value) : "";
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
      const feedSourceId = sourceNode?.getAttribute("id") || "";
      const sourceURL = safeWebURL(sourceNode?.getAttribute("url"))
        || safeWebURL(childText(channel, "link")) || window.location.href;
      const guid = childText(item, "guid");
      const link = safeWebURL(childText(item, "link"), sourceURL);
      const published = childText(item, "pubDate");
      const content = firstChildText(item, ["encoded", "description"]);
      const video = readVideoDescriptor(item, link || sourceURL);
      const entry = {
        workflowId: feed.id,
        workflowTitle: feed.title,
        sourceTitle: sourceNode?.textContent?.trim() || "",
        sourceId: subscriptionIdentity(feed),
        feedSourceId,
        sourceImageURL: sourceImageURL(feed, feedSourceId),
        view: feed.view === "video" && !video ? "article" : normalizeView(feed.view),
        title: childText(item, "title") || "未命名文章",
        author: firstChildText(item, ["creator", "author"]),
        link,
        baseURL: link || sourceURL,
        guid,
        published,
        timestamp: Date.parse(published) || 0,
        html: content,
        excerpt: getExcerpt(content),
        thumbnail: video?.poster || getThumbnail(content, link || sourceURL),
        video,
      };
      entry.key = JSON.stringify([feed.id, guid || link || entry.title + ":" + published]);
      entry.readKey = readKey(entry);
      return entry;
    });
}

// A content preview is supplementary: reject declared avatars and keep unsafe URLs out.
function getThumbnail(markup, base) {
  const parsed = parseArticleContent(markup);
  for (const image of parsed.querySelectorAll("img")) {
    if (image.matches(".emoji, .wp-smiley")) continue;
    const width = Number(image.getAttribute("width"));
    const height = Number(image.getAttribute("height"));
    if ((width > 0 && width <= 96) || (height > 0 && height <= 96)) continue;
    const src = safeWebURL(image.getAttribute("src"), base) || fullImageSource(image, base);
    if (src && !isWordPressEmojiURL(src)
        && !/(?:^|[\/_.-])(?:avatar|emoji|icon)(?:[\/_.-]|$)/iu.test(new URL(src).pathname)) return src;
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
  if (tag === "img") {
    safe.setAttribute("loading", "lazy");
    safe.setAttribute("decoding", "async");
  }
  for (const name of node.classList) {
    if (STRUCTURAL_CLASSES[tag]?.has(name)) safe.classList.add(name);
  }
  for (const attr of node.attributes) {
    const value = allowAttribute(attr.name.toLowerCase(), attr.value, base);
    if (value === null) continue;
    if (tag === "img" && attr.name.toLowerCase() === "src") setReaderImageSource(safe, value);
    else safe.setAttribute(attr.name.toLowerCase(), value);
  }
  if (tag === "a" && safe.hasAttribute("href")) {
    setExternalLink(safe);
  }
  if (tag === "img") {
    const fullSource = fullImageSource(node, base);
    if (!safe.hasAttribute("src") && fullSource) setReaderImageSource(safe, fullSource);
    if (isWordPressEmojiURL(safe.getAttribute("src"))) safe.classList.add("emoji");
    if (fullSource && !safe.matches(".emoji, .wp-smiley")) safe.dataset.readerFullSrc = fullSource;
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

function parseArticleContent(markup) {
  // DOMParser keeps source markup inert (including source styles/scripts).
  // Inspect or copy this detached tree; never mount untrusted source nodes.
  return new DOMParser().parseFromString(markup || "", "text/html").body;
}

function safeArticleFragment(markup, base) {
  const parsed = parseArticleContent(markup);
  // Keep sanitized copies inert too, until a consumer mounts them for reading.
  const outputDocument = parsed.ownerDocument;
  const fragment = outputDocument.createDocumentFragment();
  for (const child of parsed.childNodes) fragment.append(copySafeNode(child, outputDocument, base));
  return fragment;
}

function prepareArticleLayout(content) {
  // Size the native table independently of its scroll port and the article column.
  for (const table of content.querySelectorAll("table")) {
    const viewport = document.createElement("div");
    viewport.className = "article-table";
    viewport.tabIndex = 0;
    const previousViewport = table.parentElement;
    if (previousViewport.childElementCount === 1 && previousViewport.tabIndex >= 0) {
      const label = previousViewport.getAttribute("aria-label");
      viewport.setAttribute("aria-label", label || "可横向滚动的表格");
      previousViewport.removeAttribute("tabindex");
      previousViewport.removeAttribute("aria-label");
    } else {
      viewport.setAttribute("aria-label", "可横向滚动的表格");
    }
    table.replaceWith(viewport);
    viewport.append(table);
  }
  // Only standalone, zoomable landscapes get a cropped preview. Use decoded
  // dimensions, never a feed's (possibly stale) width and height attributes.
  for (const image of content.querySelectorAll(":scope > img.image-preview")) {
    if (image.nextElementSibling?.matches(".image-caption")) continue;
    const sizePreview = () => {
      const ratio = image.naturalWidth / image.naturalHeight;
      if (image.naturalWidth >= 720 && ratio >= 1.5 && ratio <= 2) {
        image.classList.add("article-landscape");
      }
    };
    if (image.complete) sizePreview();
    else image.addEventListener("load", sizePreview, { once: true });
  }
}

function prepareArticleImages() {
  for (const image of $("article-content").querySelectorAll("img")) {
    if (image.matches(".emoji, .wp-smiley") || image.closest(".reader-video")) continue;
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
  imageChrome.show();
  lightbox.index = (index + lightbox.images.length) % lightbox.images.length;
  lightbox.fallback = false;
  const item = lightbox.images[lightbox.index];
  const image = $("lightbox-image");
  image.hidden = true;
  image.alt = item.alt ?? item.image.alt;
  $("lightbox-title").textContent = lightbox.title;
  $("lightbox-position").textContent = (lightbox.index + 1) + " / " + lightbox.images.length;
  $("lightbox-position").hidden = lightbox.images.length === 1;
  $("lightbox-caption").textContent = item.caption;
  if (history.state?.viewer || history.state?.timelineViewer) history.replaceState({ ...history.state, imageIndex: lightbox.index }, "");
  $("lightbox-navigation").hidden = lightbox.images.length < 2;
  $("lightbox-status").hidden = false;
  $("lightbox-status").textContent = "正在载入图片…";
  setReaderImageSource(image, item.src);
}

function collectLightboxImages() {
  return Array.from($("article-content").querySelectorAll("img.image-preview"), (image, index) => ({
    image,
    src: imageFileURL(image.closest("a[href]")?.href) || image.dataset.readerFullSrc,
    caption: image.closest("figure")?.querySelector("figcaption, caption")?.textContent.trim()
      || (image.parentElement?.nextElementSibling?.matches(".image-caption") ? image.parentElement.nextElementSibling.textContent.trim() : "")
      || image.alt.trim() || state.activeArticle.title + " · 图" + (index + 1),
  }));
}

function restoreLightbox(index) {
  if ($("image-lightbox").open) return;
  lightbox.images = collectLightboxImages();
  if (!lightbox.images.length) return;
  lightbox.title = state.activeArticle?.title || "";
  lightbox.trigger = lightbox.images[Math.min(index, lightbox.images.length - 1)].image;
  $("image-lightbox").dataset.entryView = state.activeArticle.view;
  showLightboxImage(index);
  document.documentElement.classList.add("image-lightbox-open");
  $("image-lightbox").showModal();
  imageChrome.reset();
  moveUndoToast();
}

function openLightbox(image) {
  const index = collectLightboxImages().findIndex((item) => item.image === image);
  if (index < 0 || $("image-lightbox").open) return;
  saveReadingPosition();
  history.pushState({ ...history.state, viewer: true, imageIndex: index }, "");
  restoreLightbox(index);
}

function restoreSocialLightbox(entry, index, trigger) {
  if ($("image-lightbox").open) return;
  const row = entryRow(entry.key);
  lightbox.images = entry.view === "picture" ? media.images(entry) : social.model(entry).images.map((item) => {
    const image = row?.querySelector('[data-social-image="' + item.index + '"] img') || document.createElement("img");
    image.alt = item.alt;
    image.dataset.readerFullSrc = item.src;
    return { image, src: item.src, caption: item.alt || "帖子图片，第 " + (item.index + 1) + " 张" };
  });
  if (!lightbox.images.length) return;
  lightbox.title = entry.title || "";
  lightbox.trigger = trigger || row?.querySelector('[data-picture-image], [data-social-image="' + index + '"]') || row;
  markRead(entry);
  updateReadState();
  $("image-lightbox").dataset.entryView = entry.view;
  showLightboxImage(index);
  document.documentElement.classList.add("image-lightbox-open");
  $("image-lightbox").showModal();
  imageChrome.reset();
  moveUndoToast();
}

function openSocialLightbox(entry, index, trigger) {
  const snapshot = snapshotList(entry.key);
  history.replaceState({ ...history.state, readerVersion: 2, list: snapshot }, "");
  history.pushState({ readerVersion: 2, list: snapshot, timelineViewer: entry.key, imageIndex: index }, "");
  restoreSocialLightbox(entry, index, trigger);
}

function disposeLightbox() {
  if (!$("image-lightbox").open) return;
  $("image-lightbox").close();
  imageChrome.reset();
  document.documentElement.classList.remove("image-lightbox-open");
  $("lightbox-image").removeAttribute("src");
  delete $("image-lightbox").dataset.entryView;
  if (lightbox.trigger?.isConnected) lightbox.trigger.focus({ preventScroll: true });
  lightbox.images = [];
  lightbox.trigger = null;
  lightbox.title = "";
  moveUndoToast();
}

function closeLightbox() {
  if (!$("image-lightbox").open || state.exitPending) return;
  if (history.state?.viewer || history.state?.timelineViewer) {
    state.exitPending = true;
    history.back();
  } else disposeLightbox();
}

function getExcerpt(markup) {
  const parsed = parseArticleContent(markup);
  parsed.querySelectorAll("script, style, template").forEach((node) => node.remove());
  parsed.querySelectorAll("p, div, h1, h2, h3, h4, h5, h6, li, br, hr, pre, tr, blockquote, figure, figcaption")
    .forEach((node) => { node.before(" "); node.after(" "); });
  return (parsed.textContent || "").replace(/\s+/g, " ").trim();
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

function normalizeView(value) {
  return VIEWS.some((view) => view.id === value) ? value : "article";
}

function sourceIdentity(feed, node) {
  const id = node?.getAttribute("id");
  if (id) return JSON.stringify([feed.id, id]);
  const title = node?.textContent?.trim() || "";
  const matches = (feed.sources || []).filter((source) => source.title === title);
  return JSON.stringify([feed.id, matches.length === 1 ? matches[0].id : "legacy:" + title]);
}

function subscriptionIdentity(feed) {
  return JSON.stringify([feed.id, "subscription:" + feed.subscriptionId]);
}

function routeFeedId() {
  const route = currentRoute();
  return route.kind === "entry" ? route.feedId
    : route.kind === "legacy" ? JSON.parse(route.key)[0] : null;
}

function scopeKey() {
  return JSON.stringify([routeFeedId(), state.activeView, state.activeSource]);
}

function scopeFeeds() {
  const target = routeFeedId();
  if (target) return state.feeds.filter((feed) => feed.id === target);
  return state.feeds.filter((feed) => (normalizeView(feed.view) === state.activeView
      || state.activeView === "podcast" && state.activeSource !== "*")
    && (state.activeSource === "*" || subscriptionIdentity(feed) === state.activeSource));
}

function readableFeed(feed) {
  return feed.status !== "invalid" && feed.status !== "preparing";
}

function countKnown(view) {
  return viewCounts?.context === countContext() && countErrorContext !== countContext()
    && Boolean(viewCounts.views[view]);
}

function unavailableCount() {
  return countErrorContext === countContext() ? "计数读取失败" : "未读数待读取";
}

function unreadUnit(view) {
  return view === "podcast" ? " 条未听完" : ["social", "video", "notification"].includes(view) ? " 条未读" : " 篇未读";
}

function entryCountUnit(view) {
  return { social: "条帖子", picture: "篇图文", video: "条视频", notification: "条通知" }[view] || "篇文章";
}

function renderUnreadSummary() {
  const value = countResult(state.activeView, state.activeSource, {
    today: state.todayOnly, unreadOnly: state.unreadOnly,
  });
  const label = value ? state.activeView === "notification"
    ? value.total + " " + entryCountUnit(state.activeView) + " · " + value.unread + unreadUnit(state.activeView)
    : value.unread + unreadUnit(state.activeView) : unavailableCount();
  $("unread-summary").textContent = label;
  $("continuity-summary").textContent = $("unread-summary").textContent;
}

function ensureScope() {
  if (settingsActive) return;
  if (state.loading) {
    if (loadingScope !== scopeKey()) {
      scopeLoadPending = true;
      scopeController?.abort();
    }
    return;
  }
  if (!state.loaded) return;
  if (scopeFeeds().some((feed) => readableFeed(feed) && !state.loadedFeeds.has(feed.id)
      && !state.feedErrors.has(feed.id)) || state.activeView === "podcast" && !state.audioLoaded) {
    void refreshFeeds({ directory: false, force: false });
  }
}

function reconcileSubscriptions() {
  const selected = state.feeds.find((feed) => subscriptionIdentity(feed) === state.activeSource);
  const articleFeed = state.activeArticle && state.feeds.find((feed) => feed.id === state.activeArticle.workflowId);
  const removedArticle = state.readerOpen && state.activeArticle && !articleFeed;
  const removedSource = state.activeSource !== "*" && !selected;
  if (removedSource || removedArticle) {
    state.activeSource = "*";
    if (state.baseSnapshot) state.baseSnapshot.source = "*";
    // Repair the current list entry as soon as the directory confirms removal.
    // The later source reconciliation already sees the all-sources selection.
    const list = { ...(history.state?.list || snapshotList()), source: "*" };
    history.replaceState({ ...history.state, list }, "");
    if (removedArticle) {
      // Keep the original reading view and finish at its directory. A removed
      // subscription cannot leave a stale hash or send Back into settings.
      history.replaceState({ readerVersion: 2, list: state.baseSnapshot || snapshotList() }, "", baseURL());
      state.navigationKeys = [];
      showTimeline();
    }
    $("reader-notice").textContent = "原订阅已移除。你可以从当前列表继续阅读。";
    $("reader-notice").hidden = false;
  }
  const target = articleFeed || selected;
  const currentArticle = state.entries.find((entry) => entry.key === state.activeArticle?.key);
  const targetView = currentArticle && articleFeed ? currentArticle.view
    : target?.view === "video" && state.activeView === "article"
      && viewEntries("article").some((entry) => entry.sourceId === state.activeSource) ? "article" : target?.view;
  if (target && state.activeView !== "podcast" && normalizeView(targetView) !== state.activeView) {
    state.activeView = normalizeView(targetView);
    if (state.baseSnapshot) state.baseSnapshot.view = state.activeView;
    const list = { ...(history.state?.list || snapshotList()), view: state.activeView, source: state.activeSource };
    history.replaceState({ ...history.state, list }, "");
    state.navigationKeys = state.entries.filter((entry) => entry.view === state.activeView
      && (state.activeSource === "*" || entry.sourceId === state.activeSource)).map((entry) => entry.key);
    $("reader-notice").textContent = "订阅的阅读样式已更改，已返回它所属的栏目。";
    $("reader-notice").hidden = false;
  }
  if (state.readerOpen) syncReaderNavigation();
}

function viewEntries(view = state.activeView) {
  if (view === "podcast") return audio.viewEntries(state.entries);
  return state.entries.filter((entry) => entry.view === view && (view !== "video" || entry.video));
}

function scopedEntries() {
  const entries = viewEntries().filter((entry) => state.activeSource === "*" || entry.sourceId === state.activeSource);
  return state.activeView === "podcast" ? entries : entries
    .sort((a, b) => b.timestamp - a.timestamp || a.title.localeCompare(b.title, "zh-CN"));
}

function filteredEntries(today = null) {
  let entries = scopedEntries();
  if (state.todayOnly && TODAY_FILTER_VIEWS.has(state.activeView)) {
    const day = today || localDateKey(new Date());
    entries = entries.filter(entry => publishedOnLocalDay(entry, state.activeView, day));
  }
  return state.unreadOnly && ["article", "social", "picture", "video", "notification"].includes(state.activeView)
    ? entries.filter(entry => !isRead(entry)) : entries;
}

function ensureCurrentTodayResults() {
  if (!state.todayOnly || !TODAY_FILTER_VIEWS.has(state.activeView)) return false;
  const today = localDateKey(new Date());
  if (state.renderedTodayDay === today) return false;
  renderTimeline();
  return true;
}

let todayRolloverTimer;
function scheduleTodayRollover() {
  clearTimeout(todayRolloverTimer);
  const now = new Date();
  const midnight = new Date(now);
  midnight.setHours(24, 0, 0, 0);
  todayRolloverTimer = setTimeout(() => {
    ensureCurrentTodayResults();
    scheduleTodayRollover();
  }, Math.max(1, midnight.getTime() - now.getTime()));
}
scheduleTodayRollover();

function renderMobileMore() {
  const pinned = new Set(state.mobileViews.slice(0, 4));
  const panel = $("mobile-more-views");
  panel.replaceChildren(...VIEWS.filter(view => !pinned.has(view.id)).map(view => {
    const source = $("view-bottom").querySelector('[data-view="' + view.id + '"]');
    const button = document.createElement("button");
    button.type = "button"; button.className = "mobile-more-view";
    button.dataset.view = view.id; button.setAttribute("aria-current", String(state.activeView === view.id));
    const visual = document.createElement("span"); visual.className = "mobile-more-icon"; visual.innerHTML = view.icon;
    const label = document.createElement("span"); label.textContent = view.title;
    const count = document.createElement("span"); count.className = "mobile-more-count";
    count.textContent = source?.dataset.countUnread || "0";
    button.append(visual, label, count);
    return button;
  }));
  const currentInMore = !pinned.has(state.activeView);
  const more = $("view-bottom").querySelector("#mobile-more-trigger");
  more?.classList.toggle("active", currentInMore);
  more?.setAttribute("aria-label", currentInMore
    ? "更多，当前视图为" + VIEWS.find(view => view.id === state.activeView).title
    : "更多视图");
}

function renderMobileNavEditor() {
  const order = mobileNavDraft || [...state.mobileViews];
  const list = $("mobile-nav-order");
  list.replaceChildren(...order.map((id, index) => {
    const view = VIEWS.find(item => item.id === id);
    const row = document.createElement("li");
    row.className = index < 4 ? "pinned" : "overflow";
    const name = document.createElement("span"); name.textContent = view.title;
    const position = document.createElement("small"); position.textContent = index < 4 ? "底栏第 " + (index + 1) + " 位" : "更多视图";
    const up = document.createElement("button"); up.type = "button"; up.textContent = "上移";
    up.setAttribute("aria-label", "上移" + view.title); up.disabled = index === 0;
    const down = document.createElement("button"); down.type = "button"; down.textContent = "下移";
    down.setAttribute("aria-label", "下移" + view.title); down.disabled = index === order.length - 1;
    up.addEventListener("click", () => {
      [mobileNavDraft[index - 1], mobileNavDraft[index]] = [mobileNavDraft[index], mobileNavDraft[index - 1]];
      renderMobileNavEditor(); $("mobile-nav-order").querySelectorAll("button")[Math.max(0, (index - 1) * 2 + 1)]?.focus();
    });
    down.addEventListener("click", () => {
      [mobileNavDraft[index + 1], mobileNavDraft[index]] = [mobileNavDraft[index], mobileNavDraft[index + 1]];
      renderMobileNavEditor(); $("mobile-nav-order").querySelectorAll("button")[(index + 1) * 2]?.focus();
    });
    row.append(name, position, up, down);
    return row;
  }));
}

function openMobileMore() {
  renderMobileMore();
  $("view-bottom").querySelector("#mobile-more-trigger")?.setAttribute("aria-expanded", "true");
  $("mobile-more").showModal();
  $("mobile-more").querySelector(".mobile-more-view")?.focus({ preventScroll: true });
}

function saveMobileViews() {
  const views = mobileNavDraft?.length === VIEWS.length ? [...mobileNavDraft] : [...DEFAULT_MOBILE_VIEWS];
  try { localStorage.setItem(NAV_PREFERENCE_KEY, JSON.stringify({ views })); }
  catch {
    const notice = $("reader-notice");
    notice.textContent = "无法保存本机底栏偏好，本次会话仍保留当前顺序。";
    notice.hidden = false;
  }
  state.mobileViews = views; mobileNavDraft = null;
  renderFilters();
}

function sourceMonogram(title, imageURL = "") {
  const mark = document.createElement("span");
  mark.className = "source-monogram";
  mark.setAttribute("aria-hidden", "true");
  mark.textContent = Array.from(title || "RSS").slice(0, 2).join("").toUpperCase();
  if (imageURL) {
    const image = document.createElement("img");
    image.alt = ""; image.src = imageURL; image.loading = "lazy"; image.decoding = "async";
    image.addEventListener("error", () => { mark.textContent = Array.from(title || "RSS").slice(0, 2).join("").toUpperCase(); }, { once: true });
    mark.replaceChildren(image);
  }
  return mark;
}

function renderSourceIndex() {
  const panel = $("continuity-source-index");
  panel.hidden = !state.sourceIndex;
  if (!state.sourceIndex) return;
  const viewSources = sourcesForView();
  const value = menuCount(state.activeView);
  const unit = unreadUnit(state.activeView);
  const failed = countErrorContext === countContext();
  const summary = $("continuity-source-summary");
  summary.textContent = viewSources.length + " 个来源"
    + (state.activeView === "notification" && viewSources.length <= 1
      ? ""
      : "，" + (value ? value.unread + unit : unavailableCount()));
  if (failed) {
    const retry = document.createElement("button");
    retry.type = "button"; retry.className = "text-button"; retry.textContent = "重试计数";
    retry.addEventListener("click", () => void refreshViewCounts(true));
    summary.append(" ", retry);
  }
  const searchField = $("continuity-source-search-field");
  searchField.hidden = state.activeView === "notification" && viewSources.length <= 1;
  if (searchField.hidden) {
    state.sourceQuery = "";
    $("continuity-source-search").value = "";
  }
  const sources = [{ id: "*", title: "全部来源" }, ...viewSources];
  const query = state.sourceQuery.toLocaleLowerCase();
  const rows = sources.filter(source => source.title.toLocaleLowerCase().includes(query));
  $("continuity-source-list").replaceChildren(...rows.map(source => {
    const value = menuCount(state.activeView, source.id);
    const row = document.createElement("button");
    row.type = "button"; row.className = "continuity-source-row"; row.dataset.source = source.id;
    row.classList.toggle("current", state.activeSource === source.id);
    row.setAttribute("aria-pressed", String(state.activeSource === source.id));
    row.append(sourceMonogram(source.title));
    const name = document.createElement("span"); name.className = "source-index-name"; name.textContent = source.title;
    const detail = document.createElement("span"); detail.className = "source-index-detail";
    detail.textContent = { preparing:"准备中", paused:"暂停中", invalid:"订阅失效" }[source.status]
      || (value ? value.total + " " + (state.activeView === "podcast" ? "条节目" : entryCountUnit(state.activeView))
        : failed ? "计数读取失败" : "待读取");
    name.append(detail);
    const count = document.createElement("span"); count.className = "source-index-count";
    const number = document.createElement("b"); number.textContent = value ? value.unread : "";
    count.append(number, value ? unit : failed ? " 计数读取失败" : " 待读取");
    row.append(name, count);
    const arrow = document.createElement("span"); arrow.innerHTML = icon('<path d="m8 4 6 6-6 6"/>'); row.append(arrow);
    return row;
  }));
  $("continuity-source-empty").hidden = rows.length > 0;
}

function closeViewPicker() {
  document.body.classList.remove("views-open");
  $("continuity-views").setAttribute("aria-expanded", "false");
  syncShell();
}

function sourceLabel(entry) {
  return entry.sourceTitle || "未标注来源";
}

function displayTitle(entry) {
  const prefix = entry.sourceTitle ? "[" + entry.sourceTitle + "] " : "";
  return prefix && entry.title.startsWith(prefix) ? entry.title.slice(prefix.length) : entry.title;
}

function sourcesForView() {
  const sources = new Map();
  for (const feed of state.feeds) {
    if (normalizeView(feed.view) !== state.activeView
        && !menuCount(state.activeView, subscriptionIdentity(feed))?.total
        && !(state.activeView === "podcast" && viewEntries().some((entry) => entry.workflowId === feed.id))) continue;
    const id = subscriptionIdentity(feed);
    sources.set(id, { id, title: feed.title, status: feed.status, workflowId: feed.id });
  }
  for (const entry of viewEntries()) {
    if (!sources.has(entry.sourceId)) sources.set(entry.sourceId, {
      id: entry.sourceId, title: sourceLabel(entry),
      workflowId: entry.workflowId, workflowTitle: entry.workflowTitle,
    });
  }
  return [...sources.values()];
}

function reconcileSourceSelection() {
  if (state.activeSource === "*" || sourcesForView().some((source) => source.id === state.activeSource)) return;
  if (state.activeView === "podcast" && !state.audioLoaded
      && state.feeds.some((feed) => subscriptionIdentity(feed) === state.activeSource)) return;
  // Only a completed directory/feed refresh can prove the selected source is
  // gone. Match the existing "全部" fallback in both filtering and history.
  state.activeSource = "*";
  $("timeline-scroll").scrollTop = 0;
  listMeta.reset();
  if (state.baseSnapshot) state.baseSnapshot = { ...state.baseSnapshot, source: "*", listTop: 0, focusKey: null, anchor: null };
  history.replaceState({ ...history.state, list: snapshotList() }, "");
}

function renderFilters() {
  for (const nav of [$("view-rail"), $("view-bottom")]) {
    const orderedViews = nav.id === "view-bottom"
      ? state.mobileViews.map(id => VIEWS.find(view => view.id === id)).filter(Boolean) : VIEWS;
    for (const [index, view] of orderedViews.entries()) {
      let button = nav.querySelector('[data-view="' + view.id + '"]');
      if (!button) {
        button = document.createElement("button");
        button.type = "button";
        button.className = nav.id === "view-rail" ? "rail-link" : "bottom-link";
        button.dataset.view = view.id;
        button.innerHTML = view.icon;
        const name = document.createElement("span");
        name.textContent = view.title;
        const count = document.createElement("span");
        count.className = "count";
        button.append(name, count);
        nav.append(button);
      }
      const value = menuCount(view.id);
      const countFailed = countErrorContext === countContext();
      button.querySelector(".count").textContent = value ? String(value.unread)
        : countFailed ? "—" : "…";
      button.dataset.countTotal = value ? value.total : "";
      button.dataset.countUnread = value ? value.unread : "";
      button.classList.toggle("active", state.activeView === view.id);
      button.setAttribute("aria-pressed", String(state.activeView === view.id));
      button.setAttribute("aria-label", view.title + "，" + (value
        ? value.unread + " 条未读" : countFailed
          ? "计数暂不可用" : "正在读取计数"));
      button.title = value ? "未读数" : countFailed ? "计数暂不可用，刷新后重试" : "正在读取计数";
      button.hidden = nav.id === "view-bottom" && index >= 4;
      if (nav.children[index] !== button) nav.insertBefore(button, nav.children[index] || null);
    }
    if (nav.id === "view-bottom") {
      let more = nav.querySelector("#mobile-more-trigger");
      if (!more) {
        more = document.createElement("button"); more.id = "mobile-more-trigger";
        more.type = "button"; more.className = "bottom-link bottom-more";
        more.innerHTML = '<svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="4" cy="10" r="1"/><circle cx="10" cy="10" r="1"/><circle cx="16" cy="10" r="1"/></svg><span>更多</span>';
        more.setAttribute("aria-haspopup", "dialog"); more.setAttribute("aria-controls", "mobile-more");
        more.addEventListener("click", () => openMobileMore());
      }
      more.setAttribute("aria-expanded", String($("mobile-more").open));
      nav.append(more);
    }
  }
  renderMobileMore();
  const sources = [{ id: "*", title: "全部" }, ...sourcesForView()];
  const nav = $("feed-filters");
  const existing = new Map(Array.from(nav.children, (node) => [node.dataset.source, node]));
  for (const [index, source] of sources.entries()) {
    const value = menuCount(state.activeView, source.id);
    let button = existing.get(source.id);
    if (!button) {
      button = document.createElement("button");
      button.type = "button";
      button.className = "source-row" + (source.id === "*" ? " all" : "");
      button.dataset.source = source.id;
      const name = document.createElement("span");
      name.className = "filter-name";
      const count = document.createElement("span");
      count.className = "count filter-count";
      button.append(name, count);
    }
    button.firstElementChild.textContent = source.title;
    const status = { preparing: "准备中", paused: "暂停中", invalid: "订阅失效（聚合已删除）" }[source.status];
    let statusLabel = button.querySelector(".source-state");
    if (!statusLabel) {
      statusLabel = document.createElement("small");
      statusLabel.className = "source-state";
      button.firstElementChild.after(statusLabel);
    }
    statusLabel.textContent = status || "";
    statusLabel.hidden = !status;
    button.dataset.status = source.status || "ready";
    button.title = source.title + (status ? " · " + status : "");
    button.lastElementChild.textContent = value ? value.unread : countErrorContext === countContext() ? "—" : "…";
    button.classList.toggle("current", state.activeSource === source.id);
    button.setAttribute("aria-pressed", String(state.activeSource === source.id));
    button.setAttribute("aria-label", button.title + "，" + (value
      ? value.unread + unreadUnit(state.activeView) : unavailableCount()));
    if (nav.children[index] !== button) nav.insertBefore(button, nav.children[index] || null);
  }
  for (const [id, node] of existing) if (!sources.some((source) => source.id === id)) node.remove();
  $("source-total").textContent = sources.length - 1;
  const selected = sources.find((source) => source.id === state.activeSource) || sources[0];
  const value = menuCount(state.activeView, state.activeSource);
  $("source-picker-name").textContent = document.body.classList.contains("continuity") && selected.id === "*" ? "全部来源" : selected.title;
  $("source-picker-count").textContent = document.body.classList.contains("continuity") ? selected.id === "*" ? sources.length - 1 : "" : value ? value.unread : "";
  $("source-picker-count").hidden = state.activeView === "notification" && sources.length <= 2;
  $("toggle-workflows").title = selected.title;
  $("toggle-workflows").setAttribute("aria-label", "选择来源：" + selected.title + "，"
    + (value ? value.unread + unreadUnit(state.activeView) : unavailableCount()));
  renderUnreadSummary();
  renderSourceIndex();
}

function renderTimeline() {
  const renderedDay = localDateKey(new Date());
  readScroll?.reset();
  syncShell();
  renderFilters();
  audio.renderFilters();
  const entries = filteredEntries(renderedDay);
  media.reconcile(entries, state.activeView);
  const view = VIEWS.find((view) => view.id === state.activeView);
  const sources = sourcesForView();
  const source = sources.find((source) => source.id === state.activeSource);
  const sourceMessage = {
    preparing: "第一次抓取正在进行，内容准备好后会自动出现。",
    paused: "暂停中，暂停前的内容仍可阅读。",
    invalid: "订阅失效：聚合已删除。已有内容仍可阅读，可在设置中移除此订阅。",
  }[source?.status];
  $("timeline-title").textContent = document.body.classList.contains("continuity") && source ? source.title : view.title;
  $("reader-topbar-view").textContent = view.title;
  $("list-title").textContent = source?.title || "全部" + view.title;
  $("list-keyboard-hint").textContent = state.activeView === "social"
    ? "Enter 打开帖子　J / K 切换帖子" : state.activeView === "notification"
      ? "Enter 打开通知　J / K 切换通知" : state.activeView === "picture"
        ? "Enter 打开图文　J / K 切换图文" : "Enter 打开文章　J / K 切换文章";
  $("list-keyboard-hint").hidden = state.activeView === "podcast";
  const unread = unreadCount(entries);
  $("mark-workflow-read").hidden = state.activeView === "podcast" || unread === 0;
  $("today-filter").hidden = state.sourceIndex || !TODAY_FILTER_VIEWS.has(state.activeView);
  $("today-filter").setAttribute("aria-pressed", String(state.todayOnly));
  $("today-filter").classList.toggle("active", state.todayOnly);
  $("toggle-workflows").setAttribute("aria-expanded", String(state.sourceIndex || state.filtersOpen));
  $("toggle-workflows").setAttribute("aria-controls", document.body.classList.contains("continuity") ? "continuity-source-index" : "workflow-navigation");
  for (const button of document.querySelectorAll("[data-read-filter]")) {
    const selected = (button.dataset.readFilter === "unread") === state.unreadOnly;
    button.setAttribute("aria-checked", String(selected));
    button.tabIndex = selected ? 0 : -1;
  }
  document.querySelector(".entry-filters").hidden = state.sourceIndex;
  document.querySelector(".entry-filters [role=radiogroup]").hidden = state.sourceIndex
    || state.activeView === "podcast";
  $("mark-workflow-read").hidden ||= state.sourceIndex;
  document.querySelector(".date-label").hidden = state.sourceIndex;
  const list = $("article-list");
  list.hidden = state.sourceIndex;
  const focusedKey = document.activeElement?.closest("[data-entry]")?.dataset.entry;
  const podcastFocus = state.activeView === "podcast"
    ? ["[data-audio-row-toggle]", ".podcast-title", ".audio-more > summary"]
      .find(selector => document.activeElement?.matches(selector)) : null;
  const scrollTop = $("timeline-scroll").scrollTop;
  const resumeFocused = document.activeElement?.closest("#continue-listening");
  const rows = entries.map(state.activeView === "podcast" ? audio.renderEntry : renderEntry);
  const continuation = state.activeView === "podcast" ? audio.renderContinuation(rows) : null;
  if (continuation) rows.unshift(continuation);
  list.replaceChildren(...rows);
  state.renderedEntries = entries.slice();
  state.renderedTodayDay = renderedDay;
  list.classList.toggle("legacy-list", !["article", "social", "podcast"].includes(state.activeView));
  list.classList.toggle("podcast-list", state.activeView === "podcast");
  list.classList.toggle("social-list", state.activeView === "social");
  for (const view of ["picture", "video", "notification"]) list.classList.toggle(view + "-list", state.activeView === view);
  $("continuity-source-back").lastChild.textContent = "返回" + view.title;
  scheduleSocialClamps();
  if (focusedKey) {
    const focusedRow = entryRow(focusedKey);
    (podcastFocus && focusedRow?.querySelector(podcastFocus) || focusedRow)?.focus({ preventScroll: true });
  }
  if (resumeFocused) (continuation?.querySelector("button") || $("timeline-scroll")).focus({ preventScroll: true });
  $("timeline-scroll").scrollTop = scrollTop;
  list.setAttribute("aria-busy", String(state.loading));
  const audioFailed = state.activeView === "podcast" && audio.catalogError();
  const failed = audioFailed || state.directoryError || sources.some((source) => state.feedErrors.has(source.workflowId)
    && (state.activeSource === "*" || source.id === state.activeSource));
  $("loading-state").hidden = entries.length > 0 || !state.loading;
  $("feed-status").hidden = !sourceMessage && !failed && !(state.loading && entries.length);
  $("feed-status").textContent = audioFailed ? "音频信息读取失败，请点击刷新重试。已显示的节目说明仍可查看。" : failed
    ? (entries.length ? (state.activeView === "podcast" ? "部分订阅读取失败，已保留可收听的节目。可点击刷新重试。"
      : "部分订阅读取失败，已保留可阅读的内容。可点击刷新重试。") : "订阅读取失败，请点击刷新重试。")
    : sourceMessage || (state.activeView === "podcast" ? "正在刷新播客，已显示的节目可以继续收听。" : state.activeView === "notification"
      ? "正在刷新，已显示的通知可以继续查看。" : state.activeView === "social"
        ? "正在刷新，已显示的帖子可以继续阅读。" : state.activeView === "picture"
          ? "正在刷新，已显示的图文可以继续阅读。" : "正在刷新，已显示的文章可以继续阅读。");
  const empty = !state.sourceIndex && !entries.length && !state.loading;
  $("empty-state").hidden = !empty;
  const noSources = !sources.length;
  $("empty-title").textContent = failed ? "订阅暂时不可用" : noSources ? "这里还没有订阅源" : source ? source.title + "暂时没有条目" : "暂时没有条目";
  $("empty-copy").textContent = sourceMessage || (failed ? "请点击刷新重试，已发布的内容会继续保留。"
    : noSources ? view.title + "视图尚未分配订阅源。现有内容仍可从对应的视图阅读。"
      : "当前公开订阅中还没有这个源的条目。新内容发布后会出现在这里。");
  if (!failed && !sourceMessage && state.activeView === "social") {
    $("empty-title").textContent = noSources ? "还没有社媒订阅" : "这里还没有帖子";
    $("empty-copy").textContent = noSources ? "这里可以阅读已发布的社媒来源。" : "新内容发布后会出现在这里，可以稍后刷新或切换来源。";
  }
  if (!failed && !sourceMessage && state.activeView === "podcast") {
    $("empty-title").textContent = "这里还没有可听的内容";
    $("empty-copy").textContent = "可以稍后刷新、切换来源，或调整类型和收听状态筛选。";
  }
  const unreadEmpty = document.body.classList.contains("continuity") && !failed && state.unreadOnly && scopedEntries().length && !entries.length;
  const unreadNoun = { social: "帖子", picture: "图文", video: "视频", notification: "通知" }[state.activeView] || "文章";
  if (unreadEmpty) {
    $("empty-title").textContent = ["social", "picture", "video", "notification"].includes(state.activeView) ? "没有未读" + unreadNoun : "未读已经读完";
    $("empty-copy").textContent = state.activeView === "video"
      ? "所有视频仍在这里，可以切回全部继续浏览。"
      : state.activeView === "notification" ? "所有通知仍在这里，可以切回全部继续查看。"
        : "所有" + unreadNoun + "仍在这里，可以切回全部继续阅读。";
  }
  const todayEmpty = !failed && !sourceMessage && state.todayOnly
    && TODAY_FILTER_VIEWS.has(state.activeView) && countKnown(state.activeView)
    && !entries.length && !state.loading && !noSources;
  if (todayEmpty) {
    const todayNoun = { social: "帖子", picture: "图文", video: "视频", podcast: "播客节目", notification: "通知" }[state.activeView] || "文章";
    $("empty-title").textContent = state.activeView === "podcast"
      ? "今天没有符合筛选的" + todayNoun
      : state.unreadOnly ? "今天没有符合条件的未读" + todayNoun
        : "今天还没有新的" + todayNoun;
    $("empty-copy").textContent = "可以查看全部历史" + todayNoun + "，或稍后刷新。";
  }
  $("empty-action").hidden = !todayEmpty && !unreadEmpty && (failed || (!noSources && !source)
    || (noSources && state.activeView === "article"));
  $("empty-action").textContent = todayEmpty ? "查看全部历史" + ({ social: "帖子", picture: "图文", video: "视频", podcast: "播客节目", notification: "通知" }[state.activeView] || "文章")
    : unreadEmpty ? "查看全部" + unreadNoun : noSources ? "查看文章" : "查看全部" + view.title;
  $("empty-action").dataset.action = todayEmpty || unreadEmpty ? "all-entries" : noSources ? "articles" : "all-sources";
  restoreListPosition();
}

function entryRow(key) {
  const row = Array.from($("article-list").children).find((row) => row.dataset.entry === key);
  return row?.querySelector(".entry") || row;
}

function updateEntryState(button, entry) {
  const read = isRead(entry);
  button.classList.toggle("read", read);
  button.classList.toggle("unread", !read);
  const info = entry.view === "social" ? social.model(entry) : null;
  button.setAttribute("aria-label", (read ? "已读：" : "未读：")
    + (info ? (info.author || "作者未提供") + "，" + (info.title || "帖子") : sourceLabel(entry) + "，" + displayTitle(entry)));
  const label = button.querySelector(".read-label");
  if (label) {
    label.replaceChildren();
    const mark = button.querySelector(".entry-read-mark");
    mark?.replaceChildren();
    if (read && entry.view !== "picture" && document.body.classList.contains("continuity")) {
      (mark || label).innerHTML = icon('<path d="m4 10 4 4 8-8"/>');
    }
    label.append(read ? "已读" : document.body.classList.contains("continuity") ? "未读" : "");
  }
  if (state.activeArticle?.key === entry.key) button.setAttribute("aria-current", "true");
  else button.removeAttribute("aria-current");
}

function updateReadState() {
  if (state.activeView === "podcast") { renderTimeline(); return; }
  if (!state.readerOpen && document.body.classList.contains("continuity") && (state.unreadOnly || state.sourceIndex)) {
    // The unread filter is a projection of read state. Rebuild it after a
    // read-state update so rows that just became read leave the list instead
    // of disagreeing with the zero-unread summary.
    renderTimeline(); return;
  }
  const scrollTop = $("timeline-scroll").scrollTop;
  const entriesByKey = new Map(state.entries.map((entry) => [entry.key, entry]));
  for (const button of $("article-list").children) {
    const entry = entriesByKey.get(button.dataset.entry);
    if (entry) updateEntryState(button.querySelector(".entry") || button, entry);
  }
  renderFilters();
  const unread = unreadCount(filteredEntries());
  $("mark-workflow-read").hidden = unread === 0 || state.sourceIndex;
  $("mark-workflow-read").disabled = readUndoStarting || !!readState.pendingSubject;
  // Read typography can resize rows; preserve position instead of treating
  // the browser's scroll anchoring adjustment as an upward gesture.
  $("timeline-scroll").scrollTop = scrollTop;
}

function renderEntry(entry) {
  if (entry.view === "picture" || entry.view === "video") {
    const row = media[entry.view](entry);
    updateEntryState(row, entry);
    return row;
  }
  if (entry.view === "social") {
    const row = social.render(entry);
    if (social.model(entry).fallback) row.dataset.socialFallback = "true";
    updateEntryState(row, entry);
    return row;
  }
  const button = document.createElement("button");
  button.type = "button";
  button.className = "entry";
  button.dataset.entry = entry.key;
  const meta = document.createElement("span");
  meta.className = "entry-meta";
  const source = document.createElement("span");
  source.className = "entry-source";
  const notification = entry.view === "notification";
  if (notification) {
    // RSS supplies no event subtype. The bell denotes the view only.
    const event = document.createElement("span");
    event.className = "entry-event";
    event.setAttribute("aria-hidden", "true");
    event.innerHTML = VIEWS.find(view => view.id === entry.view).icon;
    button.append(event);
  }
  const sourceName = document.createElement("span");
  sourceName.className = "entry-source-label";
  sourceName.textContent = sourceLabel(entry);
  sourceName.title = sourceName.textContent;
  if (!notification || entry.sourceImageURL) {
    source.append(sourceMonogram(sourceName.textContent, entry.sourceImageURL));
  }
  source.append(sourceName);
  const time = document.createElement("time");
  time.className = "entry-time";
  time.dateTime = Number.isFinite(Date.parse(entry.published)) ? new Date(entry.published).toISOString() : "";
  time.textContent = relativeTime(entry.published);
  time.title = exactTime(entry.published);
  const read = document.createElement("span");
  read.className = "read-label";
  meta.append(source, time, read);
  const title = document.createElement("span");
  title.className = "entry-title";
  const text = document.createElement("span");
  text.textContent = displayTitle(entry);
  title.append(text);
  const content = document.createElement("span");
  content.className = "entry-content";
  content.append(meta, title);
  if (entry.excerpt) {
    const summary = document.createElement("span");
    summary.className = "entry-excerpt";
    summary.textContent = entry.excerpt;
    content.append(summary);
  }
  button.append(content);
  if (entry.view === "article" && entry.thumbnail) {
    const image = document.createElement("img");
    image.className = "entry-thumbnail";
    image.alt = "";
    image.loading = "lazy";
    image.decoding = "async";
    image.addEventListener("error", () => image.remove(), { once: true });
    image.src = entry.thumbnail;
    button.append(image);
  }
  const mark = document.createElement("span");
  mark.className = "entry-read-mark";
  mark.setAttribute("aria-hidden", "true");
  button.append(mark);
  updateEntryState(button, entry);
  const wrapper = document.createElement("div");
  wrapper.className = notification ? "continuity-entry-row" : "entry-with-audio";
  wrapper.dataset.entry = entry.key;
  wrapper.tabIndex = -1;
  wrapper.append(button);
  return wrapper;
}

let shareToastTimer;

function showShareToast(message) {
  const toast = $("share-toast");
  clearTimeout(shareToastTimer);
  toast.textContent = message;
  toast.hidden = false;
  chrome.show();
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
  $("reader-layer").append(input);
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
  shareBusy = true;
  chrome.show();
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
      showShareToast("复制失败，请从「阅读原文」复制链接");
    }
  } finally {
    shareBusy = false;
    button.disabled = !state.activeArticle?.link;
    chrome.show();
    if (hadFocus && state.activeArticle?.key === entry.key && document.activeElement === document.body) {
      button.focus({ preventScroll: true });
    }
  }
}

function listAnchor(focusKey) {
  const scroller = $("timeline-scroll");
  if (state.sourceIndex || scroller.scrollTop === 0) return null;
  const viewport = scroller.getBoundingClientRect();
  const visible = (row) => {
    const rect = row.getBoundingClientRect();
    return rect.bottom > viewport.top && rect.top < viewport.bottom;
  };
  const focused = entryRow(focusKey);
  const row = focused && visible(focused) ? focused
    : Array.from($("article-list").children).find(visible);
  return row ? { key: row.dataset.entry, offset: row.getBoundingClientRect().top - viewport.top } : null;
}

function snapshotList(focusKey = document.activeElement?.closest("[data-entry]")?.dataset.entry || null) {
  return {
    view: state.activeView, source: state.activeSource, unreadOnly: state.unreadOnly, todayOnly: state.todayOnly,
    sourceIndex: state.sourceIndex, sourceQuery: state.sourceQuery,
    listTop: $("timeline-scroll").scrollTop, sourceTop: $("feed-filters").scrollTop,
    windowY: window.scrollY, focusKey, anchor: listAnchor(focusKey),
  };
}

function restoreListPosition() {
  const snapshot = listRestore;
  if (!snapshot) return;
  if (state.activeView !== snapshot.view || state.activeSource !== snapshot.source
      || state.unreadOnly !== Boolean(snapshot.unreadOnly) || state.sourceIndex !== Boolean(snapshot.sourceIndex)
      || state.todayOnly !== Boolean(snapshot.todayOnly)
      || state.sourceQuery !== (snapshot.sourceQuery || "")) {
    listRestore = null;
    return;
  }
  const scroller = $("timeline-scroll");
  const row = snapshot.anchor && entryRow(snapshot.anchor.key);
  // listTop is the numeric fallback for older history entries or a missing row.
  // The visible row owns the position when banners or later feeds change layout.
  scroller.scrollTop = row && Number.isFinite(snapshot.anchor.offset)
    ? scroller.scrollTop + row.getBoundingClientRect().top - scroller.getBoundingClientRect().top - snapshot.anchor.offset
    : Number(snapshot.listTop) || 0;
  if (state.readerOpen || hasEntryRoute() || !state.loaded || state.loading
      || scopeFeeds().some(feed => readableFeed(feed) && !state.loadedFeeds.has(feed.id) && !state.feedErrors.has(feed.id))) return;
  // Never replace a return bookmark with a partially loaded/clamped position.
  // Once its scope settles, history records the actual offset at that anchor.
  const settled = { ...snapshot, listTop: scroller.scrollTop, anchor: row ? listAnchor(snapshot.anchor.key) : null };
  state.baseSnapshot = settled;
  history.replaceState({ ...history.state, readerVersion: 2, list: settled }, "");
  listRestore = null;
}

function baseURL() { return "/reader" + location.search; }

function currentRoute() { return isAccountPath() ? { kind: "list" } : parseReaderRoute(location.pathname, location.hash); }

function hasEntryRoute() { return currentRoute().kind !== "list"; }

function saveReadingPosition() {
  if (settingsActive) return;
  if (!state.readerOpen || !history.state?.readerBack) return;
  history.replaceState({ ...history.state, readTop: $("article-view").scrollTop }, "");
}

function lockShell() {
  if (state.readerOpen) return;
  if (state.filtersOpen) syncSourceDrawer(false);
  state.readerOpen = true;
  state.listScrollY = window.scrollY;
  document.body.style.top = -state.listScrollY + "px";
  document.body.classList.add("reading-active");
  syncReaderPresentation();
  moveUndoToast();
}

function syncReaderPresentation() {
  syncShell();
  if (!state.readerOpen) return;
  const layer = $("reader-layer");
  const modal = !desktop.matches;
  const top = $("article-view").scrollTop;
  const back = $("back-to-list");
  if (layer.classList.contains("continuity-reader")) {
    if (back.parentElement !== $("reader-bar")) $("reader-bar").prepend(back);
  } else if (back.parentElement !== $("article-view")) $("article-view").prepend(back);
  const focus = layer.contains(document.activeElement) ? document.activeElement : null;
  $("shell-root").inert = modal;
  layer.setAttribute("aria-modal", String(modal));
  if (!layer.open || layer.matches(":modal") !== modal) {
    const viewer = $("image-lightbox");
    const viewerOpen = viewer.open;
    const viewerFocus = viewer.contains(document.activeElement) ? document.activeElement : $("lightbox-close");
    // Reopen the gallery last so it stays above a newly modal mobile reader.
    if (viewerOpen) viewer.close();
    if (layer.open) layer.close();
    if (modal) layer.showModal();
    else layer.show();
    if (viewerOpen) {
      viewer.showModal();
      viewerFocus.focus({ preventScroll: true });
    }
    $("article-view").scrollTop = top;
    if (!viewerOpen) focus?.focus({ preventScroll: true });
  }
}

function moveUndoToast() {
  const parent = $("image-lightbox").open ? $("image-lightbox") : state.readerOpen ? $("reader-layer") : document.body;
  parent.append($("read-undo-toast"));
  document.body.classList.toggle("has-read-undo", !$("read-undo-toast").hidden);
}

let videoPlayer = null;

function showArticle(entry) {
  media.stop();
  const changed = state.activeArticle?.key !== entry.key;
  const contentChanged = changed || state.activeArticle?.html !== entry.html || state.activeArticle?.view !== entry.view
    || JSON.stringify(state.activeArticle?.video) !== JSON.stringify(entry.video);
  if (contentChanged) { disposeLightbox(); videoPlayer?.dispose(); videoPlayer = null; }
  const restoreTop = changed ? Number(history.state?.readTop) || 0 : $("article-view").scrollTop;
  state.activeArticle = entry;
  $("reader-layer").classList.add("continuity-reader");
  lockShell();
  syncReaderPresentation();
  const isSocial = entry.view === "social";
  $("reader-context").textContent = (VIEWS.find(view => view.id === state.activeView)?.title || "文章") + " / " + (sourcesForView().find(source => source.id === state.activeSource)?.title || sourceLabel(entry));
  markRead(entry);
  const info = isSocial ? social.model(entry) : null;
  $("reader-layer").classList.toggle("reading-social", isSocial);
  $("social-reading-meta").hidden = !isSocial;
  $("social-reading-meta").replaceChildren(...(isSocial ? [social.byline(entry, true)] : []));
  $("article-title").classList.toggle("social-accessible-title", isSocial && !info.title);
  $("article-title").classList.toggle("community-reader-title", isSocial && Boolean(info.title));
  $("article-title").textContent = isSocial ? info.title || (info.author || "作者未提供") + "的帖子" : displayTitle(entry);
  const source = $("article-source");
  source.textContent = sourceLabel(entry);
  $("article-origin").replaceChildren(sourceMonogram(source.textContent, entry.sourceImageURL), source);
  $("article-author").textContent = entry.author && entry.author !== source.textContent ? entry.author : "";
  $("article-date").textContent = !$("reader-layer").classList.contains("continuity-reader") ? exactTime(entry.published) : Number.isFinite(Date.parse(entry.published))
    ? new Date(entry.published).toLocaleString("zh-CN", { month:"numeric", day:"numeric", hour:"2-digit", minute:"2-digit" }) : "时间未知";
  $("article-date").title = exactTime(entry.published);
  $("article-date").dateTime = Number.isFinite(Date.parse(entry.published)) ? new Date(entry.published).toISOString() : "";
  $("reading-meta").hidden = isSocial;
  $("reader-loading").hidden = true;
  const content = $("article-content");
  if (contentChanged) {
    content.replaceChildren(safeArticleFragment(entry.html, entry.baseURL));
    prepareVideoContent(content, entry.video, entry.link, entry.baseURL);
    if (isSocial) social.prepareReader(entry, content);
    if (entry.video) {
      videoPlayer = createVideoPlayer(entry.video, { title: displayTitle(entry), original: entry.link });
      if (videoPlayer) content.prepend(videoPlayer.element);
    }
    prepareArticleImages();
    content.classList.toggle("article-prose", entry.view === "article");
    if (entry.view === "article") prepareArticleLayout(content);
    for (const paragraph of content.querySelectorAll(":scope > p")) {
      if (paragraph.children.length === 1 && paragraph.firstElementChild.tagName === "STRONG"
          && ["AI 摘要", "AI 翻译", "原文"].includes(paragraph.textContent.trim())) paragraph.classList.add("content-label");
    }
  }
  const text = content.textContent;
  const cjk = (text.match(/[\u3400-\u9fff]/g) || []).length;
  const words = (text.replace(/[\u3400-\u9fff]/g, " ").match(/[\p{L}\p{N}]+/gu) || []).length;
  $("article-duration").textContent = "约 " + Math.max(1, Math.ceil(cjk / 400 + words / 200)) + " 分钟";
  const empty = !content.textContent.trim() && !content.querySelector("img[src], .reader-video");
  $("article-body-empty").hidden = !empty;
  $("article-body-empty").textContent = entry.link
    ? "这篇文章没有正文。订阅只提供了标题。可以前往原文继续阅读。"
    : "这篇文章没有正文。订阅只提供了标题，可返回列表继续阅读。";
  if (isSocial) $("article-body-empty").textContent = "这条帖子没有正文，可以前往原文继续阅读。";
  const original = $("original-link");
  original.setAttribute("aria-disabled", String(!entry.link));
  if (entry.link) original.href = entry.link;
  else original.removeAttribute("href");
  $("share-article").disabled = !entry.link;
  $("share-article").setAttribute("aria-label", entry.link ? "分享文章" : "分享不可用：没有原文链接");
  original.setAttribute("aria-label", entry.link ? "阅读原文" : "原文不可用：没有原文链接");
  if (changed) $("share-toast").hidden = true;
  $("reader-layer").classList.remove("loading");
  document.title = $("article-title").textContent + " · 漫读";
  updateReadState();
  chrome.ignoreScroll();
  $("article-view").scrollTop = restoreTop;
  audio.updateControls();
  syncReaderNavigation();
  if (changed) {
    $("article-title").focus({ preventScroll: true });
    chrome.reset();
  }
  readerAI.sync(entry);
}

function navigationEntries() {
  const entries = new Map([...state.entries, ...audio.extraEntries(state.entries)].map((entry) => [entry.key, entry]));
  return state.navigationKeys.map((key) => entries.get(key)).filter(Boolean);
}

function syncReaderNavigation() {
  const entries = navigationEntries();
  const index = entries.findIndex((entry) => entry.key === state.activeArticle?.key);
  $("reader-previous").disabled = index <= 0;
  $("reader-next").disabled = index < 0 || index >= entries.length - 1;
  const view = VIEWS.find((candidate) => candidate.id === state.activeView)?.title || "文章";
  $("reader-dock-position").textContent = index < 0
    ? "当前阅读集合"
    : `当前${view}集合 · ${index + 1} / ${entries.length}`;
}

function switchArticle(offset, keyboard = false) {
  const entries = navigationEntries();
  const index = entries.findIndex((entry) => entry.key === state.activeArticle?.key);
  if (index >= 0 && entries[index + offset]) openEntry(entries[index + offset], keyboard);
}

$("reader-previous").addEventListener("click", () => switchArticle(-1));
$("reader-next").addEventListener("click", () => switchArticle(1));

function restoreList(snapshot) {
  readScroll.reset();
  if (!snapshot) return;
  listRestore = snapshot;
  if (state.activeView !== snapshot.view || state.activeSource !== snapshot.source || state.unreadOnly !== Boolean(snapshot.unreadOnly)
      || state.todayOnly !== Boolean(snapshot.todayOnly)
      || state.sourceIndex !== Boolean(snapshot.sourceIndex) || state.sourceQuery !== (snapshot.sourceQuery || "")) {
    state.unreadOnly = Boolean(snapshot.unreadOnly);
    state.activeView = normalizeView(snapshot.view);
    state.todayOnly = Boolean(snapshot.todayOnly);
    state.activeSource = snapshot.source || "*";
    state.sourceIndex = Boolean(snapshot.sourceIndex);
    state.sourceQuery = snapshot.sourceQuery || "";
    $("continuity-source-search").value = state.sourceQuery;
    renderTimeline();
    ensureScope();
  }
  listMeta.reset();
  restoreListPosition();
  $("feed-filters").scrollTop = Number(snapshot.sourceTop) || 0;
  window.scrollTo(0, Number(snapshot.windowY) || 0);
}

function showTimeline() {
  const wasOpen = state.readerOpen;
  const selection = state.pendingSelection;
  state.pendingSelection = null;
  disposeLightbox();
  videoPlayer?.dispose();
  videoPlayer = null;
  state.activeArticle = null;
  readerAI.sync(null);
  state.readerOpen = false;
  state.exitPending = false;
  $("reader-layer").close();
  $("shell-root").inert = false;
  document.body.classList.remove("reading-active");
  document.body.style.top = "";
  $("share-toast").hidden = true;
  chrome.stop();
  moveUndoToast();
  document.title = "阅读 · 漫读";
  syncShell();
  audio.updateControls();
  if (wasOpen) {
    restoreList(state.baseSnapshot);
    for (const row of $("article-list").children) row.classList.toggle("returned", row.dataset.entry === state.baseSnapshot?.focusKey);
    (entryRow(state.baseSnapshot?.focusKey) || $("timeline-heading")).focus({ preventScroll: true });
    history.replaceState({ readerVersion: 2, list: listRestore || snapshotList(state.baseSnapshot?.focusKey) }, "");
  }
  updateReadState();
  if (selection) {
    selectList(selection.view, selection.source, selection.resetSources);
    const target = selection.resetSources
      ? $("view-rail").querySelector('[data-view="' + state.activeView + '"]')
      : Array.from($("feed-filters").children).find((node) => node.dataset.source === state.activeSource);
    target?.focus({ preventScroll: true });
  }
}

function ensureReaderHistory() {
  if (history.state?.readerVersion === 2 && history.state.readerBack) {
    state.baseSnapshot = history.state.list;
    return;
  }
  const url = location.pathname + location.search + location.hash;
  state.baseSnapshot = history.state?.list || snapshotList();
  history.replaceState({ readerVersion: 2, list: state.baseSnapshot }, "", baseURL());
  history.pushState({ readerVersion: 2, readerBack: true, readerDepth: 1, list: state.baseSnapshot, cold: true }, "", url);
}

function routeFromLocation(event) {
  if (isAccountPath()) return;
  if (location.pathname.startsWith("/reader/settings")) {
    settingsDepth = history.state?.settingsDepth || settingsDepth;
    if (settingsDirtyBack) {
      settingsDirtyBack = false;
      settingsUI?.returnReading?.();
      return;
    }
    void openSettings(location.pathname + location.search + location.hash, true);
    return;
  }
  if (settingsActive) {
    if (!settingsReturnAuthorized && settingsUI?.hasChanges?.()) {
      if (!settingsDirtyBack) { settingsDirtyBack = true; history.go(Math.max(1, settingsDepth)); }
      return;
    }
    returnFromSettings(); return;
  }
  if (event?.type === "popstate" || event?.type === "hashchange") {
    state.exitPending = false;
    ensureScope();
  }
  const route = currentRoute();
  if (route.kind === "list") {
    const viewerEntry = state.entries.find((entry) => entry.key === history.state?.timelineViewer);
    if (viewerEntry) {
      restoreList(history.state.list);
      restoreSocialLightbox(viewerEntry, history.state.imageIndex || 0);
      return;
    }
    if (!state.readerOpen) restoreList(history.state?.list);
    showTimeline();
    syncSourceDrawer(Boolean(history.state?.drawer));
    history.replaceState({ ...history.state, readerVersion: 2, list: listRestore || snapshotList(history.state?.list?.focusKey) }, "");
    ensureScope();
    return;
  }
  if (route.kind === "invalid") return unavailableEntry(true);
  ensureReaderHistory();
  const entry = resolveEntry([...state.entries, ...audio.extraEntries(state.entries)], route);
  if (!entry) return unavailableEntry(false);
  if (route.kind === "legacy") {
    const path = entryPath(entry);
    if (!path) return unavailableEntry(true);
    history.replaceState({ ...history.state, entry: entry.key }, "", path + location.search);
  }
  state.baseSnapshot = history.state?.list || state.baseSnapshot || snapshotList();
  if (!state.navigationKeys.length || history.state?.cold) {
    if (history.state?.cold) {
      state.activeView = entry.view;
      state.activeSource = "*";
      renderTimeline();
      state.baseSnapshot = { ...snapshotList(), focusKey: entry.key };
      history.replaceState({ ...history.state, list: state.baseSnapshot, cold: false }, "");
    } else restoreList(state.baseSnapshot);
    state.navigationKeys = filteredEntries().map((entry) => entry.key);
  }
  showArticle(entry);
  if (entry._audioOnly && !entry.html) audio.loadEntry(entry).then((loaded) => {
    if (state.readerOpen && state.activeArticle?.key === loaded.key) showArticle(loaded);
  }).catch(() => { showShareToast("正文暂时无法载入，音频仍可收听，也可以前往原文。"); });
  if (history.state?.viewer) restoreLightbox(history.state.imageIndex || 0);
  else if ($("image-lightbox").open) disposeLightbox();
}

function unavailableEntry(malformed) {
  if (!malformed && (state.loading || !state.loaded || state.failures || state.directoryError)) {
    $("reader-layer").classList.add("continuity-reader");
    lockShell();
    state.activeArticle = null;
    $("reader-layer").classList.add("loading");
    $("reader-layer").classList.remove("reading-social");
    $("social-reading-meta").hidden = true;
    $("article-title").classList.remove("social-accessible-title", "community-reader-title");
    $("article-title").textContent = state.loading || !state.loaded ? "正在打开这篇文章" : "暂时无法载入这篇文章";
    $("reader-loading-message").textContent = state.loading || !state.loaded ? "正在读取已发布的订阅，请稍候。" : "部分订阅读取失败。可以重试，或关闭阅读层继续浏览。";
    $("reader-loading").hidden = false;
    $("retry-entry").hidden = state.loading || !state.loaded;
    $("reading-meta").hidden = true;
    $("article-body-empty").hidden = true;
    $("article-content").replaceChildren();
    chrome.reset();
    $("article-title").focus({ preventScroll: true });
    return;
  }
  // Only a complete successful load (or a malformed identity) proves absence.
  if (state.exitPending) return;
  if (history.state?.readerBack) {
    state.exitPending = true;
    history.go(-(history.state.readerDepth || 1));
  } else {
    history.replaceState({ readerVersion: 2 }, "", baseURL());
    showTimeline();
  }
  $("reader-notice").textContent = "这篇文章已不在当前订阅中。你可以从列表继续阅读。";
  $("reader-notice").hidden = false;
}

function openEntry(entry, keyboard = false) {
  const path = entryPath(entry);
  if (!path) return unavailableEntry(true);
  const reading = state.readerOpen;
  if (reading) saveReadingPosition();
  if (!reading) {
    listRestore = null;
    state.baseSnapshot = snapshotList(entry.key);
    state.navigationKeys = filteredEntries().map((entry) => entry.key);
    history.replaceState({ readerVersion: 2, list: state.baseSnapshot }, "", baseURL());
  }
  history.pushState({
    readerVersion: 2, readerBack: true, readerDepth: reading ? (history.state?.readerDepth || 1) + 1 : 1,
    entry: entry.key, list: state.baseSnapshot, readTop: 0,
  }, "", path + location.search);
  showArticle(entry);
  if (!keyboard) chrome.show();
}

function closeReader() {
  if (state.exitPending) return;
  if ($("image-lightbox").open) return closeLightbox();
  saveReadingPosition();
  if (history.state?.readerBack) {
    state.exitPending = true;
    history.go(-(history.state.readerDepth || 1));
  } else {
    history.replaceState({ readerVersion: 2 }, "", baseURL());
    showTimeline();
  }
}

async function showOriginalQuote(entry, index) {
  const content = $("article-content");
  const quotes = Array.from(content.querySelectorAll(".social-reader-quote"))
    .filter((node) => !node.parentElement.closest(".social-reader-quote"));
  const original = Array.from(content.querySelectorAll(".content-label")).findLast((node) => node.textContent.trim() === "原文");
  const originals = original ? quotes.filter((node) => original.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING) : quotes;
  const target = originals[index];
  if (!target) return;
  const controller = new AbortController();
  let interrupted = false;
  for (const name of ["wheel", "touchstart", "keydown"]) $("article-view").addEventListener(name, () => { interrupted = true; }, { once: true, passive: true, signal: controller.signal });
  target.scrollIntoView({ block: "start" });
  saveReadingPosition();
  // Published translations can repeat media before the original. Their late
  // intrinsic sizes must not leave the requested quote outside the viewport.
  const preceding = Array.from(content.querySelectorAll("img, video[poster]"))
    .filter((node) => node.compareDocumentPosition(target) & Node.DOCUMENT_POSITION_FOLLOWING);
  await Promise.allSettled(preceding.map((node) => {
    if (node.tagName === "IMG") return node.decode();
    const poster = new Image();
    poster.src = node.poster;
    return poster.decode();
  }).concat(document.fonts.ready));
  requestAnimationFrame(() => {
    controller.abort();
    if (!interrupted && state.readerOpen && state.activeArticle?.key === entry.key && target.isConnected) {
      target.scrollIntoView({ block: "start" });
      saveReadingPosition();
    }
  });
}

async function fetchReader(url, signal, responseType = "text") {
  const timedRequest = createRequestController(signal, 12000);
  try {
    const response = await fetch(url, {
      cache: "no-store", credentials: "omit", signal: timedRequest.signal,
    });
    if (!response.ok) throw new Error("订阅暂不可用");
    return responseType === "json" ? await response.json() : await response.text();
  } finally {
    timedRequest.dispose();
  }
}

async function refreshDirectory() {
  const { subscriptions } = await fetchReader("/reader/api/subscriptions", undefined, "json");
  if (settingsActive) return;
  if (!Array.isArray(subscriptions)) throw new Error("订阅列表暂不可用");
  state.feeds = subscriptions.filter((feed) => typeof feed.id === "string" && typeof feed.title === "string")
    .map((feed) => ({ ...feed, subscriptionId: feed.id, id: feed.workflow_id || feed.id }));
  for (const feed of state.feeds) {
    const oldIds = (feed.source_ids || []).map((id) => JSON.stringify([feed.id, id]));
    let legacySource = false;
    try {
      const [workflowId, sourceId] = JSON.parse(state.activeSource);
      legacySource = workflowId === feed.id && typeof sourceId === "string"
        && !sourceId.startsWith("subscription:");
    } catch { /* The all-sources selection is intentionally not JSON. */ }
    if (oldIds.includes(state.activeSource) || legacySource) {
      const originalSource = state.activeSource;
      state.activeSource = subscriptionIdentity(feed);
      if (state.baseSnapshot?.source === originalSource) state.baseSnapshot.source = state.activeSource;
      if (history.state?.list?.source === originalSource) {
        history.replaceState({ ...history.state, list: { ...history.state.list, source: state.activeSource } }, "");
      }
    }
  }
  state.directoryError = false;

  state.entries = state.entries.filter((entry) => state.feeds.some((feed) => feed.id === entry.workflowId));
  state.loadedFeeds = new Set([...state.loadedFeeds].filter((id) => state.feeds.some((feed) => feed.id === id)));
  state.feedErrors = new Set([...state.feedErrors].filter((id) => state.feeds.some((feed) => feed.id === id)));
  state.entries = state.entries.map((entry) => {
    const feed = state.feeds.find((candidate) => candidate.id === entry.workflowId);
    return feed ? {
      ...entry,
      sourceId: subscriptionIdentity(feed),
      view: feed.view === "video" && !entry.video ? "article" : normalizeView(feed.view),
      workflowTitle: feed.title,
      sourceImageURL: sourceImageURL(feed, entry.feedSourceId),
    } : entry;
  });
  reconcileSubscriptions();
  reconcileSourceSelection();
}

async function refreshFeeds({ directory = true, force = true } = {}) {
  await readState.ready;
  if (state.loading || settingsActive) return;
  state.loading = true;
  loadingScope = scopeKey();
  const controller = new AbortController();
  scopeController = controller;
  $("refresh").disabled = true;
  $("refresh").setAttribute("aria-busy", "true");
  $("continuity-refresh").disabled = true;
  $("continuity-refresh").setAttribute("aria-busy", "true");
  $("continuity-refresh").setAttribute("aria-label", "正在刷新订阅");
  $("sync-status").textContent = "正在刷新";
  renderTimeline();
  try {
    if (directory) await refreshDirectory();
    if (settingsActive) return;
    state.loaded = true;
    loadingScope = scopeKey();
    const available = scopeFeeds().filter((feed) => readableFeed(feed)
      && (!state.loadedFeeds.has(feed.id) || force && feed.status !== "paused"));
    for (const feed of available) state.feedErrors.delete(feed.id);
    state.failures = scopeFeeds().filter((feed) => state.feedErrors.has(feed.id)).length;
    state.pendingFeeds = new Set(available.map((feed) => feed.id));
    renderTimeline();
    // Independent subscriptions become readable as soon as they arrive. A stalled
    // source has a deadline and cannot keep the whole reader waiting indefinitely.
    const queue = [...available];
    if (directory || !viewCounts || viewCounts.context !== countContext()) {
      scheduleViewCounts(Boolean(directory));
    }
    const worker = async () => {
      while (queue.length && !controller.signal.aborted) {
        const feed = queue.shift();
        try {
          const entries = parseFeed(await fetchReader(feed.url, controller.signal), feed);
          state.entries = state.entries.filter((entry) => entry.workflowId !== feed.id).concat(entries);
          state.loadedFeeds.add(feed.id);
        } catch {
          if (!controller.signal.aborted) {
            state.failures += 1;
            state.feedErrors.add(feed.id);
          }
        } finally {
          state.pendingFeeds.delete(feed.id);
          renderTimeline();
          if (hasEntryRoute()) routeFromLocation();
          void restoreAuthPosition();
        }
      }
    };
    await Promise.all(Array.from({ length: Math.min(4, queue.length) }, worker));
    if (controller.signal.aborted) return;
    $("sync-status").textContent = state.failures
      ? "部分订阅未能读取，可点击刷新重试"
      : "已更新 · " + new Date().toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
    state.loaded = true;
    reconcileSourceSelection();
    if (state.restorePending) {
      if (state.readerOpen) {
        state.navigationKeys = filteredEntries().map((entry) => entry.key);
        syncReaderNavigation();
      }
      state.restorePending = false;
    }
    renderTimeline();
    if (hasEntryRoute()) routeFromLocation();
    void restoreAuthPosition();
  } catch {
    state.directoryError = true;
    $("sync-status").textContent = "订阅列表暂不可用，可点击刷新重试";
    if (state.entries.length === 0) state.failures += 1;
    state.loading = false;
    state.loaded = true;
    if (state.restorePending) {
      if (state.readerOpen) {
        state.navigationKeys = filteredEntries().map((entry) => entry.key);
        syncReaderNavigation();
      }
      state.restorePending = false;
    }
    renderTimeline();
  } finally {
    await readState.configure(state.entries, state.feeds.map(feed => feed.id));
    // A resolved article link needs no audio catalog. An unresolved target may
    // be an audio projection outside the RSS window; preserve those deep links.
    const route = currentRoute();
    const missingTarget = routeFeedId() && state.feeds.some((feed) => feed.id === routeFeedId())
      && !resolveEntry([...state.entries, ...audio.extraEntries(state.entries)], route)
      && !state.failures && !state.directoryError;
    if (!controller.signal.aborted && (state.activeView === "podcast" || missingTarget)) {
      state.audioLoaded = await audio.refresh();
    }
    state.pendingFeeds.clear();
    state.loading = false;
    $("refresh").disabled = false;
    $("refresh").setAttribute("aria-busy", "false");
    $("continuity-refresh").disabled = false;
    $("continuity-refresh").setAttribute("aria-busy", "false");
    $("continuity-refresh").setAttribute("aria-label", "刷新订阅");
    $("article-list").setAttribute("aria-busy", "false");
    if (controller.signal.aborted) $("sync-status").textContent = "已切换到当前列表";
    renderTimeline();
    if (document.body.classList.contains("views-open")) {
      $("view-bottom").querySelector(".active")?.focus({ preventScroll: true });
    }
    if (scopeLoadPending) {
      scopeLoadPending = false;
      ensureScope();
    }
    if (hasEntryRoute()) routeFromLocation();
    void restoreAuthPosition();
    clearTimeout(preparationTimer);
    if (!settingsActive && (refreshAfterSettings || scopeFeeds().some((feed) => feed.status === "preparing"))) {
      preparationTimer = setTimeout(refreshFeeds, refreshAfterSettings ? 0 : 5000);
      refreshAfterSettings = false;
    }
  }
}

// Keep the single settings trigger next to the visible refresh button in tab order.
function placeSettingsTrigger() {
  const refresh = $(desktop.matches && !compactLandscapeRail.matches ? "reader-topbar-refresh" : "continuity-refresh");
  refresh.after(document.querySelector(".rail-settings"));
}
placeSettingsTrigger();
for (const control of document.querySelectorAll(".rail-settings, .mobile-settings")) {
  control.addEventListener("click", () => void openSettings());
}

$("continuity-refresh").addEventListener("click", () => $("refresh").click());
$("reader-topbar-refresh")?.addEventListener("click", () => $("refresh").click());
$("continuity-source-back").addEventListener("click", () => history.back());
$("continuity-source-list").addEventListener("click", event => {
  const row = event.target.closest("[data-source]");
  if (row) selectList(state.activeView, row.dataset.source);
});
$("continuity-source-search").addEventListener("input", event => {
  state.sourceQuery = event.target.value; renderSourceIndex();
  history.replaceState({ ...history.state, list: snapshotList() }, "");
});
function selectReadFilter(button) {
  state.unreadOnly = button.dataset.readFilter === "unread";
  renderTimeline(); $("timeline-scroll").scrollTop = 0;
  history.replaceState({ ...history.state, list: snapshotList() }, "");
}
$("today-filter").addEventListener("click", () => {
  if (!TODAY_FILTER_VIEWS.has(state.activeView)) return;
  state.todayOnly = !state.todayOnly;
  renderTimeline();
  $("timeline-scroll").scrollTop = 0;
  history.replaceState({ ...history.state, list: snapshotList() }, "");
});
for (const button of document.querySelectorAll("[data-read-filter]")) {
  button.addEventListener("click", () => selectReadFilter(button));
  button.addEventListener("keydown", event => {
    const buttons = Array.from(button.parentElement.querySelectorAll("[data-read-filter]"));
    const index = buttons.indexOf(button);
    let next;
    if (["ArrowRight", "ArrowDown"].includes(event.key)) next = (index + 1) % buttons.length;
    else if (["ArrowLeft", "ArrowUp"].includes(event.key)) next = (index - 1 + buttons.length) % buttons.length;
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = buttons.length - 1;
    else return;
    event.preventDefault();
    selectReadFilter(buttons[next]);
    buttons[next].focus({ preventScroll: true });
  });
}
$("continuity-views").addEventListener("click", () => {
  const open = !document.body.classList.contains("views-open");
  document.body.classList.toggle("views-open", open);
  $("continuity-views").setAttribute("aria-expanded", String(open));
  syncShell();
  if (open && (countErrorContext === countContext() || !viewCounts || viewCounts.context !== countContext())) {
    void refreshViewCounts();
  }
  if (open) $("view-bottom").querySelector(".active")?.focus({ preventScroll: true });
});
document.addEventListener("keydown", event => {
  if (!document.body.classList.contains("views-open") || settingsActive || event.defaultPrevented
      || event.target.closest("dialog[open]")) return;
  const buttons = Array.from($("view-bottom").querySelectorAll("button"));
  if (event.key === "Escape") {
    event.preventDefault();
    closeViewPicker();
    $("continuity-views").focus({ preventScroll: true });
    return;
  }
  if (event.key === "Tab") {
    const index = buttons.indexOf(document.activeElement);
    const destination = event.shiftKey ? (index <= 0 ? buttons.length - 1 : null)
      : (index < 0 || index === buttons.length - 1 ? 0 : null);
    if (destination !== null) { event.preventDefault(); buttons[destination].focus(); }
  }
});
$("feed-filters").addEventListener("click", (event) => {
  const button = event.target.closest("[data-source]");
  if (!button) return;
  selectList(state.activeView, button.dataset.source);
  if (state.filtersOpen) closeSources();
});
for (const nav of [$("view-rail"), $("view-bottom")]) nav.addEventListener("click", (event) => {
  const button = event.target.closest("[data-view]");
  if (button) selectView(button.dataset.view);
});
$("mobile-more-views").addEventListener("click", event => {
  const button = event.target.closest("[data-view]");
  if (!button) return;
  $("mobile-more").close();
  selectView(button.dataset.view);
});
$("mobile-more-close").addEventListener("click", () => $("mobile-more").close());
$("mobile-more").addEventListener("close", () => {
  $("view-bottom").querySelector("#mobile-more-trigger")?.setAttribute("aria-expanded", "false");
  $("view-bottom").querySelector("#mobile-more-trigger")?.focus({ preventScroll: true });
});
$("mobile-more").addEventListener("cancel", () => {
  $("view-bottom").querySelector("#mobile-more-trigger")?.setAttribute("aria-expanded", "false");
});
$("edit-mobile-nav").addEventListener("click", () => {
  mobileNavDraft = [...state.mobileViews]; renderMobileNavEditor();
  $("mobile-nav-editor").showModal();
  $("mobile-nav-order").querySelector("button:not(:disabled)")?.focus({ preventScroll: true });
});
$("mobile-nav-reset").addEventListener("click", () => {
  mobileNavDraft = [...DEFAULT_MOBILE_VIEWS]; renderMobileNavEditor();
  $("mobile-nav-order").querySelector("button:not(:disabled)")?.focus({ preventScroll: true });
});
$("mobile-nav-cancel").addEventListener("click", () => {
  mobileNavDraft = null; $("mobile-nav-editor").close();
});
$("mobile-nav-editor").addEventListener("cancel", () => { mobileNavDraft = null; });
$("mobile-nav-save").addEventListener("click", () => {
  saveMobileViews(); $("mobile-nav-editor").close();
  if ($("mobile-more").open) $("mobile-more").close();
});
$("empty-action").addEventListener("click", () => {
  if ($("empty-action").dataset.action === "all-entries") {
    state.unreadOnly = false; state.todayOnly = false; selectList(state.activeView, state.activeSource); return;
  }
  if ($("empty-action").dataset.action === "articles") selectView("article");
  else selectList(state.activeView, "*");
});

$("article-list").addEventListener("click", (event) => {
  if (state.activeView === "podcast") return;
  const row = event.target.closest("[data-entry]");
  if (!row) return;
  const entry = state.entries.find((candidate) => candidate.key === row.dataset.entry);
  if (!entry) return;
  if (entry.view === "video" && event.target.closest("a, .video-inline")) return;
  if (entry.view === "picture" && event.target.closest("[data-picture-image]") && media.images(entry).length) {
    return openSocialLightbox(entry, 0, event.target.closest("[data-picture-image]"));
  }
  if (entry.view === "social") {
    if (event.target.closest("a[href]")) return;
    if (event.button || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const image = event.target.closest("[data-social-image]");
    if (image) return openSocialLightbox(entry, Number(image.dataset.socialImage), image);
    if (!window.getSelection().isCollapsed) return;
    const quote = event.target.closest(".social-more-quote");
    openEntry(entry);
    if (quote) showOriginalQuote(entry, Number(quote.dataset.quoteIndex));
    return;
  }
  openEntry(entry);
});

$("article-list").addEventListener("keydown", (event) => {
  if (!event.target.matches(".social-entry") || !["Enter", " "].includes(event.key)) return;
  event.preventDefault();
  const entry = state.entries.find((entry) => entry.key === event.target.dataset.entry);
  if (entry) openEntry(entry, true);
});

let socialClampFrame;
function scheduleSocialClamps() {
  cancelAnimationFrame(socialClampFrame);
  socialClampFrame = requestAnimationFrame(() => social.updateClamps($("article-list")));
}
new ResizeObserver(scheduleSocialClamps).observe($("article-list"));
document.fonts.ready.then(scheduleSocialClamps);

$("mark-workflow-read").addEventListener("click", markWorkflowRead);
$("undo-read").addEventListener("click", undoWorkflowRead);
$("undo-read-countdown").addEventListener("click", undoWorkflowRead);
document.addEventListener("visibilitychange", () => {
  ensureCurrentTodayResults();
  updateReadUndoCountdown();
});
window.addEventListener("pageshow", () => {
  ensureCurrentTodayResults();
  updateReadUndoCountdown();
});

$("back-to-list").addEventListener("click", closeReader);
$("close-reader").addEventListener("click", closeReader);
$("reader-layer").addEventListener("cancel", (event) => {
  if (readerAI.closeTopLayer()) { event.preventDefault(); return; }
  event.preventDefault(); if (!chrome.escape()) closeReader();
});
$("reader-layer").addEventListener("keydown", (event) => {
  if (event.key !== "Tab" || desktop.matches) return;
  const targets = Array.from($("reader-layer").querySelectorAll("button, a[href], [tabindex='0']"))
    .filter((node) => !node.disabled && !node.closest("[inert]") && node.getClientRects().length
      && getComputedStyle(node).visibility !== "hidden");
  if (!targets.length) return;
  const index = targets.indexOf(document.activeElement);
  if (event.shiftKey ? index <= 0 : index === targets.length - 1) {
    event.preventDefault();
    targets[event.shiftKey ? targets.length - 1 : 0].focus({ preventScroll: true });
  }
});
$("toggle-workflows").addEventListener("click", openSources);
$("expand-sources").addEventListener("click", expandSources);
$("reader-expand-sources").addEventListener("click", expandSources);
$("collapse-sources").addEventListener("click", collapseSources);
$("source-scrim").addEventListener("click", closeSources);
$("retry-entry").addEventListener("click", refreshFeeds);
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
  if (!event.target.closest("button, #lightbox-caption")) imageChrome.show();
});
$("lightbox-previous").addEventListener("click", () => showLightboxImage(lightbox.index - 1));
$("lightbox-next").addEventListener("click", () => showLightboxImage(lightbox.index + 1));
$("image-lightbox").addEventListener("keydown", (event) => {
  imageChrome.show();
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
  const item = lightbox.images[lightbox.index];
  const fallback = safeWebURL(item.preview) || safeWebURL(item.image?.currentSrc)
    || safeWebURL(item.image?.getAttribute("src"));
  if (!lightbox.fallback && fallback && fallback !== $("lightbox-image").src) {
    lightbox.fallback = true;
    setReaderImageSource($("lightbox-image"), fallback);
    return;
  }
  $("lightbox-image").hidden = true;
  $("lightbox-status").hidden = false;
  $("lightbox-status").textContent = "图片暂时无法加载，可切换其他图片或关闭后重试。";
});
let swipeStart = null;
$("image-lightbox").addEventListener("pointerdown", (event) => {
  if (event.pointerType !== "touch" || !event.isPrimary || event.clientX <= 20 || event.clientX >= innerWidth - 20) { swipeStart = null; return; }
  swipeStart = { x: event.clientX, y: event.clientY };
});
$("image-lightbox").addEventListener("pointerup", (event) => {
  if (!swipeStart) return;
  const dx = event.clientX - swipeStart.x, dy = event.clientY - swipeStart.y;
  swipeStart = null;
  if (lightbox.images.length > 1 && Math.abs(dx) >= 48 && Math.abs(dx) > Math.abs(dy) * 1.5) showLightboxImage(lightbox.index + (dx < 0 ? 1 : -1));
});
$("image-lightbox").addEventListener("pointercancel", () => { swipeStart = null; });
$("original-link").addEventListener("click", (event) => {
  if ($("original-link").getAttribute("aria-disabled") === "true") event.preventDefault();
});
$("share-article").addEventListener("click", shareArticle);

const readerAI = mountReaderAI({
  trigger: $("reader-ai"),
  menu: $("reader-ai-menu"),
  summaryAction: $("reader-ai-summary"),
  translationAction: $("reader-ai-translation-action"),
  resumeSummary: $("reader-ai-resume-summary"),
  resumeTranslation: $("reader-ai-resume-translation"),
  panel: $("reader-ai-panel"),
  panelClose: $("reader-ai-panel-close"),
  summaryStatus: $("reader-ai-summary-status"),
  summaryWaiting: $("reader-ai-summary-waiting"),
  summaryCopy: $("reader-ai-summary-copy"),
  summaryError: $("reader-ai-summary-error"),
  summaryRetry: $("reader-ai-summary-retry"),
  summaryCancel: $("reader-ai-summary-cancel"),
  copyButton: $("reader-ai-copy"),
  translation: $("reader-ai-translation"),
  translationHeading: $("reader-ai-translation-heading"),
  translationClose: $("reader-ai-translation-close"),
  translationCancel: $("reader-ai-translation-cancel"),
  translationState: $("reader-ai-translation-state"),
  translationError: $("reader-ai-translation-error"),
  translationRetry: $("reader-ai-translation-retry"),
  translationPanes: $("reader-ai-translation").querySelector(".reader-ai-translation-panes"),
  sourceContent: $("reader-ai-source-content"),
  resultContent: $("reader-ai-result-content"),
  focusButtons: $("reader-ai-translation").querySelectorAll("button[data-translation-focus]"),
  originalScroller: $("article-view"),
  getIdentity: () => IdentityAdapter.current(),
  getEntry: () => state.activeArticle,
  getTitle: () => $("article-title").textContent,
  makeOriginalContent: () => $("article-content").cloneNode(true),
  renderTranslatedHTML(markup, container, baseURL, previewText = "") {
    const scrollTop = container.scrollTop;
    const fragment = safeArticleFragment(markup, baseURL);
    if (previewText) fragment.append(document.createTextNode(previewText));
    container.replaceChildren(fragment);
    container.scrollTop = scrollTop;
  },
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && desktop.matches && state.readerOpen
      && !state.filtersOpen && !$("image-lightbox").open && !$("audio-panel").open && !event.defaultPrevented) {
    event.preventDefault();
    if (!chrome.escape()) closeReader();
    return;
  }
  if (settingsActive || $("image-lightbox").open || $("audio-panel").open || state.filtersOpen || !desktop.matches || !state.activeArticle || event.defaultPrevented
      || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey
      || event.target.closest("input, textarea, select, [contenteditable], [role='textbox']")
      || event.target.closest("#reader-ai-menu, #reader-ai-translation, dialog:not(#reader-layer)")) return;
  const offset = event.key === "j" ? 1 : event.key === "k" ? -1 : 0;
  if (offset) {
    event.preventDefault();
    switchArticle(offset, true);
  }
});
compactLandscapeRail.addEventListener("change", placeSettingsTrigger);
desktop.addEventListener("change", () => {
  placeSettingsTrigger();
  closeViewPicker();
  if (state.readerOpen && state.filtersOpen) syncSourceDrawer(false);
  syncReaderPresentation();
});
wide.addEventListener("change", () => {
  if (state.readerOpen && state.filtersOpen) syncSourceDrawer(false);
  syncReaderPresentation();
});
$("article-view").addEventListener("scroll", saveReadingPosition, { passive: true });
// A reader's return bookmark survives background loads, but must not pull the
// list back after the user starts browsing while the remaining sources load.
for (const name of ["wheel", "touchstart", "pointerdown", "keydown"]) {
  $("timeline-scroll").addEventListener(name, event => {
    if (event.isTrusted && !state.readerOpen) listRestore = null;
  }, { passive: true });
}
window.addEventListener("pagehide", saveReadingPosition);
window.addEventListener("popstate", routeFromLocation);
window.addEventListener("hashchange", routeFromLocation);
readState.subscribe(() => {
  updateReadState(); syncReadUndo();
  // reads changes after mark()/finishBulk() commits, including automatic reads
  // and cross-tab updates. Queue identities change again on server ack, when
  // a snapshot requested before synchronization can still contain old reads.
  const signature = JSON.stringify([countContext(), [...(readState.reads || [])],
    readState.data.outbox.filter(row => row.namespace === readState.namespace).map(row => row.id)]);
  const changed = countReadSignature !== undefined && countReadSignature !== signature;
  countReadSignature = signature;
  if (changed) scheduleViewCounts(true);
  else if (viewCounts && viewCounts.context !== countContext()) scheduleViewCounts();
});
window.addEventListener("reader:identitychange", () => scheduleViewCounts());

new ResizeObserver(() => {
  document.documentElement.style.setProperty("--read-undo-height", $("read-undo-toast").getBoundingClientRect().height + "px");
  document.body.classList.toggle("has-read-undo", !$("read-undo-toast").hidden);
}).observe($("read-undo-toast"));

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => navigator.serviceWorker.register("/reader/sw.js?v=20261220.001", { scope: "/reader" }).catch(() => {}));
}

const readScroll = createReadScroll({
  scroller: $("timeline-scroll"), list: $("article-list"), header: document.querySelector(".list-header"),
  readState, entries: () => state.activeView === "podcast" ? [] : state.entries,
  blocked: () => readUndoStarting || state.readerOpen || settingsActive || state.loading || state.sourceIndex || state.filtersOpen
    || !!document.querySelector("dialog[open],.account-page:not([hidden])") || $("shell-root").inert
    || document.body.classList.contains("views-open"),
});
mountReadChrome({ preferences: () => void openSettings("/reader/settings/preferences") });
initializeShell();
void readState.ready.then(() => { syncReadUndo(); routeFromLocation(); return refreshFeeds(); });

configureAccount({
  openSettings,
  capture() {
    return { path: location.pathname.startsWith('/reader/feeds/') ? location.pathname : '/reader',
      view: state.activeView, source: state.activeSource, listTop: $("timeline-scroll").scrollTop,
      sourceTop: $("feed-filters").scrollTop, feedId: state.activeArticle?.workflowId || null,
      guid: state.activeArticle?.guid || null, readTop: $("article-view").scrollTop,
      readRatio: $("article-view").scrollTop / Math.max(1, $("article-view").scrollHeight),
      focus: document.activeElement?.id || null };
  },
  suspend() {
    readerAI.suspend();
    const bookmark = { readerOpen: $("reader-layer").open, top: $("article-view").scrollTop };
    if (bookmark.readerOpen) $("reader-layer").close();
    $("shell-root").inert = true; return bookmark;
  },
  resume(bookmark) {
    $("shell-root").inert = false;
    if (bookmark.readerOpen) { syncReaderPresentation(); $("article-view").scrollTop = bookmark.top; }
  },
  returnPath: () => state.activeArticle && state.readerOpen ? entryPath(state.activeArticle) || '/reader' : '/reader',
});
void initAccount().then(() => restoreAuthPosition());
window.addEventListener('reader:accountclosed', () => { if (!state.readerOpen) routeFromLocation(); });
let authPositionRestored = false;
async function restoreAuthPosition() {
  const saved = takeReadingCheckpoint();
  if (!saved || authPositionRestored || !state.loaded || state.loading || isAccountPath()) return;
  authPositionRestored = true;
  const pos = saved.position;
  if (VIEWS.some(view => view.id === pos.view)) state.activeView = pos.view;
  state.activeSource = typeof pos.source === 'string' ? pos.source : '*';
  await refreshFeeds({ directory: false, force: false });
  renderTimeline(); $("timeline-scroll").scrollTop = Math.max(0, Number(pos.listTop) || 0);
  $("feed-filters").scrollTop = Math.max(0, Number(pos.sourceTop) || 0);
  const entry = state.entries.find(item => item.workflowId === pos.feedId && item.guid === pos.guid);
  if (entry) {
    openEntry(entry);
    await document.fonts.ready;
    await Promise.all([...$("article-view").querySelectorAll('img')].map(img => img.complete ? Promise.resolve() : Promise.race([img.decode().catch(() => {}), new Promise(resolve => setTimeout(resolve, 1000))])));
    $("article-view").scrollTop = Math.max(0, Number(pos.readTop) || 0);
    history.replaceState({ ...history.state, readTop: $("article-view").scrollTop }, '');
  }
  finishReadingCheckpoint();
}
