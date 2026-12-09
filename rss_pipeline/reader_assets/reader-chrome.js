import { createContinuityChrome } from "./reader-continuity.js?v=20261209.166";

// The shared list header yields space to the queue, keeping its brand row fixed.
export function createListMeta({ meta, scroller, isProtected }) {
  let previous = 0, previousMax = 0, travelled = 0, hidden = false;
  const protectedNow = () => isProtected() ||
    (meta.contains(document.activeElement) && document.activeElement.matches(":focus-visible"));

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
