<<<<<<< Updated upstream
import { icon, VisualEditor } from "./visual.js?v=20261207.13";

const configURL = "/admin/api/config";
const schemaURL = "/admin/api/schema";
const yamlURL = `${configURL}/yaml`;
const secretsURL = "/admin/api/secrets";
const tokenStorageKey = "rss-pipeline-admin-token";
const byId = (id) => document.getElementById(id);

const signIn = byId("sign-in");
const loginForm = byId("login-form");
const loginError = byId("login-error");
const login = byId("login");
const tokenField = byId("admin-token");
const rememberToken = byId("remember-token");
const workspace = byId("workspace");
const lock = byId("lock");
const editor = byId("config-editor");
const lineNumbers = byId("line-numbers");
const lineCount = byId("line-count");
const structuredPanel = byId("structured-panel");
const yamlPanel = byId("yaml-panel");
const tabs = [...workspace.querySelectorAll("[role=tab]")];
const configStatus = byId("config-status");
const unsavedBanner = byId("unsaved-banner");
const restartBanner = byId("restart-banner");
const reload = byId("reload");
const validate = byId("validate");
const save = byId("save");
const notice = byId("notice");
const noticeSummary = byId("notice-summary");
const noticeDetails = byId("notice-details");

for (const placeholder of document.querySelectorAll("[data-icon]")) {
  placeholder.append(icon(placeholder.dataset.icon));
}

let token = "";
let activeTab = "workflows";
let structuredRevision = null;
let structuredDirty = false;
let yamlRevision = null;
let savedText = "";
let lineEnding = "\n";
let configRestart = false;
let secretsRestart = false;
let busy = false;
let numberedLines = 0;

const visual = new VisualEditor({
  onChange: () => {
    structuredDirty = true;
    visual.showIssues([]);
    notice.hidden = true;
    updateControls();
  },
  onNavigate: (workflowId, persisted = true) => {
    if (structuredDirty || yamlDirty()) showNotice("有未保存的更改，草稿已保留。");
    if (!workflowId) return;
    const address = structuredPanel.querySelector('[aria-label="完整订阅地址"]');
    const status = structuredPanel.querySelector("[data-feed-url-status]");
    if (!address || !status) return;
    address.dataset.workflowId = workflowId;
    address.value = "";
    if (!persisted) {
      address.placeholder = "保存并重启后可获取订阅地址";
      status.textContent = "";
      return;
    }
    address.placeholder = "正在获取订阅地址…";
    status.textContent = "";
    request(`/admin/api/workflows/${encodeURIComponent(workflowId)}/feed-url`)
      .then(({ data }) => {
        if (!address.isConnected || address.dataset.workflowId !== workflowId) return;
        address.value = data.url;
      })
      .catch((error) => {
        if (!address.isConnected || address.dataset.workflowId !== workflowId) return;
        if (error.status === 404) {
          address.placeholder = "保存并重启后可获取订阅地址";
          return;
        }
        showNotice(error.message || "无法获取订阅地址", error.details, "error");
      });
  },
  onRuns: async (path) => (await request(path)).data,
  onModels: async (provider, apiKey) => {
    const { data } = await request("/admin/api/ai/models", jsonOptions("POST", {
      provider, ...(apiKey ? { api_key: apiKey } : {}),
    }));
    return data;
  },
  onOptimize: async (payload, signal) => (
    await request("/admin/api/ai/optimize-prompt", {
      ...jsonOptions("POST", payload), signal,
    })
  ).data,
});

function yamlDirty() {
  return yamlRevision !== null && editor.value !== savedText;
}

function hasChanges() {
  return structuredDirty || yamlDirty();
}

function updateControls() {
  const restartRequired = configRestart || secretsRestart;
  configStatus.textContent = hasChanges() ? "有未保存更改" : restartRequired ? "待重启生效" : "当前配置";
  configStatus.dataset.state = hasChanges() ? "dirty" : restartRequired ? "restart" : "active";
  unsavedBanner.hidden = !hasChanges();
  restartBanner.hidden = !restartRequired;
  const isYaml = activeTab === "yaml";
  save.disabled = busy || !(isYaml ? yamlDirty() : structuredDirty && structuredRevision !== null);
  validate.disabled = busy || (isYaml ? yamlRevision === null : structuredRevision === null);
  reload.disabled = busy;
  lock.disabled = busy;
  editor.readOnly = busy;
  visual.setBusy(busy || structuredRevision === null);
  for (const tab of tabs) tab.disabled = busy;
  workspace.setAttribute("aria-busy", String(busy));
}

function updateLines() {
  const text = editor.value;
  let total = 1;
  for (let i = 0; i < text.length; i++) {
    if (text.charCodeAt(i) === 10) total++;
  }
  if (total !== numberedLines) {
    numberedLines = total;
    lineNumbers.textContent = Array.from({ length: total }, (_, index) => index + 1).join("\n");
    lineCount.textContent = `${total} 行`;
  }
  lineNumbers.scrollTop = editor.scrollTop;
}

function displayIssue(issue) {
  if (typeof issue === "string") return issue;
  const location = issue.path || issue.loc;
  const label = Array.isArray(location) ? location.join(".") : (location || "");
  return [label, issue.message || issue.msg || "配置无效"].filter(Boolean).join(" · ");
}

function showNotice(summary, details = [], kind = "info") {
  noticeSummary.textContent = summary;
  noticeDetails.replaceChildren();
  for (const message of details) {
    const item = document.createElement("li");
    item.textContent = displayIssue(message);
    noticeDetails.append(item);
  }
  noticeDetails.hidden = details.length === 0;
  notice.dataset.kind = kind;
  notice.hidden = false;
  visual.showIssues(kind === "error" ? details : []);
}

function showSnapshotIssues(data) {
  if (data.issues?.length) {
    showNotice("当前配置需要修正", data.issues, "error");
    return true;
  }
  return false;
}

async function request(url, options = {}) {
  const response = await fetch(url, {
    ...options,
    cache: "no-store",
    headers: { Authorization: `Bearer ${token}`, ...options.headers },
  });
  let data;
  try { data = await response.json(); } catch { data = {}; }
  if (!response.ok) {
    const details = Array.isArray(data.detail) ? data.detail : data.issues || [];
    let message = details.length ? "配置校验失败" : data.detail || "配置操作失败";
    if (response.status === 409 || response.status === 412) {
      message = "已保存的配置发生变化。请重新读取，再应用当前编辑。";
    }
    const error = new Error(message);
    error.details = details;
    error.status = response.status;
    throw error;
  }
  return { data, etag: response.headers.get("ETag") };
}

function jsonOptions(method, data, headers = {}) {
  return {
    method,
    headers: { "Content-Type": "application/json", ...headers },
    body: JSON.stringify(data),
  };
}

function yamlOptions(method, headers = {}) {
  return {
    method,
    headers: { "Content-Type": "application/yaml; charset=utf-8", ...headers },
    body: editor.value.replaceAll("\n", lineEnding),
  };
}

function acceptStructured({ data, etag }) {
  const invalid = Boolean(data.issues?.length);
  const draft = invalid
    ? { ai: { providers: [] }, workflows: [] }
    : { ai: data.ai || { providers: [] }, workflows: data.workflows || [] };
  structuredRevision = invalid ? null : etag;
  structuredDirty = false;
  configRestart = Boolean(data.restart_required);
  visual.load(draft);
  return showSnapshotIssues(data);
}

function acceptYaml({ data, etag }) {
  if (typeof data.text !== "string") throw new Error("YAML 配置不可用");
  const { selectionStart, selectionEnd, scrollTop, scrollLeft } = editor;
  editor.value = data.text;
  editor.setSelectionRange(selectionStart, selectionEnd);
  editor.scrollTop = scrollTop;
  editor.scrollLeft = scrollLeft;
  lineEnding = data.text.includes("\r\n") ? "\r\n" : "\n";
  savedText = editor.value;
  yamlRevision = etag;
  configRestart = Boolean(data.restart_required);
  updateLines();
  return showSnapshotIssues(data);
}

async function refreshSecrets() {
  const { data } = await request(secretsURL);
  secretsRestart = Boolean(data.restart_required);
  visual.setSecrets(data.secrets || [], data.providers || []);
}

function setTab(tab) {
  activeTab = tab;
  byId("workspace-title").textContent = { workflows: "工作流", ai: "AI 配置", yaml: "高级" }[tab];
  for (const control of tabs) {
    const selected = control.dataset.tab === tab;
    control.setAttribute("aria-selected", String(selected));
    control.tabIndex = selected ? 0 : -1;
  }
  structuredPanel.hidden = tab === "yaml";
  yamlPanel.hidden = tab !== "yaml";
  if (tab === "yaml") updateLines();
  else {
    structuredPanel.setAttribute("aria-labelledby", `tab-${tab}`);
    visual.show(tab);
  }
}

async function editOperation(operation) {
  if (busy) return false;
  busy = true;
  updateControls();
  try {
    await operation();
    return true;
  } catch (error) {
    showNotice(error.message || "无法连接配置服务", error.details, "error");
    notice.scrollIntoView({ block: "nearest" });
    return false;
  } finally {
    busy = false;
    updateControls();
  }
}

function navigate(tab) {
  if (activeTab === tab) return;
  void editOperation(async () => {
    notice.hidden = true;
    let issues = false;
    if (tab === "yaml" && yamlRevision === null) issues = acceptYaml(await request(yamlURL));
    if (tab !== "yaml" && structuredRevision === null) issues = acceptStructured(await request(configURL));
    if (tab === "ai") {
      try { await refreshSecrets(); } catch (error) {
        issues = true;
        showNotice(error.message || "无法读取密钥状态", error.details, "error");
      }
    }
    setTab(tab);
    if (!issues && hasChanges()) {
      const message = tab === "yaml" && structuredDirty
        ? "表单草稿仍然保留。高级页签显示已保存的 YAML 和此页签的草稿。"
        : tab !== "yaml" && yamlDirty()
          ? "高级页签仍有未保存的 YAML 草稿。"
          : "有未保存的更改，草稿已保留。";
      showNotice(message);
    }
  }).then((switched) => {
    if (switched) tabs.find((item) => item.dataset.tab === tab)?.focus();
  });
}

for (const [index, tab] of tabs.entries()) {
  tab.addEventListener("click", () => navigate(tab.dataset.tab));
  tab.addEventListener("keydown", (event) => {
    const directions = { ArrowRight: (index + 1) % tabs.length, ArrowDown: (index + 1) % tabs.length, ArrowLeft: (index + tabs.length - 1) % tabs.length, ArrowUp: (index + tabs.length - 1) % tabs.length, Home: 0, End: tabs.length - 1 };
    if (!Object.hasOwn(directions, event.key)) return;
    event.preventDefault();
    navigate(tabs[directions[event.key]].dataset.tab);
  });
}

function readRememberedToken() {
  try { return window.localStorage.getItem(tokenStorageKey) || ""; }
  catch { return ""; }
}

function storeRememberedToken(value) {
  try {
    if (value) window.localStorage.setItem(tokenStorageKey, value);
    else window.localStorage.removeItem(tokenStorageKey);
    return true;
  } catch { return false; }
}

async function unlock(credential, { remember = false, restoring = false } = {}) {
  if (login.disabled) return;
  token = credential;
  login.disabled = tokenField.disabled = rememberToken.disabled = true;
  loginForm.setAttribute("aria-busy", "true");
  loginError.hidden = true;
  if (!remember) storeRememberedToken("");
  try {
    const [configuration, schemas] = await Promise.all([request(configURL), request(schemaURL)]);
    visual.setSchemas(schemas.data);
    const issues = acceptStructured(configuration);
    if (issues) {
      acceptYaml(await request(yamlURL));
      setTab("yaml");
    } else setTab("workflows");
    if (remember && !storeRememberedToken(token)) {
      showNotice("此浏览器无法记住管理令牌，刷新后请重新输入。");
    }
    tokenField.value = "";
    document.body.dataset.auth = "unlocked";
    signIn.hidden = true;
    workspace.hidden = false;
    lock.hidden = false;
    updateControls();
    tabs.find((tab) => tab.dataset.tab === activeTab)?.focus();
  } catch (error) {
    token = "";
    if (error.status === 401) storeRememberedToken("");
    loginError.textContent = restoring && error.status === 401
      ? "已记住的管理令牌已失效，请重新输入。"
      : error.message || "无法连接配置服务";
    loginError.hidden = false;
  } finally {
    login.disabled = tokenField.disabled = rememberToken.disabled = false;
    loginForm.setAttribute("aria-busy", "false");
  }
}

loginForm.addEventListener("submit", (event) => {
  event.preventDefault();
  void unlock(tokenField.value.trim(), { remember: rememberToken.checked });
});

lock.addEventListener("click", () => {
  if (hasChanges() && !window.confirm("放弃未保存的更改并锁定管理页？")) return;
  storeRememberedToken("");
  token = "";
  rememberToken.checked = false;
  loginError.hidden = true;
  structuredRevision = null;
  structuredDirty = false;
  yamlRevision = null;
  editor.value = "";
  savedText = "";
  configRestart = false;
  secretsRestart = false;
  notice.hidden = true;
  noticeSummary.textContent = "";
  noticeDetails.replaceChildren();
  visual.load({ workflows: [], ai: { providers: [] } });
  visual.setSecrets([]);
  setTab("workflows");
  delete document.body.dataset.auth;
  workspace.hidden = true;
  lock.hidden = true;
  signIn.hidden = false;
  tokenField.focus();
});

reload.addEventListener("click", () => {
  const isYaml = activeTab === "yaml";
  if ((isYaml ? yamlDirty() : structuredDirty) && !window.confirm("放弃当前编辑，重新读取已保存的配置？")) return;
  void editOperation(async () => {
    const issues = isYaml ? acceptYaml(await request(yamlURL)) : acceptStructured(await request(configURL));
    if (activeTab === "ai") await refreshSecrets();
    if (!issues) showNotice("已重新读取配置。");
  });
});

async function validateDraft(isYaml) {
  const options = isYaml ? yamlOptions("POST") : jsonOptions("POST", visual.draft);
  const { data } = await request(`${isYaml ? yamlURL : configURL}/validate`, options);
  if (data.issues?.length) {
    const error = new Error("配置校验失败");
    error.details = data.issues;
    throw error;
  }
}

validate.addEventListener("click", () => {
  void editOperation(async () => {
    await validateDraft(activeTab === "yaml");
    showNotice("配置校验通过。");
  });
});

save.addEventListener("click", () => {
  const isYaml = activeTab === "yaml";
  if (!(isYaml ? yamlDirty() : structuredDirty)) return;
  void editOperation(async () => {
    await validateDraft(isYaml);
    if (isYaml) {
      acceptYaml(await request(yamlURL, yamlOptions("PUT", { "If-Match": yamlRevision })));
      if (!structuredDirty) structuredRevision = null;
    } else {
      const pending = new Map(visual.pendingSecrets);
      for (const [id, value] of pending) {
        const name = `${id.toUpperCase().replaceAll("-", "_")}_API_KEY`;
        const provider = visual.draft.ai.providers.find((item) => item.id === id);
        await request(`${secretsURL}/${encodeURIComponent(name)}`, jsonOptions("PUT", {
          value, provider, defer_apply: true,
        }, { "If-Match": structuredRevision }));
      }
      acceptStructured(await request(configURL, jsonOptions("PUT", visual.draft, { "If-Match": structuredRevision })));
      if (!yamlDirty()) yamlRevision = null;
    }
    secretsRestart = configRestart;
    showNotice(configRestart ? "配置已保存。重启容器后生效。" : "配置已保存并已生效。");
    if (activeTab === "ai") {
      try { await refreshSecrets(); } catch {
        showNotice("配置已保存。密钥状态暂时无法刷新。");
      }
    }
  });
});

editor.addEventListener("input", () => {
  updateLines();
  updateControls();
  notice.hidden = true;
});
editor.addEventListener("scroll", () => { lineNumbers.scrollTop = editor.scrollTop; });
document.addEventListener("keydown", (event) => {
  if (!workspace.hidden && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
    event.preventDefault();
    save.click();
  }
});
window.addEventListener("beforeunload", (event) => {
  if (!hasChanges()) return;
  event.preventDefault();
  event.returnValue = "";
});

const mobileNavigation = matchMedia("(max-width: 760px)");
function updateNavigationOrientation() {
  workspace.querySelector(".tabs").setAttribute("aria-orientation", mobileNavigation.matches ? "horizontal" : "vertical");
}
mobileNavigation.addEventListener("change", updateNavigationOrientation);
updateNavigationOrientation();

const rememberedToken = readRememberedToken();
if (rememberedToken) void unlock(rememberedToken, { remember: true, restoring: true });
=======
// Compatibility entry for cached legacy admin documents.
location.replace("/reader/settings/aggregations");
>>>>>>> Stashed changes
