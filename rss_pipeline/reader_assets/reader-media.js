import { createVideoPlayer } from "./reader-video.js?v=20261214.005";

const IMAGE_REFERRER_POLICIES = new Map([
  // Verified CDN behavior: no Referer returns 403; an origin Referer returns the image.
  ["cdnfile.sspai.com", "strict-origin-when-cross-origin"],
]);

export function setReaderImageSource(image, src) {
  // Choose before src starts a request, and reset when a shared viewer changes hosts.
  // Other hosts (including mmbiz.qpic.cn) retain the reader's no-referrer behavior.
  image.referrerPolicy = IMAGE_REFERRER_POLICIES.get(new URL(src, location.href).hostname) || "no-referrer";
  image.src = src;
}

const node = (tag, cls, text = "") => {
  const element = document.createElement(tag);
  element.className = cls;
  element.textContent = text;
  return element;
};
const playIcon = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m9 5 11 7-11 7Z"/></svg>';
const PROVIDERS = { bilibili: "B 站", youtube: "YouTube", file: "视频直链" };
const PROVIDER_NAMES = { bilibili: /b站|bilibili|哔哩哔哩/, youtube: /youtube/, file: /视频直链/ };

// Published content and the validated video descriptor remain the source of truth.
// No third-party player is contacted until the reader explicitly opens a preview.
export function createMediaRenderer({ safeFragment, imageRoot, title, source, relativeTime, exactTime }) {
  const imageCache = new WeakMap();
  const pendingPreviews = new Map();
  const previewObserver = typeof IntersectionObserver === "function" ? new IntersectionObserver(entries => {
    for (const { target, isIntersecting } of entries) {
      if (!isIntersecting) continue;
      const src = pendingPreviews.get(target);
      pendingPreviews.delete(target);
      previewObserver.unobserve(target);
      if (src && target.isConnected) setReaderImageSource(target, src);
    }
  }, { root: imageRoot, rootMargin: "600px 0px" }) : null;
  let active = null;

  function observePreview(image, src) {
    // Native lazy thresholds can include most of a long media list.
    if (previewObserver) {
      pendingPreviews.set(image, src);
      previewObserver.observe(image);
    } else setReaderImageSource(image, src);
  }

  function images(entry) {
    if (imageCache.has(entry)) return imageCache.get(entry);
    const fragment = safeFragment(entry.html, entry.baseURL);
    const seen = new Set();
    const result = Array.from(fragment.querySelectorAll("img")).flatMap(image => {
      if (image.matches(".emoji, .wp-smiley")) return [];
      const preview = image.getAttribute("src");
      const src = image.dataset.readerFullSrc || preview;
      if (!src || seen.has(src)) return [];
      seen.add(src);
      const caption = image.closest("figure")?.querySelector("figcaption")?.textContent.trim()
        || image.alt || title(entry);
      // Retain metadata, never a detached img/figure tree with live resources.
      return [{ src, preview, alt: image.alt || caption, caption,
        width: Number(image.getAttribute("width")), height: Number(image.getAttribute("height")) }];
    });
    if (!result.length && entry.thumbnail) {
      result.push({ src: entry.thumbnail, preview: entry.thumbnail, alt: title(entry), caption: title(entry) });
    }
    imageCache.set(entry, result);
    return result;
  }

  function time(entry) {
    const label = node("time", "entry-time", relativeTime(entry.published));
    if (Number.isFinite(Date.parse(entry.published))) label.dateTime = new Date(entry.published).toISOString();
    label.title = exactTime(entry.published);
    return label;
  }

  function picture(entry) {
    const row = node("article", "entry picture-entry");
    row.dataset.entry = entry.key;
    row.tabIndex = -1;
    const photo = images(entry)[0];
    const button = node("button", "picture-preview");
    button.type = "button";
    button.dataset.pictureImage = "0";
    button.setAttribute("aria-label", title(entry) + (photo ? "，查看大图" : "，查看图文"));
    if (photo) {
      const image = node("img", "");
      const { width, height } = photo;
      if (Number.isSafeInteger(width) && width > 0 && width <= 2147483647
          && Number.isSafeInteger(height) && height > 0 && height <= 2147483647) {
        image.width = width;
        image.height = height;
      } else button.classList.add("unknown-size");
      image.alt = photo.alt || title(entry);
      image.loading = "lazy";
      image.decoding = "async";
      image.addEventListener("error", () => {
        if (!button.classList.contains("unknown-size")) {
          // Hiding the failed image must not remove its reserved layout space.
          button.style.aspectRatio = width + " / " + height;
          button.classList.add("picture-failed");
        }
        image.hidden = true;
        button.append(node("span", "picture-error", "图片未能加载 · 打开查看"));
      }, { once: true });
      button.append(image);
      observePreview(image, photo.preview);
    } else button.append(node("span", "picture-error", "本条没有图片 · 查看图文"));
    const caption = node("span", "picture-provenance");
    caption.append(time(entry));
    if (images(entry).length > 1) caption.append(node("span", "", images(entry).length + " 张"));
    button.append(caption);
    const details = node("div", "picture-meta");
    details.append(node("span", "", source(entry)), node("span", "read-label"));
    const heading = node("h2", "picture-title");
    const open = node("button", "", title(entry));
    open.type = "button";
    open.setAttribute("aria-label", "查看图文：" + title(entry));
    heading.append(open);
    row.append(button, heading, details);
    return row;
  }

  function stop() {
    if (!active) return;
    active.player.dispose();
    active.host.remove();
    active.preview.hidden = false;
    active.preview.setAttribute("aria-expanded", "false");
    active.row.classList.remove("is-playing");
    active = null;
  }

  function video(entry) {
    if (active?.key === entry.key) return active.row;
    const row = node("article", "entry video-entry");
    row.dataset.entry = entry.key;
    row.tabIndex = -1;
    const descriptor = entry.video;
    const media = node("div", "video-list-media");
    const preview = node("button", "video-preview");
    preview.type = "button";
    preview.setAttribute("aria-label", "播放视频：" + title(entry));
    preview.setAttribute("aria-expanded", "false");
    const poster = descriptor?.poster || entry.thumbnail;
    if (poster) {
      const image = node("img", "");
      image.alt = "";
      image.loading = "lazy";
      image.decoding = "async";
      image.addEventListener("error", () => image.remove(), { once: true });
      preview.append(image);
      observePreview(image, poster);
    }
    const play = node("span", "video-preview-play");
    play.innerHTML = playIcon;
    preview.append(play);
    if (!descriptor) preview.append(node("span", "video-provider", "前往原文观看"));
    media.append(preview);
    const copy = node("div", "video-list-copy");
    const sourceLabel = source(entry);
    const sourceNamesProvider = PROVIDER_NAMES[descriptor?.provider]?.test(sourceLabel.replace(/\s+/g, "").toLowerCase());
    const meta = node("div", "video-list-meta", sourceLabel + (sourceNamesProvider ? "" : " · " + (PROVIDERS[descriptor?.provider] || "视频")));
    meta.append(time(entry));
    const heading = node("h2", "video-list-title");
    const open = node("button", "", title(entry));
    open.type = "button";
    open.dataset.videoDetails = "";
    heading.append(open);
    copy.append(meta, heading);
    if (entry.excerpt) copy.append(node("p", "video-list-excerpt", entry.excerpt));
    copy.append(node("span", "read-label"));
    if (entry.link) {
      const original = node("a", "video-original", "在原站观看 ↗");
      original.href = entry.link;
      original.target = "_blank";
      original.rel = "noopener noreferrer";
      copy.append(original);
    }
    preview.addEventListener("click", event => {
      if (!descriptor) return; // The reader's delegated handler opens the fallback article.
      event.stopPropagation();
      stop();
      // The card's original link stays visible alongside the inline player.
      const player = createVideoPlayer(descriptor, {
        title: title(entry), original: "", hasOriginal: !!entry.link,
      });
      if (!player) return;
      const host = node("div", "video-inline");
      const collapse = node("button", "text-button", "收起播放器");
      collapse.type = "button";
      collapse.addEventListener("click", event => { event.stopPropagation(); stop(); preview.focus({ preventScroll: true }); });
      host.append(player.element, collapse);
      preview.hidden = true;
      preview.setAttribute("aria-expanded", "true");
      media.append(host);
      row.classList.add("is-playing");
      active = { key: entry.key, row, preview, host, player };
    });
    row.append(media, copy);
    return row;
  }

  return { images, picture, video, stop, reconcile(entries, view) {
    previewObserver?.disconnect();
    pendingPreviews.clear();
    if (view !== "video" || !entries.some(entry => entry.key === active?.key)) stop();
  } };
}
