import { delegate, el, esc, openModal, setHTML, toast, confirmDialog } from "../lib/dom.js";
import { icon } from "../lib/icons.js";
import { onlineText } from "../lib/online-players.js";
import { createRoomOperations, operationText } from "../lib/room-operations.js";
import { GAME_MODES, INTENTIONS, humanSize, relativeTime } from "../lib/format.js";
import { buttonHtml, fieldHtml, inputHtml, noteHtml, pageHead, panel, readForm, selectHtml, switchHtml } from "../lib/widgets.js";

function createForm() {
  return `<div class="stack">
    ${noteHtml("存档位名称会决定服务器上的目录 <code>~/.klei/DST_名称/</code>，建议使用数字或简短英文/中文，创建后不可修改。")}
    <div class="field-row c3">
      ${fieldHtml("存档位名称", inputHtml("name", "", { placeholder: "例如 1 或 养老档" }), "对应 z.sh 的存档位编号")}
      ${fieldHtml("房间名称", inputHtml("clusterName", "我的饥荒服务器", {}))}
      ${fieldHtml("最大人数", inputHtml("maxPlayers", 6, { type: "number" }))}
    </div>
    ${fieldHtml("房间简介", inputHtml("description", "由 Linux_DST服务管理管理", {}))}
    <div class="field-row c3">
      ${fieldHtml("房间密码", inputHtml("password", "", { type: "password", placeholder: "留空则无密码" }))}
      ${fieldHtml("游戏模式", selectHtml("gameMode", GAME_MODES, "survival"))}
      ${fieldHtml("房间意图", selectHtml("intention", INTENTIONS, "cooperative"))}
    </div>
    <div class="row wrap">
      ${switchHtml("caves", true, "开启洞穴")}
      ${switchHtml("pvp", false, "玩家对战 PvP")}
      ${switchHtml("lanOnly", false, "仅局域网")}
    </div>
    ${fieldHtml("集群令牌", inputHtml("token", "", { placeholder: "pds-g^... 可稍后在房间设置里填" }), "在 accounts.kleientertainment.com/game-servers 获取")}
  </div>`;
}

export default {
  id: "clusters",
  label: "房间管理",
  icon: "server",
  badge: true,
  needsSession: true,
  async mount(root, ctx) {
    let deleteModal = null;
    let deleting = false;
    let disposed = false;
    const operations=ctx.roomOps || createRoomOperations(ctx);
    let lastClusters=[];
    function syncOperations(){
      if(disposed)return;
      root.querySelectorAll('tr[data-cluster]').forEach(row=>{
        const item=ctx.state.clusters?.find(item=>item.name===row.dataset.cluster)||lastClusters.find(item=>item.name===row.dataset.cluster);
        if(!item)return;
        const op=operations.get(item.name),pending=op?.status==="running";
        const button=row.querySelector('[data-action="toggle"]');
        button.disabled=Boolean(ctx.state.busy)||pending;
        button.setAttribute('aria-busy',String(pending));
        button.classList.toggle('good',!item.running&&!pending);
        button.innerHTML=(pending?'<span class="spinner"></span>':icon(item.running?'square':'play'))+`<span>${pending?operationText(op):item.running?'关闭':'启动'}</span>`;
        button.title=pending?op.message:item.running?'保存并关闭房间':'启动房间';
        const label=row.querySelector('[data-room-run-state]');
        label.className='badge '+(pending?'warn':item.running?'ok':op?.status==='failed'?'err':'');
        label.textContent=pending?operationText(op):item.running?'运行中':op?.status==='failed'?'操作失败':'已停止';
        const detail=row.querySelector('[data-room-operation]');
        detail.hidden=!pending&&op?.status!=='failed';detail.textContent=op?.message||'';detail.title=op?.message||'';
        row.querySelectorAll('[data-action="delete"]').forEach(node=>node.disabled=Boolean(ctx.state.busy)||pending);
      });
      root.querySelector('[data-action="stop-all"]')?.toggleAttribute('disabled',Boolean(ctx.state.busy)||!lastClusters.some(item=>item.running));
    }
    const unsubscribe=operations.subscribe(syncOperations);
    const unsubscribeState=ctx.subscribe?.((_state,patch)=>{if(patch.busy!==undefined||patch.clusters||patch.roomOperations)syncOperations();});
    const render = async () => {
      const clusters = await ctx.reloadClusters({ silent: true });
      if (disposed) return;
      lastClusters=clusters;
      const rows = clusters.map((item) => `
        <tr data-cluster="${esc(item.name)}" class="${ctx.state.activeCluster === item.name ? "selected" : ""}">
          <td class="room-name-cell">
            <div class="room-name-wrap"><span class="status-dot ${item.running ? "ok" : ""}"></span>
            <div><div class="room-display-name" title="${esc(item.displayName)}">${esc(item.displayName)}</div><div class="hint room-description" title="${esc(item.description || "")}">${esc(item.description || "")}</div></div></div>
          </td>
          <td class="mono-sm">DST_${esc(item.name)}</td>
          <td><div class="room-status-badges"><span class="badge ${item.running?'ok':''}" data-room-run-state>${item.running?'运行中':'已停止'}</span>
            ${item.hasCaves ? '<span class="badge info">洞穴</span>' : ""}
            ${item.hasPassword ? '<span class="badge">密码</span>' : ""}
            ${item.tokenSet ? "" : '<span class="badge warn">无令牌</span>'}</div><div class="hint room-operation-detail" data-room-operation hidden role="status"></div></td>
          <td class="num mono-sm">${esc(item.master.port || "-")}${item.hasCaves ? ` / ${esc(item.caves.port || "-")}` : ""}</td>
          <td class="num" data-room-online="${esc(item.name)}">${onlineText(item)} / ${esc(item.maxPlayers)}</td>
          <td class="num">${esc(GAME_MODES[item.gameMode] || item.gameMode)}</td>
          <td class="num" title="地面 / 洞穴；按配置中的启用开关统计，运行中修改需重启生效">${item.master.mods < 0 || (item.hasCaves && item.caves.mods < 0) ? '<span class="badge err">异常</span>' : `${item.master.modsEnabled ?? item.master.mods}${item.hasCaves ? ` / ${item.caves.modsEnabled ?? item.caves.mods}` : ""}<div class="hint">共配置 ${item.master.mods}${item.hasCaves ? ` / ${item.caves.mods}` : ""}</div>`}</td>
          <td class="num">${humanSize(item.sizeBytes)}</td>
          <td class="num">${esc(relativeTime(item.master.lastSave))}</td>
          <td><div class="actions">
            <button class="btn sm ${item.running ? "" : "good"}" data-action="toggle">${icon(item.running ? "square" : "play")}${item.running ? "关闭" : "启动"}</button>
            <button class="btn sm" data-action="open" title="房间设置">${icon("sliders")}</button>
            <button class="btn sm danger" data-action="delete" title="删除存档位">${icon("trash")}</button>
          </div></td>
        </tr>`).join("");

      setHTML(root, `
        ${pageHead({
          title: "房间管理",
          desc: "一个存档位对应服务器上的一个 Cluster 目录，可同时开多个房间互不影响。",
          actions: `${buttonHtml({ label: "关闭全部房间", iconName: "power", kind: "danger", action: "stop-all", disabled: !clusters.some((item) => item.running) })}
            ${buttonHtml({ label: "刷新", iconName: "refresh", action: "refresh" })}
            ${buttonHtml({ label: "新建存档位", iconName: "plus", kind: "primary", action: "create" })}`,
        })}
        ${panel({
          title: "启动选项",
          sub: "对应老脚本启动前的自动更新动作",
          body: `<div class="room-start-options">
            ${switchHtml("optDownloadMods", ctx.state.ui?.optDownloadMods !== false, "启动前自动下载/更新模组")}
            ${switchHtml("optUpdateGame", ctx.state.ui?.optUpdateGame === true, "启动前自动更新游戏服务端（默认关闭）")}
            <span class="hint">设置保存在本机客户端</span>
          </div>`,
        })}
        ${panel({
          title: `存档位列表`,
          sub: `共 ${clusters.length} 个 · 运行中 ${clusters.filter((i) => i.running).length} 个`,
          tight: true,
          body: rows ? `<div class="table-wrap room-table-wrap"><table class="table rooms-table">
            <colgroup><col class="room-col-name"><col style="width:84px"><col style="width:144px"><col style="width:116px"><col style="width:68px"><col style="width:60px"><col style="width:92px"><col style="width:82px"><col style="width:94px"><col class="room-col-actions"></colgroup>
            <thead><tr><th>房间</th><th>目录</th><th>状态</th><th class="num">端口</th><th class="num">在线</th><th class="num">模式</th><th class="num">启用模组</th><th class="num">占用</th><th class="num">最近存档</th><th style="text-align:right">操作</th></tr></thead>
            <tbody>${rows}</tbody></table></div>`
            : `<div class="empty">${icon("folder")}<div class="empty-title">服务器上还没有存档位</div><div class="empty-hint">点击「新建存档位」创建第一个房间</div></div>`,
        })}`);

      delegate(root, "click", "tr[data-cluster]", (event, node) => {
        if (event.target.closest("button")) return;
        ctx.selectCluster(node.dataset.cluster);
        root.querySelectorAll("tr[data-cluster]").forEach((row) => row.classList.toggle("selected", row === node));
      });

      delegate(root, "click", "[data-action]", async (event, node) => {
        const action = node.dataset.action;
        if (action === "refresh") return render();
        if(node.disabled || (ctx.state.busy && action!=="open"))return;
        if (action === "stop-all") {
          const running = clusters.filter((item) => item.running);
          if (!running.length) return;
          const ok = await confirmDialog({
            title: "关闭全部房间",
            message: `将保存进度并关闭 ${running.length} 个运行中的房间（${running.map((item) => item.displayName).join("、")}）。`,
            confirmText: "全部关闭",
            danger: true,
          });
          if (!ok) return;
          for (const item of running) {
            const shards = item.hasCaves ? ["Master", "Caves"] : ["Master"];
            await operations.run('stop',{name:item.name,shards});
          }
          toast("全部房间已关闭", "ok");
          await ctx.reloadClusters({ silent: true });
          return render();
        }
        if (action === "create") {
          const body = el("div", "", createForm());
          const footer = el("div", "");
          footer.innerHTML = `<button class="btn ghost" data-close>取消</button><button class="btn primary" data-ok>${icon("plus")}创建</button>`;
          const modal = openModal({ title: "新建存档位", body, footer, size: "lg" });
          footer.querySelector("[data-ok]").addEventListener("click", async (clickEvent) => {
            const values = readForm(body);
            if (!values.name) return toast("请填写存档位名称", "warn");
            const button = clickEvent.currentTarget;
            button.classList.add("busy");
            try {
              await ctx.runOp("创建存档位", () => ctx.call("clusters.create", { name: values.name, settings: values }));
              toast(`存档位 ${values.name} 已创建`, "ok");
              modal.close();
              await ctx.reloadClusters({ silent: true });
              await ctx.selectCluster(values.name);
              await render();
            } catch { /* 已提示 */ } finally {
              button.classList.remove("busy");
            }
          });
          return;
        }
        const row = node.closest("tr[data-cluster]");
        if (!row) return;
        const name = row.dataset.cluster;
        const item = clusters.find((cluster) => cluster.name === name);
        if (action === "open") {
          await ctx.selectCluster(name);
          return ctx.navigate("room-settings");
        }
        if (action === "toggle") {
          if(operations.get(name)?.status==='running'||ctx.state.busy)return;
          const shards = item.hasCaves ? ["Master", "Caves"] : ["Master"];
          try {
          if (item.running) {
            const ok = await confirmDialog({ title: "关闭房间", message: `将保存进度并关闭「${item.displayName}」。`, confirmText: "关闭", danger: true });
            if (!ok) return;
            await operations.run('stop',{name,shards});
          } else {
            await operations.run('start',{
              name,
              shards,
              options: {
                downloadMods: ctx.state.ui?.optDownloadMods !== false,
                updateGame: ctx.state.ui?.optUpdateGame === true,
              },
            });
          }
          toast("操作完成", "ok");
          await ctx.reloadClusters({ silent: true });
          return render();
          }catch(error){toast(error.message||'房间操作失败','err');syncOperations();}
          return;
        }
        if (action === "delete") {
          if (deleteModal || deleting || ctx.state.busy) return;
          const body = el("div", "", `
            <div class="confirm-text">将删除服务器上的 <code>~/.klei/DST_${esc(name)}</code> 整个目录（当前约 ${esc(humanSize(item.sizeBytes))}），此操作不可撤销。</div>
            <label class="switch mb12">
              <input type="checkbox" data-backup />
              <span class="track"></span>
              <span class="label">删除前先打包备份（更安全，但慢很多且占磁盘）</span>
            </label>
            <div class="field">
              <label class="field-label">输入 <code>${esc(name)}</code> 以确认</label>
              <input class="input" data-input value="" placeholder="${esc(name)}" />
            </div>`);
          const footer = el("div", "");
          footer.innerHTML = `<button class="btn ghost" data-cancel>取消</button><button class="btn danger" data-ok disabled>${icon("trash")}删除</button>`;
          const modal = openModal({ title: "删除存档位", body, footer, size: "sm", onClose: () => { deleteModal = null; } });
          deleteModal = modal;
          const input = body.querySelector("[data-input]");
          const okButton = footer.querySelector("[data-ok]");
          input.addEventListener("input", () => { okButton.disabled = input.value.trim() !== name; });
          input.focus();
          footer.querySelector("[data-cancel]").addEventListener("click", () => modal.close());
          okButton.addEventListener("click", async () => {
            if (deleting || input.value.trim() !== name) return;
            deleting = true;
            okButton.disabled = true;
            const backup = body.querySelector("[data-backup]").checked;
            modal.close();
            try {
              await ctx.runOp(backup ? "备份并删除存档位" : "删除存档位", () => ctx.call("clusters.delete", { name, confirm: name, backup }));
              toast("已删除", "ok");
              await ctx.reloadClusters({ silent: true });
              await render();
            } catch { /* 已提示 */ }
            finally { deleting = false; }
          });
          return;
        }
      });
      delegate(root, "change", '[data-field="optDownloadMods"], [data-field="optUpdateGame"]', async (event) => {
        const values = readForm(root);
        await ctx.invoke("ui.save", { optDownloadMods: Boolean(values.optDownloadMods), optUpdateGame: Boolean(values.optUpdateGame) });
        ctx.setState({ ui: { ...ctx.state.ui, optDownloadMods: Boolean(values.optDownloadMods), optUpdateGame: Boolean(values.optUpdateGame) } });
      });
      syncOperations();
    };

    await render();
    return { refresh: render, refreshStatus: render, onPoll() {
      if (disposed) return;
      syncOperations();
      root.querySelectorAll("[data-room-online]").forEach(node => {
        const room = ctx.state.clusters.find(item => item.name === node.dataset.roomOnline);
        if (room) node.textContent = `${onlineText(room)} / ${room.maxPlayers}`;
      });
    }, destroy() { disposed = true; deleteModal?.close();unsubscribe();unsubscribeState?.();if(!ctx.roomOps)operations.destroy(); } };
  },
};
