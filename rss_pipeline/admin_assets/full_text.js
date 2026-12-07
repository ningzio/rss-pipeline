export const fullTextModes = [
  ["auto", "自动判断"], ["on", "始终开启"], ["off", "始终关闭"],
];

export function fullTextModeLabel(mode = "auto") {
  return fullTextModes.find(([value]) => value === mode)?.[1] || "自动判断";
}

export function fullTextStatus(mode = "auto", status) {
  if (mode === "on") return "人工开启：已覆盖自动判定，不再复检。";
  if (mode === "off") return "人工关闭：已覆盖自动判定，不再复检。";
  if (!status) return "自动待判定：首次运行时采样，之后定期复检。";
  const parts = [status.reason];
  if (status.sample_count > 0) {
    parts.push(`有效采样 ${status.sample_count} 条`);
    const ratios = (status.ratios || []).filter(Number.isFinite);
    if (ratios.length) parts.push(`Feed / 原文 ${ratios.map((ratio) => `${Math.round(ratio * 100)}%`).join("、")}`);
  }
  if (Number.isFinite(status.checked_at)) {
    parts.push(`判定于 ${new Date(status.checked_at * 1000).toLocaleString("zh-CN", { hour12: false })}`);
  }
  return parts.filter(Boolean).join(" · ");
}
