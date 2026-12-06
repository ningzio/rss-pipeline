import { runRecords } from "./runs.js?v=20261206.6";
import { actionCanvas } from "./canvas.js?v=20261206.6";

const svgNamespace = "http://www.w3.org/2000/svg";
const paths = {
  rss: ["M4 11a9 9 0 0 1 9 9", "M4 4a16 16 0 0 1 16 16", "M4 20h.01"],
  lock: ["M6 11h12v10H6z", "M8 11V7a4 4 0 1 1 8 0v4", "M12 15v2"],
  layers: ["m12 3 9 5-9 5-9-5 9-5Z", "m3 12 9 5 9-5", "m3 16 9 5 9-5"],
  route: ["M5 3h4v4H5z", "M15 17h4v4h-4z", "M7 7v7a5 5 0 0 0 5 5h3"],
  cpu: ["M6 6h12v12H6z", "M9 9h6v6H9z", "M9 3v3m6-3v3m-6 12v3m6-3v3M3 9h3m-3 6h3m12-6h3m-3 6h3"],
  code: ["m8 6-6 6 6 6m8-12 6 6-6 6", "m14 4-4 16"],
  refresh: ["M20 10a8 8 0 0 0-14-3L3 10m0-5v5h5", "M4 14a8 8 0 0 0 14 3l3-3m0 5v-5h-5"],
  plus: ["M12 5v14M5 12h14"],
  info: ["M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20Z", "M12 11v5m0-8h.01"],
  file: ["M5 3h9l5 5v13H5z", "M14 3v6h5", "M8 13h8m-8 4h6"],
  up: ["m5 12 7-7 7 7m-7-7v14"],
  down: ["m5 12 7 7 7-7m-7 7V5"],
  trash: ["M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13", "M10 10v6m4-6v6"],
  arrow: ["M9 18l6-6-6-6"],
  key: ["M14 3a6 6 0 0 1 5 9.3A6 6 0 0 1 13 15l-5 5H4v-4l5-5a6 6 0 0 1 5-8Z", "M16 7h.01"],
};

const actionLabels = {
  ai_filter: ["AI 筛选", "按规则决定是否收录条目"],
  full_text: ["抓取全文", "提取已启用全文抓取的来源正文"],
  ai_summary: ["AI 摘要", "生成摘要并附在正文之前"],
};

const fieldLabels = {
  criteria: "筛选规则",
  threshold: "丢弃阈值",
  max_input_chars: "最大输入字符数",
  lang: "摘要语言",
};

const protocols = [
  ["openai-chat", "OpenAI Chat Completions"],
  ["openai-responses", "OpenAI Responses"],
  ["anthropic", "Anthropic Messages"],
  ["gemini", "Gemini API"],
];
const secretName = (id) => `${id.toUpperCase().replaceAll("-", "_")}_API_KEY`;
let fieldId = 0;

function modal(title) {
  const dialog = element("dialog", "provider-dialog");
  const heading = element("div", "section-head");
  const caption = element("h2", "", title);
  caption.id = "provider-dialog-title";
  dialog.setAttribute("aria-labelledby", caption.id);
  heading.append(caption, button("关闭", () => dialog.close(), { style: "quiet" }));
  dialog.append(heading);
  dialog.addEventListener("close", () => dialog.remove());
  document.body.append(dialog);
  return dialog;
}

const units = { s: "秒", m: "分钟", h: "小时", d: "天" };

export function icon(name) {
  const svg = document.createElementNS(svgNamespace, "svg");
  for (const [key, value] of Object.entries({
    viewBox: "0 0 24 24",
    width: "16",
    height: "16",
    fill: "none",
    stroke: "currentColor",
    "stroke-width": "1.6",
    "stroke-linecap": "round",
    "stroke-linejoin": "round",
    "aria-hidden": "true",
    focusable: "false",
  })) svg.setAttribute(key, value);
  for (const d of paths[name] || []) {
    const path = document.createElementNS(svgNamespace, "path");
    path.setAttribute("d", d);
    svg.append(path);
  }
  return svg;
}

function element(tag, className = "", content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (content !== undefined) node.textContent = content;
  return node;
}

function button(title, handler, { style = "secondary", glyph, compact = false } = {}) {
  const node = element("button", `button button-${style}`);
  node.type = "button";
  if (glyph) node.append(icon(glyph));
  if (compact) {
    node.title = title;
    node.setAttribute("aria-label", title);
  } else {
    node.append(element("span", "", title));
  }
  node.addEventListener("click", handler);
  return node;
}

function input(value, onChange, options = {}) {
  const node = element(options.multiline ? "textarea" : "input", "form-input");
  if (!options.multiline) node.type = options.type || "text";
  node.value = value ?? "";
  node.spellcheck = false;
  node.autocomplete = options.autocomplete || "off";
  node.readOnly = Boolean(options.readOnly);
  if (options.name) node.setAttribute("aria-label", options.name);
  if (options.list) node.setAttribute("list", options.list);
  if (options.multiline) node.rows = options.rows || 3;
  for (const key of ["placeholder", "min", "max", "step"]) {
    if (options[key] !== undefined) node[key] = options[key];
  }
  if (onChange) {
    node.addEventListener("input", () => onChange(
      node.value && node.type === "number" ? node.valueAsNumber : node.value,
    ));
  }
  return node;
}

function select(value, options, onChange, name) {
  const node = element("select", "form-input");
  if (name) node.setAttribute("aria-label", name);
  for (const [key, label] of options) {
    const option = element("option", "", label);
    option.value = key;
    node.append(option);
  }
  node.value = value ?? "";
  node.addEventListener("change", () => onChange(node.value));
  return node;
}

function field(title, control, { wide = false, hint, path, tools } = {}) {
  const node = element(tools ? "div" : "label", wide ? "field field-wide" : "field");
  if (tools) {
    const heading = element("div", "prompt-field-head");
    const label = element("label", "field-label", title);
    control.id ||= `parameter-${++fieldId}`;
    label.htmlFor = control.id;
    heading.append(label, tools);
    node.append(heading, control);
  } else node.append(element("span", "field-label", title), control);
  if (hint) node.append(element("span", "field-hint", hint));
  if (path) node.dataset.configPath = path;
  return node;
}

function checkField(title, value, onChange, { path } = {}) {
  const node = element("label", "check-field");
  const control = element("input");
  control.type = "checkbox";
  control.checked = Boolean(value);
  control.addEventListener("change", () => onChange(control.checked));
  node.append(control, element("span", "", title));
  if (path) node.dataset.configPath = path;
  return node;
}

function section(title, body, action) {
  const panel = element("section", "panel section");
  const head = element("div", "section-head");
  const heading = element("h3");
  const glyphs = { "基本信息": "file", "订阅来源": "rss", "处理动作": "layers", "RSS 输出": "rss", "连接设置": "cpu", "模型目录": "layers", "引用此提供商的动作": "route" };
  if (glyphs[title]) heading.append(icon(glyphs[title]));
  heading.append(document.createTextNode(title));
  head.append(heading);
  if (action) head.append(action);
  panel.append(head, body);
  return panel;
}

function actionDescription(type, declarations = {}) {
  if (Object.hasOwn(actionLabels, type)) return actionLabels[type];
  const schema = declarations[type]?.schema;
  return [schema?.title || type, schema?.description || ""];
}


function setValue(object, key, value, optional = false) {
  if (optional && value === "") {
    delete object[key];
  } else {
    Object.defineProperty(object, key, { value, writable: true, configurable: true, enumerable: true });
  }
}

function jsonDisplay(value) {
  return typeof value === "string" ? value : JSON.stringify(value) ?? "";
}

function jsonValue(value) {
  try { return JSON.parse(value); } catch { return value; }
}

function schemaProperty(schema, property) {
  if (property.$ref?.startsWith("#/$defs/")) {
    return schema.$defs?.[property.$ref.slice(8)] || property;
  }
  const options = property.anyOf || property.oneOf;
  const shapes = options?.filter((item) => item.type !== "null");
  if (shapes?.length === 1) return { ...property, ...schemaProperty(schema, shapes[0]) };
  return property;
}

function schemaControl(value, property, required, onChange, multiline = false, key = "") {
  if (property.enum?.every((choice) => ["string", "number", "boolean"].includes(typeof choice))) {
    return select(
      value === undefined ? "" : String(property.enum.indexOf(value)),
      [["", required ? "请选择" : "使用默认值"], ...property.enum.map((choice, index) => [index, String(choice)])],
      (selected) => onChange(selected === "" ? "" : property.enum[Number(selected)]),
    );
  }
  if (property.type === "boolean") {
    return select(value === undefined ? "" : String(value),
      [["", required ? "请选择" : "使用默认值"], ["true", "开启"], ["false", "关闭"]],
      (selected) => onChange(selected === "" ? "" : selected === "true"));
  }
  const placeholder = property.default === undefined ? "" : String(property.default);
  if (property.type === "number" || property.type === "integer") {
    return input(value, onChange, {
      type: "number", placeholder: "", step: property.type === "integer" ? "1" : "any",
      min: property.minimum, max: property.maximum,
    });
  }
  if (property.type === "string") {
    if (key === "lang") {
      const listId = "summary-language-options";
      if (!document.getElementById(listId)) {
        const options = element("datalist");
        options.id = listId;
        for (const language of ["zh", "en", "ja"]) {
          const option = element("option");
          option.value = language;
          options.append(option);
        }
        document.body.append(options);
      }
      return input(value, onChange, { placeholder, multiline, list: listId });
    }
    return input(value, onChange, { placeholder, multiline });
  }
  return input(jsonDisplay(value), (text) => onChange(text === "" ? "" : jsonValue(text)),
    { multiline: true, placeholder: "JSON 值" });
}

export class VisualEditor {
  constructor({ onChange, onNavigate, onModels, onRuns, onOptimize }) {
    this.list = document.querySelector("#entity-list");
    this.heading = document.querySelector("#list-heading");
    this.form = document.querySelector("#detail");
    this.add = document.querySelector("#add-entity");
    this.onChange = onChange;
    this.onNavigate = onNavigate;
    this.onModels = onModels;
    this.onRuns = onRuns;
    this.onOptimize = onOptimize;
    this.savedProviders = [];
    this.pendingSecrets = new Map();
    this.providerStatus = new Map();
    this.selected = { workflow: 0, ai: 0 };
    this.savedWorkflowIds = new Set();
    this.draft = { workflows: [], ai: { providers: [] } };
    this.schemas = { actions: {}, ai_providers: [] };
    this.secrets = new Map();
    this.tab = "workflows";
    this.busy = false;
    this.add.addEventListener("click", () => this.tab === "ai" ? this.addProvider() : this.addWorkflow());
  }

  load(draft) {
    const ids = {
      workflow: this.draft.workflows[this.selected.workflow]?.id,
      ai: this.draft.ai.providers[this.selected.ai]?.id,
    };
    this.draft = draft;
    this.savedProviders = structuredClone(draft.ai.providers);
    this.savedWorkflowIds = new Set(draft.workflows.map((workflow) => workflow.id));
    this.pendingSecrets.clear();
    for (const [domain, choices] of [["workflow", draft.workflows], ["ai", draft.ai.providers]]) {
      const match = choices.findIndex((item) => item.id === ids[domain]);
      this.selected[domain] = match >= 0 ? match : Math.max(0, Math.min(this.selected[domain], choices.length - 1));
    }
    this.render();
  }

  setSchemas(schemas) { this.schemas = schemas; }

  setSecrets(statuses, providers = []) {
    this.providerStatus = new Map(providers.map((item) => [item.id, item.set]));
    this.secrets = new Map(statuses.map((item) => [item.name, Boolean(item.set)]));
    if (this.tab === "ai") this.render();
  }

  show(tab) {
    this.tab = tab;
    this.render();
  }

  setBusy(busy) {
    this.busy = busy;
    this.form.disabled = busy;
    this.add.disabled = busy;
    for (const control of this.list.querySelectorAll("button")) control.disabled = busy || control.dataset.locked === "true";
  }

  changed({ render = false, list = false } = {}) {
    if (render) this.render();
    else {
      if (list) this.renderList();
      this.canvas?.refresh();
    }
    this.onChange();
  }

  addWorkflow() {
    let index = this.draft.workflows.length + 1;
    while (this.draft.workflows.some((item) => item.id === `workflow-${index}`)) index++;
    this.selected.workflow = this.draft.workflows.length;
    this.draft.workflows.push({
      id: `workflow-${index}`, interval: "30m", keep_latest: 50,
      sources: [{ url: "" }], actions: [],
    });
    this.changed({ render: true });
    this.form.querySelector('[aria-label="工作流 ID"]')?.select();
  }

  removeWorkflow(workflow) {
    if (this.busy || !this.draft.workflows.includes(workflow)) return;
    const dialog = modal("删除工作流");
    dialog.classList.add("workflow-delete-dialog");
    const description = element("p", "", `确认删除工作流「${workflow.title || workflow.id}」？保存配置后生效，其订阅地址将失效。`);
    description.id = "workflow-delete-description";
    dialog.setAttribute("aria-describedby", description.id);
    const actions = element("div", "dialog-actions");
    const cancel = button("取消", () => dialog.close());
    cancel.autofocus = true;
    actions.append(cancel, button("确认删除", () => {
      const index = this.draft.workflows.indexOf(workflow);
      if (this.busy || index < 0) return;
      dialog.close();
      this.draft.workflows.splice(index, 1);
      if (index < this.selected.workflow) this.selected.workflow--;
      this.selected.workflow = Math.max(0, Math.min(this.selected.workflow, this.draft.workflows.length - 1));
      this.changed({ render: true });
      (this.list.querySelector('[aria-current="true"]') || this.form.querySelector("button"))?.focus();
    }, { style: "danger", glyph: "trash" }));
    dialog.append(description, actions);
    dialog.showModal();
    cancel.focus();
  }

  catalog(provider) {
    return this.schemas.ai_providers.find((entry) => entry.id === provider.builtin_id);
  }

  keyAvailable(provider) {
    return this.providerStatus.get(provider.id) || this.secrets.get(secretName(provider.id))
      || this.secrets.get(provider.legacy_api_key_env) || this.secrets.get(this.catalog(provider)?.key_env);
  }

  addProvider() {
    const dialog = modal("添加提供商");
    const tabs = element("div", "provider-tabs");
    tabs.setAttribute("role", "tablist");
    const body = element("div", "form-grid");
    const error = element("p", "field-error");
    error.setAttribute("role", "alert");
    let provider;
    let password = "";
    const uniqueID = (base) => {
      let id = base, count = 1;
      while (this.draft.ai.providers.some((entry) => secretName(entry.id) === secretName(id))) id = `${base}-${++count}`;
      return id;
    };
    const render = (source) => {
      const builtin = this.schemas.ai_providers[0];
      provider = source === "builtin"
        ? { id: uniqueID(builtin.id), name: builtin.name, source, builtin_id: builtin.id, models: [] }
        : { id: uniqueID("custom"), name: "", source, api_base: "", protocol: "openai-chat", models: [] };
      body.replaceChildren();
      for (const tab of tabs.children) tab.setAttribute("aria-selected", String(tab.dataset.source === source));
      if (source === "builtin") {
        body.append(field("提供商", select(provider.builtin_id,
          this.schemas.ai_providers.map((entry) => [entry.id, entry.name]), (id) => {
            const entry = this.schemas.ai_providers.find((item) => item.id === id);
            provider.builtin_id = id;
            provider.id = uniqueID(id);
            provider.name = entry.name;
            keyHint.textContent = `留空可使用环境变量 ${entry.key_env}`;
          }, "内置提供商"), { wide: true }));
      } else {
        body.append(
          field("Provider ID", input(provider.id, (value) => { provider.id = value; }, { name: "Provider ID" })),
          field("显示名称", input("", (value) => { provider.name = value; }, { name: "显示名称" })),
          field("API 地址", input("", (value) => { provider.api_base = value; }, { name: "API 地址", placeholder: "https://example.com/v1" })),
          field("API 协议", select(provider.protocol, protocols, (value) => { provider.protocol = value; }, "API 协议")),
        );
      }
      const key = input(password, (value) => { password = value; }, {
        type: "password", name: "API 密钥", autocomplete: "new-password", placeholder: "输入 API 密钥",
      });
      const keyField = field("API 密钥", key, { wide: true });
      const keyHint = element("span", "field-hint", source === "builtin"
        ? `留空可使用环境变量 ${builtin.key_env}` : "留空可使用 Provider ID 对应的密钥环境变量");
      keyField.append(keyHint);
      body.append(keyField);
    };
    for (const [source, title] of [["builtin", "第三方模型提供商"], ["custom", "自定义模型 API"]]) {
      const tab = button(title, () => render(source));
      tab.dataset.source = source;
      tab.setAttribute("role", "tab");
      tabs.append(tab);
    }
    const confirm = button("添加提供商", () => {
      if (!/^[a-z][a-z0-9_-]{0,63}$/.test(provider.id) || !provider.name.trim()
        || this.draft.ai.providers.some((entry) => secretName(entry.id) === secretName(provider.id))) {
        error.textContent = "请填写唯一的 Provider ID（小写字母开头）和显示名称。";
        return;
      }
      if (provider.source === "custom") {
        try {
          const url = new URL(provider.api_base);
          if (!["http:", "https:"].includes(url.protocol) || url.username || url.password || url.search || url.hash) throw new Error();
        } catch { error.textContent = "请填写有效的 HTTP 或 HTTPS API 地址。"; return; }
      }
      this.selected.ai = this.draft.ai.providers.length;
      this.draft.ai.providers.push(provider);
      if (password) this.pendingSecrets.set(provider.id, password);
      dialog.close();
      this.changed({ render: true });
    }, { style: "primary" });
    dialog.append(tabs, body, error, confirm);
    render("builtin");
    dialog.showModal();
  }

  references(id) {
    return this.draft.workflows.flatMap((workflow) => (workflow.actions || [])
      .filter((action) => action.ai_config?.provider === id || action.params?.detection_ai_config?.provider === id)
      .map((action) => ({ workflow: workflow.title || workflow.id, action: action.type })));
  }

  removeProvider(index) {
    const provider = this.draft.ai.providers[index];
    if (this.references(provider.id).length) return;
    this.pendingSecrets.delete(provider.id);
    this.draft.ai.providers.splice(index, 1);
    if (index < this.selected.ai) this.selected.ai--;
    this.selected.ai = Math.max(0, Math.min(this.selected.ai, this.draft.ai.providers.length - 1));
    this.changed({ render: true });
  }

  renderList() {
    const isAI = this.tab === "ai";
    const domain = isAI ? "ai" : "workflow";
    const selected = this.selected[domain];
    const choices = isAI ? this.draft.ai.providers : this.draft.workflows;
    this.heading.textContent = isAI ? "提供商" : "工作流";
    this.add.title = isAI ? "添加提供商" : "新建工作流";
    this.add.setAttribute("aria-label", this.add.title);
    this.list.replaceChildren();
    choices.forEach((entry, index) => {
      const listItem = element("li");
      const control = button("", () => {
        if (index === selected) return;
        this.selected[domain] = index;
        this.render();
        this.list.querySelector('[aria-current="true"]')?.focus();
      }, { style: "list" });
      control.disabled = this.busy;
      control.setAttribute("aria-current", String(index === selected));
      const info = element("span", "entity-info");
      const title = isAI ? entry.name : entry.title || entry.id;
      info.append(element("span", "entity-title", title || "未命名"));
      if (!isAI && entry.title && entry.id !== title) {
        info.append(element("code", "entity-id", entry.id));
      }
      const caption = isAI ? `${entry.source === "custom" ? "自定义" : this.catalog(entry)?.name || "内置"} · ${entry.models.length} 个模型` : `${entry.sources.length} 个来源 · ${entry.actions?.length || 0} 个动作`;
      info.append(element("span", "entity-caption", caption));
      control.replaceChildren(info, icon("arrow"));
      if (isAI) {
        control.setAttribute("aria-label", `编辑提供商 ${entry.name}`);
        const dot = element("span", `provider-status ${this.keyAvailable(entry) ? "available" : "missing"}`);
        dot.setAttribute("role", "img");
        dot.setAttribute("aria-label", this.keyAvailable(entry) ? "密钥可用" : "未配密钥");
        dot.title = dot.getAttribute("aria-label");
        info.querySelector(".entity-title").prepend(dot);
      }
      listItem.append(control);
      if (isAI) {
        listItem.classList.add("provider-list-item");
        const remove = button(`删除提供商 ${entry.name}`, () => this.removeProvider(index),
          { style: "icon", glyph: "trash", compact: true });
        remove.dataset.locked = String(this.references(entry.id).length > 0);
        remove.disabled = this.busy || remove.dataset.locked === "true";
        listItem.append(remove);
      } else {
        listItem.classList.add("workflow-list-item");
        const remove = button(`删除工作流 ${title}`, () => this.removeWorkflow(entry),
          { style: "danger", glyph: "trash", compact: true });
        remove.classList.add("workflow-delete");
        remove.disabled = this.busy;
        listItem.append(remove);
      }
      this.list.append(listItem);
    });
    if (!choices.length) {
      this.list.append(element("li", "list-empty", isAI ? "暂无提供商" : "暂无工作流"));
    }
  }

  render() {
    this.renderList();
    this.form.replaceChildren();
    this.canvas = null;
    if (this.tab === "ai") {
      const profile = this.draft.ai.providers[this.selected.ai];
      if (profile) this.form.append(this.provider(profile));
      else this.form.append(this.empty("还没有提供商", "添加提供商并选择模型后，即可用于工作流动作。", "添加提供商", () => this.addProvider()));
      return;
    }
    const workflow = this.draft.workflows[this.selected.workflow];
    if (!workflow) {
      this.form.append(this.empty("还没有工作流", "创建工作流后即可配置来源和处理动作。", "新建工作流", () => this.addWorkflow()));
    } else {
      const remove = button("删除工作流", () => this.removeWorkflow(workflow),
        { style: "danger", glyph: "trash" });
      const overview = this.overview(workflow.title || workflow.id, `/feeds/${workflow.id}.xml`, remove, true);
      const canvas = actionCanvas(workflow, {
        declarations: this.schemas.actions || {}, providers: this.draft.ai.providers,
        describeAction: (type) => actionDescription(type, this.schemas.actions), labels: fieldLabels,
        onEditAction: (index) => {
          const cards = this.form.querySelectorAll(".action-card");
          cards.forEach((card) => card.classList.remove("canvas-target"));
          const card = cards[index];
          if (!card) return;
          card.classList.add("canvas-target");
          card.focus({ preventScroll: true });
          card.scrollIntoView({ block: "center", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth" });
        },
      });
      this.canvas = canvas;
      this.form.append(
        overview,
        canvas.panel,
        this.workflowSettings(workflow, overview),
        this.sources(workflow),
        this.actions(workflow),
        this.output(workflow),
        runRecords(workflow.id, this.onRuns, (run, detail) => canvas.selectRun(run, detail),
          { persisted: this.savedWorkflowIds.has(workflow.id) }),
      );
      this.onNavigate(workflow.id, this.savedWorkflowIds.has(workflow.id));
    }
  }

  overview(title, note, action, code = false) {
    const heading = element("div", "overview");
    const text = element("div", "overview-text");
    text.append(element("h2", "", title || "未命名"));
    if (note) text.append(element(code ? "code" : "p", "overview-note", note));
    heading.append(text);
    if (action) heading.append(action);
    return heading;
  }

  empty(title, note, label, action) {
    const node = element("div", "panel empty-panel");
    node.append(element("h2", "", title), element("p", "", note),
      button(label, action, { glyph: "plus" }));
    return node;
  }

  workflowSettings(workflow, overview) {
    const body = element("div", "section-body form-grid identity-grid");
    const updateHeader = () => {
      overview.querySelector("h2").textContent = workflow.title || workflow.id || "未命名";
      overview.querySelector("code").textContent = `/feeds/${workflow.id}.xml`;
      const feedPath = this.form.querySelector('[aria-label="只读订阅路径"]');
      if (feedPath) feedPath.value = `/feeds/${workflow.id}.xml`;
      this.changed({ list: true });
    };
    const id = input(workflow.id, (value) => { workflow.id = value; updateHeader(); }, { name: "工作流 ID" });
    const title = input(workflow.title, (value) => { setValue(workflow, "title", value, true); updateHeader(); });
    const interval = element("div", "interval-control");
    let [, amount = "", unit = "m"] = /^(\d+)([smhd])$/.exec(workflow.interval) || [];
    const updateInterval = () => {
      workflow.interval = `${amount}${unit}`;
      this.changed();
    };
    interval.append(
      input(amount, (value) => { amount = value; updateInterval(); },
        { type: "number", min: 1, name: "轮询间隔数值" }),
      select(unit, Object.entries(units), (value) => { unit = value; updateInterval(); }, "轮询间隔单位"),
    );
    const intervalField = element("div", "field");
    intervalField.append(element("span", "field-label", "轮询间隔"), interval);
    const path = `workflows.${this.selected.workflow}`;
    intervalField.dataset.configPath = `${path}.interval`;
    body.append(field("工作流 ID", id, { path: `${path}.id` }),
      field("显示名称", title, { path: `${path}.title` }), intervalField);
    return section("基本信息", body);
  }

  sources(workflow) {
    const list = element("div", "section-body card-list");
    for (const [index, source] of workflow.sources.entries()) {
      const card = element("div", "panel source-card");
      const url = input(source.url, (value) => { source.url = value; this.changed(); },
        { type: "url", name: `来源 ${index + 1} URL`, placeholder: "https://example.com/feed.xml" });
      const id = input(source.id, (value) => { setValue(source, "id", value, true); this.changed(); },
        { name: `来源 ${index + 1} ID`, placeholder: "可选" });
      const label = input(source.label, (value) => { setValue(source, "label", value, true); this.changed(); },
        { name: `来源 ${index + 1} 显示名`, placeholder: "可选，默认使用源标题" });
      const remove = button(`移除来源 ${index + 1}`, () => {
        workflow.sources.splice(index, 1);
        this.changed({ render: true });
      }, { glyph: "trash", compact: true, style: "icon" });
      const path = `workflows.${this.selected.workflow}.sources.${index}`;
      card.append(field("RSS / Atom URL", url, { path: `${path}.url` }),
        field("来源 ID", id, { path: `${path}.id` }),
        field("显示名", label, { path: `${path}.label` }),
        checkField("允许抓取全文", source.full_text, (value) => {
          source.full_text = value;
          this.changed();
        }, { path: `${path}.full_text` }), remove);
      list.append(card);
    }
    if (!workflow.sources.length) list.append(element("p", "empty-note", "至少添加一个订阅来源。"));
    const add = button("添加来源", () => {
      workflow.sources.push({ url: "" });
      this.changed({ render: true });
      this.form.querySelector(`[aria-label="来源 ${workflow.sources.length} URL"]`)?.focus();
    }, { glyph: "plus" });
    return section("订阅来源", list, add);
  }

  output(workflow) {
    const body = element("div", "section-body form-grid");
    const tokenField = field("订阅令牌引用名", input(workflow.token_env, (value) => {
      setValue(workflow, "token_env", value, true);
      this.changed();
    }), {
      path: `workflows.${this.selected.workflow}.token_env`,
      hint: "可留空。留空则订阅地址不需要令牌；填写后订阅时必须带 ?token=。",
    });
    const address = input("", null, {
      name: "完整订阅地址", readOnly: true, placeholder: "正在获取订阅地址…",
    });
    address.dataset.workflowId = workflow.id;
    const copyStatus = element("span", "field-hint");
    copyStatus.dataset.feedUrlStatus = "";
    copyStatus.setAttribute("role", "status");
    copyStatus.setAttribute("aria-live", "polite");
    const addressControl = element("div", "copy-control");
    const copy = button("复制", async () => {
      if (!address.value) return;
      try {
        if (!navigator.clipboard?.writeText) throw new Error("剪贴板不可用");
        await navigator.clipboard.writeText(address.value);
        copyStatus.textContent = "已复制";
      } catch {
        address.focus();
        address.select();
        copyStatus.textContent = "已选中地址，请复制";
      }
    });
    addressControl.append(address, copy);
    const addressField = element("div", "field field-wide");
    addressField.append(element("span", "field-label", "完整订阅地址"), addressControl, copyStatus);
    body.append(
      field("保留条数", input(workflow.keep_latest, (value) => {
        setValue(workflow, "keep_latest", value, true);
        this.changed();
      }, { type: "number", min: 1, max: 1000, placeholder: "50" }),
        { path: `workflows.${this.selected.workflow}.keep_latest` }),
      tokenField,
      checkField("标题标注来源", workflow.source_title_prefix, (value) => {
        workflow.source_title_prefix = value;
        this.changed();
      }, { path: `workflows.${this.selected.workflow}.source_title_prefix` }),
      addressField,
    );
    return section("RSS 输出", body);
  }

  actions(workflow) {
    const body = element("div", "section-body");
    const list = element("ol", "action-list");
    const actions = workflow.actions || [];
    const declarations = this.schemas.actions || {};
    body.append(element("p", "field-hint", "动作按从上到下的顺序执行。"), list);
    const add = select("", [["", "添加动作"], ...Object.keys(declarations).map(
      (type) => [type, actionDescription(type, declarations)[0]],
    )], (type) => {
      if (!type) return;
      if (!workflow.actions) workflow.actions = actions;
      const action = { type, params: {} };
      const schema = declarations[type].schema || {};
      for (const [key, rawProperty] of Object.entries(schema.properties || {})) {
        const property = schemaProperty(schema, rawProperty);
        if (property.format === "multiline" && typeof property.default === "string") {
          action.params[key] = property.default;
        }
      }
      const matching = this.draft.ai.providers.filter((provider) => provider.models.length);
      if (declarations[type].requires && matching.length === 1) {
        action.ai_config = { provider: matching[0].id, model: matching[0].models[0].id };
      }
      actions.push(action);
      this.changed({ render: true });
    }, "添加动作");
    add.classList.add("action-picker");
    if (!actions.length) {
      list.append(element("li", "empty-note", "还没有处理动作。"));
    }
    actions.forEach((action, index) => {
      const declaration = Object.hasOwn(declarations, action.type) ? declarations[action.type] : null;
      const [title, description] = actionDescription(action.type, declarations);
      const card = element("li", "panel action-card");
      card.tabIndex = -1;
      const heading = element("div", "action-head");
      const spelling = element("div", "action-label");
      spelling.append(element("strong", "", title), element("code", "", action.type));
      if (description) spelling.append(element("small", "", description));
      const controls = element("div", "action-controls");
      const move = (target, glyph) => {
        [actions[index], actions[target]] = [actions[target], actions[index]];
        this.changed({ render: true });
        const reordered = this.form.querySelectorAll(".action-card")[target];
        const directions = Array.from(reordered.querySelectorAll("button"));
        directions.find((node) => !node.disabled && node.dataset.direction === glyph)?.focus();
      };
      const up = button(`上移 ${title}`, () => move(index - 1, "up"),
        { style: "icon", glyph: "up", compact: true });
      const down = button(`下移 ${title}`, () => move(index + 1, "down"),
        { style: "icon", glyph: "down", compact: true });
      up.disabled = index === 0;
      down.disabled = index === actions.length - 1;
      up.dataset.direction = "up";
      down.dataset.direction = "down";
      controls.append(up, down, button(`移除 ${title}`, () => {
        actions.splice(index, 1);
        this.changed({ render: true });
      }, { style: "icon", glyph: "trash", compact: true }));
      heading.append(element("span", "action-order", String(index + 1).padStart(2, "0")), spelling, controls);
      card.append(heading);
      const path = `workflows.${this.selected.workflow}.actions.${index}`;
      const params = action.params || {};
      const updateParam = (key, value, optional) => {
        if (!action.params) action.params = params;
        setValue(params, key, value, optional);
        this.changed();
      };

      if (declaration?.requires) {
        const choices = this.draft.ai.providers;
        const provider = choices.find((entry) => entry.id === action.ai_config?.provider);
        const grid = element("div", "form-grid action-dependency");
        grid.append(field("提供商", select(provider?.id || "", [
          ["", choices.length ? "请选择提供商" : "请先添加提供商"],
          ...choices.map((entry) => [entry.id, entry.name]),
        ], (id) => {
          const selected = choices.find((entry) => entry.id === id);
          if (selected) action.ai_config = { provider: id, model: selected.models[0]?.id || "" };
          else delete action.ai_config;
          this.changed({ render: true });
        }, "动作提供商"), { path: `${path}.ai_config.provider` }));
        const models = provider?.models || [];
        grid.append(field("模型", select(action.ai_config?.model || "", [
          ["", models.length ? "请选择模型" : "请先在提供商中添加模型"],
          ...models.map((model) => [model.id, model.name || model.id]),
        ], (id) => {
          action.ai_config.model = id;
          this.changed();
        }, "动作模型"), { path: `${path}.ai_config.model`,
          hint: declaration.requires === "decision" ? "请选择支持 Decisions 接口的决策模型。" : undefined }));
        grid.querySelector('[aria-label="动作模型"]').disabled = !provider;
        card.append(grid);
      }

      if (declaration) {
        const schema = declaration.schema || {};
        const properties = Object.entries(schema.properties || {});
        if (properties.length) {
          const grid = element("div", "form-grid action-fields");
          for (const [key, rawProperty] of properties) {
            const property = schemaProperty(schema, rawProperty);
            if (property["x-enabled-by"] && !params[property["x-enabled-by"]]) continue;
            if (property["x-ai-reference"]) {
              const nonChat = new RegExp(this.schemas.non_chat_model_pattern, "i");
              const choices = this.draft.ai.providers.map((provider) => ({
                ...provider, models: provider.models.filter((model) => !nonChat.test(model.id)),
              })).filter((provider) => provider.models.length);
              const reference = params[key];
              const provider = choices.find((entry) => entry.id === reference?.provider);
              const models = provider?.models || [];
              grid.append(field("检测提供商", select(provider?.id || "", [
                ["", "沿用翻译模型"], ...choices.map((entry) => [entry.id, entry.name]),
              ], (id) => {
                const selected = choices.find((entry) => entry.id === id);
                updateParam(key, selected ? { provider: id, model: selected.models[0]?.id || "" } : "", true);
                this.changed({ render: true });
              }, "检测提供商"), { path: `${path}.params.${key}.provider`, hint: property.description }));
              const model = select(reference?.model || "", [
                ["", provider ? "请选择模型" : "沿用翻译模型"],
                ...models.map((entry) => [entry.id, entry.name || entry.id]),
              ], (id) => updateParam(key, { provider: provider.id, model: id }), "检测模型");
              model.disabled = !provider;
              grid.append(field("检测模型", model, { path: `${path}.params.${key}.model` }));
              continue;
            }
            const required = schema.required?.includes(key);
            const multiline = property.format === "multiline" || ["array", "object"].includes(property.type);
            const assist = multiline && property.type === "string" && property["x-prompt-assist"];
            const getHint = () => [
              property.description,
              key === "threshold" ? "0–1 之间的小数。" : undefined,
              params[key] === undefined && ["number", "integer"].includes(property.type)
                && property.default !== undefined
                ? `未设置（默认 ${property.default}）`
                : undefined,
            ].filter(Boolean).join(" ");
            let parameterField;
            const value = params[key] === undefined && property.format === "multiline"
              ? property.default : params[key];
            const control = schemaControl(value, property, required, (value) => {
              updateParam(key, value, !required && !assist);
              if (properties.some(([, item]) => item["x-enabled-by"] === key)) {
                this.changed({ render: true });
                return;
              }
              const hint = parameterField.querySelector(".field-hint");
              const text = getHint();
              if (text && hint) hint.textContent = text;
              else if (text) parameterField.append(element("span", "field-hint", text));
              else hint?.remove();
            }, multiline, key);
            control.setAttribute("aria-label", (Object.hasOwn(fieldLabels, key) ? fieldLabels[key] : property.title) || key);
            if (assist) control.rows = 8;
            if (property.type === "string" && property.maxLength) control.maxLength = property.maxLength;
            parameterField = field(
              (Object.hasOwn(fieldLabels, key) ? fieldLabels[key] : property.title) || key,
              control,
              { wide: multiline, hint: getHint() || undefined, path: `${path}.params.${key}`,
                tools: assist ? this.promptTools(control, property, action.ai_config) : undefined },
            );
            grid.append(parameterField);
          }
          card.append(grid);
        }
      } else {
        card.append(this.unknownFields(action, params, updateParam));
      }
      list.append(card);
    });
    return section("处理动作", body, add);
  }

  promptTools(control, property, preferred) {
    const tools = element("div", "prompt-tools");
    const optimize = button("AI 优化", () => this.optimizePrompt(control, preferred), { style: "quiet" });
    let reset;
    if (typeof property.default === "string") {
      reset = button("恢复默认", () => {
        control.value = property.default;
        control.dispatchEvent(new Event("input", { bubbles: true }));
      }, { style: "quiet" });
      tools.append(reset);
    }
    const update = () => {
      optimize.disabled = !control.value.trim();
      if (reset) reset.disabled = control.value === property.default;
    };
    control.addEventListener("input", update);
    update();
    tools.append(optimize);
    return tools;
  }

  optimizePrompt(control, preferred) {
    const original = control.value;
    const nonChat = new RegExp(this.schemas.non_chat_model_pattern, "i");
    const providers = this.savedProviders.map((provider) => ({
      ...provider, models: provider.models.filter((model) => !nonChat.test(model.id)),
    })).filter((provider) => provider.models.length);
    let provider = providers.find((entry) => entry.id === preferred?.provider) || providers[0];
    let model = (provider && provider.id === preferred?.provider
      && provider.models.find((entry) => entry.id === preferred.model)?.id)
      || provider?.models[0]?.id || "";
    const dialog = modal("AI 优化");
    dialog.classList.add("prompt-assist-dialog");
    const description = element("p", "field-hint", "保留原意与语言，只整理表达和结构。使用已保存的提供商与模型；采用后仍需保存配置。");
    const selectors = element("div", "form-grid");
    const status = element("p", "field-hint");
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    const preview = input("", null, { multiline: true, rows: 9, readOnly: true, name: "优化结果", placeholder: "优化后的规则将在这里预览" });
    const output = field("结果预览", preview);
    const actions = element("div", "dialog-actions");
    let loading = false;
    let controller;
    const clear = () => { preview.value = ""; status.textContent = ""; update(); };
    const providerSelect = select(provider?.id || "", providers.length
      ? providers.map((entry) => [entry.id, entry.name]) : [["", "暂无可用提供商"]], (id) => {
      provider = providers.find((entry) => entry.id === id);
      model = provider?.models[0]?.id || "";
      modelSelect.replaceChildren(...(provider?.models || []).map((entry) => {
        const option = element("option", "", entry.name || entry.id);
        option.value = entry.id;
        return option;
      }));
      modelSelect.value = model;
      clear();
    }, "优化提供商");
    const modelSelect = select(model, provider?.models.map((entry) => [entry.id, entry.name || entry.id])
      || [["", "暂无可用模型"]], (id) => { model = id; clear(); }, "优化模型");
    const adopt = button("采用", () => {
      if (adopt.disabled || this.busy || !control.isConnected) return;
      control.value = preview.value;
      control.dispatchEvent(new Event("input", { bubbles: true }));
      dialog.close();
    }, { style: "primary" });
    const optimize = button("优化", async () => {
      if (loading || !provider || !model) return;
      loading = true;
      preview.value = "";
      status.className = "field-hint";
      status.textContent = "正在优化，请稍候…";
      controller = new AbortController();
      update();
      try {
        const result = await this.onOptimize({ provider: provider.id, model, text: original }, controller.signal);
        if (!dialog.open) return;
        if (typeof result.text !== "string" || !result.text.trim()) throw new Error("模型返回空文本，请重试或更换模型。");
        preview.value = result.text;
        status.textContent = preview.maxLength > 0 && result.text.length > preview.maxLength
          ? `优化结果超过此参数的 ${preview.maxLength} 字限制，请重试。`
          : "优化完成。确认后点击「采用」替换原文。";
      } catch (error) {
        if (!dialog.open) return;
        status.className = "field-error";
        status.textContent = error.message || "无法连接优化服务，请重试。";
      } finally {
        loading = false;
        if (dialog.open) update();
      }
    });
    const update = () => {
      providerSelect.disabled = loading || !providers.length;
      modelSelect.disabled = loading || !provider;
      optimize.disabled = loading || !model || !original.trim();
      optimize.textContent = loading ? "优化中…" : "优化";
      output.setAttribute("aria-busy", String(loading));
      adopt.disabled = loading || !preview.value.trim()
        || (preview.maxLength > 0 && preview.value.length > preview.maxLength);
    };
    if (control.maxLength > 0) preview.maxLength = control.maxLength;
    selectors.append(field("提供商", providerSelect), field("模型", modelSelect));
    actions.append(button("取消", () => dialog.close()), adopt);
    dialog.append(description, selectors, optimize, status, output, actions);
    dialog.addEventListener("close", () => controller?.abort());
    if (!providers.length) status.textContent = "请先在 AI 配置中保存支持对话生成的模型，专用决策等模型不可用于优化。";
    update();
    dialog.showModal();
  }

  unknownFields(action, params, updateParam) {
    const block = element("div", "generic-fields");
    const add = button("添加参数", () => {
      let ordinal = 1;
      while (Object.hasOwn(params, `param_${ordinal}`)) ordinal++;
      updateParam(`param_${ordinal}`, "", false);
      this.changed({ render: true });
    }, { style: "quiet", glyph: "plus" });
    const caption = element("div", "generic-caption");
    caption.append(element("p", "field-hint", "通用参数支持文本和 JSON 值。"), add);
    block.append(caption);
    for (const [key, value] of Object.entries(params)) {
      const row = element("div", "generic-row");
      let currentKey = key;
      const name = input(key, null, { name: "参数名" });
      name.addEventListener("change", () => {
        const next = name.value.trim();
        if (!next || (next !== currentKey && Object.hasOwn(params, next))) {
          name.value = currentKey;
          return;
        }
        if (next !== currentKey) {
          setValue(params, next, params[currentKey]);
          delete params[currentKey];
          currentKey = next;
          this.changed();
        }
      });
      const editor = input(JSON.stringify(value), (text) => {
        updateParam(currentKey, jsonValue(text), false);
      }, { name: "参数值" });
      row.append(name, editor, button(`移除参数 ${key}`, () => {
        delete action.params[currentKey];
        this.changed({ render: true });
      }, { style: "icon", glyph: "trash", compact: true }));
      block.append(row);
    }
    return block;
  }

  provider(provider) {
    const references = this.references(provider.id);
    const block = document.createDocumentFragment();
    const remove = button("删除提供商", () => this.removeProvider(this.selected.ai),
      { style: "quiet", glyph: "trash" });
    remove.disabled = references.length > 0;
    if (references.length) remove.title = "此提供商仍被动作引用";
    const overview = this.overview(provider.name, provider.source === "custom" ? "自定义模型 API" : this.catalog(provider)?.name, remove);
    const body = element("div", "section-body form-grid");
    const set = (key, value, optional = false) => { setValue(provider, key, value, optional); this.changed(); };
    const path = `ai.providers.${this.selected.ai}`;
    body.append(
      field("Provider ID", input(provider.id, (value) => { set("id", value); this.renderList(); },
        { name: "Provider ID", readOnly: true }), { path: `${path}.id` }),
      field("显示名称", input(provider.name, (value) => {
        set("name", value); overview.querySelector("h2").textContent = value; this.renderList();
      }, { name: "显示名称" }), { path: `${path}.name` }),
      field("API 地址", input(provider.api_base, (value) => set("api_base", value, true), {
        name: "API 地址", placeholder: this.catalog(provider)?.api_base || "https://example.com/v1",
      }), { path: `${path}.api_base`, hint: provider.source === "builtin" ? "留空使用提供商默认地址" : undefined }),
    );
    if (provider.source === "custom") {
      body.append(field("API 协议", select(provider.protocol, protocols, (value) => set("protocol", value), "API 协议"), { path: `${path}.protocol` }));
    }
    const password = input(this.pendingSecrets.get(provider.id) || "", (value) => {
      if (value) this.pendingSecrets.set(provider.id, value);
      else this.pendingSecrets.delete(provider.id);
      this.changed();
    }, { type: "password", name: "API 密钥", autocomplete: "new-password",
      placeholder: this.keyAvailable(provider) ? "已配置，留空不修改" : "输入 API 密钥" });
    const env = this.catalog(provider)?.key_env || secretName(provider.id);
    body.append(field("API 密钥", password, { wide: true,
      hint: `保存时更新密钥；留空可使用环境变量 ${env}。${provider.legacy_api_key_env ? `原密钥引用 ${provider.legacy_api_key_env} 仍可使用。` : ""}` }));
    block.append(overview, section("连接设置", body), this.modelSection(provider));
    if (references.length) {
      const list = element("ul", "section-body reference-list");
      for (const reference of references) {
        const item = element("li");
        item.append(element("span", "", reference.workflow), element("code", "", reference.action));
        list.append(item);
      }
      block.append(section("引用此提供商的动作", list));
    }
    return block;
  }

  requiredModels(provider) {
    return new Set(this.draft.workflows.flatMap((workflow) => workflow.actions || [])
      .flatMap((action) => [action.ai_config, action.params?.detection_ai_config])
      .filter((reference) => reference?.provider === provider.id).map((reference) => reference.model));
  }

  modelSection(provider) {
    const body = element("div", "section-body model-catalog");
    const tools = element("div", "model-tools");
    const status = element("p", "field-hint");
    status.setAttribute("role", "status");
    const fetch = button("获取可用模型", async () => {
      fetch.disabled = true;
      status.textContent = "正在获取模型…";
      try {
        const models = await this.onModels(provider, this.pendingSecrets.get(provider.id));
        if (!this.draft.ai.providers.includes(provider)) return;
        status.textContent = models.length ? `获取到 ${models.length} 个模型` : "服务未返回模型，可手动添加。";
        if (models.length) this.chooseModels(provider, models);
      } catch (error) {
        status.textContent = error.details?.length
          ? error.details.map((issue) => typeof issue === "string" ? issue : issue.msg || "连接设置无效").join("；")
          : error.message || "无法获取模型，请手动添加。";
      }
      finally { fetch.disabled = this.busy; }
    }, { glyph: "refresh" });
    tools.append(fetch, button("添加模型", () => {
      provider.models.push({ id: "", name: "" });
      this.changed({ render: true });
      this.form.querySelectorAll('[aria-label="模型 ID"]').item(provider.models.length - 1)?.focus();
    }, { glyph: "plus" }));
    const defaults = this.catalog(provider)?.default_models || [];
    if (defaults.length) tools.append(button("恢复默认模型", () => {
      const required = this.requiredModels(provider);
      provider.models = [...defaults.map((model) => ({ ...model })), ...provider.models.filter((model) => required.has(model.id) && !defaults.some((entry) => entry.id === model.id))];
      this.changed({ render: true });
    }));
    body.append(tools, status);
    if (!provider.models.length) body.append(element("p", "empty-note", "还没有模型。获取可用模型，或手动添加模型 ID。"));
    const required = this.requiredModels(provider);
    provider.models.forEach((model, index) => {
      const row = element("div", "model-row");
      const path = `ai.providers.${this.selected.ai}.models.${index}`;
      const remove = button(`删除模型 ${model.id}`, () => {
        provider.models.splice(index, 1);
        this.changed({ render: true });
      }, { style: "icon", glyph: "trash", compact: true });
      remove.disabled = required.has(model.id);
      if (remove.disabled) remove.title = "此模型仍被动作引用";
      row.append(
        field("模型 ID", input(model.id, (value) => { model.id = value; this.changed(); }, { name: "模型 ID", readOnly: required.has(model.id) }), { path: `${path}.id` }),
        field("显示名称", input(model.name, (value) => { setValue(model, "name", value, true); this.changed(); }, { name: "模型显示名称", placeholder: model.id }), { path: `${path}.name` }), remove,
      );
      body.append(row);
    });
    return section("模型目录", body);
  }

  chooseModels(provider, fetched) {
    const dialog = modal("选择模型");
    const models = new Map(fetched.map((model) => [model.id, model]));
    for (const model of provider.models) if (model.id) models.set(model.id, model);
    const selected = new Set(provider.models.map((model) => model.id));
    const required = this.requiredModels(provider);
    const tools = element("div", "model-tools");
    const list = element("div", "model-options");
    const count = element("p", "field-hint");
    count.setAttribute("role", "status");
    let search = "";
    const filtered = () => [...models.values()].filter((model) => `${model.id} ${model.name || ""}`.toLowerCase().includes(search));
    const render = () => {
      list.replaceChildren();
      count.textContent = `已选择 ${selected.size} / ${models.size} 个模型`;
      for (const model of filtered()) {
        const row = element("label", "model-option");
        const check = element("input");
        check.type = "checkbox";
        check.checked = selected.has(model.id);
        check.disabled = required.has(model.id);
        check.addEventListener("change", () => {
          if (check.checked) selected.add(model.id); else selected.delete(model.id);
          count.textContent = `已选择 ${selected.size} / ${models.size} 个模型`;
        });
        const label = element("span");
        label.append(element("strong", "", model.name || model.id), element("code", "", model.id));
        row.append(check, label);
        list.append(row);
      }
    };
    tools.append(input("", (value) => { search = value.toLowerCase(); render(); }, { name: "搜索模型", placeholder: "搜索模型" }),
      button("全选", () => { for (const model of filtered()) selected.add(model.id); render(); }),
      button("取消选择", () => { for (const model of filtered()) if (!required.has(model.id)) selected.delete(model.id); render(); }));
    dialog.append(tools, count, list, button("确认选择", () => {
      provider.models = [...models.values()].filter((model) => selected.has(model.id));
      dialog.close();
      this.changed({ render: true });
    }, { style: "primary" }));
    render();
    dialog.showModal();
  }

  showIssues(issues) {
    const messages = issues.map((issue) => {
      if (typeof issue === "string") return issue;
      const location = issue.path || issue.loc;
      const name = Array.isArray(location) ? location.join(".") : location || "";
      return [name, issue.message || issue.msg].filter(Boolean).join(" · ");
    });
    const workflow = this.draft.workflows[this.selected.workflow];
    this.form.querySelectorAll("[data-config-path]").forEach((field, index) => {
      field.querySelector(".field-error")?.remove();
      const controls = field.querySelectorAll("input, select, textarea");
      const path = field.dataset.configPath;
      const withID = workflow?.id && path.startsWith("workflows.")
        ? path.replace(/^workflows\.\d+/, `workflows.${workflow.id}`)
        : path;
      const issue = messages.find((message) => [path, withID].some(
        (loc) => message.startsWith(`${loc} ·`) || message.includes(` ${loc} `),
      ));
      for (const control of controls) {
        if (issue) control.setAttribute("aria-invalid", "true");
        else {
          control.removeAttribute("aria-invalid");
          control.removeAttribute("aria-describedby");
        }
      }
      if (issue) {
        const id = `config-issue-${index}`;
        const description = element("span", "field-error", issue.split(" · ").slice(1).join(" · ") || issue);
        description.id = id;
        field.append(description);
        for (const control of controls) control.setAttribute("aria-describedby", id);
      }
    });
  }
}
