// The shared list header yields space to the queue, keeping its brand row fixed.
export function createListMeta({ meta, scroller, isProtected }) {
  let previous = 0, previousMax = 0, travelled = 0, hidden = false;
  const protectedNow = () => isProtected() ||
    (meta.contains(document.activeElement) && document.activeElement.matches(":focus-visible"));

  function visible(show) {
    if (!show && protectedNow()) show = true;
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
  meta.addEventListener("focusin", show);

  return {
    show,
    reset() {
      previous = Math.max(0, scroller.scrollTop);
      previousMax = Math.max(0, scroller.scrollHeight - scroller.clientHeight);
      show();
    },
  };
}

// T-65 chrome, measured inside T-67's independent reading scroller.
export function createReaderChrome({ layer, scroller, dock, hotspot, wake, close, isProtected, isShort }) {
  const desktop = matchMedia("(min-width: 768px)");
  let timer, hoverTimer, tooltipTimer;
  let hovering = false, hidden = false, boundary = false;
  let previous = 0, travelled = 0, direction = 0, ignoreUntil = 0;
  let tooltip = null, tooltipWarm = false;
  const focused = () => dock.contains(document.activeElement) || document.activeElement === close;
  const protectedNow = () => hovering || focused() || isProtected();

  function stop() {
    clearTimeout(timer);
    clearTimeout(hoverTimer);
    clearTimeout(tooltipTimer);
    tooltip?.remove();
    tooltip = null;
  }

  function visible(show) {
    if (!show && (protectedNow() || boundary || isShort())) return;
    hidden = !show;
    layer.classList.toggle("tools-hidden", hidden);
    dock.inert = hidden;
    dock.setAttribute("aria-hidden", String(hidden));
    wake.hidden = !hidden || !desktop.matches;
  }

  function revealFor(duration = 2400) {
    clearTimeout(timer);
    visible(true);
    if (desktop.matches) timer = setTimeout(() => visible(false), duration);
  }

  function measure() {
    const top = Math.max(0, Math.min(scroller.scrollTop, scroller.scrollHeight - scroller.clientHeight));
    const bottom = scroller.scrollHeight - scroller.clientHeight - top;
    if (bottom <= 24) boundary = true;
    else if (bottom > 64) boundary = false;
    layer.classList.toggle("scrolled", top > 64);
    return { top, bottom };
  }

  function ignoreScroll() {
    ignoreUntil = performance.now() + 180;
    travelled = 0;
    direction = 0;
  }

  function reset() {
    stop();
    hidden = false;
    previous = scroller.scrollTop;
    travelled = 0;
    direction = 0;
    boundary = false;
    measure();
    revealFor();
  }

  scroller.addEventListener("scroll", () => {
    if (!layer.open) return;
    const { top } = measure();
    const delta = top - previous;
    previous = top;
    if (boundary || isShort() || (!desktop.matches && top <= 16)) return visible(true);
    if (performance.now() < ignoreUntil || Math.abs(delta) < 2 || protectedNow()) return;
    if (desktop.matches) {
      travelled += Math.abs(delta);
      if (travelled >= 48) { travelled = 0; visible(false); }
      return;
    }
    const nextDirection = Math.sign(delta);
    if (direction !== nextDirection) { direction = nextDirection; travelled = 0; }
    travelled += Math.abs(delta);
    if (direction > 0 && top > 64 && travelled >= 24) visible(false);
    else if (direction < 0 && travelled >= 12) visible(true);
  }, { passive: true });

  hotspot.addEventListener("pointerenter", (event) => {
    if (!desktop.matches || event.pointerType === "touch") return;
    hovering = true;
    clearTimeout(timer);
    hoverTimer = setTimeout(() => visible(true), 100);
  });
  hotspot.addEventListener("pointerleave", () => {
    hovering = false;
    clearTimeout(hoverTimer);
    if (desktop.matches) timer = setTimeout(() => visible(false), 800);
  });
  wake.addEventListener("click", () => revealFor());
  wake.addEventListener("focus", () => {
    visible(true);
    dock.querySelector("button:not(:disabled), a[href]")?.focus({ preventScroll: true });
  });
  dock.addEventListener("focusin", () => { clearTimeout(timer); visible(true); });
  close.addEventListener("focus", () => visible(true));
  dock.addEventListener("focusout", () => {
    if (desktop.matches) timer = setTimeout(() => visible(false), 800);
  });

  function dismissTooltip() {
    clearTimeout(tooltipTimer);
    tooltip?.remove();
    tooltip = null;
  }
  function showTooltip(target, immediate) {
    dismissTooltip();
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
  for (const target of dock.querySelectorAll("[data-tip]")) {
    target.addEventListener("pointerenter", (event) => {
      if (event.pointerType !== "touch") showTooltip(target, tooltipWarm);
    });
    target.addEventListener("pointerleave", dismissTooltip);
    target.addEventListener("focus", () => showTooltip(target, true));
    target.addEventListener("blur", dismissTooltip);
    target.addEventListener("click", dismissTooltip);
  }
  dock.addEventListener("pointerleave", () => { tooltipWarm = false; });
  const resize = () => { ignoreScroll(); previous = scroller.scrollTop; measure(); };
  new ResizeObserver(resize).observe(scroller);
  window.visualViewport?.addEventListener("resize", resize);
  desktop.addEventListener("change", () => { ignoreScroll(); reset(); });
  return { reset, stop, ignoreScroll, revealFor, show: () => visible(true) };
}
