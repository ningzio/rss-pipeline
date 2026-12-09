import { accountAvatar, openLogin, openAccountMenu, renderSettingsAccount, configureSettingsAccount, accountHasChanges, discardAccountDraft, refreshAccessVersion } from "./account.js?v=20261209.197";
import { refreshIdentity, identityChanged, IdentityAdapter } from "./identity.js?v=20261209.197";
import { icon, element, button, input, field, modal } from "/admin/assets/visual.js?v=20261209.197";
import { settingsIcon } from "./settings-icons.js?v=20261209.197";
import { SettingsEditor, VIEWS } from "./settings-editor.js?v=20261209.197";
import { SETTINGS_TABS, settingsLocation, settingsURL, settingsPath } from "./settings-routing.js?v=20261209.197";
const BASE = "/reader/settings", SUBSCRIPTIONS = "/reader/api/settings/subscriptions", AUTH = "/reader/api/auth", CONFIG = "/admin/api/config";
const STATUS = { ready: "更新正常", preparing: "准备中", paused: "暂停中", invalid: "订阅失效" };
const clone = value => structuredClone(value);
const equal = (a, b) => JSON.stringify(a) === JSON.stringify(b);

export function mountSettings(root, { onReturn = () => { location.href = "/reader"; }, onNavigate = (url, { replace = false } = {}) => history[replace ? "replaceState" : "pushState"](history.state, "", url) } = {}) {
  try { localStorage.removeItem("rss-pipeline-admin-token"); } catch { /* Legacy token removal only. */ }
  root.classList.add("settings-root"); root.hidden = false; document.body.classList.add("settings-active");
  let active = true, authenticated = false, expired = false, initialized = false, busy = false, dirty = false, yamlDirty = false;
  let csrf = "", etag = null, subscriptionETag = null, yamlETag = null, savedYaml = "", yamlDraft = "", lastSaved = null;
  let subscriptions = [], secretState = { secrets: [], providers: [] }, editor, panel, content, notice, savebar, controls, preparationTimer, renderEpoch = 0;
  let state = settingsLocation(location.href), path = settingsPath(state), bootstrap = new URLSearchParams(location.search).get("bootstrap");
  const frames = new Map(), selections = new Map(), accountPanels = new Map();
  const requestedDefault = !location.search && !location.hash && location.pathname.replace(/\/$/, "") === BASE;
  let navOpen = false, navReturnScroll = null;
  const currentKey = () => settingsURL(state);
  const hasChanges = () => dirty || yamlDirty || accountHasChanges();
  const accountHooks = {
    navigate: url => { accountPanels.clear(); return route(url); },
    changed: () => updateControls(), beforeWrite: () => resolveSharedDraft(),
    afterWrite: async revision => { refreshAccessVersion(revision); await reloadAfterIndependentWrite(); },
    beforeExternal: async () => {
      if (!hasChanges()) return true;
      if (!window.confirm("此操作将离开当前身份或页面。放弃未保存的配置、白名单及输入后继续？")) return false;
      discardAll(); return true;
    },
  };
  configureSettingsAccount(accountHooks);
  function showNotice(message, kind = "info", details = []) {
    notice.replaceChildren(element("p", "", message));
    if (details.length) { const list = element("ul"); for (const item of details) list.append(element("li", "", typeof item === "string" ? item : item.msg || item.message || "配置无效")); notice.append(list); }
    notice.dataset.kind = kind; notice.hidden = false;
  }
  function clearSecrets() {
    editor?.pendingSecrets.clear();
    for (const node of document.querySelectorAll('#settings-root input[type="password"], dialog input[type="password"]')) node.value = "";
    for (const node of document.querySelectorAll("dialog.provider-dialog[open]")) node.close();
  }
  function changed() { dirty = true; notice.hidden = true; updateControls(); }
  function changedTabs() {
    const result = [];
    if (!editor || !lastSaved) return result;
    if (!equal(editor.draft.workflows, lastSaved.workflows)) result.push("workflows");
    if (!equal(editor.draft.ai, lastSaved.ai) || editor.pendingSecrets.size) result.push("ai");
    if (!equal(editor.draft.auth, lastSaved.auth)) result.push("access");
    if (yamlDirty) result.push(state.tab);
    if (accountHasChanges()) result.push("access");
    return [...new Set(result)];
  }
  function updateControls() {
    if (!controls) return;
    const changed = changedTabs();
    const labels = SETTINGS_TABS.filter(([id]) => changed.includes(id)).map(([, title]) => title);
    for (const link of root.querySelectorAll('[role="tab"]')) {
      const id = link.dataset.tab, selected = id === state.tab;
      link.setAttribute("aria-selected", String(selected)); link.tabIndex = selected ? 0 : -1;
      link.classList.toggle("has-draft", changed.includes(id));
      link.setAttribute("aria-label", `${SETTINGS_TABS.find(([key]) => key === id)[1]}${changed.includes(id) ? "，有未保存更改" : ""}`);
    }
    const picker = root.querySelector(".settings-section-picker");
    picker.querySelector("strong").textContent = SETTINGS_TABS.find(([id]) => id === state.tab)[1] + (changed.includes(state.tab) ? " · 未保存" : "");
    const isYaml = state.panel === "advanced";
    controls.save.disabled = busy || !(isYaml ? yamlDirty : dirty);
    controls.save.textContent = busy ? "正在保存…" : isYaml ? "保存高级配置" : state.tab === "workflows" ? "保存聚合" : state.tab === "ai" ? "保存密钥配置" : "保存配置";
    controls.validate.disabled = controls.reload.disabled = busy;
    controls.status.textContent = dirty || yamlDirty ? `有未保存更改 · ${labels.join("、")}（共享配置）` : "所有配置更改已保存";
    savebar.hidden = !authenticated || (!isYaml && !["workflows", "ai"].includes(state.tab) && !dirty);
    editor?.setBusy(busy || yamlDirty && !isYaml);
  }
  async function request(url, options = {}) {
    const response = await fetch(url, { ...options, credentials: "same-origin", cache: "no-store", headers: { ...(csrf && options.method && !["GET", "HEAD"].includes(options.method) ? { "X-CSRF-Token": csrf } : {}), ...options.headers } });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const failure = new Error(response.status === 401 ? "登录已到期，请重新登录。" : [409, 412].includes(response.status) ? "服务器配置已变化。草稿已保留，请核对最新配置。" : response.status === 429 ? `尝试次数过多，请 ${Number(response.headers.get("Retry-After")) || 60} 秒后重试。` : typeof data.detail === "string" ? data.detail : "操作失败，请检查输入后重试。");
      Object.assign(failure, { status: response.status, details: Array.isArray(data.detail) ? data.detail : data.issues || [], retryAfter: Number(response.headers.get("Retry-After")) || 0 });
      if ([401, 403].includes(response.status) && !url.startsWith(AUTH)) lock();
      throw failure;
    }
    return { data, etag: response.headers.get("ETag") };
  }
  const json = (method, data, headers = {}) => ({ method, headers: { "Content-Type": "application/json", ...headers }, body: JSON.stringify(data) });
  async function attempt(operation) {
    if (busy) return false; busy = true; notice.hidden = true; updateControls();
    try { await operation(); return true; }
    catch (failure) {
      showNotice(failure.message || "连接失败，请重试。", "error", failure.details);
      if ([409, 412].includes(failure.status)) notice.append(button("核对最新配置", () => void compareLatest()));
      root.querySelector('[aria-invalid="true"]')?.focus(); return false;
    } finally { busy = false; updateControls(); }
  }
  async function compareLatest() {
    await attempt(async () => {
      const result = await request(CONFIG);
      const dialog = modal("核对最新配置");
      dialog.append(element("p", "field-hint", "左侧是当前草稿，右侧是服务器最新配置。继续编辑保留草稿；采用最新会放弃共享配置草稿。"));
      const grid = element("div", "settings-conflict");
      for (const [title, value] of [["本地草稿", editor.draft], ["服务器最新", result.data]]) {
        const column = element("div"); column.append(element("h3", "", title), element("pre", "", JSON.stringify(value, null, 2))); grid.append(column);
      }
      const actions = element("div", "dialog-actions");
      actions.append(button("继续编辑", () => dialog.close()), button("采用服务器最新配置", () => { clearSecrets(); lastSaved = clone(configValue(result.data)); etag = result.etag; editor.load(clone(lastSaved)); dirty = yamlDirty = false; yamlETag = null; dialog.close(); renderRoute(); }));
      dialog.append(grid, actions); dialog.showModal();
    });
  }
  function configValue(data) { return { ...(data.auth ? { auth: data.auth } : {}), ai: data.ai || { providers: [] }, workflows: data.workflows || [], subscriptions: data.subscriptions || [] }; }
  async function loadConfiguration() {
    const [snapshot, schema, secrets] = await Promise.all([request(CONFIG), request("/admin/api/schema"), request("/admin/api/secrets")]);
    etag = snapshot.etag; lastSaved = clone(configValue(snapshot.data)); secretState = secrets.data;
    editor.setSchemas(schema.data); editor.load(clone(lastSaved)); editor.setSecrets(secretState.secrets || [], secretState.providers || []); dirty = false;
    if (snapshot.data.issues?.length) showNotice("当前配置需要修正，请打开高级配置。", "error", snapshot.data.issues);
  }
  async function refreshSubscriptions() {
    const snapshot = await request(SUBSCRIPTIONS); subscriptionETag = snapshot.etag; subscriptions = snapshot.data.subscriptions || [];
  }
  async function reloadAfterIndependentWrite() {
    await loadConfiguration(); await refreshSubscriptions(); refreshAccessVersion(etag);
  }
  async function loadYaml() { const snapshot = await request(`${CONFIG}/yaml`); yamlETag = snapshot.etag; savedYaml = snapshot.data.text || ""; yamlDraft = savedYaml; yamlDirty = false; }
  function discardShared() { clearSecrets(); dirty = yamlDirty = false; yamlETag = null; if (lastSaved) editor.load(clone(lastSaved)); }
  function discardAll() { discardShared(); discardAccountDraft(); accountPanels.clear(); }
  function resolveSharedDraft() {
    if (!dirty && !yamlDirty) return Promise.resolve(true);
    return new Promise(resolve => {
      const dialog = modal("先处理共享配置草稿，再保存此项");
      dialog.append(element("p", "", "聚合、AI 与站点登录配置使用同一版本。当前输入会保留；请选择先保存配置、放弃共享草稿，或继续编辑。"));
      const actions = element("div", "dialog-actions"); let accepted = false;
      actions.append(button("继续编辑", () => dialog.close()), button("放弃共享草稿", () => { discardShared(); accepted = true; dialog.close(); }), button("先保存配置", async () => { if (await attempt(saveConfiguration)) { accepted = true; dialog.close(); } }, { style: "primary" }));
      dialog.append(actions); dialog.addEventListener("close", () => resolve(accepted), { once: true }); dialog.showModal();
    });
  }
  async function saveConfiguration() {
    let snapshot, staged = false;
    try {
      if (yamlDirty) {
        snapshot = await request(`${CONFIG}/yaml`, { method: "PUT", headers: { "Content-Type": "application/yaml; charset=utf-8", "If-Match": yamlETag }, body: yamlDraft });
        savedYaml = snapshot.data.text || yamlDraft; yamlDraft = savedYaml; yamlETag = snapshot.etag; yamlDirty = false;
      } else {
        await request(`${CONFIG}/validate`, json("POST", editor.draft));
        for (const [providerID, value] of editor.pendingSecrets) {
          const provider = editor.draft.ai.providers.find(entry => entry.id === providerID);
          await request(`/admin/api/secrets/${encodeURIComponent(providerID.toUpperCase().replaceAll("-", "_") + "_API_KEY")}`, json("PUT", { value, provider, defer_apply: true }, { "If-Match": etag })); staged = true;
        }
        snapshot = await request(CONFIG, json("PUT", editor.draft, { "If-Match": etag, "X-Confirm-Subscriptions": [...editor.removedSubscriptions].join(","), ...(state.tab === "workflows" && editor.detailID ? { "X-Saved-Aggregation": editor.detailID } : {}) }));
      }
    } catch (failure) {
      if (staged) failure.message = `密钥可能已写入，配置未保存。${failure.message}`;
      clearSecrets(); throw failure;
    }
    clearSecrets(); editor.removedSubscriptions.clear(); await loadConfiguration(); await refreshSubscriptions(); refreshAccessVersion(etag); accountPanels.clear();
    renderRoute(); showNotice(snapshot.data.applied === false || snapshot.data.restart_required ? "配置已保存，尚未全部生效。请重新读取并核对。" : "配置已保存并生效。", snapshot.data.applied === false || snapshot.data.restart_required ? "error" : "info");
  }
  function close() {
    active = false; clearTimeout(preparationTimer); clearSecrets(); configureSettingsAccount(null); root.hidden = true; document.body.classList.remove("settings-active"); onReturn();
  }
  function returnReading() {
    if (!hasChanges()) { close(); return; }
    const dialog = modal("离开设置？"); dialog.append(element("p", "", `有未保存的${accountHasChanges() ? "白名单或输入、" : ""}配置草稿。`));
    const actions = element("div", "dialog-actions");
    actions.append(button("继续编辑", () => dialog.close()), button("放弃并返回", () => { discardAll(); dialog.close(); close(); }), button("保存后返回", async () => {
      if (dirty || yamlDirty) { if (!(await attempt(saveConfiguration))) return; }
      if (accountHasChanges()) { dialog.close(); route(settingsURL({ tab: "access" })); showNotice("白名单或输入仍未保存。请在用户与访问中确认保存。", "info"); return; }
      dialog.close(); close();
    }, { style: "primary" })); dialog.append(actions); dialog.showModal();
  }
  function navLink(id, label) {
    const link = element("a", "settings-nav-link", label); link.href = settingsURL({ tab: id }); link.dataset.route = link.href; link.dataset.tab = id; link.id = `settings-tab-${id}`;
    link.setAttribute("role", "tab"); link.setAttribute("aria-controls", "settings-stage"); return link;
  }
  function closeNav(restore = false) {
    navOpen = false; root.querySelector(".settings-nav-shell").classList.remove("nav-open"); root.querySelector(".settings-section-picker").setAttribute("aria-expanded", "false");
    if (navReturnScroll !== null) { root.scrollTop = navReturnScroll; navReturnScroll = null; }
    if (restore) root.querySelector(".settings-section-picker").focus({ preventScroll: true });
  }
  function buildShell() {
    root.replaceChildren();
    const top = element("header", "settings-topbar");
    const brand = element("a", "settings-brand"); brand.href = "/reader"; brand.dataset.return = ""; brand.innerHTML = '<img src="/reader/assets/icon.svg?v=20261209.197" width="28" height="28" alt=""><span>漫读</span>';
    const tools = element("div", "settings-top-tools");
    const refresh = button("", () => void refreshWorkspace(), { style: "quiet", glyph: "refresh" }); refresh.setAttribute("aria-label", "刷新设置"); refresh.title = "刷新设置";
    const avatar = button("", openAccountMenu, { style: "quiet" }); avatar.id = "settings-account"; avatar.setAttribute("aria-label", "账户菜单"); avatar.setAttribute("aria-haspopup", "dialog"); avatar.setAttribute("aria-expanded", "false");
    tools.append(refresh, avatar); top.append(brand, tools);
    const workspace = element("div", "settings-workspace"); const title = element("header", "settings-page-heading"); title.append(element("h1", "", "设置"));
    panel = element("div", "settings-frame");
    const navShell = element("div", "settings-nav-shell");
    const picker = button("", () => {
      if (navOpen) { closeNav(true); return; }
      window.dispatchEvent(new Event("reader:closemenus"));
      const rect = picker.getBoundingClientRect();
      if (innerHeight - rect.bottom < 285) { navReturnScroll = root.scrollTop; picker.scrollIntoView({ block: "start" }); }
      navOpen = true; navShell.classList.add("nav-open"); picker.setAttribute("aria-expanded", "true");
      nav.style.maxHeight = `${Math.max(48, innerHeight - picker.getBoundingClientRect().bottom - 12)}px`;
      nav.querySelector('[aria-selected="true"]')?.focus({ preventScroll: true });
    }); picker.classList.add("settings-section-picker"); picker.setAttribute("aria-expanded", "false"); picker.setAttribute("aria-controls", "settings-tabs"); picker.append(element("span", "", "设置分区"), element("strong"), icon("down"));
    const nav = element("nav", "settings-nav"); nav.id = "settings-tabs"; nav.setAttribute("role", "tablist"); nav.setAttribute("aria-label", "设置分区"); nav.setAttribute("aria-orientation", "vertical");
    for (const [id, label] of SETTINGS_TABS) nav.append(navLink(id, label));
    nav.addEventListener("keydown", event => {
      if (!["ArrowUp", "ArrowDown", "Home", "End", "Enter", " ", "Escape"].includes(event.key)) return;
      if (event.key === "Escape") { event.preventDefault(); closeNav(true); return; }
      const links = [...nav.querySelectorAll('[role="tab"]')]; const at = links.indexOf(event.target); if (at < 0) return;
      event.preventDefault(); const index = event.key === "Home" ? 0 : event.key === "End" ? links.length - 1 : event.key === "ArrowUp" ? (at + links.length - 1) % links.length : event.key === "ArrowDown" ? (at + 1) % links.length : at;
      links[index].focus(); if (innerWidth >= 960 || ["Enter", " "].includes(event.key)) links[index].click();
    }); navShell.append(picker, nav);
    content = element("div", "settings-content"); notice = element("div", "settings-notice"); notice.hidden = true; notice.setAttribute("role", "status");
    const stage = element("div", "settings-stage"); stage.id = "settings-stage"; stage.setAttribute("role", "tabpanel"); stage.tabIndex = 0;
    const editorShell = element("div", "settings-editor-shell"); editorShell.innerHTML = '<aside id="settings-entity-panel" class="settings-entity-panel"><div class="settings-list-heading"><h2 id="list-heading">聚合</h2><button id="add-entity" class="button button-icon" type="button" aria-label="新建聚合"></button></div><ul id="entity-list" class="entity-list"></ul></aside><fieldset id="detail" class="settings-detail"></fieldset>';
    editorShell.querySelector("#add-entity").append(icon("plus")); stage.append(editorShell);
    savebar = element("div", "settings-savebar"); const status = element("span", "field-hint"); status.setAttribute("role", "status");
    const save = button("保存配置", () => void attempt(saveConfiguration), { style: "primary" });
    const validate = button("校验", () => void attempt(async () => { await request(`${CONFIG}${state.panel === "advanced" ? "/yaml" : ""}/validate`, state.panel === "advanced" ? { method: "POST", headers: { "Content-Type": "application/yaml" }, body: yamlDraft } : json("POST", editor.draft)); showNotice("配置校验通过。"); }));
    const reload = button("重新读取", () => void refreshWorkspace(), { style: "quiet" }); controls = { save, validate, reload, status };
    const saveTools = element("div", "settings-save-tools"); saveTools.append(reload, validate, save); savebar.append(status, saveTools);
    content.append(notice, stage, savebar); panel.append(navShell, content); workspace.append(title, panel); root.append(top, workspace);
    editor = new SettingsEditor({ onChange: changed, onRoute: route, onNavigate: () => {}, onRuns: async url => (await request(url)).data,
      onModels: async (provider, apiKey) => (await request("/admin/api/ai/models", json("POST", { provider, ...(apiKey ? { api_key: apiKey } : {}) }))).data,
      onOptimize: async (payload, signal) => (await request("/admin/api/ai/optimize-prompt", { ...json("POST", payload), signal })).data,
      inspect: async (url, fullText) => (await request("/reader/api/settings/inspect", json("POST", { url, sample_full_text: fullText }))).data,
      validate: async draft => request(`${CONFIG}/validate`, json("POST", draft)),
      feedURL: async id => (await request(`/admin/api/workflows/${encodeURIComponent(id)}/feed-url`)).data.url,
    });
    updateAvatar();
  }
  function updateAvatar() { const control = root.querySelector("#settings-account"); control.replaceChildren(accountAvatar(IdentityAdapter.current().session?.user)); }
  function intro(title, copy, action) { const heading = element("div", "settings-page-intro"); const text = element("div"); text.append(element("h2", "", title)); if (copy) text.append(element("p", "field-hint", copy)); heading.append(text); if (action) heading.append(action); return heading; }
  async function route(target, { replace = false, external = true } = {}) {
    const url = target.startsWith("/reader/") || target.startsWith("http") ? target : `${BASE}/${target}`;
    let next = settingsLocation(url, authenticated);
    const plainTab = !next.workflow && !next.provider && !next.panel && !next.section;
    if (plainTab && selections.has(next.tab)) next = { ...selections.get(next.tab), ...next };
    if (next.panel === "advanced" && state.panel !== "advanced" && (dirty || yamlDirty) && !(await resolveSharedDraft())) return;
    frames.set(currentKey(), root.scrollTop); selections.set(state.tab, { ...state });
    state = next; path = settingsPath(state); closeNav();
    if (external) onNavigate(settingsURL(state), { replace });
    renderRoute();
  }
  function renderRoute() {
    if (!active) return; const epoch = ++renderEpoch; clearTimeout(preparationTimer); path = settingsPath(state); root.dataset.section = state.tab;
    const stage = root.querySelector("#settings-stage"), editorShell = stage.querySelector(".settings-editor-shell");
    stage.replaceChildren(editorShell); editorShell.hidden = true; notice.hidden = true;
    stage.setAttribute("aria-labelledby", `settings-tab-${state.tab}`); updateControls();
    if (state.panel === "advanced" && authenticated) {
      stage.append(intro("高级配置", "全局 YAML 保留未知字段与服务端敏感占位符；保存后热应用。", button("返回表单", () => route(settingsURL({ tab: state.tab })))));
      const yaml = input(yamlDraft, value => { yamlDraft = value; yamlDirty = yamlDraft !== savedYaml; updateControls(); }, { multiline: true, rows: 28, name: "YAML 配置" }); yaml.id = "settings-yaml"; yaml.spellcheck = false; stage.append(yaml);
      if (!yamlETag) void attempt(async () => { await loadYaml(); if (epoch === renderEpoch) yaml.value = yamlDraft; });
    } else if (["account", "access"].includes(state.tab)) {
      const accountPath = state.tab === "access" ? "/reader/settings/access" : state.section === "sessions" ? "/reader/account/sessions" : "/reader/account";
      let main = accountPanels.get(accountPath);
      if (!main) { main = element("div"); accountPanels.set(accountPath, main); stage.append(main); void renderSettingsAccount(main, accountPath, { bootstrap }).then(() => {
        if (state.tab === "access" && authenticated) appendAccessSettings(main);
        if (state.tab === "account" && state.emergency === "1" && !authenticated) renderEmergency(main);
        if (state.section === "reading-info") main.querySelector("#reading-info")?.scrollIntoView({ block: "start" });
      }); } else stage.append(main);
    } else if (!authenticated) {
      stage.append(intro(expired ? "登录已到期" : "需要管理员权限", "公开阅读和你的账户不受影响。管理配置需要管理员权限。", button("管理员登录", () => openLogin({ admin: true, returnTo: "/reader/settings" }))));
      renderTokenLogin(stage);
    } else if (!initialized) {
      stage.append(intro("正在读取配置…", "请稍候。"));
    } else if (state.tab === "subscriptions") {
      stage.append(intro("订阅与视图", "安排来源与阅读视图。", button("添加订阅", () => subscriptionDialog(), { style: "primary", glyph: "plus" })));
      const list = element("div", "settings-subscriptions"), columns = element("div", "settings-sub-head"); for (const label of ["订阅 / 来源", "视图", "状态", ""]) columns.append(element("span", "", label)); list.append(columns);
      if (!subscriptions.length) list.append(element("p", "settings-empty", "还没有订阅。添加 RSS 地址，开始阅读。"));
      for (const entry of subscriptions) list.append(subscriptionRow(entry)); stage.append(list); schedulePreparationRefresh();
    } else {
      const isAI = state.tab === "ai"; editor.tab = isAI ? "ai" : "workflows";
      const choices = isAI ? editor.draft.ai.providers : editor.draft.workflows.filter(entry => entry.kind !== "direct");
      let id = isAI ? state.provider : state.workflow;
      if (!id && choices.length) { id = choices[0].id; state[isAI ? "provider" : "workflow"] = id; path = settingsPath(state); onNavigate(settingsURL(state), { replace: true }); }
      editor.detailID = id || null; editorShell.hidden = false; editorShell.classList.add("is-detail"); editor.render();
      const picker = element("div", "settings-object-picker"); const label = element("label", "", isAI ? "当前提供商" : "当前聚合"); label.htmlFor = "settings-object";
      const choice = element("select", "form-input"); choice.id = "settings-object"; choice.setAttribute("aria-label", label.textContent);
      for (const entry of choices) { const option = element("option", "", entry.name || entry.title || entry.id); option.value = entry.id; option.selected = entry.id === id; choice.append(option); }
      choice.addEventListener("change", () => route(`${isAI ? "keys" : "aggregations"}/${encodeURIComponent(choice.value)}`));
      picker.append(label, choice, button(isAI ? "添加提供商" : "新建聚合", () => isAI ? editor.addProvider() : editor.addWorkflow(), { style: "quiet", glyph: "plus" })); stage.prepend(picker);
      if (id && !choices.some(entry => entry.id === id)) editor.form.append(intro("对象不存在", "此对象已删除或地址无效。请从列表选择，当前草稿仍然保留。"));
      else if (!choices.length) editor.form.append(intro(isAI ? "暂无提供商" : "暂无聚合", isAI ? "添加提供商，配置可用模型与密钥。" : "新建聚合，组合来源与处理动作。"));
      if (state.panel === "runs" && id) { editor.form.replaceChildren(); editor.renderRuns(id, editor.form); }
      if (isAI) appendOtherSecrets(stage);
      stage.append(button("高级配置", () => openAdvanced(state.tab), { style: "quiet", glyph: "code" }));
    }
    updateControls();
    requestAnimationFrame(() => { if (epoch === renderEpoch) root.scrollTop = frames.get(currentKey()) || 0; });
  }
  async function openAdvanced(tab) { if (!(await resolveSharedDraft())) return; await loadYaml(); await route(settingsURL({ tab, panel: "advanced" })); }
  function appendAccessSettings(main) {
    const section = element("section", "ac-section"); section.append(element("h2", "", "站点登录方式"));
    for (const [id, provider] of Object.entries(editor.draft.auth?.providers || {})) {
      const row = element("div", "ac-row"); const text = element("div"); text.append(element("strong", "", id), element("small", "", `${provider.enabled ? "启用" : "停用"} · Client ID：${provider.client_id_env} · Client Secret：${provider.client_secret_env}`)); row.append(text); section.append(row);
    }
    section.append(element("p", "ac-muted", `应急令牌网页登录：${editor.draft.auth?.admin_token_web_login === false ? "关闭" : "允许"}。仅控制网页登录，不修改部署令牌。`), button("编辑站点登录高级配置", () => openAdvanced("access")), button("管理已引用密钥", () => route(settingsURL({ tab: "ai" })), { style: "quiet" }));
    main.append(section);
  }
  function appendOtherSecrets(stage) {
    const section = element("section", "section"); section.append(intro("其他已引用密钥", "OAuth 凭据和 RSS 令牌只接受新值，不显示旧值。引用名在原配置中管理。"));
    const aiNames = new Set(editor.draft.ai.providers.flatMap(p => [p.id.toUpperCase().replaceAll("-", "_") + "_API_KEY", p.legacy_api_key_env, editor.catalog(p)?.key_env]));
    for (const secret of secretState.secrets || []) {
      if (aiNames.has(secret.name)) continue;
      const row = element("div", "settings-secret-row"); row.append(element("code", "", secret.name), element("span", "field-hint", secret.set ? "已配置" : "未配置"), button("更新密钥", () => {
        const dialog = modal("更新已引用密钥"); const value = input("", null, { type: "password", name: "新密钥值", autocomplete: "new-password" });
        const actions = element("div", "dialog-actions"); actions.append(button("取消", () => dialog.close()), button("更新密钥", async () => {
          if (!value.value.trim()) { dialog.close(); return; }
          if (!(await resolveSharedDraft())) return;
          const newValue = value.value; value.value = "";
          if (await attempt(async () => { const result = await request(`/admin/api/secrets/${encodeURIComponent(secret.name)}`, json("PUT", { value: newValue })); secretState = (await request("/admin/api/secrets")).data; renderRoute(); showNotice(result.data.applied === false || result.data.restart_required ? "密钥已保存，尚未全部生效。请重新读取并核对。" : "密钥已更新并生效。"); })) dialog.close();
        }, { style: "primary" })); dialog.append(field(secret.name, value, { hint: "留空不修改，确认后立即写入。" }), actions); dialog.addEventListener("close", () => { value.value = ""; }); dialog.showModal();
      })); section.append(row);
    }
    if (!section.querySelector(".settings-secret-row")) section.append(element("p", "field-hint", "没有其他已引用密钥。先在站点登录或 RSS 输出配置中保存引用名。")); stage.append(section);
  }
  function renderTokenLogin(parent) {
    const details = element("details", "settings-emergency");
    details.append(element("summary", "", "使用管理员令牌应急登录"));
    const form = element("form"); form.id = "settings-login";
    const password = input("", null, { type: "password", name: "管理令牌", autocomplete: "current-password" }); password.id = "settings-token"; password.required = true;
    const error = element("p", "field-error"); error.id = "settings-login-error"; error.setAttribute("role", "alert"); error.hidden = true;
    const submit = button("解锁设置", () => {}, { style: "primary" }); submit.type = "submit";
    form.append(field("管理令牌", password), error, submit); details.append(form); parent.append(details);
    details.open = expired || new URLSearchParams(location.search).has("emergency");
    form.addEventListener("submit", async event => {
      event.preventDefault(); submit.disabled = true; error.hidden = true;
      try {
        const result = await request(`${AUTH}/login`, json("POST", { token: password.value }));
        password.value = ""; csrf = result.data.csrf_token || result.data.csrf || ""; await identityChanged(); await unlock();
      } catch (failure) { password.value = ""; error.textContent = failure.status === 401 ? "令牌不正确，请重新输入。" : failure.message; error.hidden = false; }
      finally { submit.disabled = false; }
    });
  }
  function renderEmergency(main) {
    if (IdentityAdapter.current().session?.admin_token_web_login === false) return;
    const details = element("details", "settings-emergency"); details.open = true; details.append(element("summary", "", "管理员令牌应急登录"));
    const form = element("form"); form.id = "settings-login"; const password = input("", null, { type: "password", name: "管理令牌", autocomplete: "current-password" }); password.id = "settings-token"; password.required = true;
    const error = element("p", "field-error"); error.id = "settings-login-error"; error.setAttribute("role", "alert"); const submit = button("解锁设置", () => {}, { style: "primary" }); submit.type = "submit";
    form.append(field("管理令牌", password), error, submit); details.append(form); main.append(details);
    form.addEventListener("submit", async event => {
      event.preventDefault(); submit.disabled = true; error.textContent = "";
      try { const result = await request(`${AUTH}/login`, json("POST", { token: password.value })); password.value = ""; csrf = result.data.csrf_token || result.data.csrf || ""; await identityChanged(); await unlock(); }
      catch (failure) { error.textContent = failure.status === 401 ? "令牌不正确，请重新输入。" : failure.message; }
      finally { password.value = ""; submit.disabled = false; }
    });
  }
  async function refreshWorkspace() {
    if (hasChanges() && !window.confirm("重新读取会放弃配置、白名单和当前输入草稿。继续？")) return;
    discardAll(); accountPanels.clear();
    if (authenticated) await attempt(async () => { await loadConfiguration(); await refreshSubscriptions(); if (state.panel === "advanced") await loadYaml(); renderRoute(); showNotice("已重新读取。"); }); else { await refreshIdentity().catch(() => {}); renderRoute(); }
  }
  function lock() { if (!active) return; authenticated = false; expired = true; csrf = ""; clearSecrets(); accountPanels.clear(); renderRoute(); }
  async function unlock() {
    authenticated = true; expired = false; csrf = IdentityAdapter.current().session?.csrf_token || csrf; accountPanels.clear(); updateAvatar();
    if (!initialized) { await loadConfiguration(); await refreshSubscriptions(); initialized = true; }
    renderRoute();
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
        if (previous !== JSON.stringify(subscriptions)) { frames.set(path, root.scrollTop); renderRoute(); }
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
    }, { style: "quiet" }), button(entry.enabled === false ? "恢复订阅" : "暂停订阅", async () => {
      more.open = false;
      if (!(await subscriptionGuard())) return;
      if (!window.confirm(`确认${entry.enabled === false ? "恢复" : "暂停"}订阅「${entry.title}」？确认后立即生效，聚合生产不受影响。`)) return;
      void attempt(async () => { const snapshot = await request(`${SUBSCRIPTIONS}/${encodeURIComponent(entry.id)}`, json("PATCH", { enabled: entry.enabled === false }, { "If-Match": subscriptionETag })); subscriptionETag = snapshot.etag; subscriptions = snapshot.data.subscriptions || []; await reloadAfterIndependentWrite(); renderRoute(); });
    }, { style: "quiet" }), button("删除订阅", () => { more.open = false; deleteSubscription(entry); }, { style: "danger" }));
    more.append(summary, menu); tools.append(more); row.append(name, view, status, tools); return row;
  }

  async function subscriptionGuard() { return resolveSharedDraft(); }

  async function subscriptionDialog(entry = null) {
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
      event.preventDefault();
      if (!(await subscriptionGuard())) return;
      save.disabled = true;
      const view = form.querySelector('[name="subscription-view"]:checked').value;
      try {
        const snapshot = await request(entry ? `${SUBSCRIPTIONS}/${encodeURIComponent(entry.id)}` : SUBSCRIPTIONS, json(entry ? "PATCH" : "POST", { title: title.value.trim(), view, ...(!entry ? { url: url.value.trim() } : {}) }, { "If-Match": subscriptionETag }));
        subscriptionETag = snapshot.etag; subscriptions = snapshot.data.subscriptions || [];
        dialog.close(); await reloadAfterIndependentWrite(); renderRoute(); showNotice(entry ? "订阅已更新。" : "订阅已添加，第一次抓取正在进行。", "info");
      } catch (failure) { error.textContent = failure.message; }
      finally { save.disabled = false; }
    });
    dialog.showModal(); (entry ? title : url).focus();
  }

  async function deleteSubscription(entry) {
    if (!(await subscriptionGuard())) return;
    const dialog = modal("删除订阅");
    dialog.append(element("p", "", `从阅读列表移除「${entry.title}」？${entry.kind === "direct" ? "此直订将停止抓取。" : "聚合和公开 RSS 输出会保留。"}`));
    const actions = element("div", "dialog-actions");
    actions.append(button("取消", () => dialog.close()), button("删除订阅", () => void attempt(async () => {
      const snapshot = await request(`${SUBSCRIPTIONS}/${encodeURIComponent(entry.id)}`, { method: "DELETE", headers: { "If-Match": subscriptionETag } });
      subscriptionETag = snapshot.etag; subscriptions = snapshot.data.subscriptions || []; dialog.close(); await reloadAfterIndependentWrite(); renderRoute(); showNotice("订阅已移除。");
    }), { style: "danger" }));
    dialog.append(actions); dialog.showModal();
  }

  root.addEventListener("click", event => {
    const target = event.target.closest("[data-return],a[data-route]"); if (!target || !root.contains(target)) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault(); if (target.hasAttribute("data-return")) returnReading(); else void route(target.dataset.route);
  });
  const pointer = event => { if (navOpen && !root.querySelector(".settings-nav-shell").contains(event.target)) closeNav(); };
  const closeMenus = () => { if (navOpen) closeNav(); };
  const unload = event => { if (active && hasChanges()) { event.preventDefault(); event.returnValue = ""; } };
  const identityChange = () => {
    if (!active) return; accountPanels.clear(); updateAvatar();
    if (!IdentityAdapter.current().session?.admin_authenticated) lock();
    else if (!authenticated) void unlock();
  };
  const logout = () => { discardAll(); initialized = false; authenticated = false; state = { tab: "account" }; onNavigate(settingsURL(state), { replace: true }); renderRoute(); };
  window.addEventListener("reader:identitychange", identityChange); window.addEventListener("reader:explicitlogout", logout);
  document.addEventListener("pointerdown", pointer, true); window.addEventListener("reader:closemenus", closeMenus); window.addEventListener("beforeunload", unload);
  buildShell(); renderRoute();
  void (async () => {
    try {
      await refreshIdentity(); authenticated = Boolean(IdentityAdapter.current().session?.admin_authenticated); csrf = IdentityAdapter.current().session?.csrf_token || "";
      if (requestedDefault) state = { tab: authenticated ? "subscriptions" : "account" };
      path = settingsPath(state); onNavigate(settingsURL(state), { replace: true });
      if (authenticated) await unlock(); else { accountPanels.clear(); renderRoute(); }
    } catch (failure) { showNotice(failure.message || "暂时无法连接设置服务。请刷新重试。", "error"); }
  })();
  return {
    navigate(url) {
      const reopening = !active; active = true; root.hidden = false; document.body.classList.add("settings-active"); configureSettingsAccount(accountHooks);
      if (reopening) { accountPanels.clear(); void refreshIdentity().then(async identity => { if (identity.session?.admin_authenticated) await unlock(); else { authenticated = false; renderRoute(); } }); }
      return route(url, { external: false });
    }, returnReading, hasChanges,
    suspend() { active = false; clearTimeout(preparationTimer); clearSecrets(); configureSettingsAccount(null); root.hidden = true; document.body.classList.remove("settings-active"); },
    destroy() { active = false; clearTimeout(preparationTimer); clearSecrets(); configureSettingsAccount(null); document.removeEventListener("pointerdown", pointer, true); window.removeEventListener("reader:closemenus", closeMenus); window.removeEventListener("beforeunload", unload); window.removeEventListener("reader:identitychange", identityChange); window.removeEventListener("reader:explicitlogout", logout); root.replaceChildren(); },
  };
}
const standalone = document.querySelector('#settings-root[data-standalone="true"]');
if (standalone) {
  const settings = mountSettings(standalone);
  window.addEventListener("popstate", () => settings.navigate(location.href));
  window.addEventListener("hashchange", () => settings.navigate(location.href));
}
