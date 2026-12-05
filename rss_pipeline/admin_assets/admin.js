const configURL = "/admin/api/config";
const signIn = document.querySelector("#sign-in");
const loginForm = document.querySelector("#login-form");
const loginError = document.querySelector("#login-error");
const login = document.querySelector("#login");
const tokenField = document.querySelector("#admin-token");
const workspace = document.querySelector("#workspace");
const lock = document.querySelector("#lock");
const editor = document.querySelector("#config-editor");
const lineNumbers = document.querySelector("#line-numbers");
const lineCount = document.querySelector("#line-count");
const workflowList = document.querySelector("#workflow-list");
const workflowCount = document.querySelector("#workflow-count");
const workflowEmpty = document.querySelector("#workflow-empty");
const configStatus = document.querySelector("#config-status");
const reload = document.querySelector("#reload");
const validate = document.querySelector("#validate");
const save = document.querySelector("#save");
const notice = document.querySelector("#notice");
const noticeSummary = document.querySelector("#notice-summary");
const noticeDetails = document.querySelector("#notice-details");

let token = "";
let revision = "";
let savedText = "";
let lineEnding = "\n";
let restartRequired = false;
let busy = false;
let numberedLines = 0;

function hasChanges() {
  return editor.value !== savedText;
}

function updateControls() {
  const changed = hasChanges();
  configStatus.textContent = changed ? "有未保存更改" : restartRequired ? "待重启生效" : "当前配置";
  configStatus.dataset.state = changed ? "dirty" : restartRequired ? "restart" : "active";
  save.disabled = busy || !changed;
  validate.disabled = busy;
  reload.disabled = busy;
  lock.disabled = busy;
  editor.readOnly = busy;
}

function updateLines() {
  const text = editor.value;
  let total = 1;
  for (let i = 0; i < text.length; i++) {
    if (text.charCodeAt(i) === 10) total++;
  }
  if (numberedLines !== total) {
    numberedLines = total;
    lineNumbers.textContent = Array.from({ length: total }, (_, index) => index + 1).join("\n");
    lineCount.textContent = `${total} 行`;
  }
  lineNumbers.scrollTop = editor.scrollTop;
}

function showNotice(summary, details = [], kind = "success") {
  noticeSummary.textContent = summary;
  noticeDetails.replaceChildren();
  for (const message of details) {
    const item = document.createElement("li");
    item.textContent = message;
    noticeDetails.append(item);
  }
  noticeDetails.hidden = details.length === 0;
  notice.dataset.kind = kind;
  notice.hidden = false;
}

function showWorkflows(workflows) {
  workflowCount.textContent = workflows.length;
  workflowEmpty.hidden = workflows.length > 0;
  workflowList.replaceChildren();
  for (const workflow of workflows) {
    const item = document.createElement("li");
    const title = document.createElement("span");
    title.className = "workflow-title";
    title.textContent = workflow.title;
    item.append(title);
    if (workflow.id !== workflow.title) {
      const id = document.createElement("code");
      id.className = "workflow-id";
      id.textContent = workflow.id;
      item.append(id);
    }

    const meta = document.createElement("div");
    meta.className = "workflow-meta";
    const counts = document.createElement("span");
    counts.textContent = `${workflow.sources} 个源 · ${workflow.actions} 个动作`;
    const interval = document.createElement("span");
    interval.className = "workflow-interval";
    interval.textContent = workflow.interval;
    meta.append(counts, interval);
    item.append(meta);
    workflowList.append(item);
  }
}

async function configRequest(url, options = {}) {
  const response = await fetch(url, {
    ...options,
    cache: "no-store",
    headers: { Authorization: `Bearer ${token}`, ...options.headers },
  });
  const data = await response.json();
  if (!response.ok) {
    const details = Array.isArray(data.detail) ? data.detail : [];
    const error = new Error(
      details.length ? "配置校验失败" : data.detail || "配置操作失败",
    );
    error.details = details;
    throw error;
  }
  return { data, etag: response.headers.get("ETag") };
}

function acceptSnapshot({ data, etag }) {
  const { selectionStart, selectionEnd, scrollTop, scrollLeft } = editor;
  editor.value = data.text;
  editor.setSelectionRange(selectionStart, selectionEnd);
  editor.scrollTop = scrollTop;
  editor.scrollLeft = scrollLeft;
  lineEnding = data.text.includes("\r\n") ? "\r\n" : "\n";
  savedText = editor.value;
  revision = etag;
  restartRequired = data.restart_required;
  showWorkflows(data.workflows);
  updateLines();
  updateControls();
  notice.hidden = true;
  if (data.issues.length) showNotice("当前配置存在问题", data.issues, "error");
}

async function editOperation(operation) {
  if (busy) return;
  busy = true;
  updateControls();
  try {
    await operation();
  } catch (error) {
    showNotice(error.details ? error.message : "无法连接配置服务", error.details, "error");
  } finally {
    busy = false;
    updateControls();
  }
}

function draftOptions(method, headers = {}) {
  return {
    method,
    headers: { "Content-Type": "application/yaml; charset=utf-8", ...headers },
    body: editor.value.replaceAll("\n", lineEnding),
  };
}

loginForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  token = tokenField.value.trim();
  login.disabled = true;
  loginError.hidden = true;
  try {
    const snapshot = await configRequest(configURL);
    tokenField.value = "";
    acceptSnapshot(snapshot);
    signIn.hidden = true;
    workspace.hidden = false;
    lock.hidden = false;
    editor.focus({ preventScroll: true });
  } catch (error) {
    token = "";
    loginError.textContent = error.details ? error.message : "无法连接配置服务";
    loginError.hidden = false;
  } finally {
    login.disabled = false;
  }
});

lock.addEventListener("click", () => {
  if (hasChanges() && !window.confirm("放弃未保存的更改并锁定管理页？")) return;
  token = "";
  revision = "";
  editor.value = "";
  savedText = "";
  restartRequired = false;
  notice.hidden = true;
  noticeSummary.textContent = "";
  noticeDetails.replaceChildren();
  showWorkflows([]);
  workspace.hidden = true;
  lock.hidden = true;
  signIn.hidden = false;
  tokenField.focus();
});

reload.addEventListener("click", () => {
  if (hasChanges() && !window.confirm("重新读取将放弃当前未保存的更改。继续？")) return;
  void editOperation(async () => {
    acceptSnapshot(await configRequest(configURL));
    if (notice.hidden) showNotice("已重新读取配置");
  });
});

validate.addEventListener("click", () => {
  void editOperation(async () => {
    await configRequest(`${configURL}/validate`, draftOptions("POST"));
    showNotice("配置校验通过");
  });
});

save.addEventListener("click", () => {
  if (!hasChanges()) return;
  void editOperation(async () => {
    const snapshot = await configRequest(configURL, draftOptions("PUT", { "If-Match": revision }));
    acceptSnapshot(snapshot);
    showNotice(restartRequired ? "配置已保存，重启服务后生效。" : "配置已保存。");
  });
});

editor.addEventListener("input", () => {
  updateLines();
  updateControls();
  notice.hidden = true;
});
editor.addEventListener("scroll", () => {
  lineNumbers.scrollTop = editor.scrollTop;
});
editor.addEventListener("keydown", (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
    event.preventDefault();
    save.click();
  }
});
