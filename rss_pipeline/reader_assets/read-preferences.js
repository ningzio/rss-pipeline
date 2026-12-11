import { readState } from "./read-state.js?v=20261211.003";
import { IdentityAdapter } from "./identity.js?v=20261211.003";

const element = (tag, text, cls = "") => { const node = document.createElement(tag); node.textContent = text; node.className = cls; return node; };
const button = (text, action) => { const node = element("button", text, "button button-quiet"); node.type = "button"; node.addEventListener("click", action); return node; };
export function syncCopy(status) {
  if (!status.persistent) return "记录仅暂存于本次会话，关闭页面后可能丢失";
  if (status.mergeRequired) return status.error ? "暂时无法获取账号记录，请重试或返回公开阅读" : "选择是否合并此浏览器的记录";
  if (status.expired) return "重新登录以同步，本机记录已保留";
  if (status.identity !== "authenticated") return "仅保存在此浏览器";
  if (status.failed) return `${status.failed} 条记录未同步`;
  if (status.offline && status.pending) return `离线 · ${status.pending} 条待同步`;
  if (status.error) return "暂未同步，记录已保存在此浏览器";
  if (status.pending) return `${status.pending} 条已读记录待同步`;
  if (status.busy || !status.lastSuccess) return "正在同步已读记录…";
  return "已读记录已同步";
}

export function renderPreferences(container, { login, details = false, navigate } = {}) {
  container._readUnmount?.();
  const page = element("section", "", "read-preferences");
  const heading = element("h2", details ? "已读记录" : "阅读偏好"); page.append(heading);
  if (!details) {
    const fieldset = element("fieldset", "", "read-mode-options");
    fieldset.append(element("legend", "自动标为已读"));
    const modes = [
      ["open", "点开文章时", "打开正文或图片查看器后标为已读。"],
      ["scroll_past", "滑出列表顶部时", "向下浏览，已看见的条目完全滑出顶部后标为已读。"],
      ["scroll_center", "进入列表中部时", "向下浏览，标题进入列表中部并停留片刻后标为已读。"],
    ];
    for (const [value, title, copy] of modes) {
      const row = element("label", "", "read-mode-option"), radio = document.createElement("input");
      radio.type = "radio"; radio.name = "read-mode"; radio.value = value; radio.checked = readState.mode === value;
      radio.addEventListener("change", () => { if (radio.checked) readState.setMode(value); });
      const text = element("span", ""); text.append(element("strong", title), element("small", copy)); row.append(radio, text); fieldset.append(row);
    }
    page.append(fieldset, element("p", "适用于文章、社媒、图片、视频和通知。点开条目始终会标为已读。此选择仅用于当前浏览器，不会改动已有记录。", "field-hint"));
  } else if (navigate) page.append(button("返回阅读偏好", () => navigate("preferences")));
  const sync = element("section", "", "read-sync-section");
  if (!details) sync.append(element("h3", "已读记录"));
  const statusText = element("p", "", "read-sync-status"), meta = element("p", "", "field-hint");
  statusText.role = "status"; statusText.setAttribute("aria-live", "polite");
  const actions = element("div", "", "read-sync-actions"), failures = element("p", "", "field-hint");
  sync.append(statusText, meta, actions, failures); page.append(sync); container.append(page);
  let lastActions = "";
  const update = () => {
    if (!page.isConnected) return;
    const status = readState.status();
    statusText.textContent = syncCopy(status);
    meta.textContent = `${status.count} 条已读记录` + (status.lastSuccess ? ` · 最近同步 ${new Date(status.lastSuccess).toLocaleString("zh-CN")}` : "")
      + (status.unresolved ? ` · ${status.unresolved} 条旧记录待匹配` : "") + (status.pending >= 5000 ? " · 较多记录待同步，联网后继续排队" : "");
    if (status.legacyUpdated) meta.textContent += " · 旧版本页面更新了记录，请刷新该页面";
    for (const radio of page.querySelectorAll('[name="read-mode"]')) radio.checked = radio.value === readState.mode;
    const signature = JSON.stringify([status.identity, status.expired, status.failed, status.guests > 0, status.mergeRequired, details, !!status.error]);
    if (signature === lastActions) return;
    lastActions = signature; actions.replaceChildren();
    if (status.identity !== "authenticated" || status.expired) {
      actions.append(button(status.expired ? "重新登录" : "登录以同步已读", () => login?.()));
      if (readState.deferredSubject) actions.append(button("合并此浏览器记录", () => void openMerge()));
    }
    else {
      actions.append(button("立即重试", () => void readState.retry()));
      if (status.mergeRequired && status.error) actions.append(button("返回公开阅读", () => readState.cancelMerge()));
      if (status.guests || status.mergeRequired || readState.deferredSubject) actions.append(button("合并此浏览器记录", () => void openMerge()));
    }
    if (!details && navigate) actions.append(button("同步详情", () => navigate("preferences/records")));
    const names = { feed_forbidden: "来源无访问权限", feed_unknown: "来源已不存在", op_id_payload_mismatch: "操作内容冲突", invalid_identity: "记录标识无效" };
    failures.textContent = details && status.failed ? [...new Set(status.failures)].map(code => names[code] || "记录暂时无法提交，请重试").join("；") : "";
  };
  container._readUnmount = readState.subscribe(update); update();
  void readState.ready.then(update);
  return page;
}

let mergeDialog, prompted = "";
export async function openMerge() {
  await readState.ready;
  const subject = readState.pendingSubject || readState.subject || readState.deferredSubject;
  if (!subject || mergeDialog?.open) return;
  if (!readState.pendingSubject && readState.deferredSubject) { readState.pendingSubject = subject; readState.emit(); }
  if (readState.error && readState.pendingSubject && !readState.meta.lastSuccess) { await readState.retry(); if (readState.error) return; }
  mergeDialog = element("dialog", "", "read-merge-dialog");
  const title = element("h2", `合并此浏览器的 ${readState.guests.length} 条已读记录？`); title.id = "read-merge-title";
  mergeDialog.setAttribute("aria-labelledby", title.id);
  mergeDialog.append(title, element("p", "合并后可在其他设备继续阅读。账号现有记录会保留；此浏览器的记录只在你确认后上传。"));
  const actions = element("div", "", "read-sync-actions"), error = element("p", "", "read-merge-error"); error.role = "alert";
  const choose = async merge => {
    actions.querySelectorAll("button").forEach(node => node.disabled = true);
    try {
      await readState.chooseMerge(merge); delete readState.deferredSubject; prompted = ""; mergeDialog.close();
      window.dispatchEvent(new Event("reader:mergechosen"));
      const path = "/reader/settings/preferences";
      if (document.querySelector('#settings-root[data-standalone="true"]')) {
        history.replaceState(history.state, "", path); window.dispatchEvent(new PopStateEvent("popstate"));
      } else window.dispatchEvent(new CustomEvent("reader:openpreferences", { detail: { path } }));
    }
    catch { error.textContent = "本机记录暂时无法保存，请重试。"; actions.querySelectorAll("button").forEach(node => node.disabled = false); }
  };
  const primary = button("合并并同步", () => void choose(true)); primary.classList.add("button-primary");
  actions.append(primary, button("仅使用账号记录", () => void choose(false)), button("返回公开阅读", () => mergeDialog.close()));
  mergeDialog.append(actions, element("p", "选择“仅使用账号记录”后，可在阅读偏好 → 已读记录稍后合并。", "field-hint"), error);
  mergeDialog.addEventListener("close", () => { if (readState.pendingSubject) readState.cancelMerge(); mergeDialog.remove(); });
  document.body.append(mergeDialog); mergeDialog.showModal(); primary.focus();
}
window.addEventListener("reader:mergeavailable", () => {
  if (prompted === readState.pendingSubject) return;
  prompted = readState.pendingSubject; void openMerge();
});

export function mountReadChrome({ preferences }) {
  let statusNode = document.getElementById("read-sync-note");
  if (!statusNode) {
    statusNode = button("", preferences); statusNode.id = "read-sync-note"; statusNode.className = "read-sync-note";
    document.querySelector(".source-note")?.replaceWith(statusNode);
  }
  const update = () => {
    const status = readState.status(), attention = !status.persistent || status.expired || status.failed > 0 || status.pending > 0 && (status.offline || !!status.error);
    statusNode.textContent = syncCopy(status);
    for (const control of document.querySelectorAll(".mobile-settings,#continuity-settings")) {
      control.classList.toggle("read-sync-attention", attention);
      control.setAttribute("aria-label", attention ? "设置，已读记录待同步" : "设置");
    }
  };
  readState.subscribe(update); update();
  window.addEventListener("reader:openpreferences", () => preferences());
}
