import { accountAvatar, openLogin, openAccountMenu, configureSettingsAccount, accountHasChanges, discardAccountDraft, refreshAccessVersion, renderSettingsAccount, showAccount } from "./account.js?v=20261210.002";
import { refreshIdentity, identityChanged, IdentityAdapter } from "./identity.js?v=20261210.002";
import { icon, element, button, input, select, field, modal } from "/admin/assets/visual.js?v=20261210.002";
import { settingsIcon } from "./settings-icons.js?v=20261210.002";
import { SettingsEditor, VIEWS } from "./settings-editor.js?v=20261210.002";
import { SETTINGS_TABS, settingsLocation, settingsURL, settingsPath } from "./settings-routing.js?v=20261210.002";
import { renderPreferences } from "./read-preferences.js?v=20261210.002";
const BASE = "/reader/settings";
const SUBSCRIPTIONS = "/reader/api/settings/subscriptions";
const AUTH = "/reader/api/auth";
const CONFIG = "/admin/api/config";
const STATUS = { ready: "更新正常", preparing: "准备中", paused: "暂停中", invalid: "订阅失效" };
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[character]);
const clone = (value) => structuredClone(value);


export function mountSettings(root, { onReturn = (view) => { location.href = "/reader" + (view ? "?view=" + view : ""); }, onNavigate = (path, { replace = false } = {}) => { history[replace ? "replaceState" : "pushState"](history.state, "", path); } } = {}) {
  document.body.classList.add("settings-active");
  try { localStorage.removeItem("rss-pipeline-admin-token"); } catch { /* Legacy token storage may be unavailable. */ }
  root.classList.add("settings-root");
  root.hidden = false;
  let active = true;
  const entryURL = location.href;
  let state = settingsLocation(entryURL);
  let path = settingsPath(state);
  let authenticated = false;
  let expired = false;
  let csrf = "";
  let etag = null;
  let subscriptionETag = null;
  let subscriptions = [];
  let dirty = false;
  let yamlDirty = false;
  let savedYaml = "";
  let yamlDraft = "";
  let yamlETag = null;
  let busy = false;
  let editor;
  let lastSaved = null;
  let initialized = false;
  let authTimer;
  let preparationTimer;
  const frames = new Map();
  let panel;
  let content;
  let notice;
  let savebar;
  let controls;
  let returnView;
  let navOpen = false;
  const tabStates = new Map();

  function closeNav(focus = false) {
    navOpen = false;
    root.classList.remove("settings-nav-open");
    root.querySelector(".settings-section-picker")?.setAttribute("aria-expanded", "false");
    if (focus) root.querySelector(".settings-section-picker")?.focus();
  }

  function focusNavigation() {
    const target = matchMedia("(max-width:959px)").matches ? root.querySelector(".settings-section-picker") : root.querySelector('.settings-nav [aria-current="page"]');
    target?.focus({ preventScroll: true });
  }

  function updateNavigation() {
    root.dataset.tab = state.tab;
    for (const link of root.querySelectorAll(".settings-nav-link[data-tab]")) {
      if (link.dataset.tab === state.tab) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    const label = root.querySelector(".settings-section-picker strong");
    if (label) label.textContent = SETTINGS_TABS.find(([id]) => id === state.tab)[1];
    const account = root.querySelector("#settings-account");
    const identity = IdentityAdapter.current();
    if (account) {
      const logged = identity.status === "authenticated" || identity.session?.admin_authenticated;
      account.replaceChildren(accountAvatar(identity.session?.user), element("span", "", logged ? "账户" : "登录"));
    }
  }

  function discardSharedDrafts() {
    dirty = yamlDirty = false; clearSecrets();
    if (lastSaved && editor) editor.load(clone(lastSaved));
    if (savedYaml) yamlDraft = savedYaml;
    updateControls();
  }

  function configureAccountHooks() { configureSettingsAccount({
    navigate: url => route(url), changed: () => { updateControls(); root.dataset.accountDirty = String(accountHasChanges()); },
    get returnTo() { return settingsURL({ tab: "account", ...(state.section === "sessions" ? { section: "sessions" } : {}) }); },
    beforeExternal: () => {
      if (!(dirty || yamlDirty || accountHasChanges())) return true;
      if (!window.confirm("此操作将离开设置。放弃未保存的配置和白名单草稿后继续？")) return false;
      discardSharedDrafts(); discardAccountDraft(); return true;
    },
    beforeWrite: () => {
      if (dirty || yamlDirty) throw new Error("请先保存聚合或密钥配置，再保存白名单。当前草稿已保留。");
      return true;
    },
    afterWrite: async revision => {
      refreshAccessVersion(revision);
      await loadConfiguration();
      await refreshSubscriptions();
    },
    saved: message => showNotice(message),
  }); }
  configureAccountHooks();

  function showNotice(message, kind = "info", details = []) {
    if (!notice) return;
    notice.replaceChildren(element("p", "", message));
    if (details.length) {
      const list = element("ul");
      for (const issue of details) list.append(element("li", "", typeof issue === "string" ? issue : issue.msg || issue.message || "配置无效"));
      notice.append(list);
    }
    notice.dataset.kind = kind;
    notice.hidden = false;
  }

  function clearSecrets() {
    editor?.pendingSecrets.clear();
    for (const control of document.querySelectorAll('#settings-root input[type="password"],dialog input[type="password"]')) control.value = "";
    for (const dialog of document.querySelectorAll("dialog.provider-dialog[open]")) dialog.close();
  }

  function lock(expiration = false) {
    clearTimeout(preparationTimer);
    authenticated = false;
    expired = expiration;
    csrf = "";
    clearSecrets();
    if (path.startsWith("preferences")) renderPublic(); else renderWall();
  }

  async function request(url, options = {}) {
    const response = await fetch(url, {
      ...options, credentials: "same-origin", cache: "no-store",
      headers: { ...(csrf && options.method && !["GET", "HEAD"].includes(options.method) ? { "X-CSRF-Token": csrf } : {}), ...options.headers },
    });
    let data; try { data = await response.json(); } catch { data = {}; }
    if (!response.ok) {
      const error = new Error(response.status === 401 ? "登录已到期，请重新输入管理令牌。" : response.status === 409 || response.status === 412 ? "已保存的配置发生变化。请重新读取，再应用当前编辑。" : typeof data.detail === "string" ? data.detail : "操作失败，请检查输入后重试。");
      error.status = response.status;
      error.details = Array.isArray(data.detail) ? data.detail : data.issues || [];
      error.retryAfter = Number(response.headers.get("Retry-After")) || 0;
      if ((response.status === 401 || response.status === 403) && !url.startsWith(AUTH)) lock(true);
      throw error;
    }
    return { data, etag: response.headers.get("ETag") };
  }

  const json = (method, data, headers = {}) => ({ method, headers: { "Content-Type": "application/json", ...headers }, body: JSON.stringify(data) });

  function changed() { dirty = true; if (notice) notice.hidden = true; updateControls(); }
  function updateControls() {
    if (!controls || !editor) return;
    if (["account", "account/sessions", "access"].includes(path)) {
      savebar.hidden = true;
      controls.status.textContent = accountHasChanges() ? "白名单有未保存的更改" : "所有更改已保存";
      return;
    }
    const isYaml = path.endsWith("/advanced");
    const runs = path.endsWith("/runs");
    controls.save.disabled = busy || !(isYaml ? yamlDirty : dirty);
    controls.save.textContent = busy ? "正在保存…" : isYaml ? "保存高级配置" : path.startsWith("keys") ? "保存密钥配置" : "保存聚合";
    controls.validate.disabled = controls.reload.disabled = busy;
    controls.status.textContent = dirty || yamlDirty ? "有未保存的更改" : accountHasChanges() ? "白名单有未保存的更改" : "所有更改已保存";
    savebar.hidden = runs || !path || path === "subscriptions" || path === "keys" || path === "aggregations" && !dirty;
    editor.setBusy(busy);
  }

  function route(target, { replace = false, external = true } = {}) {
    frames.set(settingsURL(state), root.scrollTop);
    tabStates.set(state.tab, { ...state });
    const url = target.startsWith("/") ? target : `${BASE}/${target}`;
    state = settingsLocation(url, authenticated);
    path = settingsPath(state);
    closeNav();
    const canonical = settingsURL(state);
    if (external && location.pathname + location.search + location.hash !== canonical) onNavigate(canonical, { replace });
    updateNavigation();
    if (authenticated) renderRoute(); else if (state.emergency) renderWall(); else renderPublic();
    if (external) focusNavigation();
  }

  async function attempt(operation) {
    if (busy) return false;
    busy = true; if (notice) notice.hidden = true; updateControls();
    try { await operation(); return true; }
    catch (error) { if (authenticated) showNotice(error.message || "无法连接设置服务，请重试。", "error", error.details); return false; }
    finally { busy = false; updateControls(); }
  }

  async function loadConfiguration() {
    const [configuration, schema, secretState] = await Promise.all([request(CONFIG), request("/admin/api/schema"), request("/admin/api/secrets")]);
    const data = configuration.data;
    if (data.issues?.length) showNotice("当前配置需要修正，可打开高级配置。", "error", data.issues);
    etag = configuration.etag;
    lastSaved = clone({ ...(data.auth ? { auth: data.auth } : {}), ai: data.ai || { providers: [] }, workflows: data.workflows || [], subscriptions: data.subscriptions || [] });
    editor.setSchemas(schema.data);
    editor.load(clone(lastSaved));
    editor.setSecrets(secretState.data.secrets || [], secretState.data.providers || []);
    dirty = false;
  }

  async function refreshSubscriptions() {
    const snapshot = await request(SUBSCRIPTIONS);
    subscriptionETag = snapshot.etag;
    subscriptions = snapshot.data.subscriptions || [];
    if (editor?.draft && !dirty) editor.draft.subscriptions = subscriptions.map(({ id, workflow_id, title, view, enabled, kind }) => ({ id, workflow_id, title, view, enabled, kind }));
  }

  async function loadYaml() {
    const snapshot = await request(`${CONFIG}/yaml`);
    yamlETag = snapshot.etag; savedYaml = snapshot.data.text || ""; yamlDraft = savedYaml; yamlDirty = false;
    return savedYaml;
  }

  async function saveConfiguration() {
    const isYaml = path.endsWith("/advanced");
    const savedAggregation = path.startsWith("aggregations/") && !isYaml ? editor.detailID : null;
    let snapshot;
    if (isYaml) {
      if (dirty && !window.confirm("保存高级配置将替换未保存的表单草稿。放弃表单草稿并保存高级配置？")) throw new Error("已保留两份草稿，请确认要保存的配置。");
      const value = root.querySelector("#settings-yaml")?.value ?? yamlDraft;
      const options = { method: "PUT", headers: { "Content-Type": "application/yaml; charset=utf-8", "If-Match": yamlETag }, body: value };
      snapshot = await request(`${CONFIG}/yaml`, options);
      savedYaml = snapshot.data.text || value; yamlDraft = savedYaml; yamlETag = snapshot.etag; yamlDirty = false;
      await loadConfiguration();
    } else {
      await request(`${CONFIG}/validate`, json("POST", editor.draft));
      for (const [providerID, value] of editor.pendingSecrets) {
        const name = `${providerID.toUpperCase().replaceAll("-", "_")}_API_KEY`;
        const provider = editor.draft.ai.providers.find((entry) => entry.id === providerID);
        await request(`/admin/api/secrets/${encodeURIComponent(name)}`, json("PUT", { value, provider, defer_apply: true }, { "If-Match": etag }));
      }
      snapshot = await request(CONFIG, json("PUT", editor.draft, { "If-Match": etag, "X-Confirm-Subscriptions": [...editor.removedSubscriptions].join(","), ...(path.startsWith("aggregations/") && !path.endsWith("/advanced") ? { "X-Saved-Aggregation": savedAggregation } : {}) }));
      etag = snapshot.etag;
      const data = snapshot.data;
      lastSaved = clone({ ...(data.auth ? { auth: data.auth } : {}), ai: data.ai || { providers: [] }, workflows: data.workflows || [], subscriptions: data.subscriptions || [] });
      editor.load(clone(lastSaved));
      editor.removedSubscriptions.clear();
      if (savedAggregation && path.split("/")[1] !== savedAggregation) { path = `aggregations/${encodeURIComponent(savedAggregation)}`; route(`${BASE}/${path}`, { replace: true }); }
      dirty = false;
    }
    clearSecrets();
    await refreshSubscriptions();
    const status = await request("/admin/api/secrets");
    editor.setSecrets(status.data.secrets || [], status.data.providers || []);
    renderRoute();
    showNotice(snapshot.data.applied === false ? "配置已保存，热应用尚未完成；请重新读取并检查。" : "配置已保存并生效。聚合订阅已同步。", snapshot.data.applied === false ? "error" : "info");
  }

  function returnReading(view) {
    if (typeof view === "string") returnView = view;
    if (accountHasChanges()) {
      if (!window.confirm("白名单草稿尚未保存。放弃白名单草稿并返回阅读？")) return;
      discardAccountDraft();
    }
    if (!dirty && !yamlDirty) { close(); return; }
    const dialog = modal("返回阅读");
    dialog.append(element("p", "", "有未保存的更改。请先保存，或放弃本次编辑。"));
    const actions = element("div", "dialog-actions");
    actions.append(button("继续编辑", () => dialog.close()), button("放弃更改", () => {
      dirty = yamlDirty = false; clearSecrets(); if (lastSaved) editor.load(clone(lastSaved)); savedYaml = ""; yamlETag = null; dialog.close(); close();
    }), button("保存并返回", async () => {
      dialog.close();
      if (yamlDirty && !path.endsWith("/advanced")) {
        route(`${path.startsWith("keys") ? "keys" : "aggregations"}/advanced`);
        showNotice("高级配置还有未保存的草稿，请确认并保存后返回阅读。", "info");
        return;
      }
      if (await attempt(saveConfiguration)) {
        if (!dirty && !yamlDirty) close();
        else showNotice("另一份配置草稿仍有修改，请确认后再返回阅读。", "info");
      }
    }, { style: "primary" }));
    dialog.append(actions); dialog.showModal();
  }

  function close() {
    clearTimeout(preparationTimer);
    active = false; closeNav(); configureSettingsAccount(null); clearTimeout(authTimer); clearSecrets(); root.hidden = true;
    document.body.classList.remove("settings-active");
    onReturn(returnView); returnView = undefined;
  }

  function navigation() {
    const shell = element("div", "settings-nav-shell");
    const picker = button("", () => {
      const open = !navOpen;
      window.dispatchEvent(new Event("reader:closemenus"));
      navOpen = open; root.classList.toggle("settings-nav-open", open);
      picker.setAttribute("aria-expanded", String(open));
      if (open) nav.querySelector('[aria-current="page"]')?.focus();
    }, { style: "quiet" });
    picker.classList.add("settings-section-picker");
    picker.setAttribute("aria-label", "设置分区"); picker.setAttribute("aria-expanded", "false"); picker.setAttribute("aria-controls", "settings-navigation");
    picker.append(element("span", "", "设置分区"), element("strong"), settingsIcon("chevronDown"));
    const nav = element("nav", "settings-nav"); nav.id = "settings-navigation"; nav.setAttribute("aria-label", "设置分类");
    for (const [id, label] of SETTINGS_TABS) {
      const link = element("a", "settings-nav-link", label); link.href = settingsURL({ tab: id }); link.dataset.tab = id;
      nav.append(link);
    }
    nav.addEventListener("keydown", event => {
      const links = [...nav.querySelectorAll("a")], at = links.indexOf(document.activeElement);
      const next = event.key === "Home" ? 0 : event.key === "End" ? links.length - 1 : (at + (event.key === "ArrowUp" ? -1 : 1) + links.length) % links.length;
      if (["Home", "End", "ArrowUp", "ArrowDown"].includes(event.key)) { event.preventDefault(); links[next]?.focus(); }
      if (event.key === "Escape" && navOpen) { event.preventDefault(); closeNav(true); }
    });
    shell.append(picker, nav); return shell;
  }

  function topbar() {
    const header = element("header", "settings-topbar");
    const brand = element("a", "settings-brand"); brand.href = "/reader"; brand.dataset.return = ""; brand.setAttribute("aria-label", "漫读首页");
    brand.innerHTML = '<img src="/reader/assets/icon.svg?v=20261210.002" width="28" height="28" alt=""><span>漫读</span>';
    const tools = element("div", "settings-topbar-tools");
    const refresh = button("", () => {
      if ((dirty || yamlDirty || accountHasChanges()) && !window.confirm("刷新会丢弃未保存的设置和账户草稿。继续？")) return;
      location.reload();
    }, { style: "quiet", glyph: "refresh" });
    refresh.setAttribute("aria-label", "刷新");
    const account = button("", openAccountMenu, { style: "quiet" }); account.id = "settings-account";
    account.setAttribute("aria-label", "账户菜单"); account.setAttribute("aria-haspopup", "dialog"); account.setAttribute("aria-expanded", "false");
    tools.append(refresh, account); header.append(brand, tools); return header;
  }

  function pageHeading() {
    const heading = element("div", "settings-page-heading"); heading.append(element("h1", "", "设置")); return heading;
  }

  function buildShell() {
    root.replaceChildren();
    const workspace = element("div", "settings-workspace");
    panel = element("div", "settings-frame");
    const nav = navigation();
    content = element("div", "settings-content");
    notice = element("div", "settings-notice"); notice.hidden = true; notice.setAttribute("role", "status");
    const stage = element("div", "settings-stage"); stage.id = "settings-stage";
    const editorShell = element("div", "settings-editor-shell");
    editorShell.innerHTML = '<aside id="settings-entity-panel" class="settings-entity-panel"><div class="settings-list-heading"><h2 id="list-heading">聚合</h2><button id="add-entity" class="button button-icon" type="button" aria-label="新建聚合"></button></div><ul id="entity-list" class="entity-list"></ul></aside><fieldset id="detail" class="settings-detail"></fieldset>';
    editorShell.querySelector("#add-entity").append(icon("plus"));
    stage.append(editorShell);
    savebar = element("div", "settings-savebar");
    const status = element("span", "field-hint");
    const save = button("保存聚合", () => void attempt(saveConfiguration), { style: "primary" });
    const validate = button("校验", () => void attempt(async () => {
      const options = path.endsWith("/advanced") ? { method: "POST", headers: { "Content-Type": "application/yaml" }, body: root.querySelector("#settings-yaml").value } : json("POST", editor.draft);
      await request(`${CONFIG}${path.endsWith("/advanced") ? "/yaml" : ""}/validate`, options); showNotice("配置校验通过。");
    }));
    const reload = button("重新读取", () => {
      if ((dirty || yamlDirty) && !window.confirm("放弃未保存的更改，重新读取？")) return;
      void attempt(async () => { await loadConfiguration(); await refreshSubscriptions(); if (path.endsWith("/advanced")) await loadYaml(); renderRoute(); showNotice("已重新读取。"); });
    }, { style: "quiet" });
    controls = { save, validate, reload, status };
    const tools = element("div", "settings-save-tools"); tools.append(reload, validate, save);
    savebar.append(status, tools); content.append(notice, stage, savebar); panel.append(nav, content); workspace.append(pageHeading(), panel); root.append(topbar(), workspace);
    updateNavigation();
    editor = new SettingsEditor({
      onChange: changed,
      onRoute: route,
      onNavigate: () => {},
      onRuns: async (url) => (await request(url)).data,
      onModels: async (provider, apiKey) => (await request("/admin/api/ai/models", json("POST", { provider, ...(apiKey ? { api_key: apiKey } : {}) }))).data,
      onOptimize: async (payload, signal) => (await request("/admin/api/ai/optimize-prompt", { ...json("POST", payload), signal })).data,
      inspect: async (url, fullText) => (await request("/reader/api/settings/inspect", json("POST", { url, sample_full_text: fullText }))).data,
      validate: async (draft) => request(`${CONFIG}/validate`, json("POST", draft)),
    });
    editor.add.addEventListener("click", () => { updateControls(); });
  }

  function intro(title, copyText, action) {
    const heading = element("div", "settings-page-intro");
    const text = element("div"); text.append(element("h2", "", title), element("p", "field-hint", copyText));
    heading.append(text); if (action) heading.append(action); return heading;
  }

  function renderRoute() {
    clearTimeout(preparationTimer);
    if (!authenticated || !active) return;
    updateNavigation();
    root.dataset.section = path.split("/")[0] || "home";
    const stage = root.querySelector("#settings-stage");
    const editorShell = stage.querySelector(".settings-editor-shell");
    stage.querySelectorAll(":scope > :not(.settings-editor-shell)").forEach((entry) => entry.remove());
    editorShell.hidden = true;
    notice.hidden = true;
    if (path.startsWith("preferences")) {
      renderPreferences(stage, { details: path.endsWith("/records"), navigate: route, login: () => openLogin({ returnTo: "/reader/settings/preferences" }) });
      savebar.hidden = true; return;
    } else if (["account", "account/sessions", "access"].includes(path)) {
      const host = element("div", "settings-account-host"); stage.append(host);
      const accountPath = path === "access" ? "/reader/settings/access" : path.endsWith("sessions") ? "/reader/account/sessions" : "/reader/account";
      void renderSettingsAccount(host, accountPath, { bootstrap: new URLSearchParams(location.search).get("bootstrap") || undefined }).then(() => {
        if (state.section === "reading-info" && host.isConnected) host.querySelector("#reading-info")?.scrollIntoView({ block: "start" });
      });
      savebar.hidden = true; return;
    }
    if (!path) {
      path = "subscriptions"; renderRoute(); return;
    } else if (path === "subscriptions") {
      stage.prepend(intro("订阅与视图", "安排来源与阅读视图。", button("添加订阅", () => subscriptionDialog(), { style: "primary", glyph: "plus" })));
      const list = element("div", "settings-subscriptions");
      const columns = element("div", "settings-sub-head"); for (const label of ["订阅 / 来源", "视图", "状态", ""]) columns.append(element("span", "", label)); list.append(columns);
      if (!subscriptions.length) list.append(element("div", "settings-empty", "还没有订阅。添加 RSS 地址，开始阅读。"));
      for (const entry of subscriptions) list.append(subscriptionRow(entry));
      stage.append(list, element("p", "settings-sub-footnote field-hint", `${subscriptions.length} 条订阅 · 本站输出地址也可供外部阅读器订阅。`));
      schedulePreparationRefresh();
    } else if (path.endsWith("/advanced")) {
      stage.prepend(intro("高级配置", "敏感值沿用服务端占位符，原样保存可保留原值。"));
      const yaml = input(yamlDraft, () => { yamlDraft = yaml.value; yamlDirty = yamlDraft !== savedYaml; if (notice) notice.hidden = true; updateControls(); }, { multiline: true, rows: 28, name: "YAML 配置" });
      yaml.id = "settings-yaml"; yaml.spellcheck = false; stage.append(yaml);
      if (!yamlETag) void attempt(async () => { yaml.value = await loadYaml(); });
    } else {
      const [category, encodedID, mode] = path.split("/");
      const id = encodedID ? decodeURIComponent(encodedID) : null;
      const isAI = category === "keys";
      editor.tab = isAI ? "ai" : "workflows"; editor.detailID = id;
      if (mode === "runs") {
        const runs = element("div", "settings-runs-page"); editor.renderRuns(id, runs); stage.prepend(runs);
      } else {
        const parent = element("div", "settings-crumb");
        if (id) {
          const link = element("a"); link.href = `${BASE}/${category}`; link.dataset.route = category; link.textContent = isAI ? "密钥" : "聚合";
          parent.append(link, element("span", "", " / "), element("span", "", isAI ? editor.draft.ai.providers.find((entry) => entry.id === id)?.name || id : editor.draft.workflows.find((entry) => entry.id === id)?.title || id));
        }
        stage.prepend(parent);
        if (!id) stage.prepend(intro(isAI ? "密钥" : "聚合", isAI ? "提供商、模型和连接密钥。已有密钥只显示配置状态。" : "组合多个来源与处理动作，生成公开 RSS 订阅。"));
        editorShell.hidden = false;
        editorShell.classList.toggle("is-detail", Boolean(id));
        editor.render();
        const advanced = button("高级配置", () => void attempt(async () => { await loadYaml(); route(`${category}/advanced`); }), { style: "quiet", glyph: "code" });
        advanced.classList.add("settings-advanced-link"); stage.append(advanced);
      }
    }
    updateControls();
    requestAnimationFrame(() => { root.scrollTop = frames.get(settingsURL(state)) ?? editor.scrollMarks.get(path.split("/")[1]) ?? 0; });
  }

  function schedulePreparationRefresh() {
    clearTimeout(preparationTimer);
    if (!active || !authenticated || path !== "subscriptions" || !subscriptions.some((entry) => entry.status === "preparing")) return;
    preparationTimer = setTimeout(async () => {
      if (!active || !authenticated || path !== "subscriptions") return;
      const focused = document.activeElement;
      if (document.querySelector("dialog[open]") || root.querySelector("details[open]") || root.querySelector(".settings-subscriptions")?.contains(focused) && focused.matches("button,a,input,select,textarea,summary")) { schedulePreparationRefresh(); return; }
      try {
        const previous = JSON.stringify(subscriptions);
        await refreshSubscriptions();
        if (!active || !authenticated || path !== "subscriptions") return;
        if (previous !== JSON.stringify(subscriptions)) { frames.set(settingsURL(state), root.scrollTop); renderRoute(); }
        else schedulePreparationRefresh();
      } catch { if (authenticated) schedulePreparationRefresh(); }
    }, 4000);
  }

  function subscriptionRow(entry) {
    const row = element("div", "settings-sub-row");
    const name = element("div", "settings-sub-identity");
    name.append(element("strong", "", entry.title));
    const origin = element("span", "settings-sub-origin");
    origin.append(element("span", "settings-tag", entry.kind === "direct" ? "直订" : "聚合"));
    if (entry.kind !== "direct" && entry.status !== "invalid") {
      const link = element("a"); link.href = `${BASE}/aggregations/${encodeURIComponent(entry.workflow_id)}`; link.dataset.route = `aggregations/${encodeURIComponent(entry.workflow_id)}`; link.textContent = "查看聚合"; origin.append(link);
    } else if (entry.status === "invalid") origin.append(element("span", "", "聚合已删除"));
    name.append(origin);
    const view = element("span", "settings-sub-view", VIEWS.find(([id]) => id === entry.view)?.[1] || "文章");
    const status = element("span", `settings-status settings-status-${entry.status}`); status.append(settingsIcon(entry.status || "ready"), element("span", "", STATUS[entry.status] || STATUS.ready));
    const address = element("code", "settings-sub-url", entry.url || new URL(`/feeds/${encodeURIComponent(entry.workflow_id)}.xml`, location.origin).href);
    address.title = address.textContent;
    name.append(address);
    const tools = element("div", "settings-row-tools");
    tools.append(button("编辑", () => subscriptionDialog(entry), { style: "quiet" }));
    const more = element("details", "settings-more");
    const summary = element("summary", "button button-icon"); summary.setAttribute("aria-label", `更多操作 ${entry.title}`); summary.append(settingsIcon("more"));
    const menu = element("div", "settings-more-menu");
    menu.append(button("复制地址", async () => {
      const value = address.textContent;
      try { await navigator.clipboard.writeText(value); showNotice("订阅地址已复制。"); }
      catch { const selection = window.getSelection(); const range = document.createRange(); range.selectNodeContents(address); selection.removeAllRanges(); selection.addRange(range); showNotice("已选中地址，请手动复制。"); }
      more.open = false;
    }, { style: "quiet" }), button(entry.enabled === false ? "恢复订阅" : "暂停订阅", () => {
      more.open = false;
      if (!subscriptionGuard()) return;
      void attempt(async () => { const snapshot = await request(`${SUBSCRIPTIONS}/${encodeURIComponent(entry.id)}`, json("PATCH", { enabled: entry.enabled === false }, { "If-Match": subscriptionETag })); subscriptionETag = snapshot.etag; subscriptions = snapshot.data.subscriptions || []; await loadConfiguration(); renderRoute(); });
    }, { style: "quiet" }), button("删除订阅", () => { more.open = false; deleteSubscription(entry); }, { style: "danger" }));
    more.append(summary, menu); tools.append(more); row.append(name, view, status, tools); return row;
  }

  function subscriptionGuard() {
    if (!dirty && !yamlDirty) return true;
    if (!window.confirm("有未保存的聚合或密钥更改。放弃这些更改，继续管理订阅？")) return false;
    clearSecrets(); dirty = yamlDirty = false; if (lastSaved) editor.load(clone(lastSaved)); return true;
  }

  function subscriptionDialog(entry = null) {
    if (!subscriptionGuard()) return;
    const dialog = modal(entry ? "编辑订阅" : "添加订阅");
    dialog.classList.add("settings-subscription-dialog");
    const form = element("form", "settings-dialog-form");
    const body = element("div", "settings-dialog-body");
    const footer = element("div", "settings-dialog-footer");
    const error = element("p", "field-error"); error.setAttribute("role", "alert");
    let titleEdited = false;
    let currentURL = "";
    const title = input(entry?.title || "", () => { titleEdited = true; }, { name: "订阅标题" });
    title.required = true;
    const url = input("", null, { type: "url", name: "RSS 地址", placeholder: "https://example.com/feed.xml" });
    url.required = !entry;
    const message = element("p", "field-hint"); message.setAttribute("role", "status");
    const read = button("读取标题", () => void inspect());
    const inspect = async () => {
      const requestedURL = url.value.trim();
      if (!requestedURL || requestedURL === currentURL) return;
      currentURL = requestedURL; read.disabled = true; message.textContent = "正在读取 RSS 标题…";
      try {
        const result = await request("/reader/api/settings/inspect", json("POST", { url: requestedURL }));
        if (!dialog.open || url.value.trim() !== requestedURL) return;
        if (!titleEdited && result.data.title) title.value = result.data.title;
        message.textContent = "标题已读取，可继续修改。";
      } catch (failure) { currentURL = ""; message.textContent = "标题读取失败，可手填标题后保存。"; if (failure.status === 401) dialog.close(); }
      finally { read.disabled = false; }
    };
    url.addEventListener("blur", () => void inspect());
    const viewField = element("fieldset", "settings-view-choices"); viewField.append(element("legend", "", "阅读样式（必选一项）"));
    for (const [id, label] of VIEWS) {
      const choice = element("label", "settings-view-choice"); const radio = element("input");
      radio.type = "radio"; radio.name = "subscription-view"; radio.value = id; radio.checked = id === (entry?.view || "article");
      choice.append(radio, element("span", "", label)); viewField.append(choice);
    }
    if (!entry) body.append(field("RSS / Atom 地址", url), read, message);
    body.append(field("标题", title), viewField, error);
    const save = button(entry ? "保存订阅" : "添加订阅", () => {}, { style: "primary" }); save.type = "submit";
    footer.append(button("取消", () => dialog.close()), save); form.append(body, footer); dialog.append(form);
    form.addEventListener("submit", async (event) => {
      event.preventDefault(); save.disabled = true;
      const view = form.querySelector('[name="subscription-view"]:checked').value;
      try {
        const snapshot = await request(entry ? `${SUBSCRIPTIONS}/${encodeURIComponent(entry.id)}` : SUBSCRIPTIONS, json(entry ? "PATCH" : "POST", { title: title.value.trim(), view, ...(!entry ? { url: url.value.trim() } : {}) }, { "If-Match": subscriptionETag }));
        subscriptionETag = snapshot.etag; subscriptions = snapshot.data.subscriptions || [];
        dialog.close(); await loadConfiguration(); renderRoute(); showNotice(entry ? "订阅已更新。" : "订阅已添加，第一次抓取正在进行。", "info");
      } catch (failure) { error.textContent = failure.message; }
      finally { save.disabled = false; }
    });
    dialog.showModal(); (entry ? title : url).focus();
  }

  function deleteSubscription(entry) {
    if (!subscriptionGuard()) return;
    const dialog = modal("删除订阅");
    dialog.append(element("p", "", `从阅读列表移除「${entry.title}」？${entry.kind === "direct" ? "此直订将停止抓取。" : "聚合和公开 RSS 输出会保留。"}`));
    const actions = element("div", "dialog-actions");
    actions.append(button("取消", () => dialog.close()), button("删除订阅", () => void attempt(async () => {
      const snapshot = await request(`${SUBSCRIPTIONS}/${encodeURIComponent(entry.id)}`, { method: "DELETE", headers: { "If-Match": subscriptionETag } });
      subscriptionETag = snapshot.etag; subscriptions = snapshot.data.subscriptions || []; dialog.close(); await loadConfiguration(); renderRoute(); showNotice("订阅已移除。");
    }), { style: "danger" }));
    dialog.append(actions); dialog.showModal();
  }


  function renderPublic() {
    root.dataset.auth = "public"; updateNavigation();
    const stage = root.querySelector("#settings-stage");
    stage.querySelectorAll(":scope > :not(.settings-editor-shell)").forEach(entry => entry.remove());
    stage.querySelector(".settings-editor-shell").hidden = true; savebar.hidden = true;
    const main = element("div", "settings-public-directory"); stage.append(main);
    if (path.startsWith("preferences")) {
      renderPreferences(main, { details: path.endsWith("/records"), navigate: route, login: () => openLogin({ returnTo: "/reader/settings/preferences" }) });
    } else if (state.tab === "account") {
      const host = element("div", "settings-account-host"); main.append(host);
      const accountPath = path.endsWith("sessions") ? "/reader/account/sessions" : "/reader/account";
      void renderSettingsAccount(host, accountPath, { bootstrap: new URLSearchParams(location.search).get("bootstrap") || undefined }).then(() => {
        if (state.section === "reading-info" && host.isConnected) host.querySelector("#reading-info")?.scrollIntoView({ block: "start" });
      });
    } else {
      main.append(intro(SETTINGS_TABS.find(([id]) => id === state.tab)[1], "需要管理员权限。"));
      const directory = element("div", "settings-directory");
      directory.append(element("p", "field-hint", IdentityAdapter.current().status === "authenticated" ? "当前账户没有管理权限，可以管理自己的账户与登录方式。" : "使用已授权账户登录后管理站点配置；公开阅读可以继续。"));
      directory.append(button("登录", () => openLogin({ admin: true, returnTo: "/reader/settings" }), { style: "primary" }));
      main.append(directory);
    }
    requestAnimationFrame(() => { root.scrollTop = frames.get(settingsURL(state)) || 0; });
  }
  window.addEventListener("reader:identitychange", () => {
    updateNavigation();
    if (!active) return;
    window.dispatchEvent(new Event("reader:closemenus"));
    if (!IdentityAdapter.current().session?.admin_authenticated) {
      discardAccountDraft();
      if (authenticated) lock(true);
      else renderPublic();
    }
  });
  window.addEventListener("focus", () => {
    if (!active || authenticated) return;
    void refreshIdentity().then(identity => { if (identity.session?.admin_authenticated) void unlock(); }).catch(() => {});
  });

  function renderWall(message = "") {
    root.dataset.auth = "locked"; updateNavigation();
    const stage = root.querySelector("#settings-stage");
    stage.querySelectorAll(":scope > :not(.settings-editor-shell)").forEach(entry => entry.remove());
    stage.querySelector(".settings-editor-shell").hidden = true; savebar.hidden = true;
    const wall = element("div", "settings-auth-wall");
    wall.innerHTML = '<section class="settings-auth-content"><div class="settings-auth-form"><div class="settings-auth-emblem"></div><h2>' + (expired ? "登录已到期" : "进入设置") + '</h2><p>' + (expired ? `请重新登录。${dirty || yamlDirty ? "非敏感编辑留在当前标签页。" : "阅读不受影响。"}` : "全局订阅与连接设置，需要管理员权限。") + '</p><form id="settings-login"><label for="settings-token">管理令牌</label><input id="settings-token" class="form-input" type="password" autocomplete="current-password" required spellcheck="false"><p class="field-hint">登录后，此浏览器 30 天内无需再次输入。</p><p id="settings-login-error" class="field-error" role="alert" hidden></p><button class="button button-primary" type="submit">解锁设置</button></form></div></section>';
    wall.querySelector(".settings-auth-emblem").append(icon("lock"));
    const error = wall.querySelector("#settings-login-error");
    if (message) { error.textContent = message; error.hidden = false; }
    const form = wall.querySelector("form");
    const oauth = button("使用登录方式进入", () => openLogin({ admin: true, returnTo: "/reader/settings" }), { style: "primary" });
    form.before(oauth);
    if (IdentityAdapter.current().status === "authenticated" && !IdentityAdapter.current().session?.admin_authenticated) {
      oauth.textContent = "此账号没有管理权限"; oauth.disabled = true;
      form.hidden = true;
      form.before(button("管理自己的账户", () => void showAccount("/reader/account")));
    } else {
      const details = element("details", "settings-emergency"); const summary = element("summary", "button", "使用管理员令牌应急登录");
      details.append(summary); form.before(details); details.append(form);
      if (new URLSearchParams(location.search).has("emergency")) details.open = true;
    }
    if (expired) {
      oauth.textContent = "在新标签页重新登录";
      oauth.onclick = () => {
        const tab = window.open("/reader/login?return_to=/reader/settings", "_blank");
        if (!tab) { if (window.confirm("无法打开新标签页。同页登录后，未保存的设置需重新编辑。继续？")) openLogin({ admin: true, returnTo: "/reader/settings" }); }
      };
    }
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const password = form.querySelector("input"); const submit = form.querySelector("button");
      submit.disabled = true; error.hidden = true; submit.textContent = "正在解锁…";
      form.setAttribute("aria-busy", "true");
      try {
        const result = await request(`${AUTH}/login`, json("POST", { token: password.value }));
        password.value = ""; password.removeAttribute("aria-invalid");
        csrf = result.data.csrf_token || result.data.csrf || "";
        await identityChanged();
        state = settingsLocation(location.href, true); path = settingsPath(state);
        onNavigate(settingsURL(state), { replace: true });
        await unlock();
      } catch (failure) {
        password.value = ""; password.setAttribute("aria-invalid", "true");
        error.textContent = failure.status === 401 ? "令牌不正确，请重新输入。" : failure.status === 429 ? "尝试次数过多，请稍后重试。" : failure.message || "连接失败，请重试。"; error.hidden = false;
        if (failure.status === 429 && failure.retryAfter) {
          let remaining = failure.retryAfter;
          const tick = () => {
            if (!active || !wall.isConnected) return;
            error.textContent = `尝试次数过多，请 ${remaining} 秒后重试。`;
            if (remaining-- > 0) authTimer = setTimeout(tick, 1000);
            else { submit.disabled = false; submit.textContent = "解锁设置"; }
          }; tick();
        } else submit.disabled = false;
        password.focus();
      } finally { form.setAttribute("aria-busy", "false"); if (!submit.disabled) submit.textContent = "解锁设置"; }
    });
    stage.append(wall); oauth.focus();
  }

  async function unlock() {
    authenticated = true; expired = false; root.dataset.auth = "unlocked";
    root.querySelector(".settings-auth-wall")?.remove();
    if (!initialized) {
      initialized = true;
      try { await loadConfiguration(); await refreshSubscriptions(); }
      catch (failure) { if (!authenticated) return; showNotice(failure.message || "无法读取设置。", "error", failure.details); }
    }
    if (!path) path = "subscriptions";
    panel.hidden = false; renderRoute();
  }

  async function logout() {
    if ((dirty || yamlDirty) && !window.confirm("放弃未保存的更改并退出登录？")) return;
    try { await request(`${AUTH}/logout`, { method: "POST" }); }
    catch (failure) { if (failure.status !== 401) { showNotice(failure.message, "error"); return; } }
    await identityChanged(true);
    clearSecrets(); discardAccountDraft(); dirty = yamlDirty = false; initialized = false; etag = yamlETag = null; lastSaved = null;
    lock(false);
  }

  root.addEventListener("click", (event) => {
    const target = event.target.closest("[data-return],a[data-route],a[data-tab]");
    if (!target || !root.contains(target) || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (target.hasAttribute("data-return")) returnReading(target.dataset.readingView);
    else if (target.dataset.tab) route(settingsURL(tabStates.get(target.dataset.tab) || { tab: target.dataset.tab }));
    else route(target.dataset.route);
  });

  const outside = event => { if (navOpen && !root.querySelector(".settings-nav-shell")?.contains(event.target)) closeNav(); };
  const closeMenus = () => closeNav();
  document.addEventListener("pointerdown", outside, true);
  window.addEventListener("reader:closemenus", closeMenus);
  const unload = (event) => { if (active && (dirty || yamlDirty || accountHasChanges())) { event.preventDefault(); event.returnValue = ""; } };
  window.addEventListener("beforeunload", unload);

  buildShell();
  root.querySelector(".settings-editor-shell").hidden = true; savebar.hidden = true;
  void (async () => {
    if (path.startsWith("preferences")) renderPublic(); else renderWall();
    try { const result = await request(`${AUTH}/session`); csrf = result.data.csrf_token || result.data.csrf || ""; await refreshIdentity(); state = settingsLocation(entryURL, result.data.admin_authenticated); path = settingsPath(state); onNavigate(settingsURL(state), { replace: true }); if (result.data.admin_authenticated) await unlock(); else if (!new URLSearchParams(location.search).has("emergency")) renderPublic(); else lock(false); }
    catch (failure) { if (path.startsWith("preferences")) renderPublic(); else if (failure.status !== 401) renderWall(failure.message || "暂时无法连接认证服务，请重试。"); }
  })();

  return {
    navigate(nextPath) {
      const reopening = !active; active = true; root.hidden = false; document.body.classList.add("settings-active");
      configureAccountHooks();
      if (!reopening) { route(nextPath, { external: false }); return; }
      state = settingsLocation(nextPath, IdentityAdapter.current().session?.admin_authenticated); path = settingsPath(state);
      if (path.startsWith("preferences")) renderPublic(); else renderWall();
      void (async () => {
        try { const result = await request(`${AUTH}/session`); csrf = result.data.csrf_token || result.data.csrf || ""; await refreshIdentity(); if (result.data.admin_authenticated) await unlock(); else if (!new URLSearchParams(location.search).has("emergency")) renderPublic(); else lock(false); }
        catch (failure) { lock(failure.status === 401); if (failure.status !== 401 && !path.startsWith("preferences")) renderWall(failure.message); }
      })();
    },
    returnReading,
    hasChanges() { return dirty || yamlDirty || accountHasChanges(); },
    suspend() { active = false; configureSettingsAccount(null); clearTimeout(preparationTimer); clearTimeout(authTimer); clearSecrets(); root.hidden = true; document.body.classList.remove("settings-active"); },
    destroy() { active = false; clearTimeout(preparationTimer); clearTimeout(authTimer); clearSecrets(); window.removeEventListener("beforeunload", unload); document.removeEventListener("pointerdown", outside, true); window.removeEventListener("reader:closemenus", closeMenus); configureSettingsAccount(null); root.replaceChildren(); },
  };
}

const standalone = document.querySelector('#settings-root[data-standalone="true"]');
if (standalone) {
  const settings = mountSettings(standalone);
  window.addEventListener("popstate", () => settings.navigate(location.href));
}
