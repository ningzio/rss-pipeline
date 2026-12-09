import { ChromeIntent, chromeOpacity, completionEase, createContinuityChrome } from "./reader-continuity.js?v=20261209.176";

// The list header and legacy meta row share one scroll listener.
export function createListMeta({ meta, scroller, header, isProtected }) {
  let previous = 0, previousMax = 0, travelled = 0, hidden = false;
  const mobile = matchMedia("(max-width:767px)");
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  const intent = new ChromeIntent(mobile.matches);
  let max = 0, frame = 0, animation = 0, idle = 0, resizeTimer = 0;
  let keyboard = false, pinching = false, touchingHeader = false, resizing = false;
  let freshUntil = 0, lastWheel = 0, horizontalUntil = 0, touchOrigin = null, horizontalTouch = false;
  const continuityChrome = () => document.body.classList.contains("continuity");
  const protectedNow = () => isProtected() ||
    (meta.contains(document.activeElement) && document.activeElement.matches(":focus-visible"));
  const chromeProtected = () => reduced.matches || keyboard || pinching || touchingHeader || resizing || document.hidden
    || (window.visualViewport?.scale || 1) > 1.01
    || isProtected() || header.contains(document.activeElement)
    || document.body.classList.contains("views-open")
    || document.body.classList.contains("source-index-open")
    || !!window.getSelection()?.toString()
    || max <= 24;

  function clearChrome() {
    header.style.removeProperty("transform");
    header.style.removeProperty("opacity");
    header.inert = false;
    header.removeAttribute("aria-hidden");
  }

  function paint(p) {
    intent.p = Math.max(0, Math.min(1, p));
    header.style.transform = `translate3d(0,${reduced.matches ? 0 : -100 * intent.p}%,0)`;
    header.style.opacity = String(chromeOpacity(intent.p));
    header.inert = intent.p > 0;
    header.setAttribute("aria-hidden", String(intent.p === 1));
  }

  function stopAnimation() {
    cancelAnimationFrame(animation);
    animation = 0;
  }

  function showChrome() {
    stopAnimation();
    clearTimeout(idle);
    intent.activeDir = 0;
    intent.resetRun();
    if (continuityChrome()) paint(0);
    else clearChrome();
  }

  function measureChrome(reserve = false) {
    // Header size may change with text, fonts or viewport width, never with p.
    // Keeping this reservation outside the scroll sampler prevents list reflow.
    if (reserve && continuityChrome()) {
      const height = header.getBoundingClientRect().height;
      if (height) scroller.style.setProperty("--list-header-space", `${height}px`);
    }
    max = Math.max(0, scroller.scrollHeight - scroller.clientHeight);
    intent.mobile = mobile.matches;
    intent.rebase(scroller.scrollTop, performance.now());
  }

  function settleChrome() {
    if (!continuityChrome() || chromeProtected() || intent.boundary || !intent.activeDir) {
      if (continuityChrome() && chromeProtected()) showChrome();
      return;
    }
    const target = intent.activeDir > 0 ? 1 : 0, start = intent.p;
    if (target === start) return;
    const fast = intent.v >= 1.2;
    const duration = Math.max(48, (target ? (fast ? 90 : 120) : (fast ? 120 : 160)) * Math.abs(target - start));
    const started = performance.now();
    stopAnimation();
    function step(now) {
      if (!continuityChrome()) return;
      if (chromeProtected()) { showChrome(); return; }
      const elapsed = Math.min(1, (now - started) / duration);
      paint(elapsed === 1 ? target : start + (target - start) * completionEase(elapsed));
      animation = elapsed < 1 ? requestAnimationFrame(step) : 0;
    }
    animation = requestAnimationFrame(step);
  }

  function sampleChrome(now) {
    frame = 0;
    if (!continuityChrome()) return;
    const raw = scroller.scrollTop;
    if (now < horizontalUntil) { intent.rebase(raw, now); return; }
    if (chromeProtected()) {
      showChrome();
      measureChrome();
      return;
    }
    stopAnimation();
    clearTimeout(idle);
    paint(intent.sample(raw, max, now, { fresh: now < freshUntil }));
    if (!intent.boundary) idle = setTimeout(settleChrome, 80);
  }

  function newInput(event) {
    if (!continuityChrome() || !event.isTrusted) return;
    keyboard = false;
    freshUntil = performance.now() + 100;
  }

  function resetChromeAfterResize() {
    if (!continuityChrome()) { showChrome(); return; }
    showChrome();
    resizing = true;
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      resizing = false;
      intent.boundary = false; intent.releaseBoundary = false;
      measureChrome(true);
    }, 200);
  }

  function visible(show) {
    if (!show && (protectedNow() || document.body.classList.contains("continuity"))) show = true;
    if (hidden === !show) return;
    // Pointer focus must not be stranded in a collapsed, inert row.
    if (!show && meta.contains(document.activeElement)) scroller.focus({ preventScroll: true });
    hidden = !show;
    meta.classList.toggle("is-collapsed", hidden);
    meta.inert = hidden;
    meta.setAttribute("aria-hidden", String(hidden));
  }

  function show() {
    travelled = 0;
    visible(true);
  }

  scroller.addEventListener("scroll", () => {
    if (continuityChrome()) {
      if (!frame) frame = requestAnimationFrame(sampleChrome);
      return;
    }
    const max = Math.max(0, scroller.scrollHeight - scroller.clientHeight);
    const top = Math.max(0, Math.min(scroller.scrollTop, max));
    // Collapsing the row grows the viewport and clamps scrollTop at the end.
    // That layout adjustment is not an upward gesture (nor is its reverse).
    const anchored = previousMax > 0 && max !== previousMax && previous >= previousMax - 1 && top >= max - 1;
    const delta = anchored ? 0 : top - previous;
    previous = top;
    previousMax = max;
    if (top <= 0 || protectedNow()) return show();
    if (delta < 0) return show();
    travelled += delta;
    // Leave barely overflowing queues expanded: removing all overflow would
    // force scrollTop to zero and immediately reopen the row.
    if (top > 16 && travelled >= 16 && max > meta.getBoundingClientRect().height) visible(false);
  }, { passive: true });
  scroller.addEventListener("wheel", event => {
    if (!continuityChrome()) return;
    if (event.ctrlKey || Math.abs(event.deltaX) > Math.abs(event.deltaY)) {
      horizontalUntil = performance.now() + 160;
      showChrome(); measureChrome(); return;
    }
    newInput(event);
    const now = performance.now();
    if (event.isTrusted && now - lastWheel > 140) { intent.input(); intent.resetRun(); }
    lastWheel = now;
  }, { passive: true });
  scroller.addEventListener("touchstart", event => {
    if (!continuityChrome()) return;
    touchingHeader = header.contains(event.target);
    horizontalTouch = false;
    touchOrigin = event.touches.length === 1 ? { x: event.touches[0].clientX, y: event.touches[0].clientY } : null;
    pinching = event.touches.length !== 1;
    if (touchingHeader) showChrome();
    if (pinching) { showChrome(); return; }
    newInput(event);
    if (event.isTrusted) { intent.input(); intent.resetRun(); }
  }, { passive: true });
  scroller.addEventListener("touchmove", event => {
    if (!continuityChrome()) return;
    if (event.touches.length > 1) { pinching = true; showChrome(); }
    if (touchOrigin && event.touches.length === 1) {
      const dx = Math.abs(event.touches[0].clientX - touchOrigin.x);
      const dy = Math.abs(event.touches[0].clientY - touchOrigin.y);
      horizontalTouch ||= dx > 8 && dx > dy;
      if (horizontalTouch) { horizontalUntil = performance.now() + 160; showChrome(); measureChrome(); }
    }
  }, { passive: true });
  scroller.addEventListener("touchend", event => {
    if (event.touches.length === 0) {
      pinching = false; touchingHeader = false; touchOrigin = null;
      if (horizontalTouch) horizontalUntil = performance.now() + 160;
      horizontalTouch = false;
    }
  }, { passive: true });
  scroller.addEventListener("touchcancel", () => {
    pinching = false; touchingHeader = false; touchOrigin = null; horizontalTouch = false;
    if (continuityChrome()) { showChrome(); measureChrome(); }
  }, { passive: true });
  scroller.addEventListener("pointerdown", event => {
    newInput(event);
    if (!continuityChrome() || !event.isTrusted) return;
    intent.input();
    if (header.contains(event.target)) showChrome();
  }, { passive: true });
  document.addEventListener("keydown", event => {
    if (!continuityChrome() || !["Tab", "ArrowDown", "ArrowUp", "PageDown", "PageUp", "Home", "End", " "].includes(event.key)) return;
    keyboard = true;
    showChrome();
    measureChrome();
  }, true);
  document.addEventListener("focusin", event => {
    if (continuityChrome() && header.contains(event.target)) showChrome();
  });
  document.addEventListener("selectionchange", () => {
    if (continuityChrome() && window.getSelection()?.toString()) showChrome();
  });
  mobile.addEventListener("change", () => { keyboard = false; pinching = false; touchingHeader = false; showChrome(); measureChrome(); });
  reduced.addEventListener("change", () => { if (continuityChrome()) showChrome(); });
  window.addEventListener("resize", resetChromeAfterResize, { passive: true });
  window.addEventListener("orientationchange", resetChromeAfterResize, { passive: true });
  window.visualViewport?.addEventListener("resize", resetChromeAfterResize, { passive: true });
  document.addEventListener("visibilitychange", () => {
    if (continuityChrome()) { showChrome(); measureChrome(); }
  });
  const contentObserver = new ResizeObserver(() => {
    if (continuityChrome()) { showChrome(); measureChrome(true); }
  });
  contentObserver.observe(scroller.querySelector(".article-list"));
  contentObserver.observe(header);
  contentObserver.observe(scroller);
  measureChrome(true);
  meta.addEventListener("focusin", show);

  return {
    show() { show(); showChrome(); },
    reset() {
      previous = Math.max(0, scroller.scrollTop);
      previousMax = Math.max(0, scroller.scrollHeight - scroller.clientHeight);
      show();
      clearTimeout(resizeTimer); resizing = false;
      keyboard = false; pinching = false; touchingHeader = false; lastWheel = 0; freshUntil = 0;
      horizontalUntil = 0; touchOrigin = null; horizontalTouch = false;
      intent.boundary = false; intent.releaseBoundary = false; intent.inward = 0;
      showChrome(); measureChrome(true);
    },
  };
}

// Reading tools follow scroll direction inside the docked/mobile reader alike.
function createLegacyReaderChrome({ layer, scroller, tools, backToTop, close, isProtected, isShort }) {
  let idleTimer, tooltipTimer;
  let hovering = false;
  let previous = 0, travelled = 0, direction = 0, ignoreUntil = 0;
  let tooltip = null, tooltipWarm = false;
  const focused = () => tools.contains(document.activeElement) || document.activeElement === close;
  const protectedNow = () => hovering || focused() || isProtected();

  function dismissTooltip() {
    clearTimeout(tooltipTimer);
    tooltip?.remove();
    tooltip = null;
  }

  function stop() {
    clearTimeout(idleTimer);
    dismissTooltip();
    hovering = false;
    tooltipWarm = false;
  }

  function visible(show) {
    if (layer.classList.contains("continuity-reader")) return;
    if (!show && (protectedNow() || isShort())) return;
    layer.classList.toggle("tools-hidden", !show);
    // Keep controls in the tab order: focusing a faded button reveals the group.
    if (!show) dismissTooltip();
  }

  function measure() {
    const top = Math.max(0, Math.min(scroller.scrollTop, scroller.scrollHeight - scroller.clientHeight));
    layer.classList.toggle("scrolled", top > 64);
    backToTop.hidden = top <= scroller.clientHeight;
    if (backToTop.hidden && document.activeElement === backToTop) {
      scroller.focus({ preventScroll: true });
    }
    return top;
  }

  function ignoreScroll() {
    ignoreUntil = performance.now() + 180;
    travelled = 0;
    direction = 0;
  }

  function reset() {
    stop();
    previous = measure();
    travelled = 0;
    direction = 0;
    visible(true);
  }

  scroller.addEventListener("scroll", () => {
    if (!layer.open || layer.classList.contains("continuity-reader")) return;
    const top = measure();
    const delta = top - previous;
    previous = top;
    clearTimeout(idleTimer);
    idleTimer = setTimeout(() => {
      travelled = 0;
      direction = 0;
      visible(true);
    }, 700);
    if (top <= 16 || isShort()) return visible(true);
    if (performance.now() < ignoreUntil || Math.abs(delta) < 2 || protectedNow()) return;
    const nextDirection = Math.sign(delta);
    if (direction !== nextDirection) { direction = nextDirection; travelled = 0; }
    travelled += Math.abs(delta);
    if (direction > 0 && top > 64 && travelled >= 24) visible(false);
    else if (direction < 0 && travelled >= 12) visible(true);
  }, { passive: true });

  tools.addEventListener("pointerenter", (event) => {
    if (event.pointerType === "touch") return;
    hovering = true;
    visible(true);
  });
  tools.addEventListener("pointerleave", () => { hovering = false; tooltipWarm = false; });
  tools.addEventListener("focusin", () => visible(true));
  close.addEventListener("focus", () => visible(true));
  backToTop.addEventListener("click", () => {
    if (layer.classList.contains("continuity-reader")) return;
    scroller.focus({ preventScroll: true });
    scroller.scrollTo({
      top: 0,
      behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
    });
    visible(true);
  });

  function showTooltip(target, immediate) {
    dismissTooltip();
    if (layer.classList.contains("continuity-reader")) return;
    const show = () => {
      tooltip = document.createElement("span");
      tooltip.className = "tooltip";
      tooltip.setAttribute("role", "tooltip");
      tooltip.textContent = target.dataset.tip;
      target.append(tooltip);
      tooltipWarm = true;
    };
    if (immediate || matchMedia("(prefers-reduced-motion: reduce)").matches) show();
    else tooltipTimer = setTimeout(show, 450);
  }
  for (const target of tools.querySelectorAll("[data-tip]")) {
    target.addEventListener("pointerenter", (event) => {
      if (event.pointerType !== "touch") showTooltip(target, tooltipWarm);
    });
    target.addEventListener("pointerleave", dismissTooltip);
    target.addEventListener("focus", () => showTooltip(target, true));
    target.addEventListener("blur", dismissTooltip);
    target.addEventListener("click", dismissTooltip);
  }
  const resize = () => { if (!layer.classList.contains("continuity-reader")) { ignoreScroll(); previous = measure(); } };
  new ResizeObserver(resize).observe(scroller);
  window.visualViewport?.addEventListener("resize", resize);
  return { reset, stop, ignoreScroll, show: () => visible(true) };
}

// Media retains its existing presentation; only Continuity surfaces use T-149.
export function createReaderChrome(options) {
  const legacy = createLegacyReaderChrome(options);
  const continuity = createContinuityChrome(options);
  const current = () => options.layer.classList.contains("continuity-reader") ? continuity : legacy;
  return {
    reset() {
      legacy.stop(); continuity.stop();
      if (!options.layer.classList.contains("continuity-reader")) {
        for (const node of options.layer.querySelectorAll("#reader-bar, #reader-bottom, #reader-tools")) {
          node.style.removeProperty("transform"); node.style.removeProperty("opacity");
          node.inert = false; node.removeAttribute("aria-hidden");
        }
      }
      current().reset();
    },
    stop() { legacy.stop(); continuity.stop(); },
    show() { current().show(); },
    ignoreScroll() { current().ignoreScroll(); },
    escape() { return options.layer.classList.contains("continuity-reader") && continuity.escape(); },
  };
}
