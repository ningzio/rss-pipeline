const GUID_HASH = /^urn:rss-pipeline:([0-9a-f]{64})$/;

export function entryPath(entry) {
  const hash = entry.guid.match(GUID_HASH)?.[1];
  return hash ? "/reader/feeds/" + encodeURIComponent(entry.workflowId) + "/entries/" + hash.slice(0, 12) : null;
}

export function parseReaderRoute(pathname, hash = "") {
  if (pathname !== "/reader" && pathname !== "/reader/") {
    const match = pathname.match(/^\/reader\/feeds\/([^/]+)\/entries\/([0-9a-f]{12,64})\/?$/);
    if (!match) return { kind: "invalid" };
    try {
      const feedId = decodeURIComponent(match[1]);
      if (!/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(feedId)) return { kind: "invalid" };
      return { kind: "entry", feedId, entryId: match[2] };
    } catch { return { kind: "invalid" }; }
  }
  if (!hash.startsWith("#entry=")) return { kind: "list" };
  try {
    const identity = JSON.parse(decodeURIComponent(hash.slice(7)));
    if (!Array.isArray(identity) || identity.length !== 2 || !identity.every((part) => typeof part === "string")) return { kind: "invalid" };
    return { kind: "legacy", key: JSON.stringify(identity) };
  } catch { return { kind: "invalid" }; }
}

export function resolveEntry(entries, route) {
  if (route.kind === "legacy") return entries.find((entry) => entry.key === route.key) || null;
  if (route.kind !== "entry") return null;
  const matches = entries.filter((entry) => entry.workflowId === route.feedId
    && entry.guid.match(GUID_HASH)?.[1].startsWith(route.entryId));
  // A colliding prefix must never open a different article. The full hash can
  // still identify either entry without changing its GUID or read-state key.
  return matches.length === 1 ? matches[0] : null;
}
