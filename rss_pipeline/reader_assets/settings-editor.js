import {
  VisualEditor, icon, element, button, input, select, field, checkField, section,
  modal, actionDescription, setValue, schemaProperty, schemaControl, fieldLabels,
} from "/admin/assets/visual.js?v=20261211.003";
import { runRecords } from "/admin/assets/runs.js?v=20261211.003";
import { actionCanvas } from "/admin/assets/canvas.js?v=20261211.003";

import { settingsIcon } from "./settings-icons.js?v=20261211.003";

export const VIEWS = [["article", "文章"], ["social", "社媒"], ["picture", "图片"], ["video", "视频"], ["notification", "通知"], ["podcast", "播客"]];
const labels = { full_text: "抓取全文", ai_filter: "AI 筛选", ai_summary: "AI 摘要", ai_translate: "AI 翻译" };
const copy = (value) => structuredClone(value);

export class SettingsEditor extends VisualEditor {
  constructor(options) {
    super(options);
    this.options = options;
    this.detailID = null;
    this.foldState = new Map();
    this.removedSubscriptions = new Set();
    this.scrollMarks = new Map();
  }

  changed(options = {}) { super.changed(options); }

  renderList() {
    const isAI = this.tab === "ai";
    const choices = isAI ? this.draft.ai.providers : this.draft.workflows.filter((entry) => entry.kind !== "direct");
    this.heading.textContent = isAI ? "提供商" : "聚合";
    this.add.title = isAI ? "添加提供商" : "新建聚合";
    this.add.setAttribute("aria-label", this.add.title);
    this.list.replaceChildren();
    for (const entry of choices) {
      const li = element("li", "settings-entity");
      const control = button("", () => this.options.onRoute(`${isAI ? "keys" : "aggregations"}/${encodeURIComponent(entry.id)}`), { style: "list" });
      control.setAttribute("aria-label", `${isAI ? "编辑提供商" : "编辑聚合"} ${entry.name || entry.title || entry.id}`);
      if (entry.id === this.detailID) control.setAttribute("aria-current", "true");
      const text = element("span", "entity-info");
      text.append(element("strong", "entity-title", entry.name || entry.title || entry.id));
      text.append(element("span", "entity-caption", isAI
        ? `${entry.source === "custom" ? "自定义" : this.catalog(entry)?.name || "内置"} · ${entry.models.length} 个模型 · ${this.keyAvailable(entry) ? "密钥已配置" : "密钥未配置"}`
        : `${entry.sources.length} 个来源 · ${entry.actions?.length || 0} 个动作${entry.enabled === false ? " · 暂停中" : ""}`));
      control.replaceChildren(text, element("span", "entity-open", isAI ? "管理" : "编辑聚合"));
      li.append(control);
      this.list.append(li);
    }
    if (!choices.length) this.list.append(element("li", "list-empty", isAI ? "暂无提供商" : "暂无聚合"));
  }

  render() {
    this.renderList();
    this.form.replaceChildren();
    this.canvas = null;
    if (!this.detailID) return;
    if (this.tab === "ai") {
      const profile = this.draft.ai.providers.find((entry) => entry.id === this.detailID);
      if (!profile) return;
      this.selected.ai = this.draft.ai.providers.indexOf(profile);
      const fragment = super.provider(profile);
      const password = fragment.querySelector('input[type="password"]');
      if (password) {
        const box = password.closest(".field");
        const state = element("div", "settings-key-state");
        state.append(element("span", "field-hint", this.pendingSecrets.has(profile.id) ? "新密钥待保存" : this.keyAvailable(profile) ? "已配置" : "未配置"), button("替换密钥", () => this.replaceSecret(profile)));
        const replacement = element("div", "field field-wide");
        replacement.append(element("span", "field-label", "API 密钥"), state, element("span", "field-hint", "密钥只写入，不回显。留空保持原值。")); box.replaceWith(replacement);
      }
      this.form.append(fragment);
      return;
    }
    const workflow = this.draft.workflows.find((entry) => entry.id === this.detailID && entry.kind !== "direct");
    if (!workflow) return;
    this.selected.workflow = this.draft.workflows.indexOf(workflow);
    const heading = this.overview(workflow.title || workflow.id, `/feeds/${workflow.id}.xml`, button("删除聚合", () => this.removeWorkflow(workflow), { style: "danger", glyph: "trash" }), true);
    const tools = element("div", "settings-detail-tools");
    tools.append(button("运行记录", () => {
      this.scrollMarks.set(workflow.id, document.getElementById("settings-root").scrollTop);
      this.options.onRoute(`aggregations/${encodeURIComponent(workflow.id)}/runs`);
    }, { glyph: "route" }));
    tools.append(button(workflow.enabled === false ? "恢复聚合" : "暂停聚合", () => {
      workflow.enabled = workflow.enabled === false; this.changed({ render: true });
    }));
    this.form.append(heading, tools, this.structure(workflow), this.basic(workflow, heading), this.sources(workflow), this.actions(workflow), this.output(workflow));
    if (this.pendingAction !== undefined) { const index = this.pendingAction; delete this.pendingAction; queueMicrotask(() => this.actionDialog(workflow, index)); }
  }

  removeProvider(index) {
    const provider = this.draft.ai.providers[index];
    if (!provider || this.references(provider.id).length) return;
    const dialog = modal("删除提供商");
    dialog.append(
      element("p", "", `从未保存的设置草稿中移除「${provider.name || provider.id}」？`),
      element("p", "", "确认后仍需保存密钥配置才会生效。"),
    );
    const actions = element("div", "dialog-actions");
    const cancel = button("取消", () => dialog.close());
    actions.append(cancel, button("确认删除提供商", () => {
      dialog.close();
      super.removeProvider(index);
      this.options.onRoute("keys");
    }, { style: "danger" }));
    dialog.append(actions);
    dialog.showModal();
    cancel.focus();
  }

  fold(title, body, workflow, action) {
    const panel = section(title, body, action);
    panel.classList.add("settings-fold"); panel.dataset.section = title;
    const head = panel.querySelector(".section-head");
    const heading = head.querySelector("h3");
    const toggle = button("", () => {
      const collapsed = !body.hidden;
      body.hidden = collapsed;
      toggle.setAttribute("aria-expanded", String(!collapsed));
      this.foldState.set(`${workflow.id}:${title}`, !collapsed);
    }, { style: "quiet" });
    toggle.classList.add("settings-fold-toggle");
    toggle.append(...heading.childNodes);
    toggle.setAttribute("aria-expanded", String(this.foldState.get(`${workflow.id}:${title}`) !== false));
    heading.replaceWith(toggle);
    body.hidden = this.foldState.get(`${workflow.id}:${title}`) === false;
    return panel;
  }

  basic(workflow, heading) {
    const body = element("div", "section-body form-grid");
    const title = input(workflow.title, (value) => {
      workflow.title = value;
      heading.querySelector("h2").textContent = value || workflow.id;
      this.changed({ list: true });
    });
    const id = input(workflow.id, (value) => { workflow.id = value; this.detailID = value; this.changed({ list: true }); }, { readOnly: this.savedWorkflowIds.has(workflow.id), name: "聚合 ID" });
    let [, amount = "30", unit = "m"] = /^(\d+)([smhd])$/.exec(workflow.interval) || [];
    const interval = element("div", "interval-control");
    interval.append(input(amount, (value) => { amount = value; workflow.interval = `${amount}${unit}`; this.changed(); }, { type: "number", min: 1, name: "轮询间隔数值" }), select(unit, [["s", "秒"], ["m", "分钟"], ["h", "小时"], ["d", "天"]], (value) => { unit = value; workflow.interval = `${amount}${unit}`; this.changed(); }, "轮询间隔单位"));
    body.append(field("聚合 ID", id, { hint: "发布后保持稳定，改名不改变订阅地址。" }), field("显示名称", title), field("轮询间隔", interval), field("保留条数", input(workflow.keep_latest ?? 50, (value) => { workflow.keep_latest = value; this.changed(); }, { type: "number", min: 1, max: 1000 })), this.viewChoices(workflow.view || "article", (value) => { workflow.view = value; this.changed({ list: true }); }), checkField("启用聚合", workflow.enabled !== false, (value) => { workflow.enabled = value; this.changed({ list: true }); }));
    return this.fold("基本信息", body, workflow);
  }

  viewChoices(value, onChange) {
    const group = element("fieldset", "settings-basic-views field-wide"); group.append(element("legend", "", "阅读样式 · 必选一项"));
    for (const [id, label] of VIEWS) {
      const choice = element("label", "settings-view-tile"); const radio = element("input");
      radio.type = "radio"; radio.name = "aggregation-view"; radio.value = id; radio.checked = id === value;
      radio.addEventListener("change", () => { if (radio.checked) onChange(id); });
      choice.append(radio, settingsIcon(id), element("span", "", label)); group.append(choice);
    }
    group.append(element("p", "field-hint", "文章适合长文阅读；社媒、图片、视频与通知分别归入对应栏目。"));
    return group;
  }

  structure(workflow) {
    const flow = element("nav", "settings-structure"); flow.setAttribute("aria-label", "聚合处理链");
    const jump = (title) => {
      this.foldState.set(`${workflow.id}:${title}`, true);
      const section = [...this.form.querySelectorAll(".settings-fold")].find((entry) => entry.dataset.section === title);
      if (section) { section.querySelector(".section-body").hidden = false; section.querySelector(".settings-fold-toggle").setAttribute("aria-expanded", "true"); section.scrollIntoView({ block: "start" }); }
    };
    const add = (label, glyph, title, index) => {
      const control = button("", () => { jump(title); if (index !== undefined) this.actionDialog(workflow, index); }, { style: "quiet" });
      control.append(settingsIcon(glyph), element("span", "", label)); flow.append(control);
    };
    add(`${workflow.sources.length} 个来源`, "rss", "订阅来源");
    for (const [index, action] of workflow.actions.entries()) { flow.append(icon("arrow")); add(labels[action.type] || action.type, action.type === "ai_filter" ? "layers" : "file", "处理动作", index); }
    flow.append(icon("arrow")); add("RSS 输出", "rss", "RSS 输出"); return flow;
  }

  addWorkflow() {
    let number = this.draft.workflows.length + 1;
    while (this.draft.workflows.some((entry) => entry.id === `aggregation-${number}`)) number++;
    const workflow = { id: `aggregation-${number}`, title: "新聚合", view: "article", kind: "aggregation", enabled: true, interval: "30m", keep_latest: 50, sources: [], actions: [] };
    this.draft.workflows.push(workflow);
    this.detailID = workflow.id;
    this.changed();
    this.options.onRoute(`aggregations/${workflow.id}`);
  }

  addProvider() {
    const count = this.draft.ai.providers.length;
    super.addProvider();
    const dialog = document.querySelector("dialog[open]");
    dialog?.addEventListener("close", () => {
      const added = this.draft.ai.providers[count];
      if (added) this.options.onRoute(`keys/${encodeURIComponent(added.id)}`);
    }, { once: true });
  }

  removeWorkflow(workflow) {
    const subscriptions = (this.draft.subscriptions || []).filter((entry) => entry.workflow_id === workflow.id);
    const dialog = modal("删除聚合");
    dialog.append(element("p", "", `删除「${workflow.title || workflow.id}」后，公开 RSS 地址将不可用。`));
    if (subscriptions.length) {
      const list = element("ul", "settings-impact");
      for (const entry of subscriptions) list.append(element("li", "", `${entry.title} · ${VIEWS.find(([id]) => id === entry.view)?.[1] || entry.view}`));
      dialog.append(element("p", "field-hint", `${subscriptions.length} 条订阅将保留并显示“订阅失效（聚合已删除）”：`), list);
    }
    const actions = element("div", "dialog-actions");
    actions.append(button("取消", () => dialog.close()), button("确认删除聚合", () => {
      for (const entry of subscriptions) this.removedSubscriptions.add(entry.id);
      this.draft.workflows.splice(this.draft.workflows.indexOf(workflow), 1);
      dialog.close();
      this.changed();
      this.options.onRoute("aggregations");
    }, { style: "danger" }));
    dialog.append(actions);
    dialog.showModal();
  }

  redrawKeepingPlace(kind, index) {
    const root = document.getElementById("settings-root");
    const position = root.scrollTop;
    this.changed({ render: true });
    requestAnimationFrame(() => {
      root.scrollTop = position;
      const rows = this.form.querySelectorAll(kind === "source" ? ".settings-compact-row" : ".settings-action-row");
      const section = [...this.form.querySelectorAll(".settings-fold")].find((entry) => entry.dataset.section === (kind === "source" ? "订阅来源" : "处理动作"));
      const target = index >= 0 ? rows[index]?.querySelector(".settings-row-tools button") : section?.querySelector(".section-head > button:last-child");
      target?.focus({ preventScroll: true });
    });
  }

  sources(workflow) {
    const body = element("div", "section-body");
    for (const [index, source] of workflow.sources.entries()) {
      const row = element("div", "settings-compact-row");
      const name = element("div", "settings-source-name");
      name.append(element("strong", "", source.label || source.id || "未命名来源"), element("code", "", source.url));
      const mode = source.full_text_mode || source.full_text || "off";
      const status = mode === "auto" ? `自动·${source.full_text_evidence?.decision === true ? "已开启" : source.full_text_evidence?.decision === false ? "未开启" : "待判断"}` : `手动·${mode === "on" ? "开" : "关"}`;
      const controls = element("div", "settings-row-tools");
      controls.append(button("编辑", () => this.sourceDialog(workflow, index), { style: "quiet" }), button(`移除来源 ${source.label || index + 1}`, () => {
        workflow.sources.splice(index, 1); this.changed({ render: true });
      }, { style: "icon", glyph: "trash", compact: true }));
      row.append(name, element("span", "field-hint", status), controls);
      body.append(row);
    }
    if (!workflow.sources.length) body.append(element("p", "field-hint", "至少添加一个 RSS / Atom 来源。"));
    if (workflow.sources.some((source) => { const m = source.full_text_mode || source.full_text; return m === "auto" || m === "on" || m === true; }) && !workflow.actions.some((action) => action.type === "full_text")) {
      const warning = element("div", "settings-inline-warning");
      warning.append(element("p", "", "动作链未包含抓取全文，当前不会提取。"), button("添加抓取全文动作", () => this.actionDialog(workflow, -1, "full_text")));
      body.append(warning);
    }
    return this.fold("订阅来源", body, workflow, button("添加来源", () => this.sourceDialog(workflow), { glyph: "plus" }));
  }

  sourceDialog(workflow, index = -1) {
    const original = index < 0 ? null : workflow.sources[index];
    const draft = original ? copy(original) : { url: "", label: "", full_text_mode: "auto", full_text: "auto" };
    let mode = draft.full_text_mode || draft.full_text || "off";
    const dialog = modal(index < 0 ? "添加来源" : "编辑来源");
    dialog.classList.add("settings-source-dialog");
    const form = element("form", "settings-dialog-form");
    const body = element("div", "settings-dialog-body");
    const footer = element("div", "settings-dialog-footer");
    const message = element("p", "field-hint");
    message.setAttribute("role", "status");
    const error = element("p", "field-error");
    error.setAttribute("role", "alert");
    let titleEdited = false;
    let inspection = 0;
    let pending = false;
    const title = input(draft.label, (value) => { draft.label = value; titleEdited = true; }, { name: "来源名字" });
    const url = input(draft.url, (value) => {
      draft.url = value;
      delete draft.full_text_evidence;
      if (mode === "auto") draft.full_text = "auto";
      message.textContent = "链接已更改，请读取标题与重新检测。";
    }, { type: "url", name: "来源链接", placeholder: "https://example.com/feed.xml" });
    const inspect = async () => {
      if (pending || !url.value.trim()) return;
      const sequence = ++inspection;
      const requestURL = url.value.trim();
      pending = true; read.disabled = true;
      message.textContent = "正在读取标题并采样正文…";
      try {
        const result = await this.options.inspect(requestURL, true);
        if (!dialog.open || sequence !== inspection || url.value.trim() !== requestURL) return;
        if (!titleEdited && result.title) { draft.label = result.title; title.value = result.title; }
        const detection = result.full_text;
        if (detection) {
          draft.full_text_evidence = detection;
          if (mode === "auto" && detection.decision !== null) draft.full_text = "auto";
          message.textContent = detection.decision === true ? "已自动开启：采样显示 RSS 正文可能截断。" : detection.decision === false ? "不启用：RSS 已含完整正文。" : "暂时无法判断；可重试或手动选择。";
          if (detection.samples) message.textContent += ` 已比较 ${detection.samples} 条；RSS 正文 ${detection.rss_chars} 字，提取正文 ${detection.extracted_chars} 字。`;
        }
      } catch (failure) { message.textContent = failure.message || "读取失败，请重试或手填名字。"; }
      finally { pending = false; read.disabled = false; }
    };
    const read = button("读取标题与检测", () => void inspect(), { glyph: "refresh" });
    url.addEventListener("blur", () => { if (url.value.trim() && (!original || url.value !== original.url)) void inspect(); });
    const selector = select(mode, [["auto", "自动（推荐）"], ["on", "开"], ["off", "关"]], (value) => {
      mode = value; draft.full_text_mode = value;
      draft.full_text = value;
      message.textContent = value === "auto" ? "自动判断依据保留；无法判断时先使用 RSS 正文。" : `手动${value === "on" ? "开启" : "关闭"}，自动结果不会覆盖此选择。`;
    }, "全文抓取");
    const advanced = element("details", "settings-advanced");
    advanced.append(element("summary", "", "高级选项"));
    let ordinal = 1;
    while (workflow.sources.some((source) => source.id === `source-${ordinal}`)) ordinal++;
    if (!original) draft.id ||= `source-${ordinal}`;
    const baseline = JSON.stringify(draft);
    const identifier = input(draft.id, (value) => { draft.id = value; }, { name: "来源 ID" });
    const offset = input(draft.pubdate_offset_hours || 0, (value) => { draft.pubdate_offset_hours = value; }, { type: "number", min: -24, max: 24, step: "any", name: "发布时间校正" });
    advanced.append(field("来源 ID", identifier, { hint: original && !original.id ? "原来源使用链接生成身份。留空可保留旧条目身份；填写会创建新身份。" : "聚合内唯一，修改已存在的 ID 会改变来源身份。" }), field("发布时间校正（小时）", offset, { hint: "范围 −24 到 24。" }));
    body.append(field("链接", url), read, field("名字", title), field("全文抓取", selector), message, advanced, error);
    const cancel = () => {
      if (JSON.stringify(draft) !== baseline && !window.confirm("放弃未保存的来源修改？")) return;
      dialog.close();
    };
    const save = button(index < 0 ? "添加到列表" : "保存来源", () => {} , { style: "primary" });
    save.type = "submit";
    footer.append(element("p", "field-hint", "先更新聚合草稿，保存聚合后生效。"), button("取消", cancel), save);
    form.append(body, footer); dialog.append(form);
    dialog.querySelector(".section-head button").onclick = null;
    const close = dialog.querySelector(".section-head button");
    const safeClose = close.cloneNode(true); close.replaceWith(safeClose); safeClose.addEventListener("click", cancel);
    dialog.addEventListener("cancel", (event) => { event.preventDefault(); cancel(); });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      try { const parsed = new URL(url.value); if (!["http:", "https:"].includes(parsed.protocol)) throw new Error(); } catch { error.textContent = "请填写有效的 RSS 地址。"; url.focus(); return; }
      if (!draft.label?.trim()) { error.textContent = "请填写来源名字。"; title.focus(); return; }
      if (draft.id && (!/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(draft.id) || workflow.sources.some((source, at) => at !== index && source.id === draft.id))) { error.textContent = "来源 ID 格式无效或已存在。"; identifier.focus(); return; }
      if (!Number.isFinite(Number(draft.pubdate_offset_hours || 0)) || Math.abs(Number(draft.pubdate_offset_hours || 0)) > 24) { error.textContent = "发布时间校正须在 −24 到 24 小时之间。"; offset.focus(); return; }
      draft.url = url.value.trim(); draft.label = title.value.trim(); draft.full_text_mode = mode; draft.full_text = mode;
      if (!draft.id) delete draft.id;
      if (index < 0) workflow.sources.push(draft); else workflow.sources[index] = draft;
      dialog.close(); this.redrawKeepingPlace("source", index);
    });
    dialog.showModal();
  }

  actions(workflow) {
    const body = element("div", "section-body");
    body.append(element("p", "field-hint", "从上到下执行。编辑动作先更新草稿，保存聚合后生效。"));
    for (const [index, action] of workflow.actions.entries()) {
      const row = element("div", "settings-action-row");
      const name = element("div", "settings-action-name");
      const reference = action.ai_config ? `${action.ai_config.provider} / ${action.ai_config.model}` : "逐源全文策略";
      name.append(element("strong", "", `${index + 1}. ${labels[action.type] || action.type}`), element("span", "field-hint", `${reference}${action.params?.threshold !== undefined ? ` · 阈值 ${action.params.threshold}` : ""}`));
      const tools = element("div", "settings-row-tools");
      const up = button(`上移 ${labels[action.type] || action.type}`, () => { [workflow.actions[index - 1], workflow.actions[index]] = [workflow.actions[index], workflow.actions[index - 1]]; this.changed({ render: true }); }, { style: "icon", glyph: "up", compact: true });
      const down = button(`下移 ${labels[action.type] || action.type}`, () => { [workflow.actions[index + 1], workflow.actions[index]] = [workflow.actions[index], workflow.actions[index + 1]]; this.changed({ render: true }); }, { style: "icon", glyph: "down", compact: true });
      up.disabled = index === 0; down.disabled = index === workflow.actions.length - 1;
      tools.append(button("编辑", () => this.actionDialog(workflow, index), { style: "quiet" }), up, down, button(`移除 ${labels[action.type] || action.type}`, () => { workflow.actions.splice(index, 1); this.changed({ render: true }); }, { style: "icon", glyph: "trash", compact: true }));
      row.append(name, tools); body.append(row);
    }
    if (!workflow.actions.length) body.append(element("p", "empty-note", "没有处理动作，RSS 正文原样发布。"));
    return this.fold("处理动作", body, workflow, button("添加动作", () => this.actionDialog(workflow), { glyph: "plus" }));
  }

  actionDialog(workflow, index = -1, initial = "full_text") {
    const original = index < 0 ? null : workflow.actions[index];
    let draft = original ? copy(original) : { type: initial, params: {} };
    const drafts = new Map([[draft.type, draft]]);
    const dialog = modal(index < 0 ? "添加动作" : "编辑动作");
    dialog.classList.add("settings-action-dialog");
    const form = element("form", "settings-dialog-form");
    const body = element("div", "settings-dialog-body");
    const footer = element("div", "settings-dialog-footer");
    const fields = element("div", "form-grid");
    const error = element("p", "field-error"); error.setAttribute("role", "alert");
    const type = select(draft.type, Object.keys(this.schemas.actions).map((key) => [key, labels[key] || actionDescription(key, this.schemas.actions)[0]]), (value) => {
      drafts.set(draft.type, draft); draft = drafts.get(value) || { type: value, params: {} }; drafts.set(value, draft); render();
    }, "动作类型");
    const render = () => {
      fields.replaceChildren(); error.textContent = "";
      const declaration = this.schemas.actions[draft.type];
      if (declaration?.requires) {
        const providers = this.draft.ai.providers;
        const selected = providers.find((entry) => entry.id === draft.ai_config?.provider);
        fields.append(field("提供商", select(selected?.id || "", [["", "请选择提供商"], ...providers.map((entry) => [entry.id, entry.name])], (id) => {
          const provider = providers.find((entry) => entry.id === id); draft.ai_config = { provider: id, model: provider?.models[0]?.id || "" }; render(); fields.querySelector('[aria-label="动作提供商"]')?.focus({ preventScroll: true });
        }, "动作提供商")), field("模型", select(draft.ai_config?.model || "", [["", "请选择模型"], ...(selected?.models || []).map((model) => [model.id, model.name || model.id])], (value) => { if (draft.ai_config) draft.ai_config.model = value; }, "动作模型"), { hint: declaration.requires === "decision" ? "请选择支持 LiteLLM Decisions 的决策模型。" : "" }));
      } else delete draft.ai_config;
      if (draft.type === "full_text") fields.append(element("p", "field-hint field-wide", "仅为来源中自动判定开启或手动开启的来源提取正文；直接订阅始终使用零动作管线。"));
      const schema = declaration?.schema || {};
      for (const [key, raw] of Object.entries(schema.properties || {})) {
        const property = schemaProperty(schema, raw);
        const required = schema.required?.includes(key);
        const value = draft.params[key] ?? property.default;
        const control = schemaControl(value, property, required, (value) => setValue(draft.params, key, value, !required), property.format === "multiline", key);
        if (property.maxLength) control.maxLength = property.maxLength;
        if (property["x-prompt-assist"]) control.rows = 8;
        fields.append(field(fieldLabels[key] || property.title || key, control, { wide: property.format === "multiline", hint: property.description, tools: property["x-prompt-assist"] ? this.promptTools(control, property, draft.ai_config) : undefined }));
      }
      if (!declaration) fields.append(this.unknownFields(draft, draft.params, (key, value, optional) => setValue(draft.params, key, value, optional)));
    };
    const changed = () => JSON.stringify(draft) !== JSON.stringify(original || { type: initial, params: {} });
    const cancel = () => { if (changed() && !window.confirm("放弃未保存的动作修改？")) return; dialog.close(); };
    const close = dialog.querySelector(".section-head button"); const safeClose = close.cloneNode(true); close.replaceWith(safeClose); safeClose.addEventListener("click", cancel);
    dialog.addEventListener("cancel", (event) => { event.preventDefault(); cancel(); });
    const save = button(index < 0 ? "添加到动作链" : "保存动作", () => {}, { style: "primary" }); save.type = "submit";
    footer.append(element("p", "field-hint", "先更新聚合草稿，保存聚合后生效。"), button("取消", cancel), save);
    body.append(field("动作类型", type), fields, error); form.append(body, footer); dialog.append(form); render();
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const declaration = this.schemas.actions[draft.type];
      if (declaration?.requires && (!draft.ai_config?.provider || !draft.ai_config?.model)) { error.textContent = "请选择提供商与模型。"; return; }
      const candidate = copy(this.draft); const target = candidate.workflows.find((entry) => entry.id === workflow.id);
      if (index < 0) target.actions.push(copy(draft)); else target.actions[index] = copy(draft);
      save.disabled = true;
      try {
        await this.options.validate(candidate);
        if (index < 0) workflow.actions.push(draft); else workflow.actions[index] = draft;
        dialog.close(); this.redrawKeepingPlace("action", index);
      } catch (failure) { error.textContent = [failure.message, ...(failure.details || []).map((issue) => typeof issue === "string" ? issue : issue.msg)].filter(Boolean).join("；"); }
      finally { save.disabled = false; }
    });
    dialog.showModal();
  }

  optimizePrompt(control, preferred) {
    const parent = control.closest(".settings-dialog-body");
    if (!parent) return super.optimizePrompt(control, preferred);
    const trigger = control.closest(".field")?.querySelector(".prompt-tools button:last-child");
    parent.querySelector(".settings-inline-optimizer")?.remove();
    const panel = element("section", "settings-inline-optimizer");
    const nonChat = new RegExp(this.schemas.non_chat_model_pattern || "^$", "i");
    const providers = this.savedProviders.map((provider) => ({ ...provider, models: provider.models.filter((model) => !nonChat.test(model.id)) })).filter((provider) => provider.models.length);
    let provider = providers.find((entry) => entry.id === preferred?.provider) || providers[0];
    let model = provider?.models.find((entry) => entry.id === preferred?.model)?.id || provider?.models[0]?.id || "";
    const original = input(control.value, null, { multiline: true, readOnly: true, rows: 5, name: "优化前规则" });
    const result = input("", null, { multiline: true, readOnly: true, rows: 7, name: "优化结果" });
    const status = element("p", "field-hint"); status.setAttribute("role", "status");
    const providerSelect = select(provider?.id || "", providers.map((entry) => [entry.id, entry.name]), (id) => {
      provider = providers.find((entry) => entry.id === id); model = provider?.models[0]?.id || "";
      modelSelect.replaceChildren(...(provider?.models || []).map((entry) => { const option = element("option", "", entry.name || entry.id); option.value = entry.id; return option; })); modelSelect.value = model;
      result.value = ""; adopt.disabled = true;
    }, "优化提供商");
    const modelSelect = select(model, (provider?.models || []).map((entry) => [entry.id, entry.name || entry.id]), (value) => { model = value; result.value = ""; adopt.disabled = true; }, "优化模型");
    const adopt = button("采用优化结果", () => {
      control.value = result.value; control.dispatchEvent(new Event("input", { bubbles: true })); panel.remove(); trigger?.focus({ preventScroll: true });
    }, { style: "primary" }); adopt.disabled = true;
    const optimize = button("开始优化", async () => {
      optimize.disabled = providerSelect.disabled = modelSelect.disabled = true; adopt.disabled = true; status.textContent = "正在优化，请稍候…";
      try {
        const response = await this.onOptimize({ provider: provider.id, model, text: original.value });
        if (!panel.isConnected) return;
        if (!response.text?.trim()) throw new Error("返回结果为空，请重试。");
        result.value = response.text;
        const tooLong = control.maxLength > 0 && response.text.length > control.maxLength;
        status.textContent = tooLong ? `结果超过 ${control.maxLength} 字限制，请重试。` : "对比原规则后，可采用此结果。采用后仍需保存动作与聚合。";
        adopt.disabled = tooLong;
      } catch (failure) { status.textContent = failure.message || "优化失败，请重试。"; }
      finally { optimize.disabled = providerSelect.disabled = modelSelect.disabled = false; }
    });
    optimize.disabled = !provider || !model || !original.value.trim();
    const selectors = element("div", "form-grid"); selectors.append(field("提供商", providerSelect), field("模型", modelSelect));
    const actions = element("div", "settings-row-tools"); actions.append(button("取消优化", () => { panel.remove(); trigger?.focus({ preventScroll: true }); }), adopt);
    panel.append(element("h3", "", "AI 规则优化"), element("p", "field-hint", "仅使用已保存的对话模型；原规则在采用前保持不变。"), selectors, field("原规则", original), optimize, status, field("结果预览", result), actions);
    parent.append(panel); panel.scrollIntoView({ block: "nearest" });
  }

  output(workflow) {
    const body = element("div", "section-body");
    const address = input(new URL(`/feeds/${encodeURIComponent(workflow.id)}.xml`, location.origin).href, null, { readOnly: true, name: "完整订阅地址" });
    const controls = element("div", "copy-control");
    const status = element("p", "field-hint"); status.setAttribute("role", "status");
    controls.append(address, button("复制地址", async () => {
      try { await navigator.clipboard.writeText(address.value); status.textContent = "已复制。"; }
      catch { address.focus(); address.select(); status.textContent = "已选中地址，请手动复制。"; }
    }));
    body.append(field("公开 RSS 输出地址", controls, { hint: "不需要令牌，可在外部阅读器订阅。" }), status, checkField("标题标注来源", workflow.source_title_prefix, (value) => { workflow.source_title_prefix = value; this.changed(); }), element("p", "field-hint", "保存聚合会生成或更新对应订阅；删除订阅不会删除此聚合。"));
    return this.fold("RSS 输出", body, workflow);
  }

  replaceSecret(provider) {
    const dialog = modal("替换密钥");
    const password = input("", null, { type: "password", name: "新 API 密钥", autocomplete: "new-password" });
    const actions = element("div", "dialog-actions");
    actions.append(button("取消", () => { password.value = ""; dialog.close(); }), button("更新到草稿", () => {
      if (password.value) this.pendingSecrets.set(provider.id, password.value);
      password.value = ""; dialog.close(); this.changed({ render: true });
    }, { style: "primary" }));
    dialog.append(field("新 API 密钥", password, { hint: "只接收新值。留空不改；保存配置后生效。" }), actions);
    dialog.addEventListener("close", () => { password.value = ""; }); dialog.showModal();
  }

  renderRuns(workflowID, target) {
    const workflow = this.draft.workflows.find((entry) => entry.id === workflowID);
    if (!workflow) { target.append(element("p", "field-hint", "此聚合已不存在。")); return; }
    const title = element("div", "settings-runs-heading");
    title.append(element("h2", "", `${workflow.title || workflow.id} · 运行记录`), button("返回配置", () => this.options.onRoute(`aggregations/${encodeURIComponent(workflow.id)}`)));
    const canvas = actionCanvas(workflow, { declarations: this.schemas.actions, providers: this.draft.ai.providers, describeAction: (type) => actionDescription(type, this.schemas.actions), labels: fieldLabels, onEditAction: (index) => { this.pendingAction = index; this.options.onRoute(`aggregations/${encodeURIComponent(workflow.id)}`); } });
    const hint = canvas.panel.querySelector(".canvas-body > .field-hint");
    if (hint) hint.textContent = "选择运行记录查看当时的动作快照；点击动作可返回配置编辑。";
    const records = runRecords(workflow.id, this.onRuns, (run, detail) => canvas.selectRun(run, detail), { persisted: this.savedWorkflowIds.has(workflow.id) });
    target.append(title, canvas.panel, records);
  }
}
