// T-149's measured intent model. Inputs are actual scroll positions, never wheel deltas.
export class ChromeIntent {
  constructor(mobile = false) {
    this.mobile = mobile;
    this.p = 0;
    this.lastY = 0;
    this.lastT = 0;
    this.v = 0;
    this.boundary = false;
    this.releaseBoundary = false;
    this.inward = 0;
    this.activeDir = 0;
    this.resetRun();
  }

  resetRun() {
    this.dir = 0;
    this.distance = 0;
    this.samples = 0;
    this.started = 0;
    this.armed = false;
  }

  rebase(y, t) {
    this.lastY = y;
    this.lastT = t;
    this.v = 0;
    this.activeDir = 0;
    this.resetRun();
  }

  input() {
    this.releaseBoundary = true;
    this.inward = 0;
  }

  sample(raw, max, t, { locked = false, fresh = false } = {}) {
    const y = Math.min(max, Math.max(0, raw));
    const dt = Math.max(8, Math.min(50, t - this.lastT || 16));
    const dy = y - this.lastY;
    this.lastY = y;
    this.lastT = t;
    if (locked) {
      this.p = 0;
      this.activeDir = 0;
      this.resetRun();
      return this.p;
    }
    if (raw < 0 || raw > max || (max > 24 && max - y <= 2)) {
      this.boundary = true;
      this.releaseBoundary = false;
      this.inward = 0;
      this.activeDir = 0;
      this.resetRun();
      if (y <= 24) this.p = 0;
      return this.p;
    }
    if (y <= 24) {
      this.p = 0;
      this.activeDir = 0;
      this.resetRun();
      return this.p;
    }
    if (this.boundary) {
      if (!this.releaseBoundary) return this.p;
      this.inward += Math.abs(dy);
      if (this.inward < 24) return this.p;
      this.boundary = false;
      this.releaseBoundary = false;
      this.inward = 0;
      this.activeDir = 0;
      this.resetRun();
      return this.p; // This position is the new baseline, not an upward gesture.
    }
    if (Math.abs(dy) < 0.6) return this.p;
    const dir = Math.sign(dy);
    this.v = 0.75 * this.v + 0.25 * Math.abs(dy) / dt;
    if (dir !== this.dir) {
      this.dir = dir;
      this.distance = 0;
      this.samples = 0;
      this.started = t;
      this.armed = false;
    }
    this.distance += Math.abs(dy);
    this.samples++;
    const threshold = dir > 0 ? (this.mobile ? 18 : 24) : (this.mobile ? 8 : 10);
    const travel = dir > 0 ? (this.mobile ? 48 : 64) : (this.mobile ? 32 : 40);
    if (dir > 0 && y < (this.mobile ? 84 : 96)) return this.p;
    let distance = Math.abs(dy);
    if (!this.armed) {
      // A real wheel notch is commonly reported as a single 32px sample. It
      // is enough to establish a fresh upward gesture, while an untrusted
      // one-frame jump still needs the normal two-sample continuity check.
      const confirmed = (this.samples >= 2 && t - this.started >= 16)
        || (fresh && (dir < 0 ? distance >= 32 : distance >= (this.mobile ? 64 : 96)));
      if (!confirmed || this.distance < threshold) return this.p;
      this.armed = true;
      distance = Math.max(0, this.distance - threshold);
    }
    this.activeDir = dir;
    this.p = Math.max(0, Math.min(1, this.p + dir * Math.min(0.45, distance / travel)));
    return this.p;
  }
}

export function chromeOpacity(p) {
  const x = Math.max(0, Math.min(1, (p - 0.08) / 0.77));
  return 1 - x * x * (3 - 2 * x);
}

// A fitted photograph has no document scroll. Measure wheel/touch travel instead,
// then use the same intent thresholds, opacity curve and idle completion as Read.
// The photograph is never resized or translated by these gestures.
export function createImageChrome(layer) {
  const regions = [layer.querySelector(".lightbox-toolbar"), layer.querySelector(".lightbox-footer")];
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  const mobile = matchMedia("(max-width:767px)");
  const model = new ChromeIntent(mobile.matches);
  let position = 1000000, pending = 0, frame = 0, animation = 0, idle = 0, lastInput = 0;
  let touch = null, dragged = false;

  function measureFooter() {
    if (!layer.open || layer.dataset.entryView !== "picture") return;
    // Reserve the actual caption/navigation height, including wrapped mobile rows.
    // Transforms and opacity never resize this box, so scroll-driven chrome does
    // not change the photograph's available space.
    const height = regions[1].getBoundingClientRect().height;
    layer.style.setProperty("--picture-footer-space", `${height + 12}px`);
  }
  new ResizeObserver(measureFooter).observe(regions[1]);

  function paint(p) {
    model.p = p;
    regions.forEach((region, index) => {
      region.style.opacity = String(chromeOpacity(p));
      region.style.transform = `translate3d(0,${reduced.matches ? 0 : (index ? 100 : -100) * p}%,0)`;
      region.inert = p > 0;
      region.setAttribute("aria-hidden", String(p === 1));
    });
  }
  function cancel() {
    clearTimeout(idle); cancelAnimationFrame(animation); animation = 0;
  }
  function show() {
    cancel(); pending = 0; model.resetRun(); model.activeDir = 0; paint(0);
  }
  function reset() {
    show(); position = 1000000; lastInput = 0; touch = null; dragged = false;
    model.mobile = mobile.matches; model.rebase(position, performance.now());
    measureFooter();
  }
  function settle() {
    if (!layer.open || !model.activeDir) return;
    const start = model.p, target = model.activeDir > 0 ? 1 : 0;
    const duration = Math.max(48, (target ? 120 : 160) * Math.abs(target - start));
    const started = performance.now();
    function step(now) {
      if (!layer.open) return;
      const elapsed = Math.min(1, (now - started) / duration);
      paint(elapsed === 1 ? target : start + (target - start) * completionEase(elapsed));
      animation = elapsed < 1 ? requestAnimationFrame(step) : 0;
    }
    animation = requestAnimationFrame(step);
  }
  function sample(now) {
    frame = 0;
    if (!layer.open) { pending = 0; return; }
    position += pending;
    pending = 0;
    paint(model.sample(position, 2000000, now, { fresh: true }));
    idle = setTimeout(settle, 80);
  }
  function travel(delta) {
    if (!layer.open || Math.abs(delta) < .6 || window.getSelection()?.toString()) return;
    if ((window.visualViewport?.scale || 1) > 1.01) return show();
    const now = performance.now();
    cancel();
    if (now - lastInput > 140) { model.input(); model.rebase(position, now); }
    lastInput = now;
    if (regions.some(region => region.contains(document.activeElement))) layer.focus({ preventScroll: true });
    pending += delta;
    if (!frame) frame = requestAnimationFrame(sample);
  }
  layer.addEventListener("wheel", event => {
    if (event.ctrlKey || Math.abs(event.deltaX) > Math.abs(event.deltaY)
        || event.target.closest(".lightbox-caption")) return;
    travel(event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? innerHeight : 1));
  }, { passive: true });
  layer.addEventListener("touchstart", event => {
    dragged = false;
    touch = event.touches.length === 1 && !event.target.closest(".lightbox-caption")
      ? { x: event.touches[0].clientX, y: event.touches[0].clientY } : null;
    if (!touch) show();
  }, { passive: true });
  layer.addEventListener("touchmove", event => {
    if (!touch || event.touches.length !== 1) return;
    const point = event.touches[0], dy = touch.y - point.clientY, dx = touch.x - point.clientX;
    touch = { x: point.clientX, y: point.clientY };
    if (Math.abs(dx) >= Math.abs(dy)) return;
    dragged ||= Math.abs(dy) > 4;
    travel(dy);
  }, { passive: true });
  layer.addEventListener("click", event => {
    if (!dragged) return;
    dragged = false; event.preventDefault(); event.stopImmediatePropagation();
  }, true);
  layer.addEventListener("keydown", show, true);
  layer.addEventListener("focusin", () => { if (layer.open && model.p > 0 && document.activeElement !== layer) show(); });
  layer.addEventListener("close", reset);
  window.addEventListener("resize", () => { if (layer.open) reset(); });
  window.visualViewport?.addEventListener("resize", () => { if (layer.open) reset(); });
  reduced.addEventListener("change", show);
  return { show, reset };
}

// Invert the x component of cubic-bezier(.22,1,.36,1) for the idle completion only.
export function completionEase(x) {
  let lo = 0, hi = 1, u = x;
  for (let i = 0; i < 12; i++) {
    u = (lo + hi) / 2;
    const bx = 3 * (1 - u) ** 2 * u * 0.22 + 3 * (1 - u) * u ** 2 * 0.36 + u ** 3;
    if (bx < x) lo = u; else hi = u;
  }
  return 3 * (1 - u) ** 2 * u + 3 * (1 - u) * u ** 2 + u ** 3;
}

export function createContinuityChrome({ layer, scroller, tools, backToTop, isProtected, isShort }) {
  const bar = layer.querySelector("#reader-bar");
  const regions = [bar, tools];
  const pins = layer.querySelectorAll("[data-reader-pin]");
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  const mobile = matchMedia("(max-width:767px)");
  const model = new ChromeIntent(mobile.matches);
  let max = 0, viewport = 0, frame = 0, animation = 0, idle = 0, resizeTimer = 0, programTimer = 0;
  let pinned = false, keyboard = false, pinching = false, resizing = false, programmatic = false;
  let freshUntil = 0, lastWheel = 0, horizontalUntil = 0, hovering = false;
  let touchOrigin = null, horizontalTouch = false;
  let tooltip = null, tooltipTimer = 0, tooltipWarm = false;
  const active = () => layer.open && layer.classList.contains("continuity-reader");
  // A short article has at most one viewport of scroll; keep its controls visible.
  const protectedNow = () => pinned || keyboard || pinching || resizing || document.hidden
    || (window.visualViewport?.scale || 1) > 1.01 || hovering || max <= viewport || isShort() || isProtected()
    || !!window.getSelection()?.toString()
    || regions.some(node => node.contains(document.activeElement));

  function dismissTooltip() {
    clearTimeout(tooltipTimer);
    tooltip?.remove();
    tooltip = null;
  }

  function stopAnimation() { cancelAnimationFrame(animation); animation = 0; }

  function paint(p) {
    model.p = Math.max(0, Math.min(1, p));
    const alpha = chromeOpacity(model.p), inert = model.p > 0;
    for (const node of regions) {
      const shift = reduced.matches ? 0 : node === bar ? -100 * model.p : 16 * model.p;
      node.style.transform = `translate3d(0,${shift}${node === tools ? "px" : "%"},0)`;
      node.style.opacity = String(alpha);
      node.inert = inert;
      node.setAttribute("aria-hidden", String(model.p === 1));
    }
    if (inert) dismissTooltip();
  }

  function show() {
    stopAnimation(); clearTimeout(idle);
    model.resetRun(); model.activeDir = 0;
    paint(0);
  }

  function syncTopButton() {
    const hidden = scroller.scrollTop <= viewport;
    if (backToTop.hidden === hidden) return;
    if (hidden && document.activeElement === backToTop) scroller.focus({ preventScroll: true });
    backToTop.hidden = hidden;
  }

  function measure() {
    viewport = scroller.clientHeight;
    max = Math.max(0, scroller.scrollHeight - viewport);
    syncTopButton();
    model.mobile = mobile.matches;
    model.rebase(scroller.scrollTop, performance.now());
  }

  function settle() {
    if (!active() || programmatic || resizing || model.boundary || !model.activeDir) return;
    if (protectedNow()) return show();
    const target = model.activeDir > 0 ? 1 : 0, start = model.p;
    if (target === start) return;
    const fast = model.v >= 1.2;
    const duration = Math.max(48, (target ? (fast ? 90 : 120) : (fast ? 120 : 160)) * Math.abs(target - start));
    const started = performance.now();
    stopAnimation();
    function step(now) {
      if (!active()) return;
      if (protectedNow()) return show();
      const elapsed = Math.min(1, (now - started) / duration);
      paint(elapsed === 1 ? target : start + (target - start) * completionEase(elapsed));
      animation = elapsed < 1 ? requestAnimationFrame(step) : 0;
    }
    animation = requestAnimationFrame(step);
  }

  function sample(now) {
    frame = 0;
    if (!active()) return;
    syncTopButton();
    const raw = scroller.scrollTop, delta = Math.abs(raw - model.lastY);
    if (programmatic || resizing || now < horizontalUntil) { model.rebase(raw, now); return; }
    if (delta < 0.6 && raw >= 0 && raw <= max && raw > 24 && max - raw > 2) {
      model.lastY = raw; model.lastT = now; return;
    }
    stopAnimation(); clearTimeout(idle);
    const p = model.sample(raw, max, now, { locked: protectedNow(), fresh: now < freshUntil });
    paint(p);
    if (!model.boundary) idle = setTimeout(settle, 80);
  }

  function newInput(event) {
    if (!active() || !event.isTrusted) return;
    if (programmatic) finishProgrammatic();
    keyboard = false;
    freshUntil = performance.now() + 100;
  }

  scroller.addEventListener("scroll", () => {
    if (active() && !frame) frame = requestAnimationFrame(sample);
  }, { passive: true });
  scroller.addEventListener("wheel", event => {
    if (!active()) return;
    const now = performance.now();
    if (event.ctrlKey || Math.abs(event.deltaX) > Math.abs(event.deltaY)) {
      horizontalUntil = now + 160; show(); model.rebase(scroller.scrollTop, now); return;
    }
    newInput(event);
    if (event.isTrusted && now - lastWheel > 140) { model.input(); model.resetRun(); }
    lastWheel = now;
  }, { passive: true });
  scroller.addEventListener("touchstart", event => {
    if (!active()) return;
    horizontalTouch = false;
    touchOrigin = event.touches.length === 1 ? { x: event.touches[0].clientX, y: event.touches[0].clientY } : null;
    pinching = event.touches.length !== 1;
    if (pinching) return show();
    newInput(event);
    if (event.isTrusted) { model.input(); model.resetRun(); }
  }, { passive: true });
  scroller.addEventListener("touchmove", event => {
    if (!active()) return;
    if (event.touches.length > 1) { pinching = true; show(); }
    if (touchOrigin && event.touches.length === 1) {
      const dx = Math.abs(event.touches[0].clientX - touchOrigin.x);
      const dy = Math.abs(event.touches[0].clientY - touchOrigin.y);
      horizontalTouch ||= dx > 8 && dx > dy;
      if (horizontalTouch) { horizontalUntil = performance.now() + 160; show(); model.rebase(scroller.scrollTop, performance.now()); }
    }
  }, { passive: true });
  scroller.addEventListener("touchend", event => {
    if (event.touches.length === 0) {
      pinching = false; touchOrigin = null;
      if (horizontalTouch) horizontalUntil = performance.now() + 160;
      horizontalTouch = false;
    }
  }, { passive: true });
  scroller.addEventListener("touchcancel", () => { pinching = false; show(); measure(); }, { passive: true });
  scroller.addEventListener("pointerdown", event => {
    newInput(event);
    if (active() && event.isTrusted) model.input();
  }, { passive: true });

  function finishProgrammatic() {
    clearTimeout(programTimer); programmatic = false; measure();
  }
  function ignoreScroll() {
    show(); measure(); programmatic = true;
    clearTimeout(programTimer); programTimer = setTimeout(finishProgrammatic, 1000);
  }
  scroller.addEventListener("scrollend", () => { if (programmatic) finishProgrammatic(); }, { passive: true });
  backToTop.addEventListener("click", () => {
    if (!active()) return;
    scroller.focus({ preventScroll: true }); ignoreScroll();
    scroller.scrollTo({ top: 0, behavior: reduced.matches ? "instant" : "smooth" });
  });
  scroller.addEventListener("click", event => {
    if (event.target.closest('a[href^="#"]')) ignoreScroll();
  });

  function setPinned(value) {
    pinned = value;
    for (const pin of pins) {
      pin.setAttribute("aria-pressed", String(value));
      pin.setAttribute("aria-label", value ? "恢复工具自动收放" : "固定阅读工具");
      const text = pin.querySelector("span"); if (text) text.textContent = value ? "恢复自动" : "固定工具";
    }
    show();
  }
  function escape() {
    if (!active()) return false;
    if (pinned) { setPinned(false); return true; }
    return false;
  }
  pins.forEach(pin => pin.addEventListener("click", () => setPinned(!pinned)));
  document.addEventListener("keydown", event => {
    if (!active()) return;
    if (["Tab", "ArrowDown", "ArrowUp", "PageDown", "PageUp", "Home", "End", " "].includes(event.key)) {
      keyboard = true; show(); model.rebase(scroller.scrollTop, performance.now());
    }
  }, true);
  document.addEventListener("focusin", event => {
    if (active() && regions.some(node => node.contains(event.target))) show();
  });
  document.addEventListener("selectionchange", () => { if (active() && window.getSelection()?.toString()) show(); });
  tools.addEventListener("pointerenter", event => { if (event.pointerType !== "touch" && active()) { hovering = true; show(); } });
  tools.addEventListener("pointerleave", () => { hovering = false; tooltipWarm = false; });
  for (const target of tools.querySelectorAll("[data-tip]")) {
    const tooltipFor = immediate => {
      if (!active()) return;
      dismissTooltip();
      const open = () => {
        tooltip = document.createElement("span"); tooltip.className = "tooltip";
        tooltip.setAttribute("role", "tooltip"); tooltip.textContent = target.dataset.tip;
        target.append(tooltip); tooltipWarm = true;
      };
      if (immediate || tooltipWarm || reduced.matches) open(); else tooltipTimer = setTimeout(open, 450);
    };
    target.addEventListener("pointerenter", event => { if (event.pointerType !== "touch") tooltipFor(false); });
    target.addEventListener("focus", () => tooltipFor(true));
    for (const name of ["pointerleave", "blur", "click"]) target.addEventListener(name, dismissTooltip);
  }

  function resize() {
    if (!active()) return;
    show(); resizing = true;
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      resizing = false; model.boundary = false; model.releaseBoundary = false; measure();
    }, 200);
  }
  window.addEventListener("resize", resize, { passive: true });
  window.addEventListener("orientationchange", resize, { passive: true });
  window.visualViewport?.addEventListener("resize", resize, { passive: true });
  window.visualViewport?.addEventListener("scroll", resize, { passive: true });
  window.addEventListener("blur", () => { if (active()) { keyboard = true; show(); measure(); } });
  document.addEventListener("visibilitychange", () => { if (active()) { show(); measure(); } });
  reduced.addEventListener("change", () => { if (active()) show(); });
  // Re-measure content outside scroll sampling; no geometry reads in the write pass.
  new ResizeObserver(() => { if (active() && !resizing) measure(); }).observe(scroller.querySelector("article"));
  document.fonts.ready.then(() => { if (active()) measure(); });

  return {
    show, ignoreScroll, escape,
    reset() {
      clearTimeout(resizeTimer); resizing = false; keyboard = false; pinching = false; hovering = false;
      touchOrigin = null; horizontalTouch = false; horizontalUntil = 0;
      model.boundary = false; model.releaseBoundary = false; model.activeDir = 0;
      model.inward = 0; lastWheel = 0; freshUntil = 0;
      setPinned(false); measure();
    },
    stop() {
      cancelAnimationFrame(frame); frame = 0; stopAnimation();
      clearTimeout(idle); clearTimeout(resizeTimer); clearTimeout(programTimer);
      dismissTooltip(); programmatic = false; resizing = false;
    },
  };
}
