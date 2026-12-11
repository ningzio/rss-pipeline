import { SETTINGS_TABS, settingsLocation, settingsURL } from "./settings-routing.js?v=20261211.003";
import { settingsIcon } from "./settings-icons.js?v=20261211.003";
import { authRequest, refreshIdentity, identityChanged, IdentityAdapter } from "./identity.js?v=20261211.003";
import { readState } from "./read-state.js?v=20261211.003";
const AUTH = "/reader/api/auth";
const NAMES = { google: "Google", github: "GitHub", linuxdo: "Linux.do" };
const KEY = "rss-reader:auth-position:v1";
const element = (tag, text, cls) => { const node = document.createElement(tag); if (text) node.textContent = text; if (cls) node.className = cls; return node; };
const button = (text, action, cls = "") => { const node = element("button", text, cls); node.type = "button"; node.onclick = action; return node; };
const json = (method, data, headers) => ({ method, ...(data ? { body: JSON.stringify(data) } : {}), headers });
let readerHooks = {}, page, pagePath = "", pageReturnPath = "/reader", previousFocus, pageBookmark, providers = [], accessDraft, accessETag, accessEntry = "", dirty = false;
let settingsHost = null;
export function configureSettingsAccount(hooks) { settingsHost = hooks; }
export function accountHasChanges() { return dirty || Boolean(accessEntry); }
export function discardAccountDraft() { dirty = false; accessDraft = null; accessETag = null; accessEntry = ""; settingsHost?.changed?.(); }
export function refreshAccessVersion(etag) { if (etag) accessETag = etag; }
function navigateSettings(url) {
  if (settingsHost) return settingsHost.navigate(url);
  if (readerHooks.openSettings) return readerHooks.openSettings(url);
  location.assign(url);
}
let notifyChannel;
try { notifyChannel = new BroadcastChannel("rss-reader:reauth"); } catch { /* focus checks are sufficient */ }
export function configureAccount(hooks) { readerHooks = hooks; }
export function isAccountPath(path = location.pathname) { return /^\/reader\/(?:account(?:\/sessions)?|login|auth\/result)\/?$/.test(path); }
export function takeReadingCheckpoint() {
  try {
    const checkpoint = JSON.parse(sessionStorage.getItem(KEY) || "null");
    if (!checkpoint || checkpoint.expires < Date.now() || checkpoint.origin !== location.origin) { sessionStorage.removeItem(KEY); return null; }
    return checkpoint;
  } catch { return null; }
}
function checkpoint() {
  const position = readerHooks.capture?.();
  if (!position) return;
  try { sessionStorage.setItem(KEY, JSON.stringify({ origin: location.origin, expires: Date.now() + 600000, position })); }
  catch { /* Navigation still works when browser storage is unavailable. */ }
}
export function finishReadingCheckpoint() { try { sessionStorage.removeItem(KEY); } catch { /* unavailable */ } }
function message(error) {
  if (error.code === "reauth_required") return "请先重新验证身份，再回来确认此操作。";
  if (error.status === 429) return `尝试次数过多，请 ${error.retryAfter || 60} 秒后重试。`;
  return error.message || "连接失败，请重试。";
}
function errorBox(parent) { const box = element("p", "", "ac-error"); box.role = "alert"; box.hidden = true; parent.append(box); return box; }
async function perform(parent, action) {
  const box = parent.querySelector(".ac-error") || errorBox(parent);
  box.hidden = true;
  try { await action(); } catch (error) {
    box.textContent = message(error); box.hidden = false;
    if (error.code === "reauth_required") {
      const retry = button("重新验证身份", () => openLogin({ intent: "reauth", returnTo: pagePath || "/reader/account" }));
      box.append(document.createTextNode(" "), retry);
    }
  }
}
function dialog(title, cls = "") {
  const trigger = document.activeElement;
  const node = element("dialog", "", `account-surface account-dialog ${cls}`);
  const header = element("div", "", "ac-dialog-head");
  const brand = element("span", "", "ac-brand");
  const img = element("img"); img.src = "/reader/assets/icon.svg?v=20261211.003"; img.width = img.height = 24; img.alt = "";
  brand.append(img, document.createTextNode("漫读"));
  const close = button("×", () => node.close(), "ac-close ac-quiet"); close.setAttribute("aria-label", "关闭");
  header.append(brand, close);
  const heading = element("h1", title); heading.id = `ac-title-${crypto.randomUUID()}`; heading.tabIndex = -1;
  node.setAttribute("aria-labelledby", heading.id); node.append(header, heading); document.body.append(node);
  node.addEventListener("close", () => { node.remove(); if (trigger?.isConnected) trigger.focus({ preventScroll: true }); });
  if (cls === "ac-menu") node.show();
  else node.showModal();
  heading.focus(); return node;
}
function confirmAction(title, copy, label, action) {
  const node = dialog(title, "ac-confirm"); node.append(element("p", copy));
  const actions = element("div", "", "ac-actions");
  const submit = button(label, () => void perform(node, async () => { submit.disabled = true; try { await action(); node.close(); } finally { submit.disabled = false; } }), "ac-primary");
  actions.append(button("取消", () => node.close()), submit); node.append(actions); errorBox(node);
}
async function getProviders() { providers = (await authRequest("/providers")).data.providers || []; return providers; }
async function begin(provider, intent, returnTo, parent, control) {
  if (control.disabled) return;
  control.disabled = true;
  try {
    if (settingsHost?.beforeExternal && !await settingsHost.beforeExternal()) { control.disabled = false; return; }
    checkpoint();
    const destination = settingsHost?.returnTo || returnTo;
    const { data } = await authRequest(`/oauth/${provider}/start`, json("POST", { intent, return_to: destination }));
    location.assign(data.authorization_url);
  } catch (error) {
    const box = parent.querySelector(".ac-error") || errorBox(parent); box.textContent = message(error); box.hidden = false;
    if (error.status === 429) setTimeout(() => { control.disabled = false; }, Math.min(error.retryAfter || 60, 300) * 1000);
    else control.disabled = false;
  }
}
async function providerButtons(parent, intent, returnTo) {
  const list = element("div", "", "ac-providers"); parent.append(list);
  try {
    await getProviders();
    if (!providers.length) { list.append(element("p", "暂未启用登录方式。你可以继续公开阅读。", "ac-muted")); return; }
    for (const provider of providers) {
      const control = button(`${intent === "link" ? "绑定" : "使用"} ${provider.name}${intent === "link" ? "" : " 登录"}${provider.available ? "" : "（暂不可用）"}`, () => void begin(provider.id, intent, returnTo, parent, control), "ac-provider");
      if (provider.id === "google") { const img = element("img"); img.src = "/reader/assets/google-g.png?v=20261211.003"; img.alt = ""; control.prepend(img); }
      control.disabled = !provider.available; list.append(control);
    }
  } catch { list.append(element("p", "登录服务暂不可用。请稍后重试，或继续阅读。", "ac-error")); }
}
export function openLogin({ intent = "login", returnTo = "/reader", result = "", admin = false } = {}) {
  if (readState.pending) { void readState.beforeLogin().then(() => openLogin({ intent, returnTo, result, admin })); return; }
  const copy = {
    not_allowlisted: ["此账号尚未获准登录", "漫读目前仅接受受邀账号。你可以换用已受邀的账号，或继续公开阅读。", "此次未建立本站账号，也未登录。"],
    account_disabled: ["此账号已停用", "请联系站点管理员。公开阅读仍可继续。"],
    cancelled: ["已取消这次登录", "你还没有登录漫读，阅读位置已保留。"],
    state_invalid: ["登录链接已失效", "请重新开始登录。阅读位置已保留。"],
    identity_in_use: ["该登录方式已被绑定", "此账号已属于另一个阅读账户，请使用其他登录方式。"],
    identity_context_changed: ["账号或会话已改变", "请回到账户页重新开始绑定。"],
    session_expired: ["登录已过期", "公开阅读不受影响，请重新登录。"],
    login_failed: ["这次没能完成登录", "请重试，或选择其他登录方式。阅读位置已保留。"],
  };
  const state = copy[result];
  const node = dialog(state?.[0] || (intent === "reauth" ? "重新验证身份" : intent === "bootstrap" ? "绑定管理员登录方式" : "登录漫读"));
  node.append(element("p", state?.[1] || (intent === "reauth" ? "请选择已绑定的登录方式。验证后请再次确认原操作。" : intent === "bootstrap" ? "验证第三方身份后，还需要你明确确认授予管理员权限。" : "同步已读、收藏文章，在另一台设备继续阅读。"), "ac-muted"));
  if (state?.[2]) node.append(element("p", state[2], "ac-muted"));
  errorBox(node);
  if (result === "not_allowlisted" || result === "account_disabled") {
    node.append(button("继续公开阅读", () => { node.close(); closeAccount(); }, "ac-primary ac-continue"));
    node.append(button("换个账号登录", () => { node.close(); openLogin({ returnTo, admin }); }, "ac-quiet ac-continue"));
  } else void providerButtons(node, intent, returnTo);
  node.append(element("p", "当前仅限受邀账号登录", "ac-login-note"));
  const privacy = element("p", "本站只使用基本身份信息，不读取邮箱内容或代码仓库。第三方令牌不保存在本站。", "ac-privacy"); node.append(privacy);
  if (admin && intent === "login") {
    const link = element("a", "使用管理员令牌应急登录", "ac-button ac-continue"); link.href = "/reader/settings?emergency=1"; node.append(link);
  }
  node.append(button("继续公开阅读", () => { node.close(); if (isAccountPath()) closeAccount(); }, "ac-quiet ac-continue"));
  return node;
}
export function openAccountMenu(event) {
  const existing = document.querySelector("dialog.ac-menu[open]");
  if (existing) { existing.close(); return; }
  window.dispatchEvent(new Event("reader:closemenus"));
  const identity = IdentityAdapter.current();
  const control = event?.currentTarget?.matches?.("#settings-account,#reader-account") ? event.currentTarget
    : document.getElementById("settings-account") || document.getElementById("reader-account");
  const node = element("dialog", "", "account-surface account-dialog ac-menu");
  node.setAttribute("aria-label", "账户菜单"); document.body.append(node); node.show();
  control?.setAttribute("aria-expanded", "true");
  let restoreFocus = false;
  const close = (restore = false) => { restoreFocus = restore; node.close(); };
  const closeOutside = event => { if (!node.contains(event.target) && !control?.contains(event.target)) close(); };
  const focusOutside = event => { if (!node.contains(event.target) && !control?.contains(event.target)) close(); };
  const keys = event => {
    if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); close(true); return; }
    if (!node.contains(event.target)) return;
    const items = [...node.querySelectorAll("button,a")];
    const at = items.indexOf(document.activeElement);
    if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
      event.preventDefault();
      const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 : (at + (event.key === "ArrowUp" ? -1 : 1) + items.length) % items.length;
      items[next]?.focus();
    }
  };
  const initialTop = control?.getBoundingClientRect().top;
  const place = () => {
    const bounds = control?.getBoundingClientRect(); if (!bounds) return;
    node.style.top = `${bounds.bottom + 8}px`;
    node.style.right = `${Math.max(16, innerWidth - bounds.right)}px`;
    node.style.maxHeight = `${Math.max(0, innerHeight - bounds.bottom - 24)}px`;
  };
  const scroll = () => { if (Math.abs((control?.getBoundingClientRect().top || 0) - initialTop) > 1) close(); };
  const closeMenus = () => close();
  document.addEventListener("pointerdown", closeOutside, true);
  document.addEventListener("focusin", focusOutside);
  document.addEventListener("keydown", keys, true);
  document.addEventListener("scroll", scroll, true);
  window.addEventListener("resize", place); window.addEventListener("reader:closemenus", closeMenus);
  node.addEventListener("close", () => {
    document.removeEventListener("pointerdown", closeOutside, true); document.removeEventListener("focusin", focusOutside);
    document.removeEventListener("keydown", keys, true); document.removeEventListener("scroll", scroll, true);
    window.removeEventListener("resize", place); window.removeEventListener("reader:closemenus", closeMenus);
    control?.setAttribute("aria-expanded", "false"); node.remove();
    if (restoreFocus) control?.focus({ preventScroll: true });
  }, { once: true });
  const link = (title, state, glyph) => {
    const item = element("a", "", "ac-menu-link"); item.href = settingsURL(state);
    item.append(settingsIcon(glyph), document.createTextNode(title));
    item.addEventListener("click", event => {
      if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault(); close(); navigateSettings(item.getAttribute("href"));
    });
    return item;
  };
  if (identity.status !== "authenticated" && !identity.session?.admin_authenticated) {
    node.append(element("p", "公开阅读可以继续，登录后同步已读与收藏。", "ac-muted"), button("登录", () => {
      close(); openLogin({ admin: location.pathname.startsWith("/reader/settings"), returnTo: location.pathname.startsWith("/reader/settings") ? "/reader/settings?tab=account" : "/reader" });
    }, "ac-primary"));
  } else {
    const profile = element("div", "", "ac-profile");
    const info = element("div"); info.append(element("strong", identity.session.user?.display_name || "应急管理"));
    if (identity.session.user?.email) info.append(element("small", identity.session.user.email));
    info.append(element("small", identity.session.kind === "admin_emergency" ? "管理员令牌会话" : identity.session.admin_authenticated ? "管理员" : "阅读账户"));
    profile.append(accountAvatar(identity.session.user), info); node.append(profile);
    const items = element("div", "", "ac-menu-items");
    const glyphs = { account: "account", access: "shield", subscriptions: "article", workflows: "layers", ai: "key" };
    for (const [id, title] of SETTINGS_TABS) {
      const item = link(title, { tab: id }, glyphs[id]); item.dataset.settingsTab = id; items.append(item);
    }
    node.append(items);
    const footer = element("div", "", "ac-menu-footer");
    if (identity.status === "authenticated") footer.append(link("活跃会话", { tab: "account", section: "sessions" }, "monitor"));
    const logout = button(identity.session.kind === "admin_emergency" ? "退出应急管理" : "退出登录", () => { close(); confirmLogout(); }, "ac-danger ac-quiet");
    logout.prepend(settingsIcon("logout")); footer.append(logout); node.append(footer);
  }
  place(); node.querySelector("a,button")?.focus();
}

export function accountAvatar(user, className = "ac-avatar") {
  const initial = (user?.email || user?.display_name || "阅").trim().slice(0, 1).toLocaleUpperCase();
  const fallback = () => element("span", initial, className);
  const picture = user?.picture;
  if (picture) {
    const image = element("img", "", className);
    image.src = picture;
    image.alt = "";
    image.referrerPolicy = "no-referrer";
    image.addEventListener("error", () => image.replaceWith(fallback()), { once: true });
    return image;
  }
  return fallback();
}
export function confirmLogout(all = false) {
  const pending = readState.status().pending;
  const note = pending ? " 退出后，这些记录会在下次登录同一账号时继续同步。" : "";
  confirmAction(all ? "退出全部设备？" : "退出漫读？", (all ? "包含当前设备，所有本站会话将立即失效。公开阅读仍可继续。" : "仅退出本站，不影响第三方账号。公开阅读仍可继续。") + note, all ? "退出全部设备" : "退出登录", async () => {
    if (settingsHost?.beforeExternal && !await settingsHost.beforeExternal()) return;
    await authRequest(all ? "/logout-all" : "/logout", json("POST"));
    await identityChanged(true); closeAccount();
    window.dispatchEvent(new Event("reader:explicitlogout"));
  });
}
function navigateAccount(path) {
  if (path.startsWith("/reader/settings") && !path.endsWith("/access")) { location.assign(path); return; }
  void showAccount(path);
}
export function closeAccount() {
  if (settingsHost) return;
  if (dirty && !window.confirm("放弃未保存的白名单草稿？")) return;
  dirty = false; accessDraft = null; page?.remove(); page = null;
  if (pageBookmark) { readerHooks.resume?.(pageBookmark); pageBookmark = null; }
  if (isAccountPath() || pagePath === "/reader/settings/access") {
    const target = pageReturnPath || readerHooks.returnPath?.() || takeReadingCheckpoint()?.position?.path || "/reader";
    if (document.querySelector('#settings-root[data-standalone="true"]')) { location.assign(target); return; }
    history.replaceState(history.state, "", target);
    window.dispatchEvent(new Event("reader:accountclosed"));
  }
  pagePath = ""; previousFocus?.focus({ preventScroll: true });
}
function row(title, description, action) {
  const node = element("div", "", "ac-row"); const text = element("div"); text.append(element("strong", title));
  if (description) text.append(element("small", description)); node.append(text); if (action) node.append(action); return node;
}
function localDateTime(seconds) {
  return new Date(seconds * 1000).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}
function section(parent, title, copy) { const node = element("section", "", "ac-section"); node.append(element("h2", title)); if (copy) node.append(element("p", copy, "ac-muted")); parent.append(node); return node; }
function heading(parent, title, copy) { const h = element("h1", title); h.tabIndex = -1; parent.append(h); if (copy) parent.append(element("p", copy, "ac-muted")); return h; }
function renderLocalReading(main) {
  const local = section(main, "本机阅读", "本机已读仍可使用；明暗主题跟随系统设置。"); local.id = "reading-info";
  const preferences = element("a", "阅读偏好", "ac-button ac-quiet");
  preferences.href = settingsURL({ tab: "account", section: "reading-info" });
  preferences.addEventListener("click", event => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault(); navigateSettings(preferences.href);
  });
  local.append(preferences);
}
export async function showAccount(path = "/reader/account") {
  if (settingsHost) {
    return navigateSettings(settingsURL(settingsLocation(path, Boolean(IdentityAdapter.current().session?.admin_authenticated))));
  }
  if (dirty && pagePath !== path && !window.confirm("放弃未保存的白名单草稿？")) return;
  if (!page) {
    previousFocus = document.activeElement;
    pageReturnPath = isAccountPath() ? takeReadingCheckpoint()?.position?.path || "/reader" : location.pathname === "/reader/settings/access" ? "/reader/settings" : location.pathname;
    pageBookmark = readerHooks.suspend?.();
  }
  if (location.pathname !== path) history.pushState({ ...history.state, account: true }, "", path);
  page?.remove(); pagePath = path;
  page = element("main", "", "account-surface account-page"); page.setAttribute("aria-label", "账户");
  const top = element("header", "", "ac-top"); top.append(button("返回阅读", closeAccount, "ac-quiet"), element("strong", path.endsWith("access") ? "用户与访问" : "账户"));
  const layout = element("div", "", "ac-layout"), nav = element("nav", "", "ac-nav"), main = element("div", "", "ac-main"); nav.setAttribute("aria-label", "账户导航");
  for (const [label, url] of [["账户与登录方式", "/reader/account"], ["活跃会话", "/reader/account/sessions"]]) { const control = button(label, () => navigateAccount(url), "ac-quiet"); if (url === path) control.setAttribute("aria-current", "page"); nav.append(control); }
  layout.append(nav, main); page.append(top, layout); document.body.append(page);
  const error = errorBox(main); main.append(element("p", "正在读取账户…", "ac-muted"));
  try {
    const identity = await refreshIdentity(); main.replaceChildren(error);
    if (identity.session?.admin_authenticated) nav.append(button("用户与访问", () => navigateAccount("/reader/settings/access"), "ac-quiet"));
    if (path.endsWith("access")) {
      if (!identity.session?.admin_authenticated) { heading(main, "需要管理员权限", "此账号没有管理权限。公开阅读和你的账户不受影响。"); main.append(button("管理员登录", () => openLogin({ admin: true, returnTo: path }))); return; }
      await renderAccess(main); return;
    }
    if (identity.session?.kind === "admin_emergency") {
      heading(main, "应急管理", "你正使用管理员令牌。绑定一种登录方式后，可以建立独立的管理员账户。");
      const confirmation = new URLSearchParams(location.search).get("bootstrap");
      history.replaceState(history.state, "", path);
      if (confirmation) main.append(button("确认授予此登录身份管理员权限", () => confirmAction("授予管理员权限？", "刚验证的第三方身份将获得本站全局管理权限。若它已有本站账户，会提升该账户；不会合并其他身份。", "确认绑定管理员", async () => {
        await authRequest("/bootstrap/confirm", json("POST", { confirmation })); await identityChanged(); await showAccount(path);
      }), "ac-primary"));
      else main.append(button("绑定管理员登录方式", () => openLogin({ intent: "bootstrap", returnTo: path }), "ac-primary"));
      renderLocalReading(main);
      main.append(button("退出应急管理", () => confirmLogout(), "ac-quiet")); return;
    }
    if (identity.status !== "authenticated") {
      heading(main, "登录后管理账户", "使用受邀账号登录。你可以随时返回公开阅读。"); main.append(button("登录", () => openLogin({ returnTo: path }), "ac-primary")); renderLocalReading(main); return;
    }
    if (path.endsWith("sessions")) await renderSessions(main);
    else await renderIdentities(main, identity);
    main.querySelector("h1")?.focus();
  } catch (failure) { main.replaceChildren(error); error.textContent = message(failure); error.hidden = false; main.append(button("重新读取", () => void showAccount(path))); }
}
export async function renderSettingsAccount(main, path = "/reader/account", { bootstrap } = {}) {
  pagePath = path;
  main.classList.add("account-surface", "settings-account-panel");
  const error = errorBox(main);
  main.append(element("p", "正在读取账户…", "ac-muted"));
  try {
    const identity = IdentityAdapter.current();
    main.replaceChildren(error);
    if (path.endsWith("access")) {
      if (!identity.session?.admin_authenticated) {
        heading(main, "需要管理员权限", "此账号没有管理权限。公开阅读和个人账户不受影响。");
        main.append(button("管理员登录", () => openLogin({ admin: true, returnTo: "/reader/settings?tab=access" })));
        return;
      }
      await renderAccess(main);
      return;
    }
    if (identity.session?.kind === "admin_emergency") {
      heading(main, "应急管理", "你正使用管理员令牌。绑定登录方式后，可建立独立的管理员账户。");
      if (bootstrap) main.append(button("确认授予此登录身份管理员权限", () => confirmAction(
        "授予管理员权限？", "刚验证的第三方身份将获得本站全局管理权限。若它已有本站账户，会提升该账户；不会合并其他身份。", "确认绑定管理员", async () => {
          await authRequest("/bootstrap/confirm", json("POST", { confirmation: bootstrap }));
          await identityChanged(); await showAccount(path);
        }), "ac-primary"));
      else main.append(button("绑定管理员登录方式", () => openLogin({ intent: "bootstrap", returnTo: "/reader/account" }), "ac-primary"));
      renderLocalReading(main);
      main.append(button("退出应急管理", () => confirmLogout(), "ac-quiet ac-danger"));
      return;
    }
    if (identity.status !== "authenticated") {
      heading(main, "账户与登录", "公开阅读可以继续，登录后同步已读与收藏。");
      main.append(button("登录", () => openLogin({ returnTo: "/reader/settings?tab=account" }), "ac-primary"));
      renderLocalReading(main);
      return;
    }
    if (path.endsWith("sessions")) await renderSessions(main);
    else await renderIdentities(main, identity);
  } catch (failure) {
    main.replaceChildren(error); error.textContent = message(failure); error.hidden = false;
    main.append(button("重新读取", () => void showAccount(path)));
  }
}
async function renderIdentities(main, identity) {
  heading(main, "账户与登录方式", "管理登录方式。至少保留一种，以便下次登录。");
  const profile = element("div", "", "ac-profile");
  profile.append(accountAvatar(identity.session.user), element("strong", identity.session.user.display_name)); main.append(profile);
  const rows = (await authRequest("/identities")).data.identities; await getProviders();
  const list = section(main, "登录方式", "绑定另一种方式，可在主入口不可用时继续登录。");
  for (const [id, name] of Object.entries(NAMES)) {
    const bound = rows.find(item => item.provider === id), enabled = providers.find(item => item.id === id);
    if (!bound && !enabled) continue;
    if (bound) {
      const unlink = button("解绑", () => confirmAction(`解绑 ${name}？`, `将撤销通过 ${name} 登录的本站会话。若包含当前设备，完成后需要用其他方式重新登录。`, "确认解绑", async () => {
        const result = await authRequest(`/identities/${id}`, { method: "DELETE" });
        await identityChanged(); await showAccount(pagePath); if (result.data.signed_out) openLogin({ returnTo: settingsHost ? "/reader/settings?tab=account" : "/reader/account" });
      }), "ac-quiet ac-danger");
      unlink.disabled = rows.length <= 1;
      const node = row(name, `已绑定 · ${bound.provider_email || bound.provider_username || bound.display_name || "阅读账户"}`, unlink);
      if (rows.length <= 1) node.firstChild.append(element("small", "先绑定另一种登录方式，才可以解绑。")); list.append(node);
    } else {
      const bind = button("绑定", () => confirmAction(`绑定 ${name}`, `将新的登录方式绑定到「${identity.session.user.display_name}」。不会合并其他账户。`, "继续验证", async () => {
        const node = dialog(`绑定 ${name}`); const control = button(`继续使用 ${name}`, () => void begin(id, "link", "/reader/account", node, control), "ac-primary"); node.append(control); errorBox(node);
      }), "ac-quiet"); bind.disabled = !enabled.available; list.append(row(name, enabled.available ? "未绑定" : "暂不可用", bind));
    }
  }
  const sessions = section(main, "活跃会话", "查看已登录设备，或让其他设备退出本站。"); sessions.append(button("管理活跃会话", () => navigateAccount("/reader/account/sessions")));
  renderLocalReading(main);
  main.append(button("退出登录", () => confirmLogout(), "ac-quiet ac-danger"));
}
async function renderSessions(main) {
  heading(main, "活跃会话", "设备名称由浏览器信息估计。");
  const { sessions } = (await authRequest("/sessions")).data;
  for (const item of sessions) {
    const ua = item.user_agent || "未知浏览器";
    const device = /iPhone|iPad/.test(ua) ? "Safari · iPhone / iPad" : /Android/.test(ua) ? "Android 浏览器" : /Chrome/.test(ua) ? "Chrome · 电脑" : /Safari/.test(ua) ? "Safari · 电脑" : "浏览器设备";
    const control = button(item.current ? "退出当前设备" : "退出此设备", () => confirmAction("退出此设备？", "此设备的本站会话将立即失效，公开阅读仍可继续。", "确认退出", async () => {
      const response = await authRequest(`/sessions/${encodeURIComponent(item.id)}`, { method: "DELETE" });
      if (response.data.signed_out) { await identityChanged(); closeAccount(); } else await showAccount(pagePath);
    }), "ac-quiet");
    main.append(row(device + (item.current ? " · 当前设备" : ""), `${NAMES[item.auth_provider] || "登录"} · 最近活跃 ${localDateTime(item.last_seen_at)} · 登录于 ${localDateTime(item.created_at)}`, control));
  }
  main.append(button("退出全部设备", () => confirmLogout(true), "ac-danger"));
}
async function renderAccess(main) {
  heading(main, "用户与访问", "首次登录白名单决定谁可以建立账户；停用已注册用户是独立操作。");
  if (!accessDraft) { const response = await authRequest("/reader/api/settings/access"); accessDraft = [...response.data.allowlist]; accessETag = response.etag; dirty = false; }
  const list = section(main, "首次登录白名单", "删除条目不会停用已注册用户。修改保留在草稿，保存后生效。");
  for (const value of accessDraft) list.append(row(value, "仅用于首次准入", button("移除", () => confirmAction("从白名单草稿移除？", "保存后将停止此身份的首次准入。已经注册的用户仍可登录，若需撤销访问，请单独停用用户。", "移除条目", async () => { accessDraft = accessDraft.filter(item => item !== value); dirty = true; await showAccount(pagePath); }), "ac-quiet ac-danger")));
  if (!accessDraft.length) list.append(element("p", "暂无首次准入条目。已注册且启用的用户仍可登录。", "ac-muted"));
  const form = element("form"); const label = element("label", "添加邮箱或稳定标识"); label.htmlFor = "access-identity";
  const entry = element("input"); entry.value = accessEntry; entry.id = "access-identity"; entry.autocomplete = "off"; entry.placeholder = "google_email:reader@example.com"; entry.setAttribute("aria-describedby", "access-hint access-error");
  const add = button("添加到草稿", () => {}); add.type = "submit"; const line = element("div", "", "ac-allow-add"); line.append(entry, add);
  const hint = element("p", "支持 google_email:邮箱、google:sub、github:数字ID、linuxdo:稳定ID。只去两端空格，精确匹配；不支持用户名或通配符。", "ac-form-hint"); hint.id = "access-hint";
  const error = errorBox(form); error.id = "access-error"; form.append(label, line, hint, error); list.append(form);
  const entryIssue = () => {
    const value = entry.value.trim();
    if (accessDraft.includes(value)) return "该条目已在草稿中。";
    return /^(google_email:[^\s@:*]+@[^\s@:*]+\.[^\s@:*]+|google:[A-Za-z0-9_-]{1,255}|(?:github|linuxdo):[0-9]{1,64})$/.test(value) ? "" : "格式有误，请填写精确的邮箱或稳定 ID。";
  };
  entry.addEventListener("input", () => {
    accessEntry = entry.value;
    if (entry.getAttribute("aria-invalid") === "true" && !entryIssue()) {
      error.textContent = ""; error.hidden = true; entry.removeAttribute("aria-invalid");
    }
    settingsHost?.changed?.();
  });
  form.onsubmit = event => {
    event.preventDefault(); const value = entry.value.trim();
    const issue = entryIssue();
    if (issue) {
      error.textContent = issue; error.hidden = false; entry.setAttribute("aria-invalid", "true"); return;
    }
    accessDraft.push(value); accessEntry = ""; dirty = true; settingsHost?.changed?.(); void showAccount(pagePath);
  };
  const actions = element("div", "", "ac-actions"); const save = button("保存白名单", () => void perform(main, async () => {
    if (settingsHost?.beforeWrite && !await settingsHost.beforeWrite()) return;
    const controls = [...list.querySelectorAll("button,input")].map(control => [control, control.disabled]);
    controls.forEach(([control]) => { control.disabled = true; }); list.setAttribute("aria-busy", "true");
    try { const response = await authRequest("/reader/api/settings/access", json("PUT", { allowlist: accessDraft }, { "If-Match": accessETag })); accessETag = response.etag; dirty = false; await settingsHost?.afterWrite?.(response.etag); settingsHost?.changed?.(); if (response.data.applied === false) throw new Error("配置已保存，热应用未完成，请重新读取并核对。"); await showAccount(pagePath); }
    catch (failure) { if (failure.status === 412) throw new Error("配置已被修改。你的草稿已保留，请重新读取后核对，再确认保存。"); throw failure; }
    finally { controls.forEach(([control, disabled]) => { control.disabled = disabled; }); list.removeAttribute("aria-busy"); save.disabled = !dirty; }
  }), "ac-primary"); save.disabled = !dirty;
  actions.append(button("重新读取", () => { if ((dirty || accessEntry) && !window.confirm("放弃当前白名单草稿，重新读取？")) return; discardAccountDraft(); void showAccount(pagePath); }), save); list.append(actions);
  const users = section(main, "已注册用户", "停用会立即撤销该用户全部会话；不删除收藏或外部保存的内容。不能停用自己或最后一个管理员。");
  const currentId = IdentityAdapter.current().subject;
  for (const user of (await authRequest("/reader/api/settings/users")).data.users) {
    const disable = button(user.status === "disabled" ? "已停用" : "停用", () => confirmAction(`停用「${user.display_name}」？`, "所有设备将立即退出本站。保留用户数据及其外部保存内容。白名单条目不受此操作影响。", "确认停用", async () => {
      await authRequest(`/reader/api/settings/users/${encodeURIComponent(user.id)}`, json("PATCH", { status: "disabled" }, { "If-Match": `"${user.version}"` })); await showAccount(pagePath);
    }), "ac-quiet ac-danger"); disable.disabled = user.id === currentId || user.status !== "active";
    users.append(row(user.display_name, `${user.role === "admin" ? "管理员" : "阅读账户"} · ${user.status === "active" ? "启用" : "停用"} · ${user.session_count} 个会话`, disable));
  }
}
function updateChrome() {
  if (IdentityAdapter.current().status === "authenticated") document.getElementById("account-expired")?.remove();
  const identity = IdentityAdapter.current(), control = document.getElementById("reader-account");
  if (control) { control.replaceChildren(); const logged = identity.status === "authenticated" || identity.session?.admin_authenticated; if (logged) control.append(accountAvatar(identity.session.user)); else control.innerHTML = '<svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="6" r="3"/><path d="M3 18v-3a7 7 0 0 1 14 0v3"/></svg>'; control.append(element("span", logged ? "账户" : "登录")); control.setAttribute("aria-label", logged ? "账户菜单" : "登录"); control.setAttribute("aria-haspopup", "dialog"); control.setAttribute("aria-expanded", "false"); }
  document.querySelectorAll(".source-login").forEach(node => { node.textContent = identity.status === "authenticated" ? "管理阅读账户" : "登录以同步已读"; });
}
window.addEventListener("reader:identitychange", () => { updateChrome(); if (page && IdentityAdapter.current().status !== "authenticated") { page.querySelectorAll("input").forEach(input => { input.value = ""; }); if (IdentityAdapter.current().session?.kind !== "admin_emergency") { accessDraft = null; dirty = false; void showAccount(pagePath); } } });
window.addEventListener("reader:sessionexpired", () => {
  if (document.getElementById("account-expired")) return;
  const node = element("aside", "", "account-surface ac-expired"); node.id = "account-expired"; node.role = "status";
  node.append(element("span", "登录已过期，本机已读已保留。重新登录后继续同步。"), button("重新登录", () => openLogin()), button("关闭", () => node.remove(), "ac-quiet")); (document.querySelector("#reader-layer[open]") || document.body).append(node);
});
window.addEventListener("reader:beginlogin", event => openLogin({ returnTo: event.detail?.returnTo || "/reader" }));
window.addEventListener("beforeunload", event => { if (dirty) { event.preventDefault(); event.returnValue = ""; } });
window.addEventListener("popstate", () => { if (isAccountPath() || location.pathname.endsWith("/settings/access")) void showAccount(location.pathname); else if (page) closeAccount(); });
export async function initAccount() {
  await refreshIdentity().catch(() => {}); updateChrome();
  document.getElementById("reader-account")?.addEventListener("click", openAccountMenu);
  document.querySelectorAll(".source-login").forEach(node => node.addEventListener("click", openAccountMenu));
  const params = new URLSearchParams(location.search), result = params.get("result");
  if (location.pathname === "/reader/login" || location.pathname === "/reader/auth/result") {
    history.replaceState(history.state, "", "/reader"); openLogin({ result: result || "", returnTo: params.get("return_to") || "/reader" });
  } else if (location.pathname.startsWith("/reader/account") || location.pathname.endsWith("/settings/access")) await showAccount(location.pathname);
  if (params.has("auth_result")) {
    const result = params.get("auth_result"), url = new URL(location.href);
    url.searchParams.delete("auth_result");
    history.replaceState(history.state, "", url.pathname + url.search + url.hash);
    notifyChannel?.postMessage("check");
    const note = element("p", result === "reauthenticated" ? "身份已验证。请再次确认刚才的操作。" : result === "linked" ? "登录方式已绑定。" : "已登录。", "account-surface ac-expired");
    note.role = "status"; note.append(button("关闭", () => note.remove(), "ac-quiet")); document.body.append(note);
  }
}
