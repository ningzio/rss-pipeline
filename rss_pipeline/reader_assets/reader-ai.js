const AI_ENDPOINT = "/reader/api/ai/generate";

function describeError(code, status) {
  if (code === "authentication_required" || code === "session_expired") return "请重新登录后再试。";
  if (status === 404 || code === "article_not_found") return "这篇文章已不可用，请返回列表后重试。";
  if (status === 409 || code === "identity_context_changed") return "登录账号已改变，请重新打开 AI 助手后重试。";
  if (status === 403 || code === "ai_access_denied") return "当前账号暂时无法使用 AI。你仍可继续阅读原文。";
  if (code === "ai_model_unconfigured") return "在线生成服务尚未配置，请稍后再试。";
  if (status === 422 || ["invalid_request", "unsupported_language"].includes(code)) return "暂时无法处理这次请求，请重新打开文章后重试。";
  if (status === 503 || code === "ai_provider_unavailable") return "生成服务暂时不可用，请稍后重试。";
  if (code === "translation_invalid") return "译文未通过结构校验，临时预览已清除，请重试。";
  if (status === 504 || code === "ai_timeout") return "生成超时，请重试。";
  if (status === 429 || code === "quota_exceeded") return "暂时无法发起请求，请稍后重试。";
  return "网络连接中断，暂时没有收到结果。";
}

export function parseSSEFrame(frame) {
  const lines = frame.split(/\r?\n/u);
  let event = "message";
  const data = [];
  for (const line of lines) {
    if (!line || line.startsWith(":")) continue;
    const colon = line.indexOf(":");
    const field = colon < 0 ? line : line.slice(0, colon);
    const value = colon < 0 ? "" : line.slice(colon + 1).replace(/^ /u, "");
    if (field === "event") event = value;
    else if (field === "data") data.push(value);
  }
  if (!data.length) return null;
  try { return { event, data: JSON.parse(data.join("\n")) }; }
  catch { throw new Error("暂时无法读取生成结果，请重试。"); }
}

export function createSSEParser(onEvent) {
  const decoder = new TextDecoder();
  let buffer = "";
  function consume(text) {
    buffer += text;
    const events = [];
    let match;
    while ((match = /\r?\n\r?\n/u.exec(buffer))) {
      const frame = buffer.slice(0, match.index);
      buffer = buffer.slice(match.index + match[0].length);
      const parsed = parseSSEFrame(frame);
      if (parsed) { events.push(parsed); onEvent(parsed); }
    }
    return events;
  }
  return {
    feed(chunk) { return consume(decoder.decode(chunk, { stream: true })); },
    finish() {
      consume(decoder.decode());
      if (buffer.trim()) {
        const final = parseSSEFrame(buffer);
        if (final) onEvent(final);
      }
      buffer = "";
    },
  };
}

function provisionalHTMLText(markup) {
  let inTag = false;
  let quote = "";
  let text = "";
  for (let index = 0; index < markup.length; index++) {
    const character = markup[index];
    if (inTag) {
      if (quote) {
        if (character === quote) quote = "";
      } else if (character === "\"" || character === "'") {
        quote = character;
      } else if (character === ">") {
        inTag = false;
      }
      continue;
    }
    if (character === "<" && /[A-Za-z/!?]/u.test(markup[index + 1] || "")) {
      inTag = true;
      continue;
    }
    text += character;
  }
  // Decode references in an inert document. The result is always inserted as
  // a text node, even when a reference decodes to angle brackets or markup.
  return new DOMParser().parseFromString(text, "text/html").body.textContent || "";
}

export function mountReaderAI(options) {
  const {
    trigger, menu, summaryAction, translationAction, resumeSummary, resumeTranslation,
    panel, panelClose, summaryStatus, summaryWaiting, summaryCopy, summaryError,
    summaryRetry, summaryCancel, copyButton, translation, translationHeading, translationClose,
    translationCancel, translationState, translationError, translationRetry,
    translationPanes, sourceContent, resultContent, focusButtons,
    originalScroller, getIdentity, refreshIdentity, promptLogin, identityUnavailable,
    getEntry, makeOriginalContent,
    renderTranslatedHTML, getTitle,
  } = options;
  let activeEntry = null;
  let activeController = null;
  let activeKind = null;
  let requestSequence = 0;
  let actionSequence = 0;
  let summaryResult = "";
  let restoreFocus = null;
  let previousScrollerTop = 0;
  const mobile = matchMedia("(max-width:767px)");
  const sourcePane = sourceContent.closest(".reader-ai-translation-pane");
  const resultPane = resultContent.closest(".reader-ai-translation-pane");
  const copyLabel = copyButton.querySelector(".reader-ai-copy-label");
  const panelHead = panel.querySelector(".reader-ai-panel-head");
  const panelTitle = panel.querySelector("#reader-ai-panel-title");
  const panelCaption = panel.querySelector("#reader-ai-panel-caption");
  const menuDock = trigger.closest("#reader-tools");
  let sheetGesture = null;

  const positionMenu = () => {
    if (menu.hidden || !menuDock) return;
    const dockTop = menuDock.getBoundingClientRect().top;
    const clearance = Math.max(8, Math.ceil(window.innerHeight - dockTop + 8));
    menu.style.setProperty("--reader-ai-menu-clearance", `${clearance}px`);
  };
  const setMenu = open => {
    menu.hidden = !open;
    trigger.setAttribute("aria-expanded", String(open));
    if (open) positionMenu();
    else menu.style.removeProperty("--reader-ai-menu-clearance");
  };
  function abortRequest() {
    requestSequence++;
    activeController?.abort();
    activeController = null;
  }
  function restoreReaderFocus() {
    if (restoreFocus?.isConnected) restoreFocus.focus({ preventScroll: true });
    else trigger.focus({ preventScroll: true });
    restoreFocus = null;
  }
  function syncPanelMode() {
    if (panel.hidden || panel.open && panel.matches(":modal")) return;
    const focused = panel.contains(document.activeElement) ? document.activeElement : null;
    if (panel.open) panel.close();
    panel.showModal();
    focused?.focus({ preventScroll: true });
  }
  function closePanel(focus = true) {
    if (focus) actionSequence++;
    if (restoreFocus && panel.contains(restoreFocus)) restoreFocus = trigger;
    sheetGesture = null;
    if (panel.open) panel.close();
    if (!panel.hidden) panel.hidden = true;
    document.body.classList.remove("reader-ai-panel-open");
    if (focus) restoreReaderFocus();
  }
  function closeTranslation(focus = true) {
    if (focus) actionSequence++;
    document.body.classList.remove("reader-ai-translation-open");
    if (restoreFocus && translation.contains(restoreFocus)) restoreFocus = trigger;
    if (!translation.hidden) {
      translation.hidden = true;
      originalScroller.hidden = false;
      originalScroller.scrollTop = previousScrollerTop;
    }
    if (focus) restoreReaderFocus();
  }
  function requireLogin() {
    suspend();
    trigger.focus({ preventScroll: true });
    promptLogin();
  }
  async function activate(kind, resumeOnly = false) {
    // The initial anonymous snapshot can still be loading. Recheck the session
    // before showing either surface, including when retrying after expiry.
    const action = ++actionSequence;
    const previous = getIdentity();
    setMenu(false);
    let identity;
    try {
      identity = await refreshIdentity({ discardStale: true });
      if (identity === null) return;
    } catch (error) {
      if (action !== actionSequence) return;
      if (error.status !== 401 && error.status !== 403) {
        identityUnavailable();
        return;
      }
    }
    if (action !== actionSequence || !activeEntry || activeEntry.key !== getEntry()?.key) return;
    if (identity?.status !== "authenticated" || !identity.subject) {
      requireLogin();
      return;
    }
    const current = getIdentity();
    if (current.status !== "authenticated" || identity.subject !== current.subject
        || previous.status === "authenticated" && previous.subject !== identity.subject) return;
    if (resumeOnly) {
      if (activeKind === kind) resume(kind);
      return;
    }
    restoreFocus = trigger;
    abortRequest();
    activeKind = kind;
    try {
      renderInitialState(kind);
      const entry = getEntry();
      if (!entry?.guid || !/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/u.test(entry.workflowId)) {
        fail(kind, new Error("文章信息已失效，请返回列表重新打开文章后重试。"));
        return;
      }
      const requestId = requestSequence;
      activeController = new AbortController();
      void request(entry, kind, requestId, activeController, identity.subject);
    } catch {
      fail(kind, new Error("暂时无法打开 AI 助手，请返回列表重新打开文章后重试。"));
    }
  }
  function renderInitialState(kind) {
    if (kind === "summary") {
      closeTranslation(false);
      panel.hidden = false;
      document.body.classList.add("reader-ai-panel-open");
      summaryResult = "";
      summaryCopy.textContent = "";
      summaryCopy.hidden = true;
      summaryError.hidden = true;
      summaryWaiting.hidden = false;
      summaryCancel.hidden = false;
      copyButton.hidden = true;
      summaryStatus.textContent = "正在生成总结…";
      syncPanelMode();
      panelClose.focus({ preventScroll: true });
      return;
    }
    closePanel(false);
    translationError.hidden = true;
    translationState.hidden = false;
    translationState.textContent = "正在准备全文翻译…";
    translationCancel.hidden = false;
    if (translation.hidden) previousScrollerTop = originalScroller.scrollTop;
    translation.hidden = false;
    document.body.classList.add("reader-ai-translation-open");
    originalScroller.hidden = true;
    translationHeading.textContent = getTitle();
    const original = makeOriginalContent();
    original.removeAttribute("id");
    original.querySelectorAll("[id]").forEach(node => node.removeAttribute("id"));
    sourceContent.replaceChildren(original);
    resultContent.replaceChildren();
    translationPanes.scrollTop = 0;
    for (const pane of translationPanes.children) pane.scrollTop = 0;
    setTranslationFocus("original");
    requestAnimationFrame(() => translationClose.focus({ preventScroll: true }));
  }
  function setTranslationFocus(focus) {
    translationPanes.dataset.translationFocus = focus;
    for (const button of focusButtons) button.setAttribute("aria-pressed", String(button.dataset.translationFocus === focus));
    syncTranslationOrder();
    translationPanes.scrollTop = 0;
  }
  function syncTranslationOrder() {
    const translatedFirst = mobile.matches && translationPanes.dataset.translationFocus === "translated";
    const panes = translatedFirst ? [resultPane, sourcePane] : [sourcePane, resultPane];
    if (translationPanes.firstElementChild !== panes[0]) translationPanes.replaceChildren(...panes);
  }
  function finish(kind) {
    summaryCancel.hidden = true;
    translationCancel.hidden = true;
    if (kind === "summary") {
      summaryWaiting.hidden = true;
      summaryError.hidden = true;
      summaryStatus.textContent = "总结已完成 · 原文未被改写";
      summaryResult = summaryCopy.textContent;
      copyButton.hidden = !summaryResult;
    } else {
      translationState.hidden = false;
      translationState.textContent = "翻译完成 · 原文未被改写";
    }
  }
  function fail(kind, error) {
    summaryCancel.hidden = true;
    translationCancel.hidden = true;
    if (kind === "summary") {
      summaryWaiting.hidden = true;
      summaryError.hidden = false;
      summaryError.querySelector("p").textContent = error.message;
      summaryStatus.textContent = "生成失败";
    } else {
      resultContent.replaceChildren();
      translationState.hidden = true;
      translationError.hidden = false;
      const message = error.message.includes("临时预览已清除")
        ? error.message : `${error.message} 临时预览已清除。`;
      translationError.querySelector("p").textContent = message;
    }
  }
  async function request(entry, kind, requestId, controller, subject) {
    const language = "zh";
    let sawDone = false;
    let sawError = false;
    let meta = null;
    let verifiedTranslation = false;
    let reader;
    let timedOut = false;
    // Safari versions without AbortSignal.any/timeout still support an ordinary
    // AbortController. The sequence distinguishes our cancellation from a
    // transport AbortError, which must remain visible to the reader.
    const timeout = setTimeout(() => { timedOut = true; controller.abort(); }, 180000);
    const accumulated = [];
    const parser = createSSEParser(event => {
      if (requestId !== requestSequence || activeEntry?.key !== entry.key || sawDone || sawError) return;
      if (event.event === "meta") {
        meta = event.data;
        if (typeof meta?.request_id !== "string" || meta.kind !== kind
            || !["preprocess", "runtime", "miss"].includes(meta.cache)) {
          throw new Error("生成结果不完整，请重试。");
        }
        if (kind === "summary") summaryStatus.textContent = "正在生成总结…";
        else translationState.textContent = "正在翻译全文…";
      } else if (event.event === "delta" && typeof event.data?.text === "string") {
        if (!meta) throw new Error("生成结果不完整，请重试。");
        if (kind === "summary") {
          accumulated.push(event.data.text);
          summaryWaiting.hidden = true;
          summaryCopy.hidden = false;
          summaryCopy.textContent += event.data.text;
          summaryStatus.textContent = "正在生成总结…";
        } else {
          translationState.textContent = "正在翻译全文…";
          if (meta.cache === "miss") {
            if (event.data.provisional !== true) throw new Error("生成结果不完整，请重试。");
            accumulated.push(event.data.text);
            renderTranslatedHTML(
              "", resultContent, entry.baseURL,
              provisionalHTMLText(accumulated.join("")),
            );
          } else {
            if (event.data.provisional === true) throw new Error("生成结果不完整，请重试。");
            accumulated.push(event.data.text);
            renderTranslatedHTML(accumulated.join(""), resultContent, entry.baseURL);
          }
        }
      } else if (event.event === "verified") {
        if (!meta || kind !== "translation" || meta.cache !== "miss"
            || typeof event.data?.html !== "string" || verifiedTranslation) {
          throw new Error("生成结果不完整，请重试。");
        }
        verifiedTranslation = true;
        renderTranslatedHTML(event.data.html, resultContent, entry.baseURL);
      } else if (event.event === "done") {
        if (!meta || event.data?.kind !== kind || event.data.language !== language
            || typeof event.data.artifact_id !== "string"
            || !["preprocess", "realtime"].includes(event.data.origin)
            || typeof event.data.usage?.estimated !== "boolean"
            || kind === "translation" && meta.cache === "miss" && !verifiedTranslation) {
          throw new Error("生成结果不完整，请重试。");
        }
        sawDone = true;
        finish(kind);
      } else if (event.event === "error") {
        sawError = true;
        fail(kind, new Error(describeError(event.data?.code)));
      }
    });
    try {
      const response = await fetch(AI_ENDPOINT, {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        headers: {
          "Content-Type": "application/json",
          Accept: "text/event-stream",
          "X-Reader-Subject": subject,
        },
        body: JSON.stringify({ feed_id: entry.workflowId, guid: entry.guid, kind, language }),
        signal: controller.signal,
      });
      if (requestId !== requestSequence) return;
      if (controller.signal.aborted) throw new Error("生成超时，请重试。");
      if (response.status === 401) {
        // The session can expire between the identity check and this POST.
        // A dismissed request must not open a dialog over the reader.
        if (!panel.hidden || !translation.hidden) requireLogin();
        else suspend();
        void refreshIdentity({ discardStale: true }).catch(() => {});
        return;
      }
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw Object.assign(new Error(describeError(body.code, response.status)), { status: response.status });
      }
      if (!response.headers.get("content-type")?.toLowerCase().includes("text/event-stream") || !response.body) {
        throw new Error("生成服务返回了无法读取的内容。");
      }
      reader = response.body.getReader();
      while (true) {
        const { done, value } = await reader.read();
        if (done || requestId !== requestSequence) break;
        parser.feed(value);
        if (sawDone || sawError) break;
      }
      parser.finish();
      if (requestId !== requestSequence) return;
      if (sawError) return;
      if (!sawDone) throw new Error("连接提前结束，结果尚未完成。请重试。");
    } catch (error) {
      if (requestId !== requestSequence) return;
      const message = timedOut || error?.name === "TimeoutError" ? "生成超时，请重试。"
        : error?.name === "AbortError" ? describeError() : error?.message || describeError();
      fail(kind, new Error(message));
    } finally {
      clearTimeout(timeout);
      await reader?.cancel().catch(() => {});
      reader?.releaseLock();
      if (activeController === controller) activeController = null;
    }
  }
  function retry(kind) {
    if (!activeEntry || activeEntry.key !== getEntry()?.key) return;
    void activate(kind);
  }
  function resume(kind) {
    restoreFocus = trigger;
    if (kind === "summary") {
      panel.hidden = false;
      document.body.classList.add("reader-ai-panel-open");
      syncPanelMode();
      panelClose.focus({ preventScroll: true });
      return;
    }
    if (translation.hidden) {
      translation.hidden = false;
      document.body.classList.add("reader-ai-translation-open");
      originalScroller.hidden = true;
    }
    translationClose.focus({ preventScroll: true });
  }
  function cancelActive(kind) {
    if (activeKind !== kind || !activeController) return;
    abortRequest();
    if (kind === "summary") {
      summaryWaiting.hidden = true;
      summaryCopy.hidden = !summaryCopy.textContent;
      summaryError.hidden = false;
      summaryError.querySelector("p").textContent = "已取消生成。原文仍可继续阅读。";
      summaryStatus.textContent = "生成已取消";
      summaryCancel.hidden = true;
    } else {
      translationState.hidden = false;
      translationState.textContent = "翻译已取消 · 临时预览已清除";
      resultContent.replaceChildren();
      translationError.hidden = false;
      translationError.querySelector("p").textContent = "已取消翻译。临时预览已清除，原文仍可继续阅读。";
      translationCancel.hidden = true;
    }
  }
  function suspend() {
    actionSequence++;
    resetSession();
  }
  function resetSession() {
    activeKind = null;
    abortRequest();
    setMenu(false);
    closePanel(false);
    closeTranslation(false);
    restoreFocus = null;
  }
  function sync(entry) {
    const changed = activeEntry?.key !== entry?.key;
    activeEntry = entry;
    if (changed) suspend();
    const social = entry?.view === "social";
    const notification = entry?.view === "notification";
    panelTitle.textContent = social ? "帖子总结" : notification ? "通知总结" : "文章总结";
    panelCaption.textContent = social ? "只对当前帖子生成" : notification ? "只对当前通知生成" : "只对当前文章生成";
    trigger.hidden = !entry || !entry.guid || !["article", "notification", "social"].includes(entry.view)
      || !originalScroller.isConnected;
  }
  function closeTopLayer() {
    if (!translation.hidden) { closeTranslation(); return true; }
    if (!panel.hidden) { closePanel(); return true; }
    if (!menu.hidden) { setMenu(false); trigger.focus({ preventScroll: true }); return true; }
    return false;
  }
  trigger.addEventListener("click", () => {
    resumeSummary.hidden = activeKind !== "summary" || !panel.hidden;
    resumeTranslation.hidden = activeKind !== "translation" || !translation.hidden;
    if (menu.hidden) {
      setMenu(true);
      [...menu.querySelectorAll('[role="menuitem"]:not(:disabled)')]
        .find(item => !item.hidden)?.focus({ preventScroll: true });
    } else setMenu(false);
  });
  summaryAction.addEventListener("click", () => activate("summary"));
  translationAction.addEventListener("click", () => activate("translation"));
  resumeSummary.addEventListener("click", () => activate("summary", true));
  resumeTranslation.addEventListener("click", () => activate("translation", true));
  menu.addEventListener("keydown", event => {
    const items = [...menu.querySelectorAll('[role="menuitem"]:not(:disabled)')].filter(item => !item.hidden);
    const current = items.indexOf(document.activeElement);
    if (event.key === "Escape") { event.preventDefault(); setMenu(false); trigger.focus(); }
    else if (event.key === "Tab") setMenu(false);
    else if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
      event.preventDefault();
      const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1
        : (current + (event.key === "ArrowUp" ? -1 : 1) + items.length) % items.length;
      items[next]?.focus();
    }
  });
  document.addEventListener("click", event => {
    const path = event.composedPath?.() || [];
    const insideMenu = path.includes(menu) || menu.contains(event.target);
    const insideTrigger = path.includes(trigger) || trigger.contains(event.target);
    if (!menu.hidden && !insideMenu && !insideTrigger) setMenu(false);
  });
  panelClose.addEventListener("click", () => closePanel());
  panel.addEventListener("cancel", event => {
    event.preventDefault();
    event.stopPropagation();
    closePanel();
  });
  panel.addEventListener("keydown", event => {
    if (event.key !== "Tab" || !panel.matches(":modal")) return;
    // The reader has its own Tab loop. The modal AI surface owns the inner loop.
    event.stopPropagation();
    const targets = [...panel.querySelectorAll("button, a[href], [tabindex='0']")]
      .filter(node => !node.disabled && node.getClientRects().length
        && getComputedStyle(node).visibility !== "hidden");
    const index = targets.indexOf(document.activeElement);
    if (event.shiftKey ? index <= 0 : index === targets.length - 1) {
      event.preventDefault();
      targets[event.shiftKey ? targets.length - 1 : 0]?.focus({ preventScroll: true });
    }
  });
  // Drag from the title/handle only, so scrolling or selecting the summary
  // never dismisses it. Pointer capture keeps the gesture on the sheet.
  panelHead.addEventListener("pointerdown", event => {
    if (!panel.matches(":modal") || event.pointerType !== "touch" || !event.isPrimary
        || event.target.closest("button")) return;
    sheetGesture = { id: event.pointerId, x: event.clientX, y: event.clientY };
    panelHead.setPointerCapture(event.pointerId);
  });
  panelHead.addEventListener("pointerup", event => {
    if (sheetGesture?.id !== event.pointerId) return;
    const dx = Math.abs(event.clientX - sheetGesture.x);
    const dy = event.clientY - sheetGesture.y;
    sheetGesture = null;
    if (panel.matches(":modal") && dy >= 56 && dy > dx * 1.5) {
      closePanel();
    }
  });
  for (const name of ["pointercancel", "lostpointercapture"]) {
    panelHead.addEventListener(name, () => { sheetGesture = null; });
  }
  summaryRetry.addEventListener("click", () => retry("summary"));
  translationRetry.addEventListener("click", () => retry("translation"));
  summaryCancel.addEventListener("click", () => cancelActive("summary"));
  translationCancel.addEventListener("click", () => cancelActive("translation"));
  for (const button of focusButtons) button.addEventListener("click", () => setTranslationFocus(button.dataset.translationFocus));
  translationClose.addEventListener("click", () => closeTranslation());
  copyButton.addEventListener("click", async () => {
    if (!summaryResult) return;
    try {
      await navigator.clipboard.writeText(summaryResult);
      copyLabel.textContent = "已复制";
      setTimeout(() => { if (copyButton.isConnected) copyLabel.textContent = "复制要点"; }, 1800);
    } catch { summaryStatus.textContent = "无法访问剪贴板，请手动选择总结文本复制。"; }
  });
  window.addEventListener("pagehide", suspend);
  mobile.addEventListener("change", () => { syncTranslationOrder(); syncPanelMode(); positionMenu(); });
  window.addEventListener("resize", positionMenu, { passive: true });
  window.visualViewport?.addEventListener("resize", positionMenu, { passive: true });
  // Hydration itself can publish an identity change while activate is waiting.
  window.addEventListener("reader:identitychange", () => {
    if (activeKind) resetSession();
  });
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.defaultPrevented
        || document.querySelector('dialog[open]:not(#reader-layer):not(#reader-ai-panel)')) return;
    const open = !translation.hidden || !panel.hidden || !menu.hidden;
    if (!open) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    closeTopLayer();
  }, true);
  return { sync, suspend, closeTopLayer };
}
