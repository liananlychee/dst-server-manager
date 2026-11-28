/** 全局界面状态：路由、连接、存档位、日志缓冲。 */
const MAX_LOGS = 3000;

export const state = {
  mode: "browser",
  route: "dashboard",
  appInfo: null,
  connections: [],
  activeConnectionId: null,
  session: { state: "idle" },
  system: null,
  clusters: [],
  activeCluster: null,
  logs: [],
  busy: null,
  roomOperations: {},
  ui: { logOpen: true, sidebarCollapsed: false, theme: "dark", themeStyle: "macos", accent: "#8b8df5", colorIntensity: 65, optUpdateGame: false },
};

const subscribers = new Set();

export function subscribe(listener) {
  subscribers.add(listener);
  return () => subscribers.delete(listener);
}

export function setState(patch) {
  Object.assign(state, patch);
  for (const listener of subscribers) listener(state, patch);
}

export function pushLog(entry) {
  state.logs.push({ ...entry, at: Date.now() });
  if (state.logs.length > MAX_LOGS) state.logs.splice(0, state.logs.length - MAX_LOGS);
  for (const listener of subscribers) listener(state, { logs: true });
}

export function clearLogs() {
  state.logs = [];
  for (const listener of subscribers) listener(state, { logs: true });
}

export function activeCluster() {
  if (!state.clusters.length) return null;
  return state.clusters.find((item) => item.name === state.activeCluster) || state.clusters[0];
}
