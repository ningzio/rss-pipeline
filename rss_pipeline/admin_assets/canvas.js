import { translationDetails } from "./runs.js?v=20261206.6";

const svgNS = "http://www.w3.org/2000/svg";
const pageSize = 50;
const failed = (step) => ["failed", "interrupted"].includes(step.outcome);
const filtered = (step) => ["dropped", "filtered"].includes(step.outcome);
const stepKey = (index, type) => `action:${index}:${type}`;
const time = (value) => new Date(value * 1000).toLocaleString("zh-CN", { hour12: false });

function node(tag, className = "", text) {
  const result = document.createElement(tag);
  result.className = className;
  if (text !== undefined) result.textContent = text;
  return result;
}

function control(text, handler, className = "button button-quiet") {
  const result = node("button", className, text);
  result.type = "button";
  result.addEventListener("click", handler);
  return result;
}

function articleLink(title, url) {
  const result = node("span", "", title || "无标题");
  try {
    const link = new URL(url);
    if (["http:", "https:"].includes(link.protocol)) {
      const anchor = node("a", "", title || "无标题");
      anchor.href = link.href;
      anchor.target = "_blank";
      anchor.rel = "noopener noreferrer";
      result.replaceChildren(anchor);
    }
  } catch { /* Untrusted or missing URLs remain plain text. */ }
  return result;
}

// Short scalar fields and their defaults come from the existing action schema.
// Long free text (e.g. filter criteria) stays in the action editor.
export function actionSummary(action, declaration, providers, labels, description) {
  const parts = [];
  if (declaration?.requires) {
    const reference = action.ai_config;
    const provider = providers.find((item) => item.id === reference?.provider);
    parts.push(reference?.model
      ? `${provider?.name || reference.provider} / ${reference.model}`
      : "未选择提供商 / 模型");
  }
  const properties = declaration?.schema?.properties || {};
  for (const [key, property] of Object.entries(properties)) {
    if (property["x-enabled-by"] && !action.params?.[property["x-enabled-by"]]) continue;
    if (!["number", "integer", "boolean"].includes(property.type)
        && !(property.type === "string" && (property.enum || property.maxLength <= 80))) continue;
    const value = action.params?.[key] ?? property.default;
    if (value === undefined || value === "") continue;
    parts.push(`${labels[key] || property.title || key} ${typeof value === "boolean" ? (value ? "开启" : "关闭") : value}`);
  }
  return parts.join(" · ") || description || "无额外参数";
}

function connector() {
  const svg = document.createElementNS(svgNS, "svg");
  svg.setAttribute("class", "canvas-connector");
  svg.setAttribute("viewBox", "0 0 40 40");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  const path = document.createElementNS(svgNS, "path");
  path.setAttribute("d", "M2 20H37 M31 14l6 6-6 6");
  svg.append(path);
  return svg;
}

export function actionCanvas(workflow, { declarations, providers, describeAction, labels, onEditAction }) {
  const panel = node("section", "panel section action-canvas");
  panel.setAttribute("aria-label", "流程");
  const head = node("div", "section-head");
  const mode = node("span", "field-hint");
  head.append(node("h3", "", "流程"), mode);
  const body = node("div", "section-body canvas-body");
  const status = node("div", "canvas-status");
  status.setAttribute("role", "status");
  const statusText = node("span");
  const exit = control("退出", () => {
    revision++;
    run = detail = null;
    error = "";
    selected = null;
    render();
    panel.querySelector(".canvas-node")?.focus({ preventScroll: true });
  });
  status.append(statusText, exit);
  const hint = node("p", "field-hint");
  const viewport = node("div", "canvas-viewport");
  viewport.tabIndex = 0;
  viewport.setAttribute("role", "region");
  viewport.setAttribute("aria-label", "流程节点，可横向滚动");
  const chain = node("ol", "canvas-chain");
  viewport.append(chain);
  const details = node("div", "canvas-details");
  details.setAttribute("aria-label", "节点明细");
  details.setAttribute("role", "region");
  const detailsID = `canvas-details-${workflow.id}`;
  details.id = detailsID;
  body.append(status, hint, viewport, details);
  panel.append(head, body);
  let run = null, detail = null, selected = null, error = "";
  let revision = 0, visible = pageSize;
  let definitions = [];
  let sourcesByKey = new Map();

  async function sourceNames() {
    const entries = await Promise.all(workflow.sources.map(async (source) => {
      if (source.id) return [source.id, source];
      if (!globalThis.crypto?.subtle) return [null, source];
      const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(source.url));
      return [[...new Uint8Array(hash)].map((value) => value.toString(16).padStart(2, "0")).join(""), source];
    }));
    return new Map(entries);
  }

  function records(definition) {
    return (detail?.items || []).flatMap((item) => item.actions
      .filter((step) => step.action_index === definition.index && step.action === definition.type)
      .map((step) => ({ item, step })));
  }

  function badge(label, count, problem = false) {
    return node("span", `run-badge${problem ? " run-problem" : ""}`, `${label} ${count}`);
  }

  function render() {
    const scrollLeft = viewport.scrollLeft;
    const active = chain.contains(document.activeElement) ? document.activeElement.dataset.nodeKey : null;
    mode.textContent = run ? "运行模式" : "结构模式";
    status.hidden = !run;
    statusText.textContent = run ? `正在查看 ${time(run.started_at)} 的执行情况${!detail && !error ? " · 读取中…" : ""}` : "";
    hint.textContent = error || (run
      ? `点击节点查看本轮明细。参数为当前配置；计数来自所选轮次，首次抓取直接发布的条目不执行动作。${run.status === "running" ? "运行中为已记录快照，刷新记录后重新展开可更新。" : ""}`
      : "点击动作跳转到对应编辑卡；点击订阅来源查看全部来源。超宽时可横向滚动。");
    viewport.setAttribute("aria-busy", String(Boolean(run && !detail && !error)));
    definitions = (workflow.actions || []).map((action, index) => ({
      key: stepKey(index, action.type), index, type: action.type, action,
    }));
    // Keep recorded steps visible even if they have since been removed/replaced.
    const known = new Set(definitions.map((entry) => entry.key));
    for (const item of detail?.items || []) {
      for (const step of item.actions) {
        const key = stepKey(step.action_index, step.action);
        if (known.has(key)) continue;
        known.add(key);
        definitions.push({ key, index: step.action_index, type: step.action, historical: true });
      }
    }
    definitions.sort((a, b) => a.index - b.index);
    definitions.unshift({ key: "sources", title: "订阅来源", subtitle: `${workflow.sources.length} 个来源` });
    definitions.push({ key: "output", title: "RSS 输出", subtitle: `/feeds/${workflow.id}.xml` });
    chain.replaceChildren();
    definitions.forEach((definition, position) => {
      const [title, description] = definition.type ? describeAction(definition.type) : [];
      const summary = definition.historical ? `第 ${definition.index + 1} 步 · 历史记录（当前配置已变化）`
        : definition.type ? actionSummary(definition.action, declarations[definition.type], providers, labels, description)
        : definition.subtitle;
      const card = control("", () => {
        if (!run && definition.type) {
          onEditAction(definition.index);
          return;
        }
        selected = definition.key;
        visible = pageSize;
        for (const button of chain.querySelectorAll("button")) {
          button.setAttribute("aria-pressed", String(button.dataset.nodeKey === selected));
        }
        renderDetails();
      }, "canvas-node");
      card.dataset.nodeKey = definition.key;
      card.setAttribute("aria-pressed", String(selected === definition.key));
      card.setAttribute("aria-controls", detailsID);
      card.append(node("span", "canvas-node-kind", definition.type ? `动作 ${definition.index + 1}` : position === 0 ? "输入" : "输出"),
        node("strong", "", definition.title || title), node("span", "canvas-node-summary", summary));
      if (detail) {
        const badges = node("span", "canvas-badges");
        if (definition.key === "sources") {
          badges.append(badge("抓取", detail.sources.reduce((total, source) => total + source.item_count, 0)), badge("新增", detail.new_count));
        } else if (definition.key === "output") {
          badges.append(badge("发布", detail.items.filter((item) => item.state === "published").length));
        } else {
          const results = records(definition);
          const count = (predicate) => new Set(results.filter(({ step }) => predicate(step)).map(({ item }) => item.entry_id)).size;
          const failures = count(failed), drops = count(filtered);
          badges.append(badge("执行", count(() => true)));
          const skips = count((step) => step.outcome === "skipped");
          if (skips) badges.append(badge("跳过", skips));
          if (drops) badges.append(badge("过滤", drops));
          if (failures) {
            badges.append(badge("失败", failures, true));
            card.classList.add("canvas-node-failed");
          }
        }
        card.append(badges);
      }
      const entry = node("li", "canvas-step");
      entry.append(card);
      if (position < definitions.length - 1) entry.append(connector());
      chain.append(entry);
    });
    viewport.scrollLeft = scrollLeft;
    if (active) [...chain.querySelectorAll("button")].find((card) => card.dataset.nodeKey === active)?.focus({ preventScroll: true });
    renderDetails();
  }

  function renderDetails() {
    details.replaceChildren();
    details.hidden = !selected;
    if (!selected) return;
    const definition = definitions.find((entry) => entry.key === selected);
    if (!definition) { details.hidden = true; return; }
    details.append(node("h4", "canvas-detail-title", definition.title || `动作 ${definition.index + 1} · ${describeAction(definition.type)[0]}`));
    if (run && !detail) {
      details.append(node("p", "field-hint", error || "正在读取本轮明细…"));
      return;
    }
    let entries, renderEntry;
    if (selected === "sources") {
      entries = detail ? detail.sources : workflow.sources;
      renderEntry = (source, index) => {
        const article = node("article", "run-item");
        // Match anonymous sources by the same SHA-256 key used by SourceConfig.
        // Removed sources keep their recorded key instead of borrowing a name.
        const configured = detail ? sourcesByKey.get(source.source_key) : source;
        const title = configured?.id || configured?.url || `来源 ${index + 1}`;
        article.append(node("strong", "", title || `来源 ${index + 1}`));
        if (detail) {
          article.append(node("code", "run-id", source.source_key),
            node("p", "field-hint", `HTTP ${source.http_status ?? "—"} · 抓取 ${source.item_count} 条${source.error ? ` · 错误：${source.error}` : ""}`));
        } else {
          article.append(articleLink(source.url, source.url),
            node("p", "field-hint", `全文抓取：${source.full_text ? "开启" : "关闭"}`));
        }
        return article;
      };
    } else if (selected === "output") {
      if (!detail) {
        details.append(node("p", "field-hint", `保留最近 ${workflow.keep_latest ?? 50} 条。选择运行记录后可查看该轮发布条目。`));
        return;
      }
      details.append(node("p", "field-hint", "本轮记录为已发布的条目，包含首次抓取直接发布的条目；失败后继续处理并发布的条目也计入。不是 RSS 当前保留总数。"));
      entries = detail.items.filter((item) => item.state === "published");
      renderEntry = (item) => {
        const article = node("article", "run-item");
        article.append(articleLink(item.title, item.link));
        if (!item.actions.length) article.append(node("p", "field-hint", "本轮未执行动作（首次抓取或无处理动作）。"));
        return article;
      };
    } else {
      entries = records(definition);
      renderEntry = ({ item, step }) => {
        const article = node("article", "run-item");
        const heading = node("div", "run-item-heading");
        heading.append(articleLink(item.title, item.link),
          node("span", `run-badge${failed(step) ? " run-problem" : ""}`, failed(step) ? "失败" : filtered(step) ? "过滤" : step.outcome === "skipped" ? "已跳过" : "通过"));
        article.append(heading);
        const metadata = step.metadata || {};
        const values = [];
        if (typeof metadata.probability === "number") values.push(`筛选分数 ${metadata.probability.toFixed(3)}`);
        if (typeof metadata.threshold === "number") values.push(`阈值 ${metadata.threshold.toFixed(3)}`);
        if (metadata.translation_status) values.push(translationDetails(metadata));
        if ((metadata.reason || metadata.error) && (!metadata.translation_status || metadata.error)) {
          values.push(metadata.reason || metadata.error);
        }
        if (values.length) article.append(node("p", "field-hint", values.join(" · ")));
        return article;
      };
    }
    details.append(node("p", "field-hint", `共 ${entries.length} 条 · 已显示 ${Math.min(visible, entries.length)} 条`));
    if (!entries.length) details.append(node("p", "empty-note", "本轮此节点没有记录。"));
    entries.slice(0, visible).forEach((entry, index) => details.append(renderEntry(entry, index)));
    if (entries.length > visible) {
      details.append(control("显示更多", () => { visible += pageSize; renderDetails(); }, "button button-secondary canvas-more"));
    }
  }

  render();
  return {
    panel,
    refresh: render,
    async selectRun(selectedRun, pendingDetail) {
      const current = ++revision;
      run = selectedRun;
      detail = null;
      error = "";
      visible = pageSize;
      render();
      const [loaded, names] = await Promise.all([pendingDetail, sourceNames()]);
      if (current !== revision || !panel.isConnected) return;
      sourcesByKey = names;
      if (loaded) detail = loaded;
      else error = "无法读取本轮明细，请在运行记录中重试。";
      render();
    },
  };
}
