import { icon } from "/admin/assets/visual.js?v=20261209.201";

const ICON_PATHS = {
  account: ["M8 8a4 4 0 1 0 8 0 4 4 0 0 0-8 0", "M4 21v-2a8 8 0 0 1 16 0v2"],
  shield: ["M12 3 3 7v5c0 5 9 9 9 9s9-4 9-9V7l-9-4Z", "m8 12 3 3 5-6"],
  monitor: ["M3 4h18v13H3Z", "M12 17v4m-5 0h10"],
  logout: ["M10 3H3v18h7", "M7 12h14m-5-5 5 5-5 5"],
  chevronDown: ["m6 9 6 6 6-6"],
  article: ["M3 4h6a3 3 0 0 1 3 2v15a4 4 0 0 0-4-2H3V4Z", "M12 6a3 3 0 0 1 3-2h6v15h-5a4 4 0 0 0-4 2"],
  social: ["M21 11a8 8 0 0 1-8 8H8l-5 3 1-6a8 8 0 1 1 17-5Z", "M8 10h8M8 14h5"],
  picture: ["M3 4h18v16H3z", "m3 16 5-5 4 4 3-3 6 6", "M16 8h.01"],
  video: ["M3 5h14v14H3z", "m17 10 5-3v10l-5-3", "m8 9 4 3-4 3z"],
  notification: ["M18 8a6 6 0 0 0-12 0c0 7-3 7-3 10h18c0-3-3-3-3-10", "M10 21h4"],
  podcast: ["M4 14v-3a8 8 0 0 1 16 0v3", "M4 12H2v8h5v-8ZM20 12h2v8h-5v-8Z"],
  settings: ["M9 3h6l1 3 3 1 2 5-2 5-3 1-1 3H9l-1-3-3-1-2-5 2-5 3-1 1-3Z", "M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0"],
  back: ["M20 12H4m7-7-7 7 7 7"],
  more: ["M5 12h.01M12 12h.01M19 12h.01"],
  paused: ["M8 5v14M16 5v14"],
  preparing: ["M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0", "M12 7v5l3 2"],
  invalid: ["m12 3 10 18H2L12 3Z", "M12 9v5m0 3h.01"],
  ready: ["M21 12a9 9 0 1 1-5-8", "m8 11 4 4L22 5"],
};
export function settingsIcon(name) {
  if (!ICON_PATHS[name]) return icon(name);
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg"); svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("aria-hidden", "true");
  for (const d of ICON_PATHS[name]) { const path = document.createElementNS(svg.namespaceURI, "path"); path.setAttribute("d", d); svg.append(path); }
  return svg;
}
