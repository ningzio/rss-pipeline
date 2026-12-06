const statuses = { running: "运行中", ok: "成功", partial: "部分失败", error: "失败" };
const outcomes = { completed: "完成", skipped: "已跳过", dropped: "已过滤", failed: "失败", interrupted: "中断" };
const actions = { ai_filter: "AI 筛选", ai_summary: "AI 摘要", ai_translate: "AI 翻译", full_text: "抓取全文" };
const translationReasons = {
  same_language: "正文与目标语言相同", different_language: "正文与目标语言不同",
  uncertain_language: "语言不确定，继续翻译", detection_failed: "语言检测失败，继续翻译",
  detection_timeout: "语言检测超时，继续翻译",
};

export function translationDetails(metadata) {
  if (!metadata.translation_status) return "";
  const status = { skipped: "已跳过翻译", translated: "已翻译", failed: "翻译失败" }[metadata.translation_status];
  return [status, `检出语言 ${metadata.detected_language || "未知"}`,
    translationReasons[metadata.reason],
    metadata.detection_provider && `检测模型 ${metadata.detection_provider} / ${metadata.detection_model}`,
    metadata.detection_cached ? "复用检测结果" : ""].filter(Boolean).join(" · ");
}
const time = (value) => value == null ? "—" : new Date(value * 1000).toLocaleString("zh-CN", { hour12: false });

function node(tag, className = "", text) {
  const result = document.createElement(tag);
  result.className = className;
  if (text !== undefined) result.textContent = text;
  return result;
}

function control(text, handler) {
  const result = node("button", "button button-quiet", text);
  result.type = "button";
  result.addEventListener("click", handler);
  return result;
}

export function runRecords(workflowId, request, onSelect = () => {}, { persisted = true } = {}) {
  const panel = node("section", "panel section run-records");
  panel.setAttribute("aria-label", "运行记录");
  const head = node("div", "section-head");
  const body = node("div", "section-body run-list");
  const message = node("p", "field-hint");
  message.setAttribute("role", "status");
  const pages = node("div", "run-pages");
  const pageInfo = node("span", "field-hint");
  let offset = 0;
  let loading = false;
  const limit = 20;
  const url = `/admin/api/workflows/${encodeURIComponent(workflowId)}/runs`;
  const refresh = control("刷新记录", () => load(0));
  const previous = control("上一页", () => load(Math.max(0, offset - limit)));
  const next = control("下一页", () => load(offset + limit));
  head.append(node("h3", "", "运行记录"), refresh);
  pages.append(previous, pageInfo, next);
  panel.append(head, body);
  body.append(message, pages);

  async function showDetail(run, target, retry) {
    target.replaceChildren(node("p", "field-hint", "正在读取条目…"));
    try {
      const detail = await request(`${url}/${encodeURIComponent(run.run_id)}`);
      if (!panel.isConnected) return;
      target.replaceChildren(
        node("code", "run-id", detail.run_id),
        node("p", "field-hint", `计划 ${time(detail.scheduled_at)} · 开始 ${time(detail.started_at)} · 结束 ${time(detail.finished_at)}`),
      );
      if (detail.error) target.append(node("p", "run-problem", `运行失败：${detail.error}`));
      for (const [index, source] of detail.sources.entries()) {
        const line = node("p", "field-hint", `来源 ${index + 1} · HTTP ${source.http_status ?? "—"} · 拉回 ${source.item_count} 条${source.error ? ` · 错误：${source.error}` : ""}`);
        line.title = source.source_key;
        target.append(line);
      }
      if (!detail.items.length) target.append(node("p", "empty-note", "本轮没有新增或待处理条目。"));
      for (const item of detail.items) {
        const article = node("article", "run-item");
        const heading = node("div", "run-item-heading");
        const title = node("span", "", item.title || "无标题");
        try {
          const link = new URL(item.link);
          if (["https:", "http:"].includes(link.protocol)) {
            const anchor = node("a", "", item.title || "无标题");
            anchor.href = link.href;
            anchor.target = "_blank";
            anchor.rel = "noopener noreferrer";
            title.replaceChildren(anchor);
          }
        } catch { /* A missing/invalid URL is displayed as plain text. */ }
        heading.append(title);
        if (item.state === "dropped") heading.append(node("span", "run-badge", "已过滤"));
        if (item.actions.some((step) => ["failed", "interrupted"].includes(step.outcome))) {
          heading.append(node("span", "run-badge run-problem", "动作失败"));
        }
        article.append(heading);
        if (!item.actions.length) article.append(node("p", "field-hint", "本轮未执行动作。"));
        const list = node("ol", "run-actions");
        for (const step of item.actions) {
          const record = node("li", ["failed", "interrupted", "dropped"].includes(step.outcome) ? "run-problem" : "");
          const metadata = step.metadata;
          let text = `第 ${step.action_index + 1} 步 · ${actions[step.action] || step.action} · ${outcomes[step.outcome] || step.outcome}`;
          if (typeof metadata.probability === "number") text += ` · 筛选分数 ${metadata.probability.toFixed(3)}`;
          if (typeof metadata.threshold === "number") text += ` · 阈值 ${metadata.threshold.toFixed(3)}`;
          if (metadata.translation_status) text += ` · ${translationDetails(metadata)}`;
          if (metadata.error) text += ` · ${metadata.reason || metadata.error}`;
          record.textContent = text;
          list.append(record);
        }
        article.append(list);
        target.append(article);
      }
      return detail;
    } catch (error) {
      if (!panel.isConnected) return;
      target.replaceChildren(node("p", "run-problem", error.message || "无法读取条目明细"),
        control("重试", retry));
      return null;
    }
  }

  async function load(start) {
    if (loading) return;
    loading = true;
    refresh.disabled = previous.disabled = next.disabled = true;
    panel.setAttribute("aria-busy", "true");
    message.textContent = "正在读取运行记录…";
    try {
      const data = await request(`${url}?limit=${limit}&offset=${start}`);
      if (!panel.isConnected) return;
      offset = start;
      body.querySelectorAll(":scope > details").forEach((entry) => entry.remove());
      message.textContent = data.total ? "每工作流保留最近 200 轮。点击一轮查看条目及动作明细。" : "暂无运行记录；新工作流保存生效后自动运行。";
      for (const run of data.runs) {
        const row = node("details", "run-row");
        row.dataset.runId = run.run_id;
        const summary = node("summary", "run-summary");
        summary.append(node("span", "run-time", time(run.started_at)),
          node("span", "run-counts", `新增 ${run.new_count} · 过滤 ${run.filtered_count} · 失败 ${run.action_failed_count}`),
          node("span", `run-badge run-status-${run.status}`, statuses[run.status] || run.status));
        const detail = node("div", "run-detail");
        let pendingDetail = null;
        const selectRun = (retry = false) => {
          if (!pendingDetail || retry) {
            pendingDetail = showDetail(run, detail, () => selectRun(true)).then((data) => {
              if (!data) pendingDetail = null;
              return data;
            });
          }
          onSelect(run, pendingDetail);
        };
        row.addEventListener("toggle", () => {
          if (row.open) selectRun();
        });
        row.append(summary, detail);
        body.insertBefore(row, pages);
      }
      pageInfo.textContent = data.total ? `${offset + 1}–${offset + data.runs.length} / ${data.total}` : "0 / 0";
      previous.disabled = offset === 0;
      next.disabled = offset + data.runs.length >= data.total;
    } catch (error) {
      if (!panel.isConnected) return;
      message.textContent = error.status === 404 ? "保存工作流后可查看运行记录。" : error.message || "无法读取运行记录，请重试。";
    } finally {
      loading = false;
      refresh.disabled = false;
      panel.setAttribute("aria-busy", "false");
    }
  }
  if (persisted) void load(0);
  else {
    message.textContent = "保存工作流后可查看运行记录。";
    refresh.disabled = previous.disabled = next.disabled = true;
    pages.hidden = true;
    panel.setAttribute("aria-busy", "false");
  }
  return panel;
}
