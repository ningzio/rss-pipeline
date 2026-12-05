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

const kinds = {
  chat: "对话",
  decision: "决策",
  embedding: "嵌入",
  image: "图像",
};

const providers = {
  "openai-compatible": "OpenAI 兼容",
  "gemini-decisions": "Gemini Decisions",
};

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

function field(title, control, { wide = false, hint, path } = {}) {
  const node = element("label", wide ? "field field-wide" : "field");
  node.append(element("span", "field-label", title), control);
  if (hint) node.append(element("span", "field-hint", hint));
  if (path) node.dataset.configPath = path;
  return node;
}

function section(title, body, action) {
  const panel = element("section", "panel section");
  const head = element("div", "section-head");
  head.append(element("h3", "", title));
  if (action) head.append(action);
  panel.append(head, body);
  return panel;
}

function actionDescription(type) {
  return Object.hasOwn(actionLabels, type) ? actionLabels[type] : [type, ""];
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
  constructor({ onChange, onNavigate, onSecret }) {
    this.list = document.querySelector("#entity-list");
    this.heading = document.querySelector("#list-heading");
    this.form = document.querySelector("#detail");
    this.add = document.querySelector("#add-entity");
    this.onChange = onChange;
    this.onNavigate = onNavigate;
    this.onSecret = onSecret;
    this.selected = { workflow: 0, ai: 0 };
    this.draft = { workflows: [], ai: { configs: [] } };
    this.schemas = { actions: {}, ai_kinds: [] };
    this.secrets = new Map();
    this.tab = "workflows";
    this.busy = false;
    this.add.addEventListener("click", () => this.tab === "ai" ? this.addProfile() : this.addWorkflow());
  }

  load(draft) {
    const ids = {
      workflow: this.draft.workflows[this.selected.workflow]?.id,
      ai: this.draft.ai.configs[this.selected.ai]?.id,
    };
    this.draft = draft;
    for (const [domain, choices] of [["workflow", draft.workflows], ["ai", draft.ai.configs]]) {
      const match = choices.findIndex((item) => item.id === ids[domain]);
      this.selected[domain] = match >= 0 ? match : Math.max(0, Math.min(this.selected[domain], choices.length - 1));
    }
    this.render();
  }

  setSchemas(schemas) { this.schemas = schemas; }

  setSecrets(statuses) {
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
    for (const control of this.list.querySelectorAll("button")) control.disabled = busy;
  }

  changed({ render = false, list = false } = {}) {
    if (render) this.render();
    else if (list) this.renderList();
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

  addProfile() {
    let index = this.draft.ai.configs.length + 1;
    while (this.draft.ai.configs.some((item) => item.id === `ai-${index}`)) index++;
    this.selected.ai = this.draft.ai.configs.length;
    this.draft.ai.configs.push({
      id: `ai-${index}`, kind: "chat", provider: "openai-compatible",
      api_key_env: `AI_${index}_API_KEY`, model: "",
    });
    this.changed({ render: true });
    this.form.querySelector('[aria-label="配置 ID"]')?.select();
  }

  references(id) {
    return this.draft.workflows.flatMap((workflow) => (workflow.actions || [])
      .filter((action) => action.ai_config === id)
      .map((action) => ({ workflow: workflow.title || workflow.id, action: action.type })));
  }

  renderList() {
    const isAI = this.tab === "ai";
    const domain = isAI ? "ai" : "workflow";
    const selected = this.selected[domain];
    const choices = isAI ? this.draft.ai.configs : this.draft.workflows;
    this.heading.textContent = isAI ? "AI 条目" : "工作流";
    this.add.title = isAI ? "新建 AI 配置" : "新建工作流";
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
      const title = isAI ? entry.id : entry.title || entry.id;
      info.append(element("span", "entity-title", title || "未命名"));
      if (!isAI && entry.title && entry.id !== title) {
        info.append(element("code", "entity-id", entry.id));
      }
      const caption = isAI ? (kinds[entry.kind] || entry.kind) : `${entry.sources.length} 个来源 · ${entry.actions?.length || 0} 个动作`;
      info.append(element("span", "entity-caption", caption));
      control.replaceChildren(info, icon("arrow"));
      listItem.append(control);
      this.list.append(listItem);
    });
    if (!choices.length) {
      this.list.append(element("li", "list-empty", isAI ? "暂无 AI 条目" : "暂无工作流"));
    }
  }

  render() {
    this.renderList();
    this.form.replaceChildren();
    if (this.tab === "ai") {
      const profile = this.draft.ai.configs[this.selected.ai];
      if (profile) this.form.append(this.profile(profile));
      else this.form.append(this.empty("还没有 AI 条目", "新建 AI 配置后，动作链可以按能力引用它。", "新建 AI 配置", () => this.addProfile()));
      return;
    }
    const workflow = this.draft.workflows[this.selected.workflow];
    if (!workflow) {
      this.form.append(this.empty("还没有工作流", "创建工作流后即可配置来源和处理动作。", "新建工作流", () => this.addWorkflow()));
    } else {
      const remove = button("删除工作流", () => {
        this.draft.workflows.splice(this.selected.workflow, 1);
        this.selected.workflow = Math.max(0, Math.min(this.selected.workflow, this.draft.workflows.length - 1));
        this.changed({ render: true });
      }, { style: "quiet", glyph: "trash" });
      const overview = this.overview(workflow.title || workflow.id, `/feeds/${workflow.id}.xml`, remove, true);
      this.form.append(
        overview,
        this.workflowSettings(workflow, overview),
        this.sources(workflow),
        this.actions(workflow),
        this.output(workflow),
      );
      this.onNavigate(workflow.id);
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
      const checkbox = element("label", "check-field");
      const fullText = element("input");
      fullText.type = "checkbox";
      fullText.checked = Boolean(source.full_text);
      fullText.addEventListener("change", () => { source.full_text = fullText.checked; this.changed(); });
      checkbox.append(fullText, element("span", "", "允许抓取全文"));
      const remove = button(`移除来源 ${index + 1}`, () => {
        workflow.sources.splice(index, 1);
        this.changed({ render: true });
      }, { glyph: "trash", compact: true, style: "icon" });
      const path = `workflows.${this.selected.workflow}.sources.${index}`;
      card.append(field("RSS / Atom URL", url, { path: `${path}.url` }),
        field("来源 ID", id, { path: `${path}.id` }), checkbox, remove);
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
      (type) => [type, actionDescription(type)[0]],
    )], (type) => {
      if (!type) return;
      if (!workflow.actions) workflow.actions = actions;
      const action = { type, params: {} };
      const matching = this.draft.ai.configs.filter((profile) => profile.kind === declarations[type].requires);
      if (matching.length === 1) action.ai_config = matching[0].id;
      actions.push(action);
      this.changed({ render: true });
    }, "添加动作");
    add.classList.add("action-picker");
    if (!actions.length) {
      list.append(element("li", "empty-note", "还没有处理动作。"));
    }
    actions.forEach((action, index) => {
      const declaration = Object.hasOwn(declarations, action.type) ? declarations[action.type] : null;
      const [title, description] = actionDescription(action.type);
      const card = element("li", "panel action-card");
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
        const choices = this.draft.ai.configs.filter((profile) => profile.kind === declaration.requires);
        const available = choices.some((profile) => profile.id === action.ai_config);
        const node = field(`AI 配置 · ${kinds[declaration.requires] || declaration.requires}`,
          select(available ? action.ai_config : "", [
            ["", choices.length ? "请选择 AI 配置" : "暂无匹配的 AI 配置"],
            ...choices.map((profile) => [profile.id, profile.id]),
          ], (value) => { setValue(action, "ai_config", value, true); this.changed(); }),
          { path: `${path}.ai_config`,
            hint: action.ai_config && !available ? `当前引用 ${action.ai_config} 不匹配或不存在。` : undefined });
        node.classList.add("action-dependency");
        card.append(node);
      }

      if (declaration) {
        const schema = declaration.schema || {};
        const properties = Object.entries(schema.properties || {});
        if (properties.length) {
          const grid = element("div", "form-grid action-fields");
          for (const [key, rawProperty] of properties) {
            const property = schemaProperty(schema, rawProperty);
            const required = schema.required?.includes(key);
            const multiline = key === "criteria" || ["array", "object"].includes(property.type);
            const getHint = () => [
              property.description,
              key === "threshold" ? "0–1 之间的小数。" : undefined,
              params[key] === undefined && ["number", "integer"].includes(property.type)
                && property.default !== undefined
                ? `未设置（默认 ${property.default}）`
                : undefined,
            ].filter(Boolean).join(" ");
            let parameterField;
            const control = schemaControl(params[key], property, required, (value) => {
              updateParam(key, value, !required);
              const hint = parameterField.querySelector(".field-hint");
              const text = getHint();
              if (text && hint) hint.textContent = text;
              else if (text) parameterField.append(element("span", "field-hint", text));
              else hint?.remove();
            }, multiline, key);
            parameterField = field(
              (Object.hasOwn(fieldLabels, key) ? fieldLabels[key] : property.title) || key,
              control,
              { wide: multiline, hint: getHint() || undefined, path: `${path}.params.${key}` },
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

  profile(profile) {
    const references = this.references(profile.id);
    const block = document.createDocumentFragment();
    const remove = button("删除 AI 配置", () => {
      this.draft.ai.configs.splice(this.selected.ai, 1);
      this.selected.ai = Math.max(0, Math.min(this.selected.ai, this.draft.ai.configs.length - 1));
      this.changed({ render: true });
    }, { style: "quiet", glyph: "trash" });
    remove.disabled = references.length > 0;
    if (references.length) remove.title = "此条目仍被动作引用";
    const overview = this.overview(profile.id, `${kinds[profile.kind] || profile.kind} · ${providers[profile.provider] || profile.provider}`, remove);
    const body = element("div", "section-body form-grid");
    const set = (key, value, optional = false) => {
      setValue(profile, key, value, optional);
      this.changed();
    };
    const id = input(profile.id, (value) => {
      profile.id = value;
      overview.querySelector("h2").textContent = value || "未命名";
      this.changed({ list: true });
    }, { name: "配置 ID", readOnly: references.length > 0 });
    const kindsPicker = select(profile.kind,
      (this.schemas.ai_kinds?.length ? this.schemas.ai_kinds : Object.keys(kinds)).map(
        (kind) => [kind, kinds[kind] || kind],
      ), (kind) => {
        profile.kind = kind;
        profile.provider = kind === "decision" ? "gemini-decisions" : "openai-compatible";
        this.changed({ render: true });
      });
    kindsPicker.disabled = references.length > 0;
    const currentProviders = profile.kind === "decision"
      ? [["gemini-decisions", providers["gemini-decisions"]]]
      : [["openai-compatible", providers["openai-compatible"]]];
    if (!currentProviders.some(([id]) => id === profile.provider)) {
      currentProviders.unshift([profile.provider, profile.provider]);
    }
    let apiField;
    const updateApiField = () => {
      const unused = profile.provider === "gemini-decisions";
      apiField.querySelector("input").disabled = unused;
      let hint = apiField.querySelector(".field-hint");
      if (unused && !hint) {
        hint = element("span", "field-hint", "此提供方不需要 API 地址。");
        apiField.append(hint);
      } else if (!unused) {
        hint?.remove();
      }
    };
    const provider = select(profile.provider, currentProviders, (value) => {
      set("provider", value);
      updateApiField();
    });
    let keySection = this.keySection(profile);
    const key = input(profile.api_key_env, (value) => {
      profile.api_key_env = value;
      this.changed();
    });
    key.addEventListener("change", () => {
      const updated = this.keySection(profile);
      keySection.replaceWith(updated);
      keySection = updated;
    });
    const path = `ai.configs.${this.selected.ai}`;
    apiField = field("API 地址", input(profile.base_url, (value) => set("base_url", value, true),
      { type: "text", placeholder: "https://example.com/v1" }),
    { path: `${path}.base_url` });
    body.append(
      field("配置 ID", id, { path: `${path}.id`, hint: references.length ? "当前有动作引用此 ID。" : undefined }),
      field("能力类型", kindsPicker, { path: `${path}.kind` }),
      field("提供方", provider, { path: `${path}.provider` }),
      field("模型", input(profile.model, (value) => set("model", value)), { path: `${path}.model` }),
      apiField,
      field("密钥引用名", key, {
        path: `${path}.api_key_env`,
        hint: "此引用名决定运行时读取哪把钥匙；下方「密钥」显示的正是该引用名对应钥匙的设置状态。",
      }),
    );
    updateApiField();
    block.append(overview, section("连接设置", body), keySection);
    if (references.length) {
      const list = element("ul", "section-body reference-list");
      for (const reference of references) {
        const item = element("li");
        item.append(element("span", "", reference.workflow), element("code", "", reference.action));
        list.append(item);
      }
      block.append(section("引用此配置的动作", list));
    }
    return block;
  }

  keySection(profile) {
    const secret = element("div", "section-body secret-body");
    const available = this.secrets.has(profile.api_key_env);
    const isSet = this.secrets.get(profile.api_key_env);
    const secretLabel = element("div", "secret-label");
    secretLabel.append(element("code", "", profile.api_key_env || "未填写引用名"),
      element("span", "badge", available ? (isSet ? "已设置" : "未设置") : "请先保存配置"));
    secret.append(secretLabel);
    if (available) {
      const row = element("div", "secret-edit");
      const reference = profile.api_key_env;
      const password = input("", null, { type: "password", name: "新密钥", autocomplete: "new-password", placeholder: "输入新密钥" });
      const submit = button(isSet ? "更换密钥" : "写入密钥", async () => {
        const value = password.value;
        if (!value) return;
        if (await this.onSecret(reference, value)) password.value = "";
      }, { glyph: "key" });
      submit.disabled = true;
      password.addEventListener("input", () => { submit.disabled = !password.value; });
      row.append(password, submit);
      secret.append(row);
    }
    return section("密钥", secret);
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
