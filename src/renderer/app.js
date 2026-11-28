import { call, init, invoke, onEvent } from "./lib/bridge.js";
import { activeCluster, clearLogs, pushLog, setState, state, subscribe } from "./lib/state.js";
import { confirmDialog, delegate, esc, openModal, setHTML, toast } from "./lib/dom.js";
import { icon } from "./lib/icons.js";
import { humanDuration, relativeTime } from "./lib/format.js";
import { appearanceSettings, applyAppearance, openAppearance } from "./lib/appearance.js";
import { onlineCount, onlineTotal } from "./lib/online-players.js";
import { createRoomOperations } from "./lib/room-operations.js";

import dashboard from "./pages/dashboard.js";
import clustersPage from "./pages/clusters.js";
import consolePage from "./pages/console.js";
import roomSettings from "./pages/room-settings.js";
import worldPage from "./pages/world.js";
import modsPage from "./pages/mods.js";
import backupsPage from "./pages/backups.js";
import automationPage from "./pages/automation.js";
import environmentPage from "./pages/environment.js";
import cleanupPage from "./pages/cleanup.js";
import connectionsPage from "./pages/connections.js";

const NAV = [
  { group: "运行", items: [dashboard, clustersPage, consolePage] },
  { group: "配置", items: [roomSettings, worldPage, modsPage] },
  { group: "维护", items: [backupsPage, cleanupPage, automationPage, environmentPage] },
  { group: "连接", items: [connectionsPage] },
];
const PAGES = NAV.flatMap((group) => group.items);
const BY_ID = new Map(PAGES.map((page) => [page.id, page]));

let currentPage = null;
let shell = null;
let pollTimer = null;
let pollGeneration = 0;
let globalRefreshing = false;
let activeOperation = null;

const ctx = {
  state,
  setState,
  call,
  invoke,
  onEvent,
  subscribe,
  navigate,
  toast,
  confirm: confirmDialog,
  modal: openModal,
  icon,
  esc,
  cluster: activeCluster,
  clusterName: () => activeCluster()?.name || null,
  async reloadClusters({ silent = false } = {}) {
    if (!isConnected()) return [];
    const session = state.session;
    try {
      const data = await call("clusters.list");
      if (!isConnected() || session !== state.session) return state.clusters;
      setState({ clusters: data.clusters || [] });
      if (!state.activeCluster || !data.clusters.some((item) => item.name === state.activeCluster)) {
        setState({ activeCluster: data.clusters[0]?.name || null });
      }
      return data.clusters || [];
    } catch (error) {
      if (isConnected() && session === state.session) {
        const unknown = room => room?.running ? { ...room, players: [], playerCount: null, playersAvailable: false } : room;
        setState({ clusters: state.clusters.map(room => room.running ? {
          ...unknown(room), master: unknown(room.master), caves: unknown(room.caves),
        } : room) });
      }
      if (!silent) toast(error.message, "err");
      return state.clusters;
    }
  },
  async runOp(label, fn) {
    if (state.busy) {
      const error=new Error(`正在${state.busy}，请等待完成`);
      toast(error.message,"warn");
      throw error;
    }
    const operation=Symbol(label);
    activeOperation=operation;
    setState({ busy: label });
    try {
      return await fn();
    } catch (error) {
      toast(error.message || String(error), "err", 5200);
      pushLog({ kind: "session", text: `错误：${error.message || error}`, level: "err" });
      throw error;
    } finally {
      if(activeOperation===operation){activeOperation=null;setState({ busy: null });}
    }
  },
  async selectCluster(name) {
    setState({ activeCluster: name });
    await refreshPage();
  },
};
ctx.roomOps=createRoomOperations(ctx);

function isConnected() {
  return state.session?.state === "ready";
}

function navigate(route) {
  if (window.location.hash !== `#/${route}`) window.location.hash = `#/${route}`;
  else renderRoute();
}

function currentRoute() {
  const hash = window.location.hash.replace(/^#\/?/, "");
  const id = hash.split("?")[0];
  return BY_ID.has(id) ? id : "dashboard";
}

async function renderRoute() {
  const id = currentRoute();
  const page = BY_ID.get(id);
  if (!shell) return;
  shell.nav.querySelectorAll(".nav-item").forEach((node) => {
    node.classList.toggle("active", node.dataset.route === id);
  });
  if (page.needsSession && !isConnected() && id !== "connections") {
    setState({ route: id });
    mountGate(page);
    return;
  }
  if (currentPage?.id === id) {
    await currentPage.instance?.refresh?.();
    setState({ route: id });
    return;
  }
  currentPage?.instance?.destroy?.();
  currentPage = { id, instance: null };
  setState({ route: id });
  shell.content.innerHTML = "";
  shell.content.scrollTop = 0;
  shell.content.innerHTML = `<div class="loading"><span class="spinner"></span><span>正在加载${esc(page.label)}...</span></div>`;
  const pageState = currentPage;
  const pageRoot = document.createElement("div");
  pageRoot.innerHTML = shell.content.innerHTML;
  shell.content.replaceChildren(pageRoot);
  try {
    const instance = (await page.mount(pageRoot, ctx)) || null;
    if (currentPage === pageState) pageState.instance = instance;
    else instance?.destroy?.();
  } catch (error) {
    if (currentPage !== pageState) return;
    shell.content.innerHTML = `<div class="panel"><div class="panel-body"><div class="section-note danger">${icon("alert")}<div>${esc(error.message || String(error))}</div></div></div></div>`;
  }
}

function mountGate(page) {
  currentPage?.instance?.destroy?.();
  currentPage = { id: "gate", instance: null };
  setHTML(shell.content, `
    <div class="panel">
      <div class="panel-body" style="padding:40px 24px;text-align:center">
        <div class="empty-icon" style="margin:0 auto 14px">${icon(page.icon || "server")}</div>
        <div style="font-size:15px;font-weight:600;margin-bottom:6px">尚未连接服务器</div>
        <div class="hint" style="max-width:52ch;margin:0 auto 18px">
          「${esc(page.label)}」需要通过 SSH 连接到 Linux 服务器后才能使用。请先在「服务器连接」里添加服务器并连接。
        </div>
        <div class="row" style="justify-content:center">
          <button class="btn primary" data-go="connections">${icon("link")}管理服务器连接</button>
        </div>
      </div>
    </div>`);
  delegate(shell.content, "click", "[data-go]", (_event, node) => navigate(node.dataset.go));
}

function buildShell(root) {
  root.innerHTML = `
    <aside class="sidebar">
      <div class="window-handle" aria-hidden="true"></div>
      <div class="brand">
        <div class="brand-mark"><img src="./assets/pink-haired-pixel-avatar.png" alt="粉发女孩像素头像" width="52" height="52" /></div>
        <div class="brand-text">
          <div class="brand-name">Linux_DST服务管理</div>
        </div>
      </div>
      <div class="server-switch">
        <button class="server-btn" data-route="connections">
          <span class="status-dot" data-server-dot></span>
          <span class="meta">
            <span class="name" data-server-name>未连接</span>
            <span class="host" data-server-host>点击添加服务器</span>
          </span>
          ${icon("chevronRight", "sm")}
        </button>
      </div>
      <nav class="nav" data-nav></nav>
      <div class="sidebar-foot">
        <button class="appearance-trigger" data-appearance>${icon("palette")}<span>主题与外观</span><i class="appearance-dot"></i>${icon("chevronRight", "sm")}</button>
        <div class="row">
          <button class="btn sm" data-theme-toggle aria-label="切换为浅色模式">切换浅色</button>
          <button class="btn sm" data-disconnect>${icon("power")}断开</button>
        </div>
        <div class="sidebar-caption"><span class="sidebar-author">作者：梨安</span><span class="version" data-version>v0.1.0</span></div>
      </div>
    </aside>
    <div class="main">
      <header class="topbar">
        <div class="toolbar-status">
        <div class="cluster-picker">
          <label for="cluster-select">存档位</label>
          <select class="select sm" id="cluster-select" data-cluster-select style="min-width:180px"></select>
        </div>
        <div class="chips" data-chips></div>
        </div><div class="toolbar-controls">
        <div class="row" data-quick></div>
        <button class="btn sm ghost" data-refresh-global title="刷新全局状态" aria-label="刷新全局状态">${icon("refresh")}<span>刷新</span></button>
        <button class="btn sm ghost" data-toggle-log title="显示/隐藏日志面板">${icon("terminal")}<span>日志</span></button>
        </div>
      </header>
      <div class="workspace">
        <section class="content" data-content></section>
        <section class="logpanel" data-logpanel>
          <div class="log-head">
            <div class="segmented" data-log-tabs>
              <button class="active" data-filter="all">全部</button>
              <button data-filter="op">操作</button>
              <button data-filter="server">服务器</button>
              <button data-filter="session">连接</button>
            </div>
            <span class="hint" data-log-count></span>
            <div class="spacer"></div>
            <button class="btn sm ghost" data-log-clear>${icon("trash")}清空</button>
          </div>
          <div class="log-body" data-log-body></div>
        </section>
      </div>
    </div>`;

  const nav = root.querySelector("[data-nav]");
  nav.innerHTML = NAV.map((group) => `
    <div class="nav-group">
      <div class="nav-label">${esc(group.group)}</div>
      ${group.items.map((page) => `
        <button class="nav-item" data-route="${page.id}" title="${esc(page.label)}">
          ${icon(page.icon)}<span>${esc(page.label)}</span>
          ${page.badge ? `<span class="count" data-badge="${page.id}"></span>` : ""}
        </button>`).join("")}
    </div>`).join("");

  return {
    root,
    nav,
    content: root.querySelector("[data-content]"),
    chips: root.querySelector("[data-chips]"),
    quick: root.querySelector("[data-quick]"),
    clusterSelect: root.querySelector("[data-cluster-select]"),
    logPanel: root.querySelector("[data-logpanel]"),
    logBody: root.querySelector("[data-log-body]"),
    logCount: root.querySelector("[data-log-count]"),
    serverDot: root.querySelector("[data-server-dot]"),
    serverName: root.querySelector("[data-server-name]"),
    serverHost: root.querySelector("[data-server-host]"),
    version: root.querySelector("[data-version]"),
  };
}

let appearanceSave = Promise.resolve();
function updateAppearance(patch, persist = true) {
  setState({ ui: { ...state.ui, ...appearanceSettings({ ...state.ui, ...patch }) } });
  applyAppearance(state.ui, shell.root);
  if (!persist) return;
  const settings = appearanceSettings(state.ui);
  appearanceSave = appearanceSave.then(() => invoke("ui.save", settings))
    .catch(error => toast(`外观保存失败：${error.message}`, "err"));
}

function renderTopbar() {
  const refreshButton = shell.root.querySelector('[data-refresh-global]');
  refreshButton.disabled = globalRefreshing || !isConnected() || Boolean(state.busy);
  refreshButton.classList.toggle("busy", globalRefreshing);
  const cluster = activeCluster();
  const options = state.clusters.map((item) => `<option value="${esc(item.name)}" ${item.name === cluster?.name ? "selected" : ""}>${esc(item.displayName || `存档位 ${item.name}`)}（${esc(item.name)}）</option>`).join("");
  shell.clusterSelect.innerHTML = options || `<option value="">无存档位</option>`;
  shell.clusterSelect.disabled = !state.clusters.length;

  if (!cluster) {
    shell.chips.innerHTML = isConnected() ? `<span class="chip ghost">${icon("folder", "sm")}还没有存档位</span>` : "";
    shell.quick.innerHTML = "";
    return;
  }
  const shardChip = (shard) => {
    const bits = [];
    if (shard.running) {
      bits.push(humanDuration(shard.uptime));
      const count = onlineCount(shard);
      bits.push(count === null ? "人数暂不可用" : `${count} 人在线`);
    } else {
      bits.push(shard.exists ? "已停止" : "未创建");
    }
    return `<span class="chip ${shard.running ? "ok" : shard.exists ? "" : "ghost"}" title="${esc(shard.label)}：${esc(bits.join(" · "))}">
      <span class="dot"></span>${esc(shard.label)}<span style="color:var(--mute)">${esc(bits[0])}</span></span>`;
  };
  shell.chips.innerHTML = [
    shardChip(cluster.master),
    cluster.hasCaves ? shardChip(cluster.caves) : "",
    `<span class="chip ghost" title="房间端口">${icon("link", "sm")}${esc(cluster.master.port || "-")}</span>`,
    `<span class="chip ghost" title="地面已启用模组；配置总数 ${esc(cluster.master.mods)}">${icon("package", "sm")}${cluster.master.mods < 0 ? "配置异常" : cluster.master.modsEnabled ?? cluster.master.mods}</span>`,
    `<span class="chip ghost" title="最近存档">${icon("save", "sm")}${esc(relativeTime(cluster.master.lastSave))}</span>`,
    cluster.hasPassword ? `<span class="chip ghost" title="房间密码">${icon("lock", "sm")}</span>` : "",
  ].join("");

  const busy = Boolean(state.busy);
  const operation=ctx.roomOps.get(cluster.name);
  const pending=operation?.status==="running";
  const startPending=pending&&operation.action==="start";
  const restartPending=pending&&operation.action==="restart";
  const stopPending=pending&&operation.action==="stop";
  shell.quick.innerHTML = `
    ${busy ? `<span class="chip warn toolbar-busy" title="${esc(operation?.message||state.busy)}">${esc(operation?.message||state.busy)}</span>` : ""}
    <button class="btn sm good" data-act="start" ${cluster.running || busy || pending ? "disabled" : ""} title="${esc(startPending?operation.message:"启动房间")}" aria-label="${startPending?"开服中":"启动房间"}" aria-busy="${startPending}">${startPending?'<span class="spinner"></span>':icon("play")}<span>${startPending?"开服中":"启动"}</span></button>
    <button class="btn sm" data-act="save" ${cluster.running && !busy ? "" : "disabled"} title="保存当前进度" aria-label="保存当前进度">${icon("save")}<span>保存</span></button>
    <button class="btn sm" data-act="restart" ${cluster.running && !busy && !pending ? "" : "disabled"} title="保存并重启" aria-label="${restartPending?"重启中":"保存并重启"}" aria-busy="${restartPending}">${icon("rotate")}<span>${restartPending?"重启中":"重启"}</span></button>
    <button class="btn sm danger" data-act="stop" ${cluster.running && !busy && !pending ? "" : "disabled"} title="保存并关闭" aria-label="${stopPending?"关服中":"保存并关闭"}" aria-busy="${stopPending}">${icon("square")}<span>${stopPending?"关服中":"关闭"}</span></button>`;
}

function renderSidebar() {
  const session = state.session || {};
  const ready = isConnected();
  shell.serverDot.className = `status-dot ${ready ? "ok" : session.state === "connecting" ? "busy" : session.state === "error" ? "err" : ""}`;
  shell.serverName.textContent = ready ? (session.label || "已连接") : session.state === "connecting" ? "连接中..." : "未连接";
  shell.serverHost.textContent = ready ? (session.host || "") : (session.error || "点击添加服务器");
  const running = state.clusters.filter((item) => item.running).length;
  const badge = shell.nav.querySelector('[data-badge="clusters"]');
  if (badge) {
    badge.textContent = running ? `${running}/${state.clusters.length}` : String(state.clusters.length || "");
    badge.style.display = state.clusters.length ? "" : "none";
  }
  const onlinePlayers = onlineTotal(state.clusters);
  const dashBadge = shell.nav.querySelector('[data-badge="dashboard"]');
  if (dashBadge) {
    dashBadge.textContent = onlinePlayers === null ? "—" : String(onlinePlayers);
    dashBadge.title = onlinePlayers === null ? "在线人数暂不可用" : `${onlinePlayers} 人在线`;
    dashBadge.style.display = onlinePlayers === null || onlinePlayers > 0 ? "" : "none";
  }
}

let logFilter = "all";
let logRenderScheduled = false;
function scheduleRenderLogs() {
  if (logRenderScheduled) return;
  logRenderScheduled = true;
  setTimeout(() => {
    logRenderScheduled = false;
    renderLogs();
  }, 250);
}

function renderLogs() {
  const atBottom = shell.logBody.scrollHeight - shell.logBody.scrollTop - shell.logBody.clientHeight < 40;
  const items = state.logs.filter((entry) => logFilter === "all" || entry.kind === logFilter).slice(-400);
  shell.logBody.innerHTML = items.map((entry) => {
    const time = new Date(entry.at).toLocaleTimeString("zh-CN", { hour12: false });
    return `<div class="log-line ${entry.level || ""} ${entry.tail ? "tail" : ""}"><span class="t">${time}</span>${esc(entry.text)}</div>`;
  }).join("") || `<div class="log-line" style="color:var(--mute)">暂无日志</div>`;
  shell.logCount.textContent = `${items.length} 行`;
  if (atBottom) shell.logBody.scrollTop = shell.logBody.scrollHeight;
}

function handleEvent(event) {
  if (!event || !event.type) return;
  if (event.type === "session.log") {
    pushLog({ kind: "session", text: event.text });
  } else if (event.type === "agent.log") {
    const payload = event.payload || {};
    const text = payload.text || "";
    if (text.includes("__DSTP_ONLINE_") || text.includes("__DSTP_SAVED_") || text.includes("__DSTP_NOTICE_")) return;
    const level = /失败|错误|error|fail/i.test(text) ? "err"
      : text.startsWith("==") ? "step"
      : /Success|完成|已注册|ok/i.test(text) ? "ok" : "";
    pushLog({ kind: payload.tail ? "server" : "op", text, level, tail: Boolean(payload.tail) });
  } else if (event.type === "agent.stderr") {
    pushLog({ kind: "session", text: event.text, level: "warn" });
  } else if (event.type === "shell.output") {
    pushLog({ kind: "session", text: event.text });
  } else if (event.type === "session.state") {
    setState({ session: { ...state.session, ...(event.status || {}), state: event.state },
      ...(event.status?.system ? { system: event.status.system } : {}) });
    if (event.state === "ready") afterConnect();
    if (event.state === "idle" || event.state === "closed") afterDisconnect();
  } else if (event.type === "session.closed") {
    toast(event.reason || "连接已断开", "warn");
    setState({ session: { state: "idle" } });
    afterDisconnect();
  } else if (event.type === "agent.closed") {
    pushLog({ kind: "session", text: `远程脚本通道关闭：${event.reason || ""}`, level: "warn" });
  }
}

async function afterConnect() {
  await ctx.reloadClusters({ silent: true });
  renderTopbar();
  renderSidebar();
  await renderRoute();
  startPolling();
}

function afterDisconnect() {
  activeOperation=null;
  ctx.roomOps.disconnect();
  setState({ clusters: [], activeCluster: null, busy: null });
  stopPolling();
  renderTopbar();
  renderSidebar();
  renderRoute();
}

function startPolling() {
  stopPolling();
  const generation = pollGeneration;
  let pending = false;
  pollTimer = setInterval(async () => {
    if (pending || globalRefreshing || !isConnected() || state.busy || document.hidden) return;
    pending = true;
    try {
      await ctx.reloadClusters({ silent: true });
      if (generation !== pollGeneration || !isConnected()) return;
      renderTopbar();
      renderSidebar();
      await currentPage?.instance?.onPoll?.();
    } finally { pending = false; }
  }, 5000);
}

function stopPolling() {
  pollGeneration++;
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = null;
}

async function refreshPage() {
  renderTopbar();
  await renderRoute();
}

async function refreshGlobalStatus() {
  if (globalRefreshing || !isConnected() || state.busy) return;
  const session = state.session;
  const page = currentPage;
  const active = state.activeCluster;
  globalRefreshing = true;
  renderTopbar();
  try {
    const [status, system, rooms] = await Promise.allSettled([
      invoke("session.status"), call("system.info"), call("clusters.list", { refresh: true }),
    ]);
    if (!isConnected() || session !== state.session) return;
    if (status.status === "fulfilled" && status.value.state !== "ready") {
      setState({ session: status.value });
      afterDisconnect();
      return;
    }
    const patch = {};
    if (status.status === "fulfilled") patch.session = status.value;
    if (system.status === "fulfilled") patch.system = system.value;
    if (rooms.status === "fulfilled") {
      patch.clusters = rooms.value.clusters || [];
      if (!patch.clusters.some(room => room.name === state.activeCluster)) patch.activeCluster = patch.clusters[0]?.name || null;
    }
    setState(patch);
    renderTopbar();
    renderSidebar();
    if (page === currentPage) {
      if (active !== state.activeCluster) await refreshPage();
      else if (page?.instance?.refreshStatus) await page.instance.refreshStatus();
      else await page?.instance?.onPoll?.();
    }
    const failed = [status, system, rooms].filter(result => result.status === "rejected");
    toast(failed.length ? "部分状态刷新失败，请检查连接后重试" : "全局状态已刷新", failed.length ? "warn" : "ok");
  } catch (error) { toast(error.message || "刷新失败，请重试", "err"); }
  finally { globalRefreshing = false; renderTopbar(); }
}

async function boot() {
  const bootNode = document.getElementById("boot");
  const appNode = document.getElementById("app");
  const { mode, info } = await init();
  if (mode !== "electron") {
    bootNode.innerHTML = `<div class="boot-mark">DST</div><div class="boot-text">请在客户端里打开本界面：双击 Linux_DST服务管理.exe</div>`;
    return;
  }
  setState({ mode, appInfo: info });
  document.documentElement.dataset.platform = info?.platform || "";
  shell = buildShell(appNode);
  appNode.hidden = false;
  bootNode.remove();
  shell.version.textContent = `v${info?.version || "0.1.0"}`;

  onEvent(handleEvent);
  subscribe((_state, patch) => {
    if (patch.logs) scheduleRenderLogs();
    if (patch.busy !== undefined || patch.clusters || patch.roomOperations || patch.activeCluster !== undefined) renderTopbar();
    if (patch.session) renderSidebar();
  });

  delegate(shell.root, "click", "[data-route]", (_event, node) => navigate(node.dataset.route));
  delegate(shell.root, "click", "[data-refresh-global]", refreshGlobalStatus);
  delegate(shell.root, "click", "[data-theme-toggle]", () => {
    updateAppearance({ theme: state.ui.theme === "light" ? "dark" : "light" });
  });
  delegate(shell.root, "click", "[data-appearance]", () => openAppearance({ getUi: () => state.ui, update: updateAppearance }));
  delegate(shell.root, "click", "[data-disconnect]", async () => {
    await invoke("session.disconnect");
    toast("已断开连接", "info");
  });
  delegate(shell.root, "change", "[data-cluster-select]", (event) => {
    ctx.selectCluster(event.target.value);
  });
  delegate(shell.root, "click", "[data-toggle-log]", () => {
    shell.logPanel.classList.toggle("collapsed");
    setState({ ui: { ...state.ui, logOpen: !shell.logPanel.classList.contains("collapsed") } });
  });
  delegate(shell.root, "click", "[data-log-tabs] button", (event, node) => {
    shell.root.querySelectorAll("[data-log-tabs] button").forEach((item) => item.classList.remove("active"));
    node.classList.add("active");
    logFilter = node.dataset.filter;
    renderLogs();
  });
  delegate(shell.root, "click", "[data-log-clear]", () => clearLogs());
  delegate(shell.root, "click", "[data-act]", (event, node) => quickAction(node.dataset.act));

  window.addEventListener("hashchange", renderRoute);

  const stored = await invoke("connections.list").catch(() => ({ connections: [], activeId: null, ui: {} }));
  setState({ connections: stored.connections || [], activeConnectionId: stored.activeId,
    ui: { ...state.ui, ...(stored.ui || {}), ...appearanceSettings(stored.ui || {}) } });
  applyAppearance(state.ui, shell.root);
  shell.logPanel.classList.toggle("collapsed", state.ui.logOpen === false);
  const status = await invoke("session.status").catch(() => ({ state: "idle" }));
  setState({ session: status || { state: "idle" }, system: status?.system || null });
  if (isConnected()) await afterConnect();
  else {
    renderSidebar();
    renderTopbar();
    if (!window.location.hash) window.location.hash = "#/connections";
    await renderRoute();
  }
}

async function quickAction(action) {
  if(state.busy)return;
  const cluster = activeCluster();
  if (!cluster) return toast("请先选择一个存档位", "warn");
  const name = cluster.name;
  const labels = { start: "启动房间", stop: "关闭房间", restart: "重启房间", save: "保存进度" };
  if (action === "stop" || action === "restart") {
    const ok = await confirmDialog({
      title: labels[action],
      message: `将对「${cluster.displayName}」执行${labels[action]}，会先保存进度并通知在线玩家。`,
      confirmText: labels[action],
      danger: action === "stop",
    });
    if (!ok) return;
  }
  try {
    if(action==="save")await ctx.runOp(labels[action],()=>call("server.save",{name}));
    else await ctx.roomOps.run(action,{name,shards:cluster.hasCaves?["Master","Caves"]:["Master"],saveFirst:action==="restart"});
    toast(`${labels[action]}完成`, "ok");
    await ctx.reloadClusters({ silent: true });
    await refreshPage();
  } catch { /* 错误已在 runOp 中提示 */ }
}

boot().catch((error) => {
  const bootNode = document.getElementById("boot") || document.body;
  bootNode.innerHTML = `<div class="boot-text" style="color:var(--red)">启动失败：${esc(error.message || error)}</div>`;
});
