export const SETTINGS_TABS = [
  ["account", "账户与登录"],
  ["access", "用户与访问"],
  ["subscriptions", "订阅与视图"],
  ["workflows", "聚合工作流"],
  ["ai", "AI 与密钥"],
];

const tabIDs = new Set(SETTINGS_TABS.map(([id]) => id));
const decode = value => {
  try { return decodeURIComponent(value); } catch { return value; }
};

export function settingsLocation(value, admin = false) {
  const url = new URL(value, location.origin);
  const parts = url.pathname.replace(/^\/reader\/(?:settings|account)\/?/, "").split("/");
  const account = url.pathname.startsWith("/reader/account");
  const legacy = {
    tab: account ? "account" : ({ aggregations: "workflows", keys: "ai", preferences: "account" }[parts[0]] || parts[0]),
  };

  if (account && parts[0] === "sessions") legacy.section = "sessions";
  if (parts[0] === "preferences") {
    legacy.section = "reading-info";
    if (parts[1] === "records") legacy.panel = "records";
  }
  if (["aggregations", "keys"].includes(parts[0])) {
    if (parts[1] === "advanced") legacy.panel = "advanced";
    else if (parts[1]) {
      legacy[parts[0] === "keys" ? "provider" : "workflow"] = decode(parts[1]);
      if (parts[2] === "runs") legacy.panel = "runs";
    }
  }

  const hashValue = url.hash.slice(1);
  const hash = new URLSearchParams(hashValue ? (hashValue.includes("=") ? hashValue : `tab=${hashValue}`) : "");
  const query = url.searchParams;
  const state = { ...legacy };
  for (const key of ["tab", "workflow", "provider", "panel", "section", "emergency"]) {
    if (hash.has(key)) state[key] = hash.get(key);
    if (query.has(key)) state[key] = query.get(key);
  }

  if (!tabIDs.has(state.tab)) state.tab = admin ? "subscriptions" : "account";
  if (state.tab !== "workflows") delete state.workflow;
  if (state.tab !== "ai") delete state.provider;
  if (!["advanced", "runs", "records"].includes(state.panel)) delete state.panel;
  if (state.panel === "runs" && state.tab !== "workflows") delete state.panel;
  if (!["workflows", "ai", "access"].includes(state.tab)
    && !(state.tab === "account" && state.section === "reading-info" && state.panel === "records")) delete state.panel;
  if (state.tab !== "account") delete state.section;
  else if (!["sessions", "reading-info"].includes(state.section)) delete state.section;
  if (state.emergency !== "1") delete state.emergency;
  return state;
}

export function settingsURL(state) {
  const query = new URLSearchParams();
  for (const key of ["tab", "workflow", "provider", "panel", "section", "emergency"]) {
    if (state[key]) query.set(key, state[key]);
  }
  return `/reader/settings?${query}`;
}

export function settingsPath(state) {
  if (state.tab === "account" && state.section === "reading-info") {
    return state.panel === "records" ? "preferences/records" : "preferences";
  }
  if (state.tab === "workflows" || state.tab === "ai") {
    const base = state.tab === "ai" ? "keys" : "aggregations";
    if (state.panel === "advanced") return `${base}/advanced`;
    const id = state.tab === "ai" ? state.provider : state.workflow;
    return base + (id ? `/${encodeURIComponent(id)}` : "") + (state.panel === "runs" ? "/runs" : "");
  }
  if (state.tab === "access") return "access";
  if (state.tab === "subscriptions") return "subscriptions";
  return state.section === "sessions" ? "account/sessions" : "account";
}
