// T-81/T-82 integration boundary: a root administrator is never a personal subject.
const AUTH = "/reader/api/auth";
let current = { status: "anonymous", subject: null, namespace: `${location.origin}:guest` };
let refreshSequence = 0;
let channel;
try { channel = new BroadcastChannel("rss-reader:identity"); } catch { /* focus probe remains */ }
export async function authRequest(path, options = {}) {
  const response = await fetch(path.startsWith("/reader/") || path.startsWith("/admin/") ? path : AUTH + "/" + path.replace(/^\/+/, ""), {
    ...options, credentials: "same-origin", cache: "no-store",
    headers: { ...(options.body ? { "Content-Type": "application/json" } : {}), ...options.headers },
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    // Session checks must establish response ordering before expiring an account.
    if (path !== "/session" && (response.status === 401 || data.code === "account_disabled")) expire();
    const error = new Error(typeof data.detail === "string" ? data.detail : "请求失败，请重试。");
    Object.assign(error, { status: response.status, code: data.code, retryAfter: Number(response.headers.get("Retry-After")) || 0 });
    throw error;
  }
  return { data, etag: response.headers.get("ETag") };
}
function publish(session) {
  const authenticatedSubject = session.kind === "user" ? session.user.id : null;
  const expired = !authenticatedSubject && session.kind !== "admin_emergency"
    && (current.status === "authenticated" || current.status === "expired");
  const subject = authenticatedSubject || (expired ? current.subject : null);
  const next = { status: authenticatedSubject ? "authenticated" : expired ? "expired" : "anonymous", subject,
    namespace: `${location.origin}:${subject || "guest"}`, session,
    explicitLogout: !authenticatedSubject && !!current.explicitLogout };
  const changed = current.subject !== next.subject || current.status !== next.status || current.session?.kind !== session.kind;
  const newlyExpired = expired && current.status === "authenticated";
  current = next;
  if (changed) window.dispatchEvent(new CustomEvent("reader:identitychange", { detail: current }));
  if (newlyExpired) window.dispatchEvent(new Event("reader:sessionexpired"));
  return current;
}
export function expire() {
  if (current.status !== "authenticated") return;
  refreshSequence++;
  current = { ...current, status: "expired" };
  window.dispatchEvent(new CustomEvent("reader:identitychange", { detail: current }));
  window.dispatchEvent(new Event("reader:sessionexpired"));
}
export async function refreshIdentity({ discardStale = false } = {}) {
  const sequence = ++refreshSequence;
  let session, failure;
  try { session = (await authRequest("/session")).data; }
  catch (error) { failure = error; }
  // A newer check (including a local or broadcast account change) owns the
  // snapshot. An action requiring its own confirmation cannot use that snapshot.
  if (sequence !== refreshSequence) return discardStale ? null : current;
  if (!failure) return publish(session);
  if (failure.status === 403) publish({ kind: "anonymous", authenticated: false });
  else if (failure.status === 401 || failure.code === "account_disabled") expire();
  throw failure;
}
export function identityChanged(logout = false) { current = { ...current, status: "anonymous", subject: null, explicitLogout: logout }; channel?.postMessage({ type: "check", explicit: true, logout }); return refreshIdentity(); }
channel?.addEventListener("message", event => { if (event.data?.explicit) current = { ...current, status: "anonymous", subject: null, explicitLogout: !!event.data.logout }; void refreshIdentity().catch(() => {}); });
window.addEventListener("focus", () => void refreshIdentity().catch(() => {}));
window.addEventListener("pageshow", () => void refreshIdentity().catch(() => {}));
export const IdentityAdapter = {
  current: () => current,
  beginLogin: (returnTo) => window.dispatchEvent(new CustomEvent("reader:beginlogin", { detail: { returnTo } })),
};
export async function personalRequest(url, options = {}) {
  if (current.status !== "authenticated") throw new Error("请先登录阅读账户");
  return authRequest(url, { ...options, headers: { ...options.headers, "X-Reader-Subject": current.subject } });
}
