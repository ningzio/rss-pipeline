const CACHE_NAME = "rss-reader-shell-20261206.8";
const SHELL = [
  "/reader",
  "/reader/",
  "/reader/manifest.webmanifest",
  "/reader/manifest.webmanifest?v=20261206.8",
  "/reader/assets/reader.css?v=20261206.8",
  "/reader/assets/reader.js?v=20261206.8",
  "/reader/assets/icon.svg?v=20261206.8",
  "/reader/assets/icon-180.png?v=20261206.8",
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
  if (url.pathname !== "/reader" && url.pathname !== "/reader/" && !url.pathname.startsWith("/reader/assets/")) return;

  event.respondWith(
    caches.open(CACHE_NAME).then(async (cache) => {
      const cached = await cache.match(request, { ignoreSearch: true });
      if (cached) return cached;
      const response = await fetch(request);
      if (response.ok) await cache.put(request, response.clone());
      return response;
    }),
  );
});
