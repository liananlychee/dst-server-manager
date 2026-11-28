import { delegate, el, esc, openModal, setHTML, toast } from "../lib/dom.js";
import { icon } from "../lib/icons.js";
import { humanDuration, humanSize, relativeTime, GAME_MODES, INTENTIONS } from "../lib/format.js";
import { buttonHtml, fieldHtml, noteHtml, pageHead, panel, statHtml, textareaHtml } from "../lib/widgets.js";
import { createCpuMonitor } from "../lib/cpu-monitor.js";
import { onlineText, onlineTotal } from "../lib/online-players.js";
import { operationText } from "../lib/room-operations.js";

function pct(used, total) {
  if (!total) return 0;
  return Math.round((used / total) * 100);
}

export default {
  id: "dashboard",
  label: "概览",
  icon: "gauge",
  badge: true,
  needsSession: true,
  async mount(root, ctx) {
    const cpuMonitor = createCpuMonitor(ctx);
    let disposed = false;
    let renderSequence = 0;
    let updatingGame = false;
    let updateDialog = null;
    const syncRoomButtons=()=>{
      if(disposed)return;
      const cluster=ctx.cluster(),op=cluster&&ctx.roomOps?.get(cluster.name),pending=op?.status==='running';
      for(const [action,label] of Object.entries({start:'启动房间',stop:'关闭房间',restart:'重启房间',save:'保存进度'})){
        const button=root.querySelector('[data-action="'+action+'"]');if(!button)continue;
        const own=pending&&op.action===action;
        button.disabled=Boolean(ctx.state.busy)||pending||!cluster||(action==='start'?cluster.running:!cluster.running);
        button.setAttribute('aria-busy',String(own));
        button.innerHTML=icon({start:'play',stop:'square',restart:'rotate',save:'save'}[action])+'<span>'+(own?operationText(op):label)+'</span>';
      }
    };
    const offRoomOps=ctx.roomOps?.subscribe(syncRoomButtons);
    const offState=ctx.subscribe?.((_state,patch)=>{if(patch.busy!==undefined||patch.clusters||patch.roomOperations){syncRoomButtons();syncUpdateButton();}});
    const syncUpdateButton = () => {
      const button = root.querySelector('[data-action="update-game"]');
      if (button) button.disabled = updatingGame || Boolean(ctx.state.busy);
    };
    const updateGame = async () => {
      if (disposed || updatingGame || ctx.state.busy) return;
      updatingGame = true;
      syncUpdateButton();
      try {
        const [settingsData, roomsData] = await Promise.all([
          ctx.call("settings.get"),
          ctx.call("clusters.list"),
        ]);
        if (disposed) return;
        const running = roomsData.clusters.filter(room => room.running);
        const beta = settingsData.settings.beta ? "updatebeta" : "";
        const result = await new Promise(resolve => {
          updateDialog = openModal({
            title: "更新游戏",
            size: "sm",
            body: `<div class="stack">
              ${noteHtml(`将通过 SteamCMD 更新所有存档位共用的游戏服务端，沿用当前的${beta ? "测试版（updatebeta）" : "正式版（public）"}设置。`, "", "download")}
              ${running.length
                ? noteHtml(`当前运行中：${running.map(room => esc(room.displayName || room.name)).join("、")}。将提前 60 秒发送游戏内预告，自动保存进度后关闭房间，更新完成再恢复原来运行的世界。`, "warn", "alert")
                : noteHtml("所有房间均已停止，可以开始更新。下载和校验可能需要几分钟，进度会显示在操作日志中。", "", "info")}
            </div>`,
            footer: `<button class="btn ghost" data-close>取消</button><button class="btn primary" data-update-confirm>${icon("download")}开始更新</button>`,
            onClose: value => { updateDialog = null; resolve(value === true); },
          });
          const dialog = updateDialog;
          dialog.node.querySelector("[data-update-confirm]").addEventListener("click", () => dialog.close(true));
        });
        if (!result || disposed || ctx.state.busy) return;
        let updated;
        try {
          updated = await ctx.runOp("更新游戏", () => ctx.call("game.safeUpdate", { beta }));
        } catch { return; /* runOp 已提示，后端也会再次检查运行中的房间。 */ }
        if (!updated?.ok) {
          toast("游戏更新未完成，请查看操作日志", "warn", 6000);
          return;
        }
        toast(`游戏更新完成${updated.version ? `：${updated.version}` : ""}`, "ok");
        if (!disposed) await render();
      } catch (error) {
        toast(error.message || "无法读取游戏更新信息，请重试", "err", 6000);
      } finally {
        updatingGame = false;
        syncUpdateButton();
      }
    };
    const render = async () => {
      const sequence = ++renderSequence;
      const [system, agentInfo] = await Promise.all([
        ctx.call("system.info"),
        ctx.call("panel.info").catch(() => null),
      ]);
      const clusters = await ctx.reloadClusters({ silent: true });
      if (disposed || sequence !== renderSequence) return;
      const detailsOpen = root.querySelector("[data-host-details]")?.open || false;
      const running = clusters.filter((item) => item.running);
      const players = onlineTotal(clusters);
      const cluster = ctx.cluster();

      const cards = [
        statHtml({ id: "online", label: "在线玩家", value: players ?? "—", note: players === null ? "部分房间人数暂不可用" : running.length ? `每 5 秒更新 · ${running.length} 个运行中房间` : "当前没有房间在运行", iconName: "users" }),
        statHtml({ label: "运行中房间", value: `${running.length} / ${clusters.length}`, note: clusters.length ? "点击右侧房间卡片查看详情" : "还没有存档位", iconName: "server" }),
        statHtml({ label: "服务端版本", value: system.gameVersion || "未安装", note: system.gameInstalled ? "已安装" : "需要先安装游戏服务端", iconName: "package" }),
        statHtml({ label: "主机运行", value: humanDuration(system.uptime), note: `${system.os} · ${system.arch}`, iconName: "clock" }),
      ].join("");

      const memPct = pct(system.mem.total - system.mem.free, system.mem.total);
      const diskPct = pct(system.disk.total - system.disk.free, system.disk.total);

      const cpuName = (system.cpuModel || "未知处理器")
        .replace(/Intel\(R\)|AMD|Intel|\(R\)|\(TM\)/gi, "")
        .replace(/\s*CPU\s*/i, " ")
        .replace(/\s+/g, " ")
        .trim();
      const systemPanel = panel({
        title: "主机状态",
        sub: `${system.user}@${system.host}`,
        actions: `<button class="btn sm ghost" data-action="refresh" title="刷新">${icon("refresh")}刷新</button>`,
        body: `<div class="stack">
          <div class="stack">
            <div class="stat">
              <div class="stat-label">${icon("cpu", "sm")}处理器 · ${system.cpuCores} 个逻辑核心</div>
              <div class="stat-value small">${esc(cpuName)}</div>
            </div>
            <div class="cpu-monitor" data-cpu-monitor></div>
            <div class="grid c2">
              <div class="stat">
                <div class="stat-label">${icon("memory", "sm")}内存 ${memPct}%</div>
                <div class="meter ${memPct > 85 ? "red" : ""}"><span style="width:${memPct}%"></span></div>
                <div class="stat-note">${humanSize(system.mem.total - system.mem.free)} / ${humanSize(system.mem.total)}</div>
              </div>
              <div class="stat">
                <div class="stat-label">${icon("disk", "sm")}磁盘 ${diskPct}%</div>
                <div class="meter ${diskPct > 85 ? "red" : "amber"}"><span style="width:${diskPct}%"></span></div>
                <div class="stat-note">剩余 ${humanSize(system.disk.free)} / ${humanSize(system.disk.total)}</div>
              </div>
            </div>
          </div>
          <details class="host-details" data-host-details ${detailsOpen ? "open" : ""}><summary>更多主机信息</summary><dl class="kv">
            <dt>系统</dt><dd>${esc(system.os)}</dd>
            <dt>内核</dt><dd class="mono-sm">${esc(system.kernel)}</dd>
            <dt>目录</dt><dd class="mono-sm">${esc(system.home)}</dd>
            <dt>工具</dt><dd>${["screen", "curl", "wget", "tar", "crontab"].map((name) => `<span class="badge ${system.tools[name] ? "ok" : "err"}">${name}</span>`).join(" ")}</dd>
            <dt>包管理</dt><dd class="mono-sm">${esc(system.tools.packageManager || "未识别")}${system.tools.root ? " · root" : system.tools.sudo ? " · sudo" : " · 无提权"}</dd>
            <dt>面板脚本</dt><dd class="mono-sm">${esc(agentInfo?.agentVersion || "-")} · ${esc(agentInfo?.python || "-")}</dd>
            <dt>服务器时间</dt><dd>${esc(system.time)}</dd>
          </dl></details>
        </div>`,
      });

      const clusterCards = clusters.length ? `<div class="cluster-cards">
        ${clusters.map((item) => `
          <div class="cluster-card ${cluster?.name === item.name ? "active" : ""}" data-cluster="${esc(item.name)}">
            <div class="head">
              <span class="status-dot ${item.running ? "ok" : ""}"></span>
              <span class="name">${esc(item.displayName)}</span>
              <span class="slot">DST_${esc(item.name)}</span>
            </div>
            <div class="desc">${esc(item.description || "暂无简介")}</div>
            <div class="foot">
              <span class="chip ${item.running ? "ok" : ""}"><span class="dot"></span>${item.running ? `运行中 ${humanDuration(item.master.uptime)}` : "已停止"}</span>
              <span class="chip ghost">${icon("users", "sm")}<span data-room-online="${esc(item.name)}">${onlineText(item)}</span></span>
              <span class="chip ghost">${esc(GAME_MODES[item.gameMode] || item.gameMode)}</span>
              ${item.hasCaves ? '<span class="chip ghost">洞穴</span>' : ""}
              <span class="spacer"></span>
              <span class="hint">${esc(relativeTime(item.master.lastSave))}存档</span>
            </div>
          </div>`).join("")}
      </div>` : `<div class="empty">${icon("folder")}<div class="empty-title">还没有存档位</div><div class="empty-hint">到「房间管理」新建一个存档位</div></div>`;

      const wizardSteps = [
        { done: Boolean(system.gameInstalled), label: "检测并部署开服环境（运行库 + SteamCMD + 游戏服务端）", page: "environment", button: "一键部署" },
        { done: clusters.length > 0, label: "新建存档位（房间名、密码、是否开洞穴）", page: "clusters", button: "去新建" },
        { done: Boolean(cluster?.tokenSet), label: "填写集群令牌（公网房间必需；只局域网玩可跳过）", page: "room-settings", button: "去填写" },
        { done: Boolean(cluster?.running), label: "启动房间，把 IP 和直连代码发给朋友", page: "clusters", button: "去启动" },
      ];
      const needWizard = !system.gameInstalled || clusters.length === 0 || (cluster && !cluster.tokenSet && !cluster.running);
      const wizard = needWizard ? panel({
        title: "开服向导",
        sub: "从空白服务器到朋友能进服，按顺序走完四步",
        body: `<div class="stack">
          ${wizardSteps.map((step, index) => `
            <div class="row">
              <span class="badge ${step.done ? "ok" : "amber"}">${step.done ? icon("check", "sm") : index + 1}</span>
              <span class="grow">${esc(step.label)}</span>
              ${step.done ? '<span class="hint">已完成</span>' : buttonHtml({ label: step.button, iconName: "chevronRight", size: "sm", action: `wizard:${step.page}` })}
            </div>`).join("")}
        </div>`,
      }) : "";

      const quick = panel({
        title: "快捷操作",
        sub: cluster ? `当前存档位：${cluster.displayName}` : "请先选择存档位",
        actions: buttonHtml({ label: "环境体检", iconName: "shield", size: "sm", action: "env" }),
        body: `<div class="row wrap">
          ${buttonHtml({ label: "启动房间", iconName: "play", kind: "good", action: "start", disabled: !cluster || cluster.running })}
          ${buttonHtml({ label: "保存进度", iconName: "save", action: "save", disabled: !cluster?.running })}
          ${buttonHtml({ label: "重启房间", iconName: "rotate", action: "restart", disabled: !cluster?.running })}
          ${buttonHtml({ label: "关闭房间", iconName: "square", kind: "danger", action: "stop", disabled: !cluster?.running })}
          ${buttonHtml({ label: "发送公告", iconName: "megaphone", action: "announce", disabled: !cluster?.running })}
          ${buttonHtml({ label: "更新游戏", iconName: "download", action: "update-game", disabled: updatingGame || Boolean(ctx.state.busy) })}
        </div>
        ${cluster && !cluster.tokenSet ? `<div class="mt12">${noteHtml("该存档位还没有填写集群令牌，公网房间不会出现在服务器列表里。可在「房间设置 → 集群令牌」中填写。", "warn", "alert")}</div>` : ""}`,
      });

      setHTML(root, `
        <div class="dashboard-welcome">
        ${pageHead({
          title: "服务器概览",
          desc: `${system.host} · ${clusters.length} 个存档位 · ${running.length} 个运行中`,
          actions: cluster ? `<span class="chip info"><span class="dot"></span>${esc(cluster.displayName)}</span>` : "",
        })}
        </div>
        <div class="grid c4 mb12">${cards}</div>
        ${wizard}
        <div class="grid sidebar-split dashboard-grid">
          <div class="stack">
            ${panel({ title: "房间", sub: "点击卡片切换当前存档位", actions: buttonHtml({ label: "房间管理", iconName: "server", size: "sm", action: "goto-clusters" }), body: clusterCards })}
            ${quick}
          </div>
          <div class="stack">${systemPanel}</div>
        </div>`);
      cpuMonitor.attach(root.querySelector("[data-cpu-monitor]"));

      const announce = () => {
        const body = el("div", "", fieldHtml("公告内容", textareaHtml("text", "", { rows: 3, placeholder: "例如：服务器 10 分钟后重启" }), "会发送到游戏内聊天框，所有在线玩家可见"));
        const footer = el("div", "");
        footer.innerHTML = `<button class="btn ghost" data-close>取消</button><button class="btn primary" data-send>${icon("megaphone")}发送</button>`;
        const modal = openModal({ title: "发送服务器公告", body, footer, size: "sm" });
        footer.querySelector("[data-send]").addEventListener("click", async () => {
          const text = body.querySelector('[data-field="text"]').value.trim();
          if (!text) return toast("请输入公告内容", "warn");
          try {
            await ctx.runOp("发送公告", () => ctx.call("announce.send", { name: cluster.name, text }));
            toast("公告已发送", "ok");
            modal.close();
          } catch { /* 已提示 */ }
        });
      };

      delegate(root, "click", "[data-cluster]", (_event, node) => ctx.selectCluster(node.dataset.cluster));
      delegate(root, "click", "[data-action^='wizard:']", (_event, node) => ctx.navigate(node.dataset.action.split(":")[1]));
      delegate(root, "click", "[data-action]", async (_event, node) => {
        const action = node.dataset.action;
        if (action.startsWith("wizard:")) return;
        if (action === "refresh") return render();
        if (action === "goto-clusters") return ctx.navigate("clusters");
        if (action === "env") return ctx.navigate("environment");
        if(node.disabled||ctx.state.busy)return;
        if (action === "update-game") return updateGame();
        if (action === "announce") return announce();
        if (!cluster) return toast("请先选择存档位", "warn");
        const shards = cluster.hasCaves ? ["Master", "Caves"] : ["Master"];
        const labels = { start: "启动房间", stop: "关闭房间", restart: "重启房间", save: "保存进度" };
        if (!labels[action]) return;
        if (action === "stop" || action === "restart") {
          const ok = await ctx.confirm({ title: labels[action], message: `将对「${cluster.displayName}」执行${labels[action]}。`, confirmText: labels[action], danger: action === "stop" });
          if (!ok) return;
        }
        try {
          if(action!=='save'&&ctx.roomOps)await ctx.roomOps.run(action,{name:cluster.name,shards,saveFirst:action==='restart'});
          else await ctx.runOp(labels[action], () => {
            if (action === "save") return ctx.call("server.save", { name: cluster.name });
            return ctx.call(`server.${action}`, { name: cluster.name, shards });
          });
          toast(`${labels[action]}完成`, "ok");
        } catch { /* 已提示 */ }
        await render();
      });
      syncRoomButtons();
    };

    await render();
    return { refresh: render, refreshStatus: render, onPoll() {
      if (disposed) return;
      const rooms = ctx.state.clusters;
      const count = onlineTotal(rooms);
      const card = root.querySelector('[data-stat="online"]');
      if (card) {
        card.querySelector(".stat-value").textContent = count ?? "—";
        const running = rooms.filter(item => item.running).length;
        card.querySelector(".stat-note").textContent = count === null ? "部分房间人数暂不可用" : running ? `每 5 秒更新 · ${running} 个运行中房间` : "当前没有房间在运行";
      }
      root.querySelectorAll("[data-room-online]").forEach(node => {
        const room = rooms.find(item => item.name === node.dataset.roomOnline);
        if (room) node.textContent = onlineText(room);
      });
    }, destroy() { disposed = true; updateDialog?.close(); cpuMonitor.destroy();offRoomOps?.();offState?.(); } };
  },
};
