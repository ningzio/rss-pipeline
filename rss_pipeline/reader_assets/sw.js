const CACHE_NAME = "rss-reader-shell-20261210.316";
const SHELL = [
  "/reader",
  "/reader/",
  "/reader/manifest.webmanifest",
  "/reader/manifest.webmanifest?v=20261210.316",
  "/reader/assets/reader.css?v=20261210.316",
  "/reader/assets/account.css?v=20261210.316",
  "/reader/assets/account.js?v=20261210.316",
  "/reader/assets/settings-routing.js?v=20261210.316",
  "/reader/assets/settings-icons.js?v=20261210.316",
  "/reader/assets/identity.js?v=20261210.316",
  "/reader/assets/read-state.js?v=20261210.316",
  "/reader/assets/read-state.css?v=20261210.316",
  "/reader/assets/read-scroll.js?v=20261210.316",
  "/reader/assets/read-preferences.js?v=20261210.316",
  "/reader/assets/fonts.css?v=20261210.316",
  "/reader/assets/reader.js?v=20261210.316",
  "/reader/assets/reader-ai.js?v=20261210.316",
  "/reader/assets/reader-chrome.js?v=20261210.316",
  "/reader/assets/reader-continuity.js?v=20261210.316",
  "/reader/assets/continuity.css?v=20261210.316",
  "/reader/assets/reader-routes.js?v=20261210.316",
  "/reader/assets/reader-social.js?v=20261210.316",
  "/reader/assets/reader-video.js?v=20261210.316",
  "/reader/assets/reader-media.js?v=20261210.316",
  "/reader/assets/reader-audio.js?v=20261210.316",
  "/reader/assets/reader-audio.css?v=20261210.316",
  "/reader/assets/icon.svg?v=20261210.316",
  "/reader/assets/icon-180.png?v=20261210.316",
  "/reader/assets/fonts/song-common.woff2?v=20261210.316",
  "/reader/assets/fonts/literata-latin.woff2?v=20261210.316",
  "/admin/assets/visual.js?v=20261210.316",
  "/admin/assets/runs.js?v=20261210.316",
  "/admin/assets/canvas.js?v=20261210.316",
  "/admin/assets/full_text.js?v=20261210.316",
];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((key) => key.startsWith("rss-reader-shell-") && key !== CACHE_NAME).map((key) => caches.delete(key))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/reader/api/") || url.pathname.startsWith("/feeds/")) return;
  const documentPath = url.pathname === "/reader" || url.pathname === "/reader/" || url.pathname.startsWith("/reader/feeds/");
  const applicationAssetPath = url.pathname.startsWith("/reader/assets/")
    || url.pathname.startsWith("/admin/assets/");
  if (!documentPath && !applicationAssetPath) return;

  event.respondWith(
    caches.open(CACHE_NAME).then(async (cache) => {
      if (documentPath) {
        // Revalidate the document on navigation so a returning installed reader
        // sees new asset versions. Keep the last shell for offline startup.
        try {
          const response = await fetch(request);
          if (response.ok) await cache.put("/reader", response.clone());
          return response;
        } catch {
          const cached = await cache.match("/reader");
          if (cached) return cached;
          throw new Error("Reader shell unavailable");
        }
      }
      const cached = await cache.match(request);
      if (cached) return cached;
      const response = await fetch(request);
      if (response.ok) await cache.put(request, response.clone());
      return response;
    }),
  );
});
