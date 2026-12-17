const MEDIA_NS = "http://search.yahoo.com/mrss/";
const ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd";
const EMBED_RULES = [
  { provider: "bilibili", origin: "https://player.bilibili.com", path: /^\/player\.html$/u,
    params: { bvid: /^BV[0-9A-Za-z]{10}$/u, aid: /^[1-9][0-9]{0,19}$/u,
      cid: /^[1-9][0-9]{0,19}$/u, page: /^[1-9][0-9]{0,3}$/u, autoplay: /^0$/u },
    required: (params) => (params.has("bvid") || params.has("aid")) && params.get("autoplay") === "0" },
  { provider: "youtube", origin: "https://www.youtube.com", path: /^\/embed\/[A-Za-z0-9_-]{11}$/u,
    params: { autoplay: /^0$/u, playsinline: /^1$/u },
    required: (params) => params.get("autoplay") === "0" && params.get("playsinline") === "1" },
];

function webURL(value, base) {
  if (!value || /[\u0000-\u0020\u007f\\]/u.test(value)) return "";
  try {
    const url = new URL(value, base);
    return ["https:", "http:"].includes(url.protocol) && !url.username && !url.password ? url.href : "";
  } catch { return ""; }
}

function embedDescriptor(value, poster) {
  if (!webURL(value)) return null;
  const url = new URL(value);
  for (const rule of EMBED_RULES) {
    if (value.match(/^https:\/\/([^/?#]+)/iu)?.[1].toLowerCase() !== new URL(rule.origin).host) continue;
    if (url.origin !== rule.origin || !rule.path.test(url.pathname) || url.hash) continue;
    if (!rule.required(url.searchParams)) continue;
    if ([...url.searchParams].some(([key, value]) => !rule.params[key]?.test(value)
        || url.searchParams.getAll(key).length !== 1)) continue;
    return { kind: "embed", provider: rule.provider, src: url.href, poster };
  }
  return null;
}

function fileDescriptor(value, poster, base) {
  const src = webURL(value, base);
  if (!src) return null;
  const url = new URL(src);
  const filename = url.pathname.split("/").pop();
  if (!/\.(mp4|webm)$/iu.test(filename) && !(url.hostname === "video.twimg.com" && !filename.includes("."))) return null;
  return { kind: "file", provider: "file", src, poster };
}

function parseDuration(value) {
  const text = String(value || "").trim();
  if (!text) return null;
  const numeric = Number(text);
  if (Number.isFinite(numeric) && numeric > 0 && numeric <= 24 * 60 * 60) return numeric;
  if (!/^\d{1,3}(?::\d{1,2}){1,2}$/u.test(text)) return null;
  const parts = text.split(":").map(Number);
  if (parts.length === 3 && (parts[1] >= 60 || parts[2] >= 60)) return null;
  if (parts.length === 2 && parts[1] >= 60) return null;
  const seconds = parts.reduce((total, part) => total * 60 + part, 0);
  return seconds > 0 && seconds <= 24 * 60 * 60 ? seconds : null;
}

function itemDuration(item, media) {
  const values = [
    ...media.filter((node) => node.localName === "content").map((node) => node.getAttribute("duration")),
    ...Array.from(item.getElementsByTagNameNS(ITUNES_NS, "duration")).map((node) => node.textContent),
    ...Array.from(item.children)
      .filter((node) => !node.namespaceURI && node.localName?.toLowerCase() === "duration")
      .map((node) => node.textContent),
  ];
  return values.map(parseDuration).find((seconds) => seconds !== null) ?? null;
}

export function readVideoDescriptor(item, base) {
  const media = Array.from(item.getElementsByTagNameNS(MEDIA_NS, "*"));
  const poster = webURL(media.find((node) => node.localName === "thumbnail")?.getAttribute("url"), base) || null;
  const durationSeconds = itemDuration(item, media);
  const withDuration = (descriptor) => descriptor && durationSeconds !== null
    ? { ...descriptor, durationSeconds } : descriptor;
  for (const node of media.filter((node) => node.localName === "player")) {
    const descriptor = embedDescriptor(node.getAttribute("url"), poster);
    if (descriptor) return withDuration(descriptor);
  }
  const files = [...media.filter((node) => node.localName === "content"),
    ...Array.from(item.children).filter((node) => node.localName === "enclosure")];
  for (const node of files) {
    const descriptor = fileDescriptor(node.getAttribute("url"), poster, base);
    if (descriptor) return withDuration(descriptor);
  }
  return null;
}

export function prepareVideoContent(container, descriptor, original, base) {
  for (const video of container.querySelectorAll("video")) {
    if (descriptor) { video.remove(); continue; }
    const fallback = document.createElement("p");
    const poster = webURL(video.getAttribute("poster"), base);
    if (poster) {
      const image = document.createElement("img");
      image.src = poster;
      image.alt = "视频封面";
      fallback.append(image);
    }
    const label = document.createElement(original ? "a" : "span");
    label.textContent = "视频格式暂不支持，请前往原文观看。";
    if (original) { label.href = original; label.target = "_blank"; label.rel = "noopener noreferrer"; }
    fallback.append(label);
    video.replaceWith(fallback);
  }
  if (descriptor?.poster) {
    for (const image of container.querySelectorAll("img")) {
      if (image.src !== descriptor.poster) continue;
      const parent = image.parentElement;
      image.remove();
      if (parent.matches("p, figure, a") && !parent.textContent.trim() && !parent.children.length) parent.remove();
    }
  }
}

export function createVideoPlayer(descriptor, {
  title, original, hasOriginal = !!original, showPosterFallback = false,
}) {
  const validated = descriptor.kind === "embed" ? embedDescriptor(descriptor.src, descriptor.poster)
    : fileDescriptor(descriptor.src, descriptor.poster);
  if (!validated || validated.provider !== descriptor.provider) return null;
  const root = document.createElement("section");
  root.className = "reader-video";
  root.dataset.kind = descriptor.kind;
  root.dataset.provider = descriptor.provider;
  root.setAttribute("aria-label", "视频播放器");
  const stage = document.createElement("div");
  stage.className = "video-stage";
  const cover = document.createElement("div");
  cover.className = "video-cover";
  const poster = webURL(descriptor.poster);
  const coverState = showPosterFallback ? document.createElement("span") : null;
  if (coverState) {
    coverState.className = "video-cover-state";
    coverState.textContent = poster ? "正在载入封面" : "暂无封面";
    cover.append(coverState);
  }
  if (poster) {
    const image = document.createElement("img");
    image.src = poster;
    image.alt = "视频封面";
    image.addEventListener("load", () => coverState?.remove(), { once: true });
    image.addEventListener("error", () => {
      image.remove();
      if (coverState) coverState.textContent = "封面未能加载";
    }, { once: true });
    cover.append(image);
  }
  const status = document.createElement("p");
  status.className = "video-status";
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  const controls = document.createElement("div");
  controls.className = "video-controls";
  const toggle = document.createElement("button");
  toggle.type = "button";
  const fullscreen = document.createElement("button");
  fullscreen.type = "button";
  fullscreen.textContent = "全屏播放";
  fullscreen.hidden = !stage.requestFullscreen;
  controls.append(toggle, fullscreen);
  if (original) {
    const link = document.createElement("a");
    link.href = original;
    link.textContent = "阅读原文";
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    controls.append(link);
  }
  stage.append(cover);
  root.append(stage, status, controls);
  let media = null;
  let timeout;
  let disposed = false;
  const retryHint = hasOriginal ? "可以重试或前往原文观看。" : "可以重试。";

  function stop() {
    clearTimeout(timeout);
    if (!media) return;
    media.onload = null;
    media.onerror = null;
    if (media.tagName === "VIDEO") {
      media.pause();
      media.removeAttribute("src");
      media.load();
    }
    media.remove();
    media = null;
  }

  function fallback(message) {
    if (disposed) return;
    stop();
    cover.hidden = false;
    fullscreen.disabled = true;
    status.textContent = message;
    toggle.textContent = "重新加载播放器";
  }

  function load() {
    stop();
    cover.hidden = false;
    fullscreen.disabled = false;
    status.textContent = "正在加载视频…";
    toggle.textContent = "显示封面";
    media = document.createElement(descriptor.kind === "embed" ? "iframe" : "video");
    const current = media;
    const ready = () => {
      if (disposed || media !== current) return;
      clearTimeout(timeout);
      cover.hidden = true;
      status.textContent = hasOriginal ? "无法播放时可显示封面，或前往原文观看。"
        : "无法播放时可显示封面并重新加载播放器。";
    };
    const failed = () => {
      if (media === current) fallback("视频加载失败。" + retryHint);
    };
    if (descriptor.kind === "embed") {
      media.title = title + " · 视频播放器";
      media.setAttribute("sandbox", "allow-scripts allow-same-origin allow-presentation");
      media.setAttribute("referrerpolicy", "strict-origin-when-cross-origin");
      media.setAttribute("allow", "autoplay; encrypted-media; fullscreen; picture-in-picture");
      media.setAttribute("allowfullscreen", "");
      media.onload = ready;
      media.onerror = failed;
    } else {
      media.controls = true;
      media.playsInline = true;
      media.preload = "metadata";
      media.setAttribute("aria-label", title + " · 视频播放器");
      if (poster) media.poster = poster;
      media.addEventListener("loadedmetadata", ready, { once: true });
      media.onerror = failed;
    }
    media.src = descriptor.src;
    timeout = setTimeout(() => fallback("视频加载超时。" + retryHint), 15000);
    stage.append(media);
  }

  toggle.addEventListener("click", () => media ? fallback("已显示封面，可重新加载播放器。") : load());
  fullscreen.addEventListener("click", async () => {
    try { await stage.requestFullscreen(); }
    catch { status.textContent = "暂时无法全屏，可使用播放器内的全屏按钮。"; }
  });
  load();
  return { element: root, dispose() { disposed = true; stop(); root.remove(); } };
}
