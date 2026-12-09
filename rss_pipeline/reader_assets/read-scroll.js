// The pure sampler shares exactly the same clock and geometry contract as the DOM driver.
export class ReadScrollSampler {
  constructor() { this.reset(0); }
  reset(top) { this.last = this.start = this.high = top; this.down = false; this.rows = new Map(); }
  sample({ now, top, bounds, rows, mode, authorized }) {
    const delta = top - this.last;
    this.last = top;
    if (!authorized && Math.abs(delta) > 2) { this.reset(top); return []; }
    if (this.down && this.high - top >= 8) { this.reset(top); return []; }
    if (!this.down && top < this.start) this.start = top;
    if (authorized && top - this.start >= 8) { this.down = true; this.high = Math.max(this.high, top); }
    if (this.down) this.high = Math.max(this.high, top);
    const result = [], { t, b } = bounds, h = b - t;
    const live = new Set(rows.map(row => row.id));
    for (const id of this.rows.keys()) if (!live.has(id)) this.rows.delete(id);
    for (const row of rows) {
      const saved = this.rows.get(row.id) || { bottom: row.bottom, visibleSince: null, seen: false, candidate: null };
      const visible = Math.max(0, Math.min(b, row.bottom) - Math.max(t, row.top));
      if (visible >= Math.min(48, row.height, h * .1)) {
        saved.visibleSince ??= now;
        if (now - saved.visibleSince >= 120) saved.seen = true;
      } else saved.visibleSince = null;
      if (mode === "scroll_past") {
        if (this.down && saved.seen && saved.bottom > t - 2 && row.bottom <= t - 2) saved.candidate = now;
        if (row.bottom > t - 2) saved.candidate = null;
        if (this.down && saved.candidate !== null && now - saved.candidate >= 120 && row.bottom <= t - 2) result.push(row.id);
      } else if (mode === "scroll_center") {
        const inside = row.anchor >= t + .4 * h && row.anchor <= t + .6 * h;
        if (this.down && inside) saved.candidate ??= now;
        else saved.candidate = null;
        if (this.down && saved.candidate !== null && now - saved.candidate >= 300 && inside) result.push(row.id);
      }
      saved.bottom = row.bottom; this.rows.set(row.id, saved);
    }
    return result;
  }
}

function titleAnchor(row) {
  const title = row.querySelector(".entry-title,.social-title,.picture-title,.video-title,h2,h3") || row.querySelector(".entry") || row;
  const walker = document.createTreeWalker(title, NodeFilter.SHOW_TEXT);
  let node;
  while ((node = walker.nextNode())) {
    if (!node.textContent.trim()) continue;
    const range = document.createRange(); range.selectNodeContents(node);
    const first = [...range.getClientRects()].find(rect => rect.height && rect.width);
    if (first) return first.top + first.height / 2;
  }
  return null;
}

export function createReadScroll({ scroller, list, header, readState, entries, blocked }) {
  const sampler = new ReadScrollSampler(), submitting = new Set();
  let authorized = false, frame = 0, signature = "", stableSince = 0, stableFrames = 0;
  let lastMode = readState.mode, pause = true, touching = false;
  const top = () => Math.max(0, Math.min(scroller.scrollTop, scroller.scrollHeight - scroller.clientHeight));
  function reset() { authorized = false; stableSince = performance.now(); stableFrames = 0; signature = ""; sampler.reset(top()); }
  function geometry() {
    const rect = scroller.getBoundingClientRect(), viewport = window.visualViewport;
    let t = Math.max(rect.top, viewport?.offsetTop || 0), b = Math.min(rect.bottom, (viewport?.offsetTop || 0) + (viewport?.height || innerHeight));
    for (const element of [header, document.querySelector("#read-undo-toast:not([hidden])"), document.querySelector("#view-bottom")]) {
      if (!element || getComputedStyle(element).display === "none" || Number(getComputedStyle(element).opacity) === 0) continue;
      const obstacle = element.getBoundingClientRect();
      if (obstacle.right <= rect.left || obstacle.left >= rect.right) continue;
      if (obstacle.top <= t + 2 && obstacle.bottom > t) t = Math.min(b, obstacle.bottom);
      else if (obstacle.top > t && obstacle.top < b && obstacle.bottom >= b - 2) b = obstacle.top;
    }
    return { t, b };
  }
  function sample(now) {
    frame = requestAnimationFrame(sample);
    const stopped = blocked() || readState.automaticPaused || document.hidden || readState.mode === "open" || (window.visualViewport?.scale || 1) > 1.01;
    if (stopped || lastMode !== readState.mode || pause) { reset(); lastMode = readState.mode; pause = stopped; if (stopped) return; }
    pause = false;
    const position = top(), bounds = geometry();
    if (bounds.b <= bounds.t) return reset();
    const catalog = new Map(entries().map(entry => [entry.key, entry]));
    const rows = [...list.children].filter(row => !row.hidden).map(row => {
      const entry = catalog.get(row.dataset.entry);
      if (!entry || readState.isRead(entry) || submitting.has(entry.key)) return null;
      const rect = row.getBoundingClientRect();
      return { id: entry.key, top: rect.top, bottom: rect.bottom, height: rect.height, anchor: titleAnchor(row) };
    }).filter(row => row && row.height && row.anchor !== null);
    // Scroll moves rects; content-space changes identify reflow independently of it.
    const nextSignature = [bounds.t.toFixed(1), bounds.b.toFixed(1), ...rows.map(row => [row.id, Math.round(row.top + position), Math.round(row.height), Math.round(row.anchor + position)].join(":"))].join("|");
    if (nextSignature !== signature) { reset(); signature = nextSignature; stableSince = now; stableFrames = 0; return; }
    if (now - stableSince < 120 || ++stableFrames < 2) { sampler.reset(position); return; }
    for (const id of sampler.sample({ now, top: position, bounds, rows, mode: readState.mode, authorized })) {
      const entry = catalog.get(id); submitting.add(id);
      void readState.mark(entry, readState.mode).finally(() => { submitting.delete(id); });
    }
  }
  function input(event) { if (event.isTrusted && !blocked() && !readState.automaticPaused && performance.now() - stableSince >= 120) authorized = true; }
  scroller.addEventListener("wheel", event => { if (!event.ctrlKey && Math.abs(event.deltaY) >= Math.abs(event.deltaX)) input(event); }, { passive: true });
  scroller.addEventListener("touchstart", event => { touching = event.touches.length === 1; if (!touching) reset(); }, { passive: true });
  scroller.addEventListener("touchmove", event => { if (touching && event.touches.length === 1) input(event); else reset(); }, { passive: true });
  scroller.addEventListener("pointerdown", event => { if (event.target === scroller) input(event); }, { passive: true });
  scroller.addEventListener("keydown", event => {
    if (["ArrowDown", "ArrowUp", "PageDown", "PageUp", " ", "Home", "End"].includes(event.key) && !event.target.closest("input,textarea,select,[contenteditable]")) input(event);
  });
  for (const event of ["resize", "orientationchange"]) window.addEventListener(event, reset);
  window.visualViewport?.addEventListener("resize", reset);
  document.addEventListener("visibilitychange", reset);
  list.addEventListener("load", reset, true);
  document.fonts?.addEventListener("loadingdone", reset);
  frame = requestAnimationFrame(sample);
  return { reset, destroy: () => cancelAnimationFrame(frame) };
}
