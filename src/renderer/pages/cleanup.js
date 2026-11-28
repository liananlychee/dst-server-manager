import { delegate, el, esc, openModal, setHTML, toast } from "../lib/dom.js";
import { icon } from "../lib/icons.js";
import { humanSize } from "../lib/format.js";
import { buttonHtml, noteHtml, pageHead, panel, selectHtml, statHtml } from "../lib/widgets.js";
import { mountResourceOptimization } from "../lib/resource-optimization.js";

const DESCRIPTIONS = {
  logs: "地面和洞穴自动归档的旧日志，清理前保存历史玩家索引。",
  dumps: "已识别格式的 core / dmp 崩溃转储，用于故障分析。",
  downloads: "过期的游戏下载残留和 SteamCMD 更新包，可重新下载。房间运行或下载更新期间跳过。",
  systemPackages: "与游戏无关的 APT / DNF / YUM 软件包缓存。软件包管理器运行时跳过。",
  systemLogs: "系统及常见服务的旧轮转日志，保留当前正在写入的日志。",
  systemTemp: "仅 /var/tmp 下过期且长期未访问的 .tmp / .temp / .part 文件，不清理目录及游戏命名的文件。",
};
const CLEANUP_GROUPS = {
  game: [["logs", "历史日志"], ["dumps", "崩溃转储"], ["downloads", "下载与更新缓存"]],
  system: [["systemPackages", "系统软件包缓存"], ["systemLogs", "系统轮转日志"], ["systemTemp", "系统过期临时文件"]],
};

export default {
  id: "cleanup",
  label: "释放磁盘",
  icon: "disk",
  needsSession: true,
  async mount(root, ctx) {
    setHTML(root, `${pageHead({title:"释放磁盘与资源优化", desc:"按顺序查看游戏文件、系统文件和服务器资源，各区域可分别扫描与处理。"})}
      <h2 class="cleanup-section-title">${icon("package")}游戏文件清理</h2><div data-cleanup-section="game"></div>
      <h2 class="cleanup-section-title">${icon("disk")}系统文件清理 · 与游戏无关</h2><div data-cleanup-section="system"></div>
      <h2 class="cleanup-section-title">${icon("cpu")}内存 / CPU 优化</h2><div data-cleanup-section="resources"></div>`);
    const parts = [
      mountDiskCleanup(root.querySelector('[data-cleanup-section="game"]'), ctx, "game"),
      mountDiskCleanup(root.querySelector('[data-cleanup-section="system"]'), ctx, "system"),
      mountResourceOptimization(root.querySelector('[data-cleanup-section="resources"]'), ctx),
    ];
    await Promise.allSettled(parts.map(part => part.refresh()));
    return { refresh: () => Promise.allSettled(parts.map(part => part.refresh())), destroy() { parts.forEach(part => part.destroy()); } };
  },
};

function mountDiskCleanup(root, ctx, scope) {
    let days = 7;
    let plan = null;
    let result = null;
    let busy = false;
    let disposed = false;
    let scanError = "";
    let cleanupDialog = null;
    const selected = new Set(scope === "system" ? ["systemPackages", "systemLogs"] : ["logs", "dumps"]);

    const totals = () => (plan?.groups || []).filter(group => selected.has(group.id))
      .reduce((total, group) => ({ count: total.count + group.count, bytes: total.bytes + group.bytes }), { count: 0, bytes: 0 });

    function render() {
      if (disposed) return;
      const total = totals();
      const files = (plan?.files || []).filter(file => selected.has(file.group));
      const resultHtml = result ? panel({
        title: result.errorCount || result.skippedCount ? "清理结束，部分文件已跳过" : "清理完成",
        sub: `删除 ${result.removed} 个文件，占用 ${humanSize(result.bytes)}，当前磁盘可用 ${humanSize(result.disk.free)}`,
        body: `<div class="row wrap"><span class="badge ok">已清理 ${result.removed} 项</span><span class="badge">跳过 ${result.skippedCount} 项</span><span class="badge ${result.errorCount ? "warn" : ""}">失败 ${result.errorCount} 项</span></div>
          ${result.historyArchived?.length ? '<div class="hint mt8">相关存档位的历史玩家索引已保留，可继续按昵称管理名单。</div>' : ""}
          ${[...(result.errors || []), ...(result.skipped || [])].slice(0, 5).map(item => `<div class="hint mt8 cleanup-path">${esc(item.path)} · ${esc(item.reason)}</div>`).join("")}`,
      }) : "";
      setHTML(root, `<div class="row wrap mb12"><span class="hint grow">${scope === "system" ? "与游戏无关的系统软件包缓存、轮转日志和过期临时文件" : "DST 自动产生的旧日志、崩溃转储和下载缓存"}</span>
        ${buttonHtml({ label: busy ? "处理中…" : "重新扫描", iconName: "search", action: "scan", disabled: busy })}</div>
        <div class="grid c3 mb12">
          ${statHtml({ label: "预计可释放", value: plan ? humanSize(total.bytes) : "—", note: "仅统计已选类型的磁盘占用", iconName: "disk" })}
          ${statHtml({ label: "可清理文件", value: plan ? total.count : "—", note: `超过 ${days} 天未修改的文件`, iconName: "file" })}
          ${statHtml({ label: "磁盘可用", value: plan ? humanSize(plan.disk.free) : "—", note: plan ? `总容量 ${humanSize(plan.disk.total)}` : "扫描后显示服务器磁盘信息", iconName: "server" })}
        </div>
        ${resultHtml}
        ${panel({ title: "清理项目", sub: "清理后无法还原，请先检查下方文件预览。", body: `<div class="stack">
          <div class="row wrap"><label for="cleanup-days-${scope}" class="field-label">保留最近</label>
            <div style="width:150px">${selectHtml("cleanup-days", [[1, "1 天"], [7, "7 天"], [14, "14 天"], [30, "30 天"], [90, "90 天"]], days, { disabled: busy }).replace("<select", `<select id="cleanup-days-${scope}"`)}</div>
            <span class="hint">仅清理超过此时间未修改的文件</span></div>
          <div class="cleanup-categories">${(plan?.groups || CLEANUP_GROUPS[scope].map(([id, label]) => ({ id, label }))).map(group => `
            <label class="cleanup-category ${selected.has(group.id) ? "selected" : ""}">
              <input type="checkbox" data-cleanup-group="${esc(group.id)}" ${selected.has(group.id) ? "checked" : ""} ${busy ? "disabled" : ""} />
              <span class="grow"><strong>${esc(group.label)}</strong><span class="hint">${esc(DESCRIPTIONS[group.id])}</span></span>
              <span class="cleanup-amount">${plan ? humanSize(group.bytes) : "—"}<small>${plan ? `${group.count} 个文件` : "等待扫描"}</small></span>
            </label>`).join("")}</div>
          ${noteHtml("存档、回档节点、手动备份、配置、令牌和模组本体始终保留。正在使用、扫描后发生变化或位于符号链接中的文件会跳过。", "", "shield")}
          ${scanError ? noteHtml(esc(scanError), "danger", "alert") : ""}
          ${(plan?.warnings || []).map(warning => noteHtml(esc(warning), "warn", "alert")).join("")}
          <div class="row wrap"><button class="btn primary" data-action="clean" ${busy || !plan || !total.count ? "disabled" : ""}>${icon("trash")}清理已选 ${total.count} 项</button>
            <span class="hint">${busy ? "正在处理，请稍候" : plan ? "预览有效期 15 分钟，清理前会再次核对文件" : "正在扫描可清理文件…"}</span></div>
        </div>` })}
        ${panel({ title: "文件预览", sub: plan ? `已选 ${total.count} 个文件，展示 ${files.length} 个；每种类型最多预览 80 个，实际按全部已选文件清理。` : "扫描结果会显示在这里", tight: true,
          body: files.length ? `<div class="table-wrap cleanup-file-list"><table class="table"><thead><tr><th>路径</th><th>最后修改</th><th class="num">磁盘占用</th></tr></thead><tbody>${files.map(file => `<tr><td class="cleanup-path mono-sm">${esc(file.path)}</td><td class="nowrap hint">${esc(new Date(file.modifiedAt * 1000).toLocaleDateString("zh-CN"))}</td><td class="num nowrap">${humanSize(file.bytes)}</td></tr>`).join("")}</tbody></table></div>`
            : `<div class="empty">${busy ? '<span class="spinner"></span>' : icon("shield")}<div class="empty-title">${busy ? "正在扫描文件" : !plan ? "暂无扫描结果" : !selected.size ? "请选择清理类型" : "当前没有符合条件的可清理文件"}</div><div class="empty-hint">${plan && !total.count ? "可以调整保留天数后重新扫描" : "扫描只读取文件信息"}</div></div>` })}`);
    }

    async function scan() {
      if (busy || disposed) return;
      busy = true;
      scanError = "";
      render();
      try { plan = await ctx.call("disk.scan", { days, scope }); }
      catch (error) { plan = null; scanError = error.message; toast(error.message, "err"); }
      finally { busy = false; render(); }
    }

    delegate(root, "change", '[data-field="cleanup-days"]', async (_event, node) => {
      days = Number(node.value);
      plan = null;
      await scan();
    });
    delegate(root, "change", "[data-cleanup-group]", (_event, node) => {
      if (node.checked) selected.add(node.dataset.cleanupGroup);
      else selected.delete(node.dataset.cleanupGroup);
      render();
    });
    delegate(root, "click", "[data-action]", async (_event, node) => {
      if (busy) return;
      if (node.dataset.action === "scan") return scan();
      if (node.dataset.action !== "clean" || !plan || !totals().count) return;
      const total = totals();
      const token = plan.token;
      const groups = [...selected];
      busy = true;
      render();
      const confirmed = await new Promise(resolve => {
        const body = el("div", "confirm-text", `将删除已预览的 ${total.count} 个旧文件，占用约 ${humanSize(total.bytes)}。保留最近 ${days} 天的文件。删除后无法还原，存档、配置、备份和模组本体保留。`);
        const footer = el("div", "", '<button class="btn ghost" data-cancel>取消</button><button class="btn danger" data-ok>确认清理</button>');
        cleanupDialog = openModal({title:"释放磁盘空间", body, footer, size:"sm", onClose:value => { cleanupDialog = null; resolve(value === true); }});
        footer.querySelector("[data-cancel]").onclick = () => cleanupDialog?.close();
        footer.querySelector("[data-ok]").onclick = () => cleanupDialog?.close(true);
      });
      if (!confirmed || disposed) { busy = false; render(); return; }
      try {
        result = await ctx.runOp("释放磁盘空间", () => ctx.call("disk.clean", { token, groups, confirm: "释放磁盘空间" }));
        toast(`已清理 ${result.removed} 个文件，占用 ${humanSize(result.bytes)}`, result.errorCount ? "warn" : "ok");
      } catch (error) { toast(error.message, "err"); }
      finally { plan = null; busy = false; }
      await scan();
    });

    render();
    return { refresh: scan, destroy() { disposed = true; cleanupDialog?.close(); } };
}
