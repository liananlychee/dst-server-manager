import { delegate, el, esc, setHTML, toast } from "../lib/dom.js";
import { icon } from "../lib/icons.js";
import { characterName } from "../lib/format.js";
import { buttonHtml, noteHtml, panel, selectHtml, switchHtml } from "../lib/widgets.js";

const QUICK_COMMANDS = [
  { label: "保存进度", command: "c_save()" },
  { label: "回档 1 次", command: "c_rollback(1)" },
  { label: "回档 3 次", command: "c_rollback(3)" },
  { label: "安全关闭", command: "c_shutdown(true)" },
];

export default {
  id: "console",
  label: "控制台",
  icon: "terminal",
  needsSession: true,
  async mount(root, ctx) {
    let shard = "Master";
    let chat = false;
    let live = false;
    let tailOps = [];
    let destroyed = false;
    let playersLoading = null;
    let moderating = false;

    function syncPlayerActions() {
      root.querySelectorAll('[data-player-act]').forEach(node => {
        node.disabled = moderating;
      });
    }

    const cluster = () => ctx.cluster();

    const render = async () => {
      const active = cluster();
      setHTML(root, `
        <div class="page-head">
          <div>
            <h1 class="page-title">服务器控制台</h1>
            <p class="page-desc">查看服务端日志、发送控制台指令、管理在线玩家。日志来自 <code>server_log.txt</code>，指令通过 screen 会话注入。</p>
          </div>
          <div class="page-actions">
            <div class="segmented" data-shards>
              <button class="${shard === "Master" ? "active" : ""}" data-shard="Master">${icon("map", "sm")}地面</button>
              <button class="${shard === "Caves" ? "active" : ""}" data-shard="Caves" ${active?.hasCaves ? "" : "disabled"}>${icon("folder", "sm")}洞穴</button>
            </div>
            ${switchHtml("chat", chat, "只看聊天")}
            ${switchHtml("live", live, "实时跟踪")}
          </div>
        </div>
        <div class="split" style="grid-template-columns: minmax(0,1.65fr) minmax(0,1fr)">
          <div class="stack">
            ${panel({
              title: "服务端日志",
              sub: active ? `${active.displayName} · ${shard === "Master" ? "地面" : "洞穴"}` : "未选择存档位",
              actions: `${buttonHtml({ label: "加载最近", iconName: "refresh", size: "sm", action: "reload" })}
                ${buttonHtml({ label: "清屏", iconName: "trash", size: "sm", action: "clear" })}`,
              tight: true,
              body: `<div class="log-body" data-log style="height:min(46vh,460px)">${esc("加载中...")}</div>`,
              foot: `<div class="console-input">
                  <input class="input" data-command placeholder='输入 Lua 控制台命令，回车发送，例如 c_announce("10 分钟后重启")' />
                  ${buttonHtml({ label: "发送", iconName: "chevronRight", kind: "primary", action: "send" })}
                </div>
                <div class="cmd-grid mt8">
                  ${QUICK_COMMANDS.map((item, index) => `<button class="btn sm" data-quick="${index}" title="${esc(item.command)}">${esc(item.label)}</button>`).join("")}
                </div>
                <div class="hint mt8">指令要求对应世界正在运行，且 cluster.ini 中 console_enabled = true；指令原样写入 screen 会话。</div>`,
            })}
          </div>
          <div class="stack">
            ${panel({ title: "在线玩家", sub: "", actions: `<button class="btn sm ghost" data-action="players">${icon("refresh")}</button>`, tight: true, body: `<div data-players>${esc("加载中...")}</div>` })}
            ${panel({
              title: "发布公告",
              body: `<div class="stack">
                <input class="input" data-announce placeholder="例如：服务器 5 分钟后重启" />
                <div class="row">${buttonHtml({ label: "发送到游戏内", iconName: "megaphone", kind: "primary", action: "announce" })}</div>
              </div>`,
            })}
          </div>
        </div>`);

      bind();
      await Promise.all([loadLog(), loadPlayers()]);
      if (live) startLive();
    };

    const logNode = () => root.querySelector("[data-log]");

    function appendLines(lines, kind = "") {
      lines = lines.filter(line => !line.includes("__DSTP_ONLINE_") && !line.includes("__DSTP_SAVED_") && !line.includes("__DSTP_NOTICE_") && !line.includes("__DSTP_MODERATE_"));
      const node = logNode();
      if (!node) return;
      const atBottom = node.scrollHeight - node.scrollTop - node.clientHeight < 60;
      const html = lines.map((line) => {
        const level = /error|fail|失败/i.test(line) ? "err" : /\[Say\]|\[Join|\[Leave/.test(line) ? "" : "";
        return `<div class="log-line ${level} ${kind}">${esc(line)}</div>`;
      }).join("");
      if (node.dataset.filled !== "1") {
        node.innerHTML = html;
        node.dataset.filled = "1";
      } else {
        node.insertAdjacentHTML("beforeend", html);
        while (node.childElementCount > 3000) node.firstElementChild.remove();
      }
      if (atBottom) node.scrollTop = node.scrollHeight;
    }

    async function loadLog() {
      const active = cluster();
      const node = logNode();
      if (!active || !node) return;
      node.dataset.filled = "";
      node.innerHTML = `<div class="log-line" style="color:var(--mute)">加载中...</div>`;
      try {
        const data = await ctx.call("console.log", { name: active.name, shards: [shard], chat, lines: 500 });
        const lines = data.logs?.[shard]?.lines || [];
        node.innerHTML = "";
        node.dataset.filled = "1";
        appendLines(lines.length ? lines : ["（暂无日志，世界可能还没启动过）"]);
      } catch (error) {
        node.innerHTML = `<div class="log-line err">${esc(error.message)}</div>`;
      }
    }

    async function loadPlayers(refresh = false) {
      const active = cluster();
      const node = root.querySelector("[data-players]");
      if (!active || !node || destroyed || moderating || playersLoading === node) return;
      playersLoading = node;
      try {
        const data = await ctx.call("players.list", { name: active.name, refresh });
        if (destroyed || !node.isConnected || cluster()?.name !== active.name) return;
        const signature = JSON.stringify([data.running, data.count, data.playersAvailable, data.playersError, data.players]);
        if (node.dataset.signature === signature) return;
        node.dataset.signature = signature;
        if (!data.running) {
          node.innerHTML = `<div class="empty">${icon("users")}<div class="empty-title">房间未运行</div><div class="empty-hint">启动后才能看到在线玩家</div></div>`;
          return;
        }
        if (data.playersAvailable === false || data.count === null) {
          node.innerHTML = `<div class="empty">${icon("alert")}<div class="empty-title">暂时无法读取在线玩家</div><div class="empty-hint">${esc(data.playersError || "请稍后刷新")}</div></div>`;
          return;
        }
        if (!data.players.length) {
          node.innerHTML = `<div class="empty">${icon("users")}<div class="empty-title">当前没有玩家在线</div></div>`;
          return;
        }
        node.innerHTML = data.players.map((player) => {
          const configuredAdmin = player.adminConfigured ?? Boolean(player.admin);
          const adminPending = configuredAdmin !== Boolean(player.admin);
          const adminLabel = configuredAdmin ? "取消管理员" : "设为管理员";
          const adminStatus = adminPending
            ? configuredAdmin ? "待设为管理员 · 重启后生效" : "待取消管理员 · 重启后生效"
            : player.admin ? "管理员" : "普通玩家";
          return `
          <div class="player-row online-player" data-online-player="${esc(player.klei)}">
            <div class="online-player-head">
              <div class="avatar">${esc(Array.from(player.name || "?")[0].toUpperCase())}</div>
              <div class="grow">
                <div class="online-player-name">${esc(player.name)}</div>
                <div class="hint online-player-meta">${esc(characterName(player.prefab))} · ${esc(player.shard === "Master" ? "地面" : player.shard === "Caves" ? "洞穴" : player.state === "migrating" ? "切换世界中" : "选角或连接中")}
                  <span class="${configuredAdmin || player.admin ? "badge amber" : "hint"}">${adminStatus}</span></div>
              </div>
            <div class="row-actions">
              <button class="btn icon sm ghost" data-player-act="admin" data-admin="${configuredAdmin}" data-klei="${esc(player.klei)}" data-name="${esc(player.name)}" title="${adminLabel}" aria-label="${esc(player.name)} ${adminLabel}" aria-pressed="${configuredAdmin}" ${moderating ? "disabled" : ""}>${icon("shield")}</button>
              <button class="btn icon sm ghost" data-player-act="kick" data-klei="${esc(player.klei)}" data-name="${esc(player.name)}" title="踢出房间并确认玩家离线" ${moderating ? "disabled" : ""}>${icon("x")}</button>
              <button class="btn icon sm danger" data-player-act="ban" data-klei="${esc(player.klei)}" data-name="${esc(player.name)}" title="立即封禁并踢出房间" ${moderating ? "disabled" : ""}>${icon("lock")}</button>
            </div>
            </div>
            <dl class="online-player-ids"><dt>Klei ID</dt><dd>${esc(player.klei)}</dd><dt>Steam ID</dt><dd>${esc(player.steam || "—")}</dd></dl>
          </div>`;
        }).join("");
      } catch (error) {
        if (destroyed || !node.isConnected) return;
        delete node.dataset.signature;
        node.innerHTML = `<div class="panel-body"><div class="section-note danger">${icon("alert")}<div>${esc(error.message)}</div></div></div>`;
      } finally { if (playersLoading === node) playersLoading = null; }
    }

    async function startLive() {
      const active = cluster();
      if (!active) return;
      await stopLive();
      try {
        const data = await ctx.call("console.tail.start", { name: active.name, shards: [shard], chat });
        tailOps = (data.streams || []).map((item) => item.op);
        toast("已开始实时跟踪", "ok");
      } catch (error) {
        live = false;
        const node = root.querySelector('[data-field="live"]');
        if (node) node.checked = false;
        toast(error.message, "err");
      }
    }

    async function stopLive() {
      if (!tailOps.length) return;
      try {
        await ctx.call("console.tail.stop", { ops: tailOps });
      } catch { /* 断开时忽略 */ }
      tailOps = [];
    }

    async function sendCommand(command) {
      const active = cluster();
      if (!active) return toast("请先选择存档位", "warn");
      if (!command.trim()) return;
      try {
        await ctx.call("console.exec", { name: active.name, shards: [shard], command: command.trim() });
        appendLines([`> ${command.trim()}`, "指令已发送（结果请看日志）"], "step");
      } catch (error) {
        toast(error.message, "err");
      }
    }

    function bind() {
      delegate(root, "click", "[data-shard]", (event, node) => {
        if (node.disabled) return;
        shard = node.dataset.shard;
        root.querySelectorAll("[data-shard]").forEach((item) => item.classList.toggle("active", item === node));
        loadLog();
      });
      delegate(root, "change", '[data-field="chat"]', (event) => {
        chat = event.target.checked;
        loadLog();
      });
      delegate(root, "change", '[data-field="live"]', async (event) => {
        live = event.target.checked;
        if (live) await startLive();
        else await stopLive();
      });
      delegate(root, "click", "[data-action]", async (_event, node) => {
        const action = node.dataset.action;
        if (action === "reload") return loadLog();
        if (action === "clear") {
          const node2 = logNode();
          node2.innerHTML = "";
          node2.dataset.filled = "1";
          return;
        }
        if (action === "players") return loadPlayers(true);
        if (action === "announce") {
          const input = root.querySelector("[data-announce]");
          const text = input.value.trim();
          if (!text) return toast("请输入公告内容", "warn");
          try {
            await ctx.call("announce.send", { name: cluster().name, text });
            input.value = "";
            toast("公告已发送", "ok");
          } catch (error) {
            toast(error.message, "err");
          }
        }
      });
      delegate(root, "click", "[data-action='send']", () => {
        const input = root.querySelector("[data-command]");
        sendCommand(input.value);
        input.value = "";
      });
      delegate(root, "click", "[data-quick]", (_event, node) => {
        const item = QUICK_COMMANDS[Number(node.dataset.quick)];
        root.querySelector("[data-command]").value = item.command;
      });
      delegate(root, "keydown", "[data-command]", (event) => {
        if (event.key === "Enter") {
          sendCommand(event.target.value);
          event.target.value = "";
        }
      });
      delegate(root, "click", "[data-player-act]", async (event, node) => {
        const active = cluster();
        const klei = node.dataset.klei;
        const action = node.dataset.playerAct;
        if (!active || moderating || node.disabled || ctx.state.busy) return;
        const name = active.name, sessionId = ctx.state.session?.id;
        moderating = true;
        syncPlayerActions();
        node.setAttribute("aria-busy", "true");
        try {
          if (action === "admin") {
            const enabled = node.dataset.admin !== "true";
            const result = await ctx.runOp(enabled ? "设置管理员" : "取消管理员", () => ctx.call("players.setList", { name, kind: "adminlist", klei, enabled }));
            if (!destroyed && ctx.state.session?.id === sessionId) {
              const message = enabled ? `已将 ${node.dataset.name} 设为管理员` : `已取消 ${node.dataset.name} 的管理员权限`;
              toast(`${message}，${result.restartRequired ? "重启房间后生效" : "下次启动房间时生效"}`, "ok");
            }
          } else {
            const result = await ctx.runOp(action === "kick" ? "踢出玩家" : "封禁玩家", () => ctx.call("players.moderate", { name, klei, action }));
            if (!destroyed && ctx.state.session?.id === sessionId) toast(result.message, result.status === "done" ? "ok" : "warn");
          }
        } catch { /* runOp 已显示服务端确认失败的具体原因。 */ }
        finally {
          moderating = false;
          if (!destroyed) {
            node.removeAttribute("aria-busy");
            syncPlayerActions();
            const target = root.querySelector("[data-players]");
            if (target) delete target.dataset.signature;
            if (ctx.state.session?.id === sessionId && cluster()?.name === name) {
              await loadPlayers(true);
              await ctx.reloadClusters({ silent: true });
            }
          }
        }
      });
    }

    const offEvent = ctx.onEvent?.((event) => {
      if (event.type === "agent.log" && event.payload?.tail) appendLines([event.payload.text], "tail");
    });

    await render();
    return {
      refresh: render,
      onPoll: () => loadPlayers(),
      destroy() {
        destroyed = true;
        stopLive();
        offEvent?.();
      },
    };
  },
};
