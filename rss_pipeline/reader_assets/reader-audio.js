const $ = (id) => document.getElementById(id);
const ACTIVE = new Set(["queued", "generating", "encoding"]);
const PREFIX = "rss-reader:audio:v1:";
const glyphs = {
  play: '<path d="m7 4 10 8-10 8Z"/>', pause: '<path d="M8 4v16M16 4v16"/>',
  headphones: '<path d="M4 14v-3a8 8 0 0 1 16 0v3M4 12H2v8h5v-8ZM20 12h2v8h-5v-8Z"/>',
  queue: '<path d="M3 5h18M3 11h12M3 17h8m7-2v6m-3-3h6"/>',
  close: '<path d="m6 6 12 12M18 6 6 18"/>', next: '<path d="m5 5 10 7-10 7Zm13 0v14"/>',
};
function node(tag, className, text) {
  const result = document.createElement(tag);
  if (className) result.className = className;
  if (text !== undefined) result.textContent = text;
  return result;
}
function button(label, action, icon) {
  const result = node("button", icon ? "audio-icon" : "text-button", icon ? undefined : label);
  result.type = "button";
  result.setAttribute("aria-label", label);
  result.title = label;
  if (icon) result.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true">' + glyphs[icon] + '</svg>';
  result.addEventListener("click", (event) => { event.stopPropagation(); action(); });
  return result;
}
function stored(key, fallback) {
  try { return JSON.parse(localStorage.getItem(PREFIX + key)) ?? fallback; }
  catch { return fallback; }
}
function remember(key, value) {
  try { localStorage.setItem(PREFIX + key, JSON.stringify(value)); }
  catch { /* Playback still works when persistent storage is unavailable. */ }
}
function clock(seconds) {
  if (!Number.isFinite(seconds)) return "时长待获取";
  seconds = Math.max(0, Math.floor(seconds));
  const hours = Math.floor(seconds / 3600);
  return (hours ? hours + ":" : "") + String(Math.floor(seconds / 60) % 60).padStart(hours ? 2 : 1, "0")
    + ":" + String(seconds % 60).padStart(2, "0");
}

export function createAudioController(hooks) {
  const media = document.createElement("audio");
  media.preload = "metadata";
  media.hidden = true;
  document.body.append(media);
  const panel = node("dialog", "audio-panel");
  panel.id = "audio-panel";
  panel.setAttribute("aria-labelledby", "audio-panel-title");
  document.body.append(panel);
  const bars = [node("section", "audio-bar"), node("section", "audio-bar audio-reader-bar")];
  bars[0].id = "audio-bar";
  bars[1].id = "reader-audio-bar";
  for (const bar of bars) { bar.hidden = true; bar.setAttribute("aria-label", "音频播放器"); }
  document.body.append(bars[0]);
  $("reader-layer").append(bars[1]);
  const notice = node("p", "audio-notice");
  notice.setAttribute("role", "status");
  notice.hidden = true;
  document.body.append(notice);
  let assets = new Map(), current = null, authenticated = false, ownerLoaded = false;
  let scope = "guest", playbackScope = scope, progress = stored("guest:progress", {});
  let queue = stored("guest:queue", []), queueVersion = 0, autoNext = stored("auto-next", true);
  const savedStatus = stored("status-filter", "all");
  let rate = stored("rate", 1), type = "all", personal = false, oldest = false;
  let status = ["all", "unfinished", "generating", "failed"].includes(savedStatus) ? savedStatus : "all";
  let library = new Set(stored("guest:library", [])), feedEnabled = false, feedURL = null;
  let libraryDates = stored("guest:library-dates", {});
  const dismissedTTS = new Set(stored("guest:removed-tts", []));
  const parents = new Map();
  let view = null, returnFocus = null, saving = false, refreshBusy = false, noticeTimer;
  let naturalSeconds = 0, lastPosition = 0, lastSave = 0, reconnects = 0, playError = "";
  let playAttempt = 0;
  const mediaFailures = new Set();
  let restorePosition = null, serverProgress = {}, remoteProgressBusy = new Set(), remoteProgressPending = new Map();
  let queueSave = Promise.resolve();
  let catalogSignature = "", catalogReady = false, catalogError = false;
  let channel;
  function pausePlayback() {
    playAttempt++;
    media.pause();
  }
  try { channel = new BroadcastChannel("rss-reader:audio-playback"); }
  catch { /* Single-tab playback continues without BroadcastChannel. */ }
  channel?.addEventListener("message", (event) => { if (event.data === "play") pausePlayback(); });
  const filters = node("div", "podcast-filters");
  filters.id = "podcast-filters";
  filters.hidden = true;
  $("today-filter").before(filters);

  function closeMenus(except = null) {
    document.querySelectorAll(".audio-more[open],.podcast-options[open]").forEach(menu => {
      if (menu !== except) menu.open = false;
    });
  }
  function prepareMenu(menu, summary) {
    menu.name = "podcast-menus";
    summary.addEventListener("click", () => {
      if (!menu.open) {
        window.dispatchEvent(new Event("reader:closemenus"));
        closeMenus(menu);
      }
    });
  }
  window.addEventListener("reader:closemenus", () => closeMenus());
  function dismissOutside(event) {
    document.querySelectorAll(".audio-more[open],.podcast-options[open]").forEach(menu => {
      if (!menu.contains(event.target)) menu.open = false;
    });
  }
  document.addEventListener("pointerdown", dismissOutside, true);
  document.addEventListener("focusin", dismissOutside);
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    const menu = document.querySelector(".audio-more[open],.podcast-options[open]");
    if (!menu) return;
    event.preventDefault(); event.stopPropagation();
    closeMenus();
    menu.querySelector("summary").focus({ preventScroll: true });
  }, true);

  function inform(message) {
    notice.textContent = message;
    notice.hidden = false;
    const parent = panel.open ? panel : $("reader-layer").open ? $("reader-layer") : document.body;
    parent.append(notice);
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => { notice.hidden = true; }, 6000);
  }
  async function api(path, options = {}) {
    const response = await fetch("/reader/api/audio" + path, {
      cache: "no-store", credentials: "same-origin", signal: AbortSignal.timeout(15000),
      ...options, headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      const error = new Error(typeof data.detail === "string" ? data.detail : "操作未完成，请重试。");
      error.status = response.status;
      error.code = data.detail?.code;
      if (data.detail?.message) error.message = data.detail.message;
      throw error;
    }
    return response.json();
  }
  function login() {
    closePanel();
    hooks.login();
  }
  const generationLogin = "请使用管理员账号登录后再试 AI 朗读。";
  function onError(error, generating = false) {
    if (error.status === 401 || error.status === 403) {
      authenticated = false;
      inform(generating ? generationLogin : "请登录后继续管理听单与订阅。");
    } else inform(error.message);
  }
  function parentAsset(entry, preferred = type) {
    if (!entry) return null;
    const matches = [...assets.values()].filter((asset) => asset.workflow_id === entry.workflowId && asset.guid === entry.guid);
    return matches.find((asset) => asset.kind === (preferred === "tts" ? "tts" : "native"))
      || matches[0] || null;
  }
  function entryFor(asset) {
    return hooks.entries().find((entry) => entry.workflowId === asset.workflow_id && entry.guid === asset.guid)
      || parents.get(JSON.stringify([asset.workflow_id, asset.guid])) || hooks.makeEntry(asset);
  }
  function extraEntries(entries) {
    const keys = new Set(entries.map((entry) => entry.key)), result = [];
    for (const asset of assets.values()) {
      const entry = entryFor(asset);
      if (entry && !keys.has(entry.key)) { keys.add(entry.key); result.push(entry); }
    }
    return result;
  }
  async function loadEntry(entry) {
    if (!entry?._audioOnly || entry._audioLoaded || entry.html) return entry;
    const asset = parentAsset(entry, "all");
    const data = await api("/assets/" + asset.id + "/article");
    const loaded = { ...entry, html: data.html, video: data.video, _audioLoaded: true };
    parents.set(entry.key, loaded);
    return loaded;
  }
  async function openParent(entry) {
    try { hooks.open(await loadEntry(entry)); }
    catch (error) { onError(error); }
  }
  function playable(asset) { return asset && (asset.kind === "native" || asset.state === "ready"); }
  function audioState(asset) {
    if (asset.kind === "native") {
      return ({ downloading: "正在准备订阅音频", snapshot_failed: "仅站内可听 · 订阅准备失败" })[asset.state] || "原声";
    }
    return ({ queued: "等待生成", generating: `生成中 · ${asset.completed_segments}/${asset.total_segments} 段`,
      encoding: "正在合成音频文件", failed: "朗读生成失败", cancelled: "已取消", expired: "音频已过期" })[asset.state] || "AI 朗读";
  }
  function duration(asset) {
    return asset.duration != null ? clock(asset.duration)
      : asset.kind === "tts" && asset.estimated_seconds ? "约 " + Math.ceil(asset.estimated_seconds / 60) + " 分钟" : "时长待获取";
  }
  function episodeNumber(asset) {
    const { season, episode } = asset.metadata;
    return season ? "S" + season + (episode ? " E" + episode : "")
      : episode ? "第 " + episode + " 期" : "";
  }
  function cover(asset, large = false) {
    const result = node("div", "audio-cover" + (large ? " audio-cover-large" : ""));
    if (asset.artwork_url) {
      const image = node("img");
      image.src = asset.artwork_url;
      image.alt = "";
      image.loading = "lazy";
      image.addEventListener("error", () => { image.remove(); result.textContent = asset.source.slice(0, 2); }, { once: true });
      result.append(image);
    } else result.textContent = asset.source.slice(0, 2) || "声音";
    return result;
  }
  function notifyChange() {
    hooks.changed();
    updateControls();
  }
  async function refresh() {
    if (refreshBusy) return;
    refreshBusy = true;
    try {
      const data = await api("");
      const catalogStateChanged = !catalogReady || catalogError;
      catalogReady = true;
      catalogError = false;
      const signature = JSON.stringify(data.assets);
      let changed = catalogStateChanged || signature !== catalogSignature || authenticated !== Boolean(data.authenticated);
      catalogSignature = signature;
      assets = new Map(data.assets.map((asset) => [asset.id, asset]));
      const wasAuthenticated = authenticated;
      authenticated = Boolean(data.authenticated);
      if (authenticated && (!ownerLoaded || !wasAuthenticated)) {
        changed = true;
        const saved = await api("/library");
        scope = "owner";
        library = new Set(saved.entries.map((entry) => entry.asset_id));
        libraryDates = Object.fromEntries(saved.entries.map((entry) => [entry.asset_id, entry.added_at]));
        serverProgress = saved.progress;
        feedEnabled = saved.feed_enabled;
        queueVersion = saved.queue_version;
        if (media.paused) {
          queue = saved.queue;
          progress = stored("owner:progress", {});
          for (const [id, value] of Object.entries(serverProgress)) progress[id] = value;
          autoNext = saved.auto_next;
        }
        ownerLoaded = true;
        if (saved.storage_warning) inform("音频存储接近上限，请在出发前清理或扩容。");
      } else if (!authenticated && wasAuthenticated) {
        scope = "guest";
        ownerLoaded = false;
        library = new Set(stored("guest:library", []));
        libraryDates = stored("guest:library-dates", {});
        if (media.paused) {
          progress = stored("guest:progress", {});
          queue = stored("guest:queue", []);
        }
      }
      if (!current) {
        const previous = assets.get(stored(scope + ":current", ""));
        if (previous && playable(previous)) { current = previous; playbackScope = scope; }
      } else if (assets.has(current.id)) current = assets.get(current.id);
      if (changed) notifyChange();
      else updateControls();
      return true;
    } catch (error) {
      catalogError = true;
      if (hooks.podcastActive()) inform(error.message);
      hooks.changed();
      return false;
    } finally { refreshBusy = false; }
  }
  async function requestListen(entry) {
    if (!entry) return;
    const asset = parentAsset(entry, "all");
    if (playable(asset)) {
      if (asset.kind === "tts" && !library.has(asset.id)) await setLibrary(asset, true);
      await play(asset); return;
    }
    if (asset && ACTIVE.has(asset.state)) { inform(audioState(asset)); return; }
    if (!authenticated) { inform(generationLogin); return; }
    if (saving) return;
    saving = true;
    try {
      const create = (confirm = false) => api("/jobs", { method: "POST", body: JSON.stringify({ workflow_id: entry.workflowId, guid: entry.guid, confirm_omissions: confirm }) });
      let generated;
      try { generated = asset ? await api("/assets/" + asset.id + "/retry", { method: "POST" }) : await create(); }
      catch (error) {
        if (error.code !== "confirm_omissions") throw error;
        if (!window.confirm(error.message)) return;
        generated = await create(true);
      }
      assets.set(generated.id, generated);
      library.add(generated.id);
      libraryDates[generated.id] ||= Date.now() / 1000;
      inform("已加入听单。生成完成后，点播放开始收听。");
      notifyChange();
    } catch (error) { onError(error, true); }
    finally { saving = false; }
  }
  async function setLibrary(asset, present) {
    if (!present && current?.id === asset.id && !media.paused
        && !window.confirm("移出听单会暂停正在播放的这条音频。继续移出？")) return false;
    if (!present && current?.id === asset.id) pausePlayback();
    let saved;
    if (authenticated) {
      await queueSave;
      try { saved = await api("/library/" + asset.id, { method: "PUT", body: JSON.stringify({ present }) }); }
      catch (error) { onError(error); return false; }
    }
    if (saved && !present) {
      queue = saved.queue;
      queueVersion = saved.queue_version;
      remember(scope + ":queue", queue);
    }
    if (!present) {
      queue = queue.filter((id) => id !== asset.id);
      remember(scope + ":queue", queue);
    }
    if (!authenticated && asset.kind === "tts") {
      if (present) dismissedTTS.delete(asset.id);
      else dismissedTTS.add(asset.id);
      remember("guest:removed-tts", [...dismissedTTS]);
    }
    if (present) library.add(asset.id);
    else library.delete(asset.id);
    if (present) libraryDates[asset.id] ||= Date.now() / 1000;
    else delete libraryDates[asset.id];
    remember(scope + ":library", [...library]);
    remember(scope + ":library-dates", libraryDates);
    notifyChange();
    if (view === "queue") renderPanel();
    return true;
  }
  function progressValue(id) { return progress[id] || {}; }
  function canResume(asset, saved) {
    return playable(asset) && !saved.completed && Number.isFinite(saved.position)
      && saved.position > 0 && (!asset.duration || saved.position < asset.duration);
  }
  function navigationCount(items) {
    const visible = items.filter(item => {
      if (item.audio_kind === "native") return true;
      if (item.audio_kind === "tts") return authenticated
        ? Boolean(item.audio_library || library.has(item.audio_id)) : !dismissedTTS.has(item.audio_id);
      return item.podcast_item;
    });
    return { total: visible.length, unread: visible.filter(item => item.audio_id
      && !item.audio_completed && !progressValue(item.audio_id).completed).length };
  }
  function persistQueue() {
    remember(scope + ":queue", queue);
    remember("auto-next", autoNext);
    if (!authenticated) return;
    const items = [...queue], enabled = autoNext;
    queueSave = queueSave.then(async () => {
      try {
        const data = await api("/queue", { method: "PUT", body: JSON.stringify({ items, auto_next: enabled, version: queueVersion }) });
        queueVersion = data.version;
      } catch (error) {
        if (error.status === 409) { ownerLoaded = false; inform("另一会话已更新队列；暂停同步，刷新后继续。"); }
        else onError(error);
      }
    });
  }
  async function enqueue(asset) {
    if (asset.id === current?.id || queue.includes(asset.id)) { inform("这条音频已在播放或队列中。"); return; }
    if (queue.length >= 100) { inform("队列最多保留 100 条，请先移除部分音频。"); return; }
    if (!await setLibrary(asset, true)) return;
    if (asset.id === current?.id || queue.includes(asset.id) || queue.length >= 100) return;
    queue.push(asset.id);
    persistQueue();
    inform("已加入播放队列。");
    updateControls();
    if (view === "queue") renderPanel();
  }
  async function play(asset) {
    if (!playable(asset)) { inform(audioState(asset) + "，就绪后可播放。"); return; }
    const attempt = ++playAttempt;
    playError = "";
    mediaFailures.delete(asset.id);
    reconnects = 0;
    if (current?.id !== asset.id || !media.src) {
      savePosition();
      current = asset;
      playbackScope = scope;
      naturalSeconds = 0;
      const saved = progressValue(asset.id);
      restorePosition = saved.completed ? 0 : saved.position || 0;
      lastPosition = restorePosition;
      media.src = asset.media_url;
      media.playbackRate = rate;
      queue = queue.filter((id) => id !== asset.id);
      persistQueue();
      remember(scope + ":current", asset.id);
      if ("mediaSession" in navigator) {
        navigator.mediaSession.metadata = new MediaMetadata({ title: asset.title, artist: asset.source,
          album: asset.kind === "native" ? "原声播客" : "AI 朗读" });
      }
    } else if (media.error) {
      restorePosition = media.currentTime || progressValue(asset.id).position || 0;
      media.load();
    }
    try { await media.play(); }
    catch {
      if (attempt === playAttempt && current?.id === asset.id && media.paused) {
        playError = "播放未开始，请再点一次播放。";
        inform(playError);
      }
    }
    if (attempt !== playAttempt) return;
    updateControls();
    if (view === "player" || view === "queue") renderPanel();
    notifyChange();
  }
  function toggle() {
    if (!current) return;
    if (media.paused) {
      if (media.error) { restorePosition = media.currentTime || progressValue(current.id).position || 0; media.load(); }
      play(current);
    } else pausePlayback();
  }
  function closePlayback() {
    if (!current) return;
    savePosition();
    pausePlayback();
    current = null;
    restorePosition = null;
    media.removeAttribute("src");
    media.load();
    remember(playbackScope + ":current", "");
    remember(scope + ":current", "");
    if ("mediaSession" in navigator) navigator.mediaSession.metadata = null;
    updateControls();
    hooks.changed();
  }
  function seek(position) {
    if (!Number.isFinite(media.duration)) return;
    naturalSeconds = 0;
    media.currentTime = Math.min(media.duration, Math.max(0, position));
    lastPosition = media.currentTime;
    savePosition();
    updateControls();
  }
  function next() {
    let skipped = 0;
    while (queue.length) {
      const asset = assets.get(queue.shift());
      if (playable(asset)) { persistQueue(); play(asset); if (skipped) inform(`${skipped} 条尚未就绪，已跳过。`); return; }
      skipped++;
    }
    persistQueue();
    if (skipped) inform(`${skipped} 条尚未就绪，已保留在听单。`);
    else inform("队列已播完。");
    updateControls();
    if (view === "queue") renderPanel();
  }
  function savePosition(completed = null) {
    if (!current || restorePosition != null || !media.src) return;
    const id = current.id;
    const old = progressValue(id);
    const value = { position: media.currentTime || 0, completed: completed ?? Boolean(old.completed),
      updated_at: Date.now() / 1000 };
    progress[id] = value;
    remember(playbackScope + ":progress", progress);
    if (Boolean(old.completed) !== value.completed
        || (hooks.podcastActive() && canResume(current, old) !== canResume(current, value))) hooks.changed();
    if (authenticated && playbackScope === "owner") syncRemoteProgress(id, value);
  }
  async function syncRemoteProgress(id, value) {
    if (!authenticated || !ownerLoaded) return;
    if (remoteProgressBusy.has(id)) { remoteProgressPending.set(id, value); return; }
    remoteProgressBusy.add(id);
    let saved = false;
    try {
      const data = await api("/progress/" + id, { method: "PUT", body: JSON.stringify({
        position: value.position, completed: value.completed, version: serverProgress[id]?.version || 0,
      }) });
      serverProgress[id] = { ...value, version: data.version };
      saved = true;
    } catch (error) {
      if (error.status === 409) {
        if (current?.id === id) pausePlayback();
        ownerLoaded = false;
        inform("另一会话已更新播放记录；已暂停，刷新后继续。");
      } else if (error.status === 401) authenticated = false;
    } finally {
      remoteProgressBusy.delete(id);
      const pending = remoteProgressPending.get(id);
      remoteProgressPending.delete(id);
      if (pending && saved) syncRemoteProgress(id, pending);
    }
  }
  function markCompleted(asset, completed) {
    const saved = progressValue(asset.id);
    const value = { position: saved.position || 0, completed, updated_at: saved.updated_at };
    progress[asset.id] = value;
    remember(scope + ":progress", progress);
    if (authenticated) syncRemoteProgress(asset.id, value);
    notifyChange();
  }
  function controls(compact = false) {
    const result = node("div", "audio-controls");
    if (!compact) result.append(button("后退 15 秒", () => seek(media.currentTime - 15)));
    const playButton = button(media.paused ? "播放" : "暂停", toggle, media.paused ? "play" : "pause");
    playButton.dataset.audioToggle = "";
    result.append(playButton);
    if (!compact) result.append(button("前进 30 秒", () => seek(media.currentTime + 30)));
    return result;
  }
  function timeControl() {
    const wrap = node("div", "audio-time");
    const range = node("input", "audio-seek");
    range.type = "range"; range.min = "0"; range.max = "100"; range.step = "1"; range.value = "0";
    range.setAttribute("aria-label", "播放进度");
    range.dataset.audioSeek = "";
    range.addEventListener("input", () => seek(Number(range.value)));
    const times = node("span", "audio-times");
    times.dataset.audioTimes = "";
    wrap.append(range, times);
    return wrap;
  }
  function speedButton() {
    const speeds = [0.75, 1, 1.25, 1.5, 1.75, 2];
    const result = button(rate + "×", () => {
      rate = speeds[(speeds.indexOf(rate) + 1) % speeds.length];
      media.playbackRate = rate;
      remember("rate", rate);
      updateControls();
    });
    result.dataset.audioSpeed = "";
    result.setAttribute("aria-label", "切换播放倍速，当前 " + rate + " 倍");
    return result;
  }
  function renderBars() {
    for (const bar of bars) {
      bar.replaceChildren();
      if (!current) continue;
      const title = button(current.title, () => openPanel("player"));
      title.className = "audio-bar-title";
      title.replaceChildren(node("span", "audio-bar-name", current.title));
      const typeLabel = node("span", "audio-bar-kind", current.kind === "native" ? "原声" : "AI 朗读");
      title.prepend(typeLabel);
      const queueButton = button("播放队列，" + queue.length + " 条", () => openPanel("queue"), "queue");
      queueButton.dataset.audioQueue = "";
      const dismissButton = button("关闭播放器", closePlayback, "close");
      dismissButton.dataset.audioDismiss = "";
      bar.append(cover(current), title, controls(true), timeControl(), speedButton(), queueButton, dismissButton);
    }
  }
  function updateControls() {
    const readerOpen = $("reader-layer").open;
    for (const [index, bar] of bars.entries()) {
      if (bar.dataset.asset !== current?.id) { renderBars(); break; }
    }
    for (const [index, bar] of bars.entries()) {
      bar.dataset.asset = current?.id || "";
      bar.hidden = !current || (index === 0 ? readerOpen : !readerOpen);
    }
    document.body.classList.toggle("has-audio-player", Boolean(current));
    for (const range of document.querySelectorAll("[data-audio-seek]")) {
      const length = Number.isFinite(media.duration) ? media.duration : current?.duration;
      range.disabled = !length || !media.src;
      range.max = String(length || 1);
      range.value = String(media.src ? media.currentTime : progressValue(current?.id).position || 0);
      range.setAttribute("aria-valuetext", clock(Number(range.value)) + " / " + clock(length));
    }
    for (const label of document.querySelectorAll("[data-audio-times]")) {
      label.textContent = clock(media.src ? media.currentTime : progressValue(current?.id).position || 0) + " / " + clock(Number.isFinite(media.duration) ? media.duration : current?.duration);
    }
    for (const control of document.querySelectorAll("[data-audio-toggle]")) {
      control.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true">' + glyphs[media.paused ? "play" : "pause"] + '</svg>';
      control.setAttribute("aria-label", media.paused ? "播放" : "暂停");
      control.title = media.paused ? "播放" : "暂停";
    }
    for (const control of document.querySelectorAll("[data-audio-speed]")) {
      control.textContent = rate + "×";
      control.setAttribute("aria-label", "切换播放倍速，当前 " + rate + " 倍");
    }
    for (const control of document.querySelectorAll("[data-audio-queue]")) {
      control.title = "播放队列，" + queue.length + " 条";
      control.setAttribute("aria-label", control.title);
    }
    for (const control of document.querySelectorAll("[data-audio-row-toggle]")) {
      const playing = control.dataset.audioRowToggle === current?.id && !media.paused;
      control.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true">' + glyphs[playing ? "pause" : "play"] + '</svg>';
      control.setAttribute("aria-label", playing ? "暂停" : "播放");
      control.title = playing ? "暂停" : "播放";
    }
    for (const row of document.querySelectorAll("[data-audio-asset]")) {
      const value = progressValue(row.dataset.audioAsset);
      const asset = assets.get(row.dataset.audioAsset);
      const position = current?.id === asset?.id && media.src ? media.currentTime : value.position || 0;
      const label = row.querySelector(".audio-listen-state");
      if (label) label.textContent = value.completed ? "已听完" : position ? "已听 " + clock(position) : "尚未收听";
      const meter = row.querySelector("progress");
      if (meter) { meter.hidden = !position; meter.value = position; }
    }
    const card = $("continue-listening");
    if (card) updateContinuation(card, assets.get(card.dataset.resumeId));
  }
  function closePanel() {
    if (panel.open) panel.close();
    view = null;
    feedURL = null;
    document.body.classList.remove("has-docked-audio-queue");
    returnFocus?.focus({ preventScroll: true });
  }
  function openPanel(nextView) {
    if (!panel.open) returnFocus = document.activeElement;
    view = nextView;
    renderPanel();
    if (!panel.open) {
      if (nextView === "queue" && matchMedia("(min-width: 1280px)").matches && !$("reader-layer").open) {
        document.body.classList.add("has-docked-audio-queue");
        panel.show();
      } else panel.showModal();
    }
    panel.querySelector("button")?.focus();
  }
  function renderPanel() {
    if (!view) return;
    panel.className = "audio-panel audio-panel-" + view;
    const heading = node("header", "audio-panel-head");
    const title = node("h2", "", ({ player: "正在收听", queue: "播放队列", subscription: "私有订阅" })[view]);
    title.id = "audio-panel-title";
    heading.append(title, button("关闭", closePanel, "close"));
    const content = node("div", "audio-panel-content");
    panel.replaceChildren(heading, content);
    if (view === "player") {
      if (!current) { content.append(node("p", "", "选择一条音频开始收听。")); return; }
      const entry = entryFor(current);
      content.append(cover(current, true), node("p", "audio-origin", current.kind === "native" ? "原声播客" : "AI 朗读"),
        node("h3", "audio-playing-title", current.title), node("p", "audio-source", current.source),
        timeControl(), controls(), speedButton());
      const actions = node("div", "audio-player-actions");
      actions.append(button("播放下一条", next, "next"), button("查看队列 · " + queue.length, () => openPanel("queue")));
      if (entry) actions.append(button(current.kind === "native" ? "查看节目说明" : "查看原文", () => { closePanel(); openParent(entry); }));
      content.append(actions, node("p", "audio-source", entry && hooks.isRead(entry) ? "原文已读 · 播放进度独立保存" : "说明 / 原文未读 · 收听不会标为已读"));
      if (playError) content.append(node("p", "audio-error", playError), button("重新连接", toggle));
    } else if (view === "queue") {
      const ready = queue.map((id) => assets.get(id)).filter(Boolean);
      const known = ready.every((asset) => asset.duration != null);
      const seconds = ready.reduce((sum, asset) => sum + (asset.duration || 0), 0);
      content.append(node("p", "audio-source", known ? `${ready.length} 条 · ${clock(seconds)} · ${rate}× 约 ${Math.ceil(seconds / rate / 60)} 分钟` : `${ready.length} 条 · 部分时长待获取`));
      const label = node("label", "audio-auto-next");
      const input = node("input"); input.type = "checkbox"; input.checked = autoNext;
      input.addEventListener("change", () => { autoNext = input.checked; persistQueue(); });
      label.append(input, "听完自动下一条");
      content.append(label);
      if (current) content.append(node("p", "audio-queue-current", "当前 · " + current.title));
      if (!ready.length) content.append(node("p", "audio-source", "队列里还没有后续音频。从列表点“入队”准备接下来要听的内容。"));
      ready.forEach((asset, index) => {
        const row = node("div", "audio-queue-row");
        const info = node("div", "audio-queue-info");
        info.append(node("strong", "", asset.title), node("span", "audio-source", audioState(asset) + " · " + duration(asset)));
        const up = button("上移", () => { [queue[index - 1], queue[index]] = [queue[index], queue[index - 1]]; persistQueue(); renderPanel(); });
        up.disabled = index === 0;
        row.append(info, up, button("移除", () => { queue = queue.filter((id) => id !== asset.id); persistQueue(); renderPanel(); }));
        content.append(row);
      });
    } else if (view === "subscription") {
      content.append(node("p", "", "将我的听单添加到播客 App，出发前下载。两种声音使用同一份音频资产。"),
        node("p", "audio-source", "只发布听单中已就绪的音频，最多最近 90 天 / 100 集。外部 App 的播放进度独立保存。"));
      if (!authenticated) { content.append(node("p", "", "登录后可以管理私有听单订阅。"), button("前往登录", login)); return; }
      content.append(node("p", "audio-source", `${library.size} 条听单内容 · ${feedEnabled ? "私有订阅已启用" : "私有订阅未启用"}`));
      if (feedURL) {
        const input = node("input", "audio-feed-url"); input.value = feedURL; input.readOnly = true;
        input.setAttribute("aria-label", "私有播客订阅链接，仅本次显示");
        content.append(input, button("复制订阅链接", async () => {
          try { await navigator.clipboard.writeText(feedURL); inform("订阅链接已复制。"); }
          catch { input.focus(); input.select(); inform("请复制已选中的订阅链接。"); }
        }), node("p", "audio-source", "链接仅本次显示。任何持有链接的人都能收听；请勿公开分享。"));
      } else content.append(button(feedEnabled ? "更换订阅链接" : "创建私有订阅", async () => {
        if (feedEnabled && !window.confirm("更换后旧链接立即失效，播客 App 需要重新订阅。继续更换？")) return;
        try { const data = await api("/subscription", { method: "POST" }); feedURL = data.url; feedEnabled = true; renderPanel(); }
        catch (error) { onError(error); }
      }));
      content.append(node("ol", "audio-subscribe-steps"));
      for (const text of ["在播客 App 中选择“通过 URL 添加节目”。", "粘贴订阅链接并订阅。", "出发前下载，弱网时继续收听。"]) content.lastElementChild.append(node("li", "", text));
      if (feedEnabled) content.append(button("停用私有订阅", async () => {
        if (!window.confirm("停用后订阅链接及音频下载链接立即失效。已下载文件无法远程删除。继续停用？")) return;
        try { await api("/subscription", { method: "DELETE" }); feedEnabled = false; feedURL = null; renderPanel(); }
        catch (error) { onError(error); }
      }));
      content.append(node("p", "audio-source", "停用或更换链接会立即撤销旧链接；已下载到 App 的文件无法远程删除。"));
    }
    updateControls();
  }
  function renderFilters() {
    filters.hidden = !hooks.podcastActive();
    if (filters.hidden) closeMenus();
    if (filters.hidden || filters.childElementCount) return;
    const quick = node("div", "podcast-quick-filter");
    quick.setAttribute("aria-label", "收听状态");
    for (const [value, label] of [["all", "全部节目"], ["unfinished", "未听完"]]) {
      const choice = button(label, () => {
        status = value;
        select.value = value === "unfinished" ? "all" : status;
        remember("status-filter", status);
        quick.querySelectorAll("button").forEach(control => control.setAttribute("aria-pressed", String(control === choice)));
        hooks.changed();
      });
      choice.setAttribute("aria-pressed", String(status === value)); quick.append(choice);
    }
    const options = node("details", "podcast-options"); options.id = "podcast-options";
    const summary = node("summary", "text-button", "更多筛选");
    prepareMenu(options, summary);
    const advanced = node("div", "podcast-options-content");
    const kinds = node("div", "audio-type-filter"); kinds.setAttribute("aria-label", "音频类型");
    for (const [value, label] of [["all", "全部音频"], ["native", "原声"], ["tts", "AI 朗读"]]) {
      const choice = button(label, () => { type = value; kinds.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b === choice))); hooks.changed(); });
      choice.setAttribute("aria-pressed", String(type === value)); kinds.append(choice);
    }
    const select = node("select", "audio-status-filter"); select.setAttribute("aria-label", "音频状态");
    for (const [value, label] of [["all", "全部状态"], ["generating", "生成中"], ["failed", "需处理"]]) {
      const option = node("option", "", label); option.value = value; select.append(option);
    }
    select.value = status === "unfinished" ? "all" : status;
    select.addEventListener("change", () => {
      status = select.value; remember("status-filter", status);
      quick.querySelectorAll("button").forEach((control, index) => control.setAttribute("aria-pressed", String(status === (index ? "unfinished" : "all"))));
      hooks.changed();
    });
    const mine = button("我的听单", () => { personal = !personal; mine.setAttribute("aria-pressed", String(personal)); hooks.changed(); });
    mine.setAttribute("aria-pressed", "false");
    const sort = button("最近可听", () => {
      oldest = !oldest;
      const label = oldest ? "最早可听" : "最近可听";
      sort.textContent = label;
      sort.setAttribute("aria-label", label);
      sort.title = label;
      hooks.changed();
    });
    advanced.append(kinds, select, mine, sort, button("私有订阅", () => openPanel("subscription")));
    options.append(summary, advanced); filters.append(quick, options);
  }
  function viewEntries(entries) {
    const selected = [...entries, ...extraEntries(entries)].filter((entry) => {
      const asset = parentAsset(entry);
      if (!asset) return entry.view === "podcast" && type === "all" && status === "all" && !personal;
      if (asset.kind === "tts" && (authenticated ? !library.has(asset.id) : dismissedTTS.has(asset.id))) return false;
      if (type !== "all" && asset.kind !== type) return false;
      if (personal && !library.has(asset.id)) return false;
      if (status === "unfinished" && progressValue(asset.id).completed) return false;
      if (status === "generating" && !ACTIVE.has(asset.state)) return false;
      if (status === "failed" && !["failed", "expired", "snapshot_failed"].includes(asset.state) && !mediaFailures.has(asset.id)) return false;
      return true;
    });
    return selected.sort((a, b) => {
      const aa = parentAsset(a), bb = parentAsset(b);
      const timestamp = (entry, asset) => personal ? (libraryDates[asset?.id] || asset?.created_at || 0) * 1000
        : asset?.kind === "tts" ? asset.created_at * 1000 : entry.timestamp || (asset?.created_at || 0) * 1000;
      return (oldest ? 1 : -1) * (timestamp(a, aa) - timestamp(b, bb)) || a.key.localeCompare(b.key);
    });
  }
  function renderEntry(entry) {
    const asset = parentAsset(entry);
    const row = node("div", "podcast-entry"); row.dataset.entry = entry.key; row.tabIndex = -1;
    const info = node("div", "podcast-info");
    const title = button(hooks.title(entry), () => openParent(entry)); title.className = "podcast-title";
    info.append(title);
    if (!asset) {
      const availability = catalogError ? "音频信息暂不可用，请刷新重试"
        : !catalogReady ? "音频信息读取中…" : "本条没有音频 · 点标题查看节目说明";
      info.append(node("p", "audio-source podcast-availability", hooks.source(entry) + " · " + availability));
      row.append(node("div", "audio-cover", hooks.source(entry).slice(0, 2)), info);
      return row;
    }
    const value = progressValue(asset.id);
    row.dataset.audioAsset = asset.id;
    const meta = node("p", "podcast-meta");
    const number = episodeNumber(asset);
    const source = hooks.source(entry);
    const detail = [number, source === title.textContent ? "" : source].filter(Boolean).join(" · ");
    if (detail) meta.append(node("span", "podcast-detail", detail));
    meta.append(node("span", "", duration(asset)),
      node("span", "audio-kind", asset.kind === "native" ? "原声" : "AI 朗读"),
      node("span", "audio-listen-state", value.completed ? "已听完" : value.position ? "已听 " + clock(value.position) : "尚未收听"));
    info.append(meta, node("p", "audio-source", (asset.kind === "native" ? "说明" : "原文") + (hooks.isRead(entry) ? "已读" : "未读")));
    if (asset.state !== "ready" && !["available", "cached"].includes(asset.state)) info.append(node("p", asset.state === "failed" ? "audio-error" : "audio-source", audioState(asset)));
    if (mediaFailures.has(asset.id)) info.append(node("p", "audio-error", "音频连接失败 · 点播放重试，已保留进度"));
    if (asset.duration) {
      const meter = node("progress", "audio-row-progress"); meter.max = asset.duration; meter.value = value.position || 0;
      meter.hidden = !value.position;
      meter.setAttribute("aria-label", "已听进度"); info.append(meter);
    }
    const actions = node("div", "podcast-actions");
    if (playable(asset)) {
      const control = button(current?.id === asset.id && !media.paused ? "暂停" : "播放", () => current?.id === asset.id && !media.paused ? pausePlayback() : play(asset), current?.id === asset.id && !media.paused ? "pause" : "play");
      control.dataset.audioRowToggle = asset.id;
      actions.append(control);
    } else if (!ACTIVE.has(asset.state)) actions.append(button("重试", () => requestListen(entry)));
    else actions.append(button("入队", () => enqueue(asset)));
    const more = node("details", "audio-more");
    const summary = node("summary", "text-button", "更多"); summary.setAttribute("aria-label", "更多音频操作");
    prepareMenu(more, summary);
    const menu = node("div", "audio-more-menu");
    more.addEventListener("toggle", () => {
      if (!more.open) return;
      const trigger = summary.getBoundingClientRect();
      const bottom = bars[0].hidden ? innerHeight : bars[0].getBoundingClientRect().top;
      menu.classList.toggle("audio-more-above", trigger.bottom + menu.offsetHeight > bottom
        && trigger.top >= menu.offsetHeight);
    });
    menu.addEventListener("click", event => {
      if (!event.target.closest("button")) return;
      more.open = false;
      summary.focus({ preventScroll: true });
    }, true);
    menu.append(button("入队", () => { enqueue(asset); more.open = false; }), button(library.has(asset.id) ? "移出听单" : "加入听单", () => setLibrary(asset, !library.has(asset.id))),
      button(value.completed ? "标为未听完" : "标为已听完", () => markCompleted(asset, !value.completed)));
    if (ACTIVE.has(asset.state)) menu.append(button("取消生成", async () => {
      try { await api("/assets/" + asset.id + "/cancel", { method: "POST" }); refresh(); } catch (error) { onError(error); }
    }));
    if (asset.kind === "native" && asset.state === "snapshot_failed") menu.append(button("重试订阅下载", async () => {
      try { await api("/assets/" + asset.id + "/retry", { method: "POST" }); await refresh(); }
      catch (error) { onError(error); }
    }));
    more.append(summary, menu);
    actions.append(more);
    row.append(cover(asset), info, actions);
    return row;
  }

  function updateContinuation(card, asset) {
    if (!asset) return;
    const active = current?.id === asset.id;
    const playing = active && !media.paused;
    const position = active && media.src && restorePosition == null
      ? media.currentTime : progressValue(asset.id).position;
    const total = active && Number.isFinite(media.duration) ? media.duration : asset.duration;
    const meter = card.querySelector("progress");
    meter.hidden = !total;
    if (total) { meter.max = total; meter.value = position; }
    let statusText = "已听 " + clock(position);
    if (total) {
      const left = Math.max(0, total - position);
      statusText += "，还有 " + (left < 60 ? Math.ceil(left) + " 秒" : Math.round(left / 60) + " 分钟");
    }
    card.querySelector(".continue-listening-status").textContent = statusText;
    const control = card.querySelector("button");
    const label = playing ? "暂停收听" : "继续收听";
    if (control.title !== label) {
      control.title = label;
      control.setAttribute("aria-label", label);
      control.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true">'
        + glyphs[playing ? "pause" : "play"] + "</svg>";
    }
  }

  function renderContinuation(rows) {
    // Only offer episodes that passed the current source, date and audio filters.
    let asset;
    for (const row of rows) {
      const candidate = assets.get(row.dataset.audioAsset);
      if (!candidate) continue;
      const saved = progressValue(candidate.id);
      if (!canResume(candidate, saved)) continue;
      if (candidate.id === current?.id) { asset = candidate; break; }
      if (!asset || saved.updated_at > (progressValue(asset.id).updated_at || 0)) asset = candidate;
    }
    if (!asset) return null;
    const card = node("section", "continue-listening");
    card.id = "continue-listening";
    card.dataset.resumeId = asset.id;
    card.setAttribute("aria-label", "继续收听");
    const artwork = cover(asset);
    artwork.setAttribute("aria-hidden", "true");
    if (!asset.artwork_url) {
      const icon = node("span", "continue-listening-icon");
      icon.innerHTML = '<svg viewBox="0 0 24 24"><rect x="9" y="2" width="6" height="13" rx="3"/>'
        + '<path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3M8 22h8"/></svg>';
      artwork.replaceChildren(node("span", "continue-listening-show", asset.source || asset.title), icon);
    }
    const copy = node("div", "continue-listening-copy");
    const number = episodeNumber(asset) || asset.source;
    const meta = [number, asset.kind === "native" ? "原声" : "AI 朗读", duration(asset)];
    const meter = node("progress", "audio-continue-track");
    meter.setAttribute("aria-label", "已听进度");
    copy.append(node("h2", "", asset.title), node("p", "", meta.join(" · ")), meter,
      node("p", "continue-listening-status"));
    const control = button("继续收听", () => current?.id === asset.id ? toggle() : play(asset), "play");
    card.append(artwork, copy, control);
    updateContinuation(card, asset);
    return card;
  }

  media.addEventListener("loadedmetadata", () => {
    if (restorePosition != null) {
      media.currentTime = Math.max(0, Math.min(restorePosition, (media.duration || restorePosition) - 0.01));
      lastPosition = media.currentTime;
      restorePosition = null;
    }
    if (current && Number.isFinite(media.duration)) current.duration = media.duration;
    updateControls();
  });
  media.addEventListener("play", () => { channel?.postMessage("play"); naturalSeconds = 0; lastPosition = media.currentTime; updateControls(); });
  media.addEventListener("pause", () => { savePosition(); updateControls(); });
  media.addEventListener("seeking", () => { naturalSeconds = 0; lastPosition = media.currentTime; });
  media.addEventListener("seeked", () => { savePosition(); });
  media.addEventListener("timeupdate", () => {
    const delta = media.currentTime - lastPosition;
    if (!media.paused && !media.seeking && delta > 0 && delta < 3) naturalSeconds += delta;
    lastPosition = media.currentTime;
    if (current && !progressValue(current.id).completed && naturalSeconds >= 2 && media.duration && media.currentTime >= media.duration * 0.95 && media.duration - media.currentTime <= 30) savePosition(true);
    if (Date.now() - lastSave > 5000) { lastSave = Date.now(); savePosition(); }
    updateControls();
  });
  media.addEventListener("ended", () => {
    if (naturalSeconds >= 0.5) { savePosition(true); if (autoNext) next(); }
    else savePosition();
    notifyChange();
  });
  media.addEventListener("error", () => {
    if (!current) return;
    if (reconnects < 2 && media.error?.code === MediaError.MEDIA_ERR_NETWORK) {
      reconnects++;
      const failedId = current.id;
      restorePosition = media.currentTime || progressValue(current.id).position || 0;
      setTimeout(() => { if (current?.id === failedId) { media.load(); media.play().catch(() => {}); } }, reconnects * 1000);
    } else { playError = "音频暂时无法连接。播放位置已保留，可以重试或播放下一条。";
      mediaFailures.add(current.id); inform(playError); hooks.changed(); if (view === "player") renderPanel(); }
  });
  window.addEventListener("pagehide", () => { savePosition(); persistQueue(); });
  document.addEventListener("visibilitychange", () => { if (document.hidden) savePosition(); });
  panel.addEventListener("cancel", (event) => { event.preventDefault(); closePanel(); });
  panel.addEventListener("close", () => { view = null; feedURL = null; document.body.classList.remove("has-docked-audio-queue"); if (!notice.hidden) document.body.append(notice); });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && panel.open && document.body.classList.contains("has-docked-audio-queue")) {
      event.preventDefault(); closePanel();
    }
  });
  if ("mediaSession" in navigator) {
    for (const [action, handler] of Object.entries({ play: () => current && play(current), pause: pausePlayback, nexttrack: next,
      seekbackward: () => seek(media.currentTime - 15), seekforward: () => seek(media.currentTime + 30),
      seekto: (event) => seek(event.seekTime) })) {
      try { navigator.mediaSession.setActionHandler(action, handler); } catch { /* Capability varies by browser. */ }
    }
  }
  setInterval(() => { if ((hooks.podcastActive() || current && !media.paused)
    && [...assets.values()].some((asset) => ACTIVE.has(asset.state) || asset.state === "downloading")) refresh(); }, 2500);
  return { refresh, renderEntry, renderContinuation, viewEntries, parentAsset, updateControls, renderFilters, extraEntries, loadEntry, navigationCount,
    catalogError: () => catalogError,
    isPodcast: (entry) => Boolean(parentAsset(entry)) || entry.view === "podcast",
    unfinished: (entry) => Boolean(parentAsset(entry)) && !progressValue(parentAsset(entry).id).completed,
    subscription: () => openPanel("subscription"), requestListen };
}
