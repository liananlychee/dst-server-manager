import { delegate, el, esc, setHTML, toast } from "./dom.js";
import { humanSize } from "./format.js";
import { icon } from "./icons.js";
import { noteHtml, panel, selectHtml, statHtml } from "./widgets.js";

const LABELS = { pauseEmpty: "开启无人时暂停", journal: "清理 systemd 归档日志", services: "临时停止所选后台服务", gamePriority: "提高游戏 CPU 调度优先级", memory: "临时释放文件缓存" };
const signedSize = value => `${value >= 0 ? "+" : "−"}${humanSize(Math.abs(value))}`;

export function mountResourceOptimization(root, ctx) {
  let data = null;
  let result = null;
  let error = "";
  let busy = false;
  let disposed = false;
  let initialized = false;
  let days = 7;
  let sort = "memory";
  let dialog = null;
  const selected = new Set();
  const services = new Set();

  const available = id => data && (id === "pauseEmpty" ? data.rooms.some(room => !room.enabled)
    : id === "journal" ? data.root && data.journal.available : id === "gamePriority" ? data.root && data.gameProcesses > 0
      : id === "memory" ? data.cacheRelease : false);
  const chosen = () => [...selected].filter(available).concat(services.size && data?.root ? ["services"] : []);
  const option = (id, description) => `<label class="cleanup-category ${selected.has(id) ? "selected" : ""}">
    <input type="checkbox" data-resource-option="${id}" ${selected.has(id) ? "checked" : ""} ${busy || !available(id) ? "disabled" : ""}>
    <span class="grow"><strong>${LABELS[id]}</strong><span class="hint">${description}</span></span></label>`;

  function render() {
    if (disposed) return;
    const advancedOpen = !!root.querySelector("[data-resource-advanced]")?.open;
    if (!data) {
      setHTML(root, panel({ title: "服务器资源诊断", body: error ? `${noteHtml(esc(error), "danger", "alert")}<button class="btn mt12" data-resource-action="refresh">重试</button>` : '<div class="loading"><span class="spinner"></span>正在采样 CPU、内存及进程占用…</div>' }));
      return;
    }
    const memory = data.memory;
    const usedPercent = memory.total ? Math.round(memory.used * 100 / memory.total) : 0;
    const processes = [...data.processes].sort((a, b) => (b[sort] || 0) - (a[sort] || 0));
    const roomsOff = data.rooms.filter(room => !room.enabled).map(room => room.name);
    setHTML(root, `<div class="row wrap mb12"><span class="hint grow">仅在打开此页或手动刷新时采样，避免持续轮询增加负担。</span>
      <button class="btn" data-resource-action="refresh" ${busy ? "disabled" : ""}>${icon("refresh")}${busy ? "处理中…" : "刷新资源状态"}</button></div>
      <div class="grid c3 mb12">
        ${statHtml({ label: "内存实际占用", value: `${usedPercent}%`, meter: usedPercent, meterKind: usedPercent > 85 ? "warn" : "", note: `可用 ${humanSize(memory.available)} / 总计 ${humanSize(memory.total)}；可回收缓存 ${humanSize(memory.cache)}`, iconName: "server" })}
        ${statHtml({ label: "CPU 当前占用", value: data.cpu.usage == null ? "—" : `${data.cpu.usage}%`, meter: data.cpu.usage, note: `${data.cpu.cores.length} 个核心；进程表 100% 表示占满一个核心`, iconName: "cpu" })}
        ${statHtml({ label: "磁盘可用", value: humanSize(data.disk.free), note: `总计 ${humanSize(data.disk.total)}；交换空间已用 ${humanSize(memory.swapUsed)} / ${humanSize(memory.swapTotal)}`, iconName: "disk" })}
      </div>
      ${error ? noteHtml(esc(error), "danger", "alert") : ""}
      ${panel({ title: "占用分析与优化项目", sub: `DST 共 ${data.gameProcesses} 个进程，占用约 ${humanSize(data.gameMemory)} 内存（RSS，含共享页）。`, body: `<div class="stack">
        ${noteHtml(`游戏进程内存需要通过减少重型模组、关闭不用的世界来持续降低。Linux 文件缓存会按需回收，已计入上方可用内存；释放缓存不能释放游戏自身占用。`, usedPercent > 85 ? "warn" : "", "info")}
        <div class="row wrap"><button class="btn sm" data-resource-go="mods">查看模组</button><button class="btn sm" data-resource-go="clusters">管理运行房间</button><button class="btn sm" data-resource-go="environment">管理交换空间</button></div>
        ${!data.root ? noteHtml("当前连接没有 root 权限，可查看资源和设置无人暂停；系统日志、服务与 CPU 调度调整需要 root 连接。", "warn", "shield") : ""}
        <div class="cleanup-categories">
          ${option("pauseEmpty", roomsOff.length ? `为存档位 ${esc(roomsOff.join("、"))} 开启无人暂停，降低无人游玩时的计算开销。仅保存设置，运行房间需自行重启。` : "所有房间已开启无人暂停，或尚未创建房间。")}
          ${option("journal", `删除超过 ${days} 天的 systemd 归档日志；保留当前日志，不触及存档或脚本。${data.journal.available ? "" : "此系统没有 journalctl。"}`)}
        </div>
        <div class="row wrap"><span class="hint">系统日志保留</span><div style="width:140px">${selectHtml("resource-days", [[1,"1 天"],[7,"7 天"],[14,"14 天"],[30,"30 天"],[90,"90 天"]], days, {disabled:busy})}</div><span class="hint resource-journal-usage">${esc(data.journal.usage || "暂无系统日志用量信息")}</span></div>
        <details data-resource-advanced><summary class="hint">高级选项 · 默认不选</summary><div class="cleanup-categories mt12">
          ${option("gamePriority", "将当前 DST 线程设为 nice -5，在 CPU 竞争时优先分配；不会降低游戏计算量。可恢复原值，房间重启后需重新应用。")}
          ${option("memory", "同步磁盘后临时释放文件和目录缓存；不会释放游戏进程内存，后续读盘及 CPU 开销可能增加。不设为定时任务。")}
        </div></details>
      </div>` })}
      ${panel({ title: "可选后台服务", sub: "逐项勾选后临时停止，可恢复；保留开机启动设置。不要勾选正在使用的硬件功能。", body: data.services.length ? `<div class="cleanup-categories">${data.services.map(service => `<label class="cleanup-category ${services.has(service.id) ? "selected" : ""}">
          <input type="checkbox" data-resource-service="${esc(service.id)}" ${services.has(service.id) ? "checked" : ""} ${busy || !data.root || !service.active ? "disabled" : ""}>
          <span class="grow"><strong>${esc(service.label)} <code>${esc(service.id)}</code></strong><span class="hint">${esc(service.impact)}</span></span>
          <span class="cleanup-amount">${service.memory == null ? "—" : humanSize(service.memory)}<small>${service.active ? "运行中" : "已停止"}</small></span></label>`).join("")}</div>` : '<div class="hint">未发现列表内的可选服务；不会自动停用其他后台程序。</div>' })}
      ${panel({ title: "执行所选优化", body: `<div class="stack">
        <div class="row wrap"><button class="btn primary" data-resource-action="apply" ${busy || error || !chosen().length ? "disabled" : ""}>${icon("sliders")}应用所选 ${chosen().length} 项优化</button>
          <button class="btn" data-resource-action="restore" ${busy || !data.root || !data.canRestore ? "disabled" : ""}>${icon("undo")}恢复服务与 CPU 优先级</button></div>
        <div class="hint">执行前列出具体项目和影响。日志清理无法还原；无人暂停请在房间设置中调整。结果显示实际完成、失败项目和资源变化。</div>
        ${result ? `<div class="resource-result" role="status">${(result.results || []).map(item => `<div class="mt8"><span class="badge ${item.ok ? "ok" : "warn"}">${item.ok ? "完成" : "未完成"}</span> ${esc(item.message)}</div>`).join("")}
          ${result.before ? `<div class="hint mt12">可用内存变化 ${signedSize(result.after.memory.available - result.before.memory.available)}；可用磁盘变化 ${signedSize(result.after.disk.free - result.before.disk.free)}。这些是执行前后快照差值，期间其他进程也会影响结果。</div>` : ""}</div>` : ""}
      </div>` })}
      ${panel({ title: "进程占用", sub: `共采样 ${data.processCount} 个进程，列出内存或 CPU 占用靠前的进程；只显示程序名，不暴露命令中的令牌或密码。`, actions: selectHtml("resource-sort", [["memory","按内存排序"],["cpu","按 CPU 排序"]], sort), tight:true,
        body: `<div class="table-wrap resource-process-list"><table class="table"><thead><tr><th>程序 / PID</th><th>类型</th><th class="num">内存 RSS</th><th class="num">CPU</th><th class="num">nice</th></tr></thead><tbody>${processes.map(process => `<tr><td><strong>${esc(process.name || "未知程序")}</strong><div class="hint mono-sm">${esc(process.pid)}</div></td><td><span class="badge ${process.game ? "ok" : ""}">${process.game ? "DST 游戏" : "系统 / 其他"}</span></td><td class="num nowrap">${humanSize(process.memory)}</td><td class="num">${process.cpu == null ? "—" : `${esc(process.cpu)}%`}</td><td class="num">${esc(process.nice)}</td></tr>`).join("")}</tbody></table></div>` })}`);
    if (advancedOpen) root.querySelector("[data-resource-advanced]").open = true;
  }

  async function refresh() {
    if (busy || disposed) return;
    busy = true; error = ""; render();
    try {
      const next = await ctx.call("system.resources", {});
      if (disposed) return;
      data = next;
      if (!initialized) { for (const id of ["pauseEmpty", "journal"]) if (available(id)) selected.add(id); initialized = true; }
      for (const id of [...selected]) if (!available(id)) selected.delete(id);
      for (const id of [...services]) if (!data.services.some(service => service.id === id && service.active)) services.delete(id);
    } catch (err) { if (!disposed) error = err.message; }
    finally { busy = false; render(); }
  }

  function ask(title, lines, danger = false) {
    return new Promise(resolve => {
      const body = el("div", "stack", lines.map(line => `<div>${esc(line)}</div>`).join(""));
      const footer = el("div", "", `<button class="btn ghost" data-cancel>取消</button><button class="btn ${danger ? "danger" : "primary"}" data-confirm>确认执行</button>`);
      dialog = ctx.modal({title, body, footer, onClose: value => { dialog = null; resolve(value === true); }});
      footer.querySelector("[data-cancel]").onclick = () => dialog?.close();
      footer.querySelector("[data-confirm]").onclick = () => dialog?.close(true);
    });
  }

  delegate(root, "change", "[data-resource-option]", (_event, node) => {
    if (busy) return;
    if (node.checked) selected.add(node.dataset.resourceOption); else selected.delete(node.dataset.resourceOption);
    render();
  });
  delegate(root, "change", "[data-resource-service]", (_event, node) => { if (busy) return; if (node.checked) services.add(node.dataset.resourceService); else services.delete(node.dataset.resourceService); render(); });
  delegate(root, "change", '[data-field="resource-days"]', (_event, node) => { if (!busy) { days = Number(node.value); render(); } });
  delegate(root, "change", '[data-field="resource-sort"]', (_event, node) => { sort = node.value; render(); });
  delegate(root, "click", "[data-resource-go]", (_event, node) => ctx.navigate(node.dataset.resourceGo));
  delegate(root, "click", "[data-resource-action]", async (_event, node) => {
    const action = node.dataset.resourceAction;
    if (busy || disposed) return;
    if (action === "refresh") return refresh();
    const actions = chosen();
    if (action === "apply" && (!actions.length || error)) return;
    if (action === "restore" && !data?.canRestore) return;
    const chosenServices = [...services];
    const descriptions = actions.map(id => id === "services" ? `临时停止：${chosenServices.join("、")}` : id === "journal" ? `清理超过 ${days} 天的 systemd 归档日志，无法还原` : id === "memory" ? "临时释放缓存：后续读盘可能增加，不释放游戏进程内存" : id === "pauseEmpty" ? "为所有未开启的房间保存无人暂停设置，运行房间需自行重启" : "将当前 DST 线程设为 nice -5，可恢复原值");
    busy = true; render();
    const confirmed = await ask(action === "restore" ? "恢复服务与 CPU 优先级" : "确认服务器优化项目", action === "restore" ? ["重新启动本面板临时停止的服务，并恢复仍在运行的原 DST 线程优先级。", "保留之后手动修改的优先级；不会恢复已删除日志或变更无人暂停设置。"] : descriptions, actions.includes("journal"));
    if (!confirmed || disposed) { busy = false; render(); return; }
    try {
      if (action === "apply") result = await ctx.runOp("优化服务器资源", () => ctx.call("system.optimize", {actions, services:chosenServices, days, confirm:"优化服务器资源"}));
      else {
        const restored = await ctx.runOp("恢复服务与优先级", () => ctx.call("system.optimizationRestore", {confirm:"恢复服务与优先级"}));
        result = {results:[{ok:!restored.errors.length, message:`已恢复 ${restored.restored} 项${restored.errors.length ? `；${restored.errors.join("；")}` : ""}`} ]};
      }
      if (!disposed) toast("操作结束，请查看逐项结果", result.results.some(item => !item.ok) ? "warn" : "ok");
    } catch (err) { if (!disposed) { result = {results:[{ok:false, message:err.message}]}; toast(err.message, "err"); } }
    finally { busy = false; render(); }
    await refresh();
  });
  render();
  return { refresh, isBusy:() => busy, destroy() { disposed = true; dialog?.close(); } };
}
