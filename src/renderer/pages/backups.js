import { delegate, esc, setHTML, toast, confirmDialog } from "../lib/dom.js";
import { icon } from "../lib/icons.js";
import { dateTime, humanSize, relativeTime } from "../lib/format.js";
import { buttonHtml, inputHtml, noteHtml, pageHead, panel, readForm, selectHtml, switchHtml } from "../lib/widgets.js";

export default {
  id: "backups",
  label: "备份与回档",
  icon: "history",
  needsSession: true,
  async mount(root, ctx) {
    let backups = [];
    let snapshots = null;
    let mode = "crash";
    let disposed = false;
    let transferring = false;
    let transferPending = false;
    let transferTarget = ctx.cluster()?.name || "";
    let transferStopFirst = false;
    let transferProgress = { phase: "idle" };
    let defaultFileName = "";
    let fileNameDraft = null;
    let fileNameCluster = null;
    let creating = false;
    let renderSequence = 0;

    function updateBackupControls() {
      if (disposed) return;
      const active = ctx.cluster();
      root.querySelectorAll('[data-backup-controls] button').forEach(button => {
        button.disabled = creating || transferring || transferPending || !active || (button.dataset.action !== "create" && !active.running);
      });
    }

    function updateTransfer() {
      if (disposed) return;
      const labels = { choosing: "请选择本地文件位置", packing: "正在打包存档", uploading: "正在上传", downloading: "正在下载", validating: "正在校验并导入存档" };
      const status = root.querySelector("[data-transfer-status]");
      if (!status) return;
      const { phase, transferred = 0, total = 0 } = transferProgress;
      status.textContent = phase === "idle" ? "支持 ZIP / TAR.GZ，单次上传最大 8 GiB；上传完成后自动新增存档位。" : `${labels[phase] || "准备传输"}${total ? ` · ${humanSize(transferred)} / ${humanSize(total)}（${Math.min(100, Math.floor(transferred / total * 100))}%）` : ""}`;
      const meter = root.querySelector("[data-transfer-meter]");
      meter.hidden = !total;
      meter.firstElementChild.style.width = total ? `${Math.min(100, transferred / total * 100)}%` : "0%";
      root.querySelectorAll("[data-transfer-control]").forEach(node => { node.disabled = transferring || transferPending || creating || (node.dataset.transferNeedsTarget === "true" && !transferTarget); });
      root.querySelectorAll('[data-action="download-backup"]').forEach(node => { node.disabled = transferring || transferPending; });
      const cancel = root.querySelector('[data-action="cancel-transfer"]');
      cancel.hidden = !["uploading", "downloading"].includes(phase);
      updateBackupControls();
    }

    async function transfer(action, payload = {}) {
      if (transferring || transferPending || creating || ctx.state.busy) return;
      const sessionId = ctx.state.session?.id;
      transferPending = true;
      transferring = true;
      transferProgress = { phase: action === "import" ? "validating" : "choosing" };
      updateTransfer();
      try {
        const result = await ctx.runOp(action === "download" ? "下载存档" : "导入为新存档位", () => action === "import"
          ? ctx.call("backups.import", payload) : ctx.invoke(`saves.${action}`, payload));
        if (disposed || ctx.state.session?.id !== sessionId) return;
        if (!result.cancelled && action !== "download") {
          const notes = [...(result.warnings || [])];
          if (result.portChanges?.length) notes.unshift(`已自动分配 ${result.portChanges.length} 个端口，避免与其他房间冲突`);
          toast(`已导入「${result.displayName || result.cluster}」，新增存档位 ${result.cluster}。${notes.join("；")}`, result.warnings?.length ? "warn" : "ok", 9000);
          await ctx.reloadClusters({ silent: true });
          if (disposed || ctx.state.session?.id !== sessionId) return;
          transferTarget = result.cluster;
          ctx.setState({ activeCluster: result.cluster });
          ctx.navigate("clusters");
          return;
        }
        if (!result.cancelled) toast(`存档已下载到：${result.path}`, "ok", 6500);
        await ctx.reloadClusters({ silent: true });
        if (!disposed) await render();
      } catch { /* runOp 已显示具体错误 */ }
      finally { transferPending = false; transferring = false; transferProgress = { phase: "idle" }; updateTransfer(); }
    }

    const offTransfer = ctx.onEvent?.(event => {
      if (event.type !== "transfer.progress" || disposed) return;
      transferProgress = event;
      transferring = event.phase !== "idle";
      updateTransfer();
    });

    const load = active => Promise.all([
      ctx.call("backups.list"),
      active ? ctx.call("saves.snapshots", { name: active.name }) : Promise.resolve(null),
      active ? ctx.call("backups.defaultName", { name: active.name }) : Promise.resolve(null),
    ]);

    const render = async () => {
      const sequence = ++renderSequence;
      const active = ctx.cluster();
      const [list, snaps, naming] = await load(active);
      if (disposed || sequence !== renderSequence || active?.name !== ctx.cluster()?.name) return;
      backups = list.backups || [];
      snapshots = snaps;
      defaultFileName = naming?.fileName || "";
      if (fileNameCluster !== active?.name) {
        fileNameCluster = active?.name;
        fileNameDraft = null;
      }
      if (!ctx.state.clusters.some(item => item.name === transferTarget)) transferTarget = active?.name || ctx.state.clusters[0]?.name || "";
      const clusterOptions = (ctx.state.clusters || []).map((item) => [item.name, item.displayName || `存档位 ${item.name}`]);
      const backupRows = backups.map((item) => `
        <tr data-file="${esc(item.file)}">
          <td class="mono-sm">${esc(item.file)}</td>
          <td>${esc(item.cluster || "-")}</td>
          <td><span class="badge ${item.tag === "auto" ? "info" : "amber"}">${esc(item.uploaded ? "本地上传" : ({ manual: "手动备份", auto: "定时备份", local: "导出存档", deleted: "删除前备份" }[item.tag] || item.tag))}</span>${item.legacy ? '<span class="badge">旧目录</span>' : ""}</td>
          <td class="num" title="${esc(dateTime(item.createdAt))}">${esc(relativeTime(item.createdAt))}</td>
          <td class="num">${humanSize(item.sizeBytes)}</td>
          <td><div class="actions">
            <button class="btn sm primary" data-action="${item.uploaded ? "import-uploaded" : "restore"}">${icon("upload")}${item.uploaded ? "导入新存档位" : "恢复"}</button>
            <button class="btn sm" data-action="download-backup">${icon("download")}下载</button>
            <button class="btn sm danger" data-action="delete-backup">${icon("trash")}</button>
          </div></td>
        </tr>`).join("");

      const slots = (snapshots?.snapshots?.[active ? (active.hasCaves ? "Master" : "Master") : "Master"] || []);
      const snapshotRows = slots.length ? slots.map((slot, index) => `
        <tr>
          <td><input type="radio" name="slot" value="${slot.slot}" ${index === 0 ? "checked" : ""} /></td>
          <td class="num mono-sm">#${slot.slot}</td>
          <td>${esc(slot.createdText || dateTime(slot.createdAt))}</td>
          <td class="num">${humanSize(slot.sizeBytes)}</td>
          <td class="num">${index === 0 ? '<span class="badge ok">最新</span>' : `回退 ${index} 步`}</td>
        </tr>`).join("") : "";

      setHTML(root, `
        ${pageHead({
          title: "备份与回档",
          desc: "上传或下载本地存档，管理服务器备份与游戏回档。",
          actions: buttonHtml({ label: "刷新", iconName: "refresh", action: "reload" }),
        })}
        ${panel({ title: "本地存档传输", sub: "上传后自动创建独立存档位，保留包内房间、世界、模组设置和游戏进度。", body: `
          <div class="field mb12" data-upload-section>
            <span class="field-label">上传为新存档位</span>
            <div class="row wrap save-transfer-controls">
              ${buttonHtml({ label: "上传本地存档", iconName: "upload", action: "upload-local" })}
              <span class="hint">无需选择目标，不覆盖现有房间；导入后保持关闭，可在房间管理启动。</span>
            </div>
          </div>
          <div class="field mb12" data-export-section>
            <span class="field-label">要导出的存档位</span>
            <div class="row wrap save-transfer-controls">
              ${selectHtml("transferTarget", clusterOptions, transferTarget, { disabled: !clusterOptions.length })}
              ${buttonHtml({ label: "打包当前存档并下载", iconName: "download", action: "download-current", kind: "primary", disabled: !transferTarget })}
            </div>
          </div>
          ${switchHtml("transferStopFirst", transferStopFirst, "导出前保存并关闭房间，保证备份一致")}
          <div class="hint mt8">导出默认不关闭房间，打包最近一次保存的数据。上传会校验原存档进度与配置；端口冲突时自动分配新端口。</div>
          <div class="row mt12"><span class="hint grow" data-transfer-status></span>${buttonHtml({ label: "取消传输", action: "cancel-transfer", size: "sm" })}</div>
          <div class="meter mt8" data-transfer-meter hidden><span></span></div>` })}
        ${panel({
          title: "手动备份",
          sub: active ? `当前存档：${active.displayName} · 以下操作均不会关闭房间` : "请先选择存档位",
          body: `<div class="row wrap">
            <div class="field" style="min-width:0;flex:1 1 320px">
              <span class="field-label">备份文件命名</span>
              ${inputHtml("fileName", fileNameDraft ?? defaultFileName, { placeholder: "存档名称-日期-天数", disabled: !active })}
              <span class="field-hint">默认：存档名称-日期-游戏天数，可自行修改。自动添加 .tar.gz，重名追加序号。</span>
            </div>
            <span class="hint">共 ${backups.length} 份备份 · 占用 ${humanSize(backups.reduce((sum, item) => sum + item.sizeBytes, 0))}</span>
          </div>
          <div class="row wrap mt12" data-backup-controls>
            ${buttonHtml({ label: "手动保存", iconName: "save", action: "save-progress", disabled: !active?.running || creating })}
            ${buttonHtml({ label: "备份最近一次已保存的存档", iconName: "history", action: "create", disabled: !active || creating })}
            ${buttonHtml({ label: "保存并备份存档", iconName: "save", kind: "primary", action: "save-and-backup", disabled: !active?.running || creating })}
          </div>
          <div class="hint mt12">手动保存：将当前游戏进度写入存档，不生成备份。备份最近一次已保存的存档：直接打包已落盘的数据。保存并备份：等待保存完成，再打包最新进度。文件名中的天数以已保存的世界为准。</div>`,
        })}
        ${panel({
          title: "备份列表",
          tight: true,
          body: backupRows ? `<div class="table-wrap"><table class="table">
            <thead><tr><th>文件</th><th>存档位</th><th>说明</th><th class="num">时间</th><th class="num">大小</th><th style="text-align:right">操作</th></tr></thead>
            <tbody>${backupRows}</tbody></table></div>`
            : `<div class="empty">${icon("history")}<div class="empty-title">还没有备份</div><div class="empty-hint">建议每天至少备份一次，或在打 Boss 前手动备份</div></div>`,
        })}
        <div class="split">
          ${panel({
            title: "回档",
            sub: active ? `${active.displayName} · 最多可回退 ${snapshots?.maxSnapshots ?? 5} 步` : "请先选择存档位",
            body: `<div class="stack">
              <div class="row wrap">
                <div class="segmented" data-mode>
                  <button class="${mode === "crash" ? "active" : ""}" data-m="crash">${icon("undo", "sm")}崩溃回档</button>
                  <button class="${mode === "live" ? "active" : ""}" data-m="live">${icon("activity", "sm")}游戏内回档</button>
                </div>
                <div class="field" style="min-width:120px">
                  <span class="field-label">回退步数</span>
                  ${inputHtml("count", 1, { type: "number" })}
                </div>
                <div class="field">
                  <span class="field-label">&nbsp;</span>
                  ${buttonHtml({ label: "执行回档", iconName: "undo", kind: "danger", action: "rollback", disabled: !active })}
                </div>
              </div>
              ${mode === "crash"
                ? noteHtml("崩溃回档会先关闭世界，然后删除最近的存档节点文件（<code>.meta</code> 与对应存档）。用于世界崩溃、进不去的情况。执行后需要重新启动房间。", "warn", "alert")
                : noteHtml("游戏内回档向运行中的世界发送 <code>c_rollback(N)</code>，效果与游戏里按回档相同，房间必须正在运行。", "", "info")}
              ${snapshotRows ? `<table class="table"><thead><tr><th></th><th class="num">节点</th><th>保存时间</th><th class="num">大小</th><th class="num">说明</th></tr></thead><tbody>${snapshotRows}</tbody></table>`
                : `<div class="empty">${icon("clock")}<div class="empty-title">没有可回档的存档节点</div><div class="empty-hint">世界运行并保存过之后才会产生节点</div></div>`}
            </div>`,
          })}
          ${panel({
            title: "恢复说明",
            body: `<div class="stack">
              ${noteHtml("恢复备份会：1) 关闭该存档位的世界；2) 把当前目录改名为 <code>DST_x.prerestore-时间</code> 保底；3) 解包备份覆盖。恢复后需要重新启动房间。", "", "info")}
              ${noteHtml("旧脚本 <code>z.sh</code> 生成的备份包（放在家目录的 <code>DST_x_标签.tar.gz</code>）也会被列出，标记为「旧目录」，同样可以恢复。", "", "info")}
              <dl class="kv">
                <dt>备份目录</dt><dd class="mono-sm">~/.klei/backups/</dd>
                <dt>存档目录</dt><dd class="mono-sm">~/.klei/DST_${esc(active?.name || "x")}/Cluster_1</dd>
                <dt>可回档数</dt><dd>${esc(snapshots?.maxSnapshots ?? "-")}（cluster.ini 的 max_snapshots）</dd>
              </dl>
            </div>`,
          })}
        </div>`);

      delegate(root, "click", "[data-m]", (event, node) => {
        mode = node.dataset.m;
        render();
      });
      root.querySelectorAll('[data-action="upload-local"], [data-action="download-current"], [data-field="transferTarget"]').forEach(node => { node.dataset.transferControl = ""; });
      root.querySelectorAll('[data-action="download-current"], [data-field="transferTarget"]').forEach(node => { node.dataset.transferNeedsTarget = "true"; });
      updateTransfer();
      delegate(root, "input", '[data-field="fileName"]', (_event, node) => { fileNameDraft = node.value; });
      delegate(root, "change", '[data-field="transferTarget"]', (_event, node) => { transferTarget = node.value; updateTransfer(); });
      delegate(root, "change", '[data-field="transferStopFirst"]', (_event, node) => { transferStopFirst = node.checked; });
      delegate(root, "click", "[data-action]", async (event, node) => {
        const action = node.dataset.action;
        try {
          if (action === "cancel-transfer") { await ctx.invoke("saves.cancelTransfer"); return; }
          if (transferring || transferPending || creating || ctx.state.busy) return;
          if (action === "upload-local") return transfer("upload");
          if (action === "download-current") {
            const target = ctx.state.clusters.find(item => item.name === transferTarget);
            const stopFirst = root.querySelector('[data-field="transferStopFirst"]').checked;
            if (target?.running && stopFirst && !await confirmDialog({ title: "下载前保存并关闭房间", message: `将保存并关闭「${target.displayName}」，打包后下载到本地。下载完成后可手动启动房间。`, confirmText: "继续下载" })) return;
            return transfer("download", { name: transferTarget, stopFirst });
          }
          if (action === "reload") return render();
          if (["save-progress", "create", "save-and-backup"].includes(action)) {
            if (creating || !active) return;
            const values = readForm(root);
            const fileName = values.fileName.trim();
            creating = true;
            root.querySelectorAll('[data-backup-controls] button').forEach(button => { button.disabled = true; });
            try {
              if (action === "save-progress") {
                await ctx.runOp("保存游戏进度", () => ctx.call("server.save", { name: active.name, wait: true }));
                toast("游戏进度已保存", "ok");
              } else {
                const mode = action === "save-and-backup" ? "save" : "saved";
                const result = await ctx.runOp(action === "save-and-backup" ? "保存并备份存档" : "备份已保存的存档", () => ctx.call("backups.create", { name: active.name, fileName, autoName: !fileName || fileName === defaultFileName, mode }));
                toast(`备份完成：${result.file}`, "ok", 6000);
                fileNameDraft = null;
              }
              await ctx.reloadClusters({ silent: true });
              await render();
            } finally {
              creating = false;
              updateBackupControls();
            }
            return;
          }
          if (action === "rollback") {
            const values = readForm(root);
            const count = Math.max(1, Number(values.count) || 1);
            const ok = await confirmDialog({
              title: mode === "crash" ? "崩溃回档" : "游戏内回档",
              message: mode === "crash"
                ? `将关闭「${active.displayName}」并删除最近 ${count} 个存档节点，无法撤销。`
                : `将向运行中的世界发送 c_rollback(${count})。`,
              confirmText: "执行回档",
              danger: true,
            });
            if (!ok) return;
            await ctx.runOp("回档", () => ctx.call("saves.rollback", { name: active.name, mode, count }));
            toast("回档完成", "ok");
            await ctx.reloadClusters({ silent: true });
            return render();
          }
          const row = node.closest("tr[data-file]");
          if (!row) return;
          const file = row.dataset.file;
          if (action === "import-uploaded") return transfer("import", { file });
          if (action === "download-backup") return transfer("download", { file });
          if (action === "restore") {
            const item = backups.find(item => item.file === file);
            if (item.uploaded) return transfer("import", { file });
            const ok = await confirmDialog({
              title: "恢复备份",
              message: `将「${file}」恢复到存档位 ${item.cluster}，恢复前关闭该房间并保留当前存档副本。`,
              confirmText: "恢复",
              danger: true,
              requireText: "恢复",
            });
            if (!ok) return;
            await ctx.runOp("恢复备份", () => ctx.call("backups.restore", { file }));
            toast("恢复完成，可以重新启动房间", "ok");
            await ctx.reloadClusters({ silent: true });
            return render();
          }
          if (action === "delete-backup") {
            const ok = await confirmDialog({ title: "删除备份", message: `确定删除 ${file}？`, confirmText: "删除", danger: true });
            if (!ok) return;
            await ctx.call("backups.delete", { file });
            toast("已删除", "ok");
            return render();
          }
        } catch (error) { toast(error.message || String(error), "err"); }
      });
    };

    const status = await ctx.invoke("saves.transferStatus").catch(() => ({ phase: "idle" }));
    transferProgress = status;
    transferring = status.phase && status.phase !== "idle";
    await render();
    return { refresh: render, refreshStatus: render, onPoll: updateBackupControls, destroy() { disposed = true; offTransfer?.(); } };
  },
};
