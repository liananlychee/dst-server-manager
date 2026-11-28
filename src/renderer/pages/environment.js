import { delegate, esc, setHTML, toast, confirmDialog } from "../lib/dom.js";
import { icon } from "../lib/icons.js";
import { humanSize } from "../lib/format.js";
import { buttonHtml, fieldHtml, noteHtml, pageHead, panel, readForm, selectHtml, switchHtml } from "../lib/widgets.js";
import { mountEnvironmentDeployment } from "../lib/environment-deployment.js";
import { mountRootRuntime } from "../lib/root-runtime.js";

export default {
  id: "environment",
  label: "环境部署",
  icon: "download",
  needsSession: true,
  async mount(root, ctx) {
    let check = null;
    let settings = { bits: 64, beta: false };
    let disposed = false;
    let info = null;
    setHTML(root, `${pageHead({title:"服务器检测与一键部署",desc:"检测系统、权限、运行库与网络，补齐环境后再验证。",actions:'<button class="btn" data-action="recheck">'+icon("refresh")+'重新体检</button>'})}<div data-root-runtime></div><fieldset data-runtime-body style="border:0;margin:0;padding:0;min-width:0"><div data-environment-deployment></div><fieldset data-environment-tools style="border:0;margin:0;padding:0;min-width:0"></fieldset></fieldset>`);
    const toolsRoot = root.querySelector("[data-environment-tools]");
    const deployment = mountEnvironmentDeployment(root.querySelector("[data-environment-deployment]"), ctx, {
      getBeta: () => settings.beta ? "updatebeta" : "",
      onBusyChanged: busy => { toolsRoot.disabled=busy;root.querySelector('[data-action="recheck"]').disabled=busy; },
      onChecked: data => { check = data; if (data.system) ctx.setState?.({system:data.system}); },
      onDeployed: async () => { await ctx.reloadClusters({silent:true}); await render(false); },
    });
    const runtime = mountRootRuntime(root.querySelector('[data-root-runtime]'),ctx,{
      isBlocked:()=>deployment.isBusy() || Boolean(ctx.state.busy),
      onBusyChanged:busy=>{root.querySelector('[data-runtime-body]').disabled=busy;root.querySelector('[data-action="recheck"]').disabled=busy;},
      onChanged:async()=>{toolsRoot.replaceChildren();await render();},
    });

    const load = async () => {
      const [, settingsData, panelInfo] = await Promise.all([
        deployment.refresh(),
        ctx.call("settings.get").catch(() => ({ settings: { bits: 64, beta: false } })),
        ctx.call("panel.info").catch(() => null),
      ]);
      check = deployment.getCheck() || check || {ready:false,checks:[],system:{}};
      settings = settingsData.settings || settings;
      info = panelInfo;
      return check;
    };

    const render = async (refresh = true) => {
      const draft = readForm(toolsRoot);
      if (refresh) await load();
      if (disposed) return;
      runtime.refresh();

      setHTML(toolsRoot, `
        ${panel({
          title: "运行设置",
          sub: "对应老脚本【0.更多】里的 32/64 位与测试服开关",
          body: `<div class="row wrap">
            <div class="field">
              <span class="field-label">服务端程序位数</span>
              <div class="segmented" data-bits>
                <button class="${Number(settings.bits) === 32 ? "active" : ""}" data-bit="32">32 位</button>
                <button class="${Number(settings.bits) === 64 ? "active" : ""}" data-bit="64">64 位</button>
              </div>
            </div>
            <div class="field">
              <span class="field-label">测试服分支</span>
              ${switchHtml("useBeta", Boolean(settings.beta), "使用 updatebeta 测试版")}
            </div>
            <div class="field">
              <span class="field-label">&nbsp;</span>
              <div class="row">
                ${buttonHtml({ label: "清空模组本体文件", iconName: "trash", action: "clear-mod-files" })}
                ${buttonHtml({ label: "查看 screen 进程", iconName: "list", action: "screens" })}
              </div>
            </div>
          </div>
          <div class="mt12">${noteHtml("切换位数或测试分支后，需要重新「更新服务端」拉取对应版本，再重启房间生效。清空模组本体只删已下载文件，保留下载清单。", "", "info")}</div>`,
        })}
        <div class="split">
          ${panel({
            title: "高级：分步安装与修复",
            sub: "默认使用上方一键部署；此处可单独修复组件，系统依赖使用上方权限方式",
            body: `<div class="stack">
              <div class="row wrap">
                ${switchHtml("step.packages", true, "系统依赖（screen / curl / Lua / 32 位库）")}
                ${switchHtml("step.steamcmd", true, "SteamCMD")}
                ${switchHtml("step.game", true, "游戏服务端（大小以 Steam 为准）")}
              </div>
              ${noteHtml("安装过程需要几分钟到十几分钟，取决于服务器带宽。期间不要关闭客户端；即使关闭，服务器上的下载也会随 SSH 会话结束而停止，可重新点击继续。", "", "info")}
              <div class="row">
                ${buttonHtml({ label: "开始安装", iconName: "download", kind: "primary", action: "install" })}
                ${buttonHtml({ label: "重装 SteamCMD", iconName: "refresh", action: "install-steamcmd" })}
              </div>
            </div>`,
          })}
          ${panel({
            title: "游戏更新",
            sub: "Klei 推送新版本后使用",
            body: `<div class="stack">
              <dl class="kv">
                <dt>当前版本</dt><dd class="mono-sm">${esc(check.system?.gameVersion || "未安装")}</dd>
                <dt>安装目录</dt><dd class="mono-sm">${esc(info?.paths?.dst || "-")}</dd>
              </dl>
              ${fieldHtml("更新分支", selectHtml("beta", [["", "正式版"], ["updatebeta", "测试版（beta）"]], settings.beta ? "updatebeta" : ""))}
              <div class="row wrap">
                ${buttonHtml({ label: "更新服务端", iconName: "refresh", kind: "primary", action: "update" })}
              </div>
              ${noteHtml("更新前向运行中的世界提前 60 秒发送预告，自动保存进度后关闭房间，更新完成再恢复原来运行的世界。保存失败时取消更新。", "", "info")}
            </div>`,
          })}
        </div>
        ${panel({
          title: "系统维护",
          body: `<div class="row wrap">
            ${buttonHtml({ label: "释放磁盘空间", iconName: "disk", action: "disk-cleanup" })}
            ${buttonHtml({ label: "查看交换空间", action: "swap-status" })}
            ${buttonHtml({ label: "创建 2GB 交换空间", action: "swap-enable" })}
            ${buttonHtml({ label: "清空全部存档", kind: "danger", action: "clear-saves" })}
            ${buttonHtml({ label: "卸载游戏服务端", kind: "danger", action: "uninstall-game" })}
          </div>`,
        })}
        ${panel({
          title: "面板脚本",
          sub: "首次连接时自动上传到服务器，客户端升级后会自动同步",
          body: `<dl class="kv">
            <dt>版本</dt><dd class="mono-sm">${esc(info?.agentVersion || "-")}</dd>
            <dt>Python</dt><dd class="mono-sm">${esc(info?.python || "-")}</dd>
            <dt>脚本路径</dt><dd class="mono-sm">~/.dst-panel/dst_agent.py</dd>
            <dt>存档根目录</dt><dd class="mono-sm">${esc(info?.paths?.klei || "-")}</dd>
            <dt>备份目录</dt><dd class="mono-sm">${esc(info?.paths?.backups || "-")}</dd>
            <dt>磁盘可用</dt><dd>${humanSize(check.system?.disk?.free || 0)}</dd>
          </dl>
          <div class="row mt12">
            ${buttonHtml({ label: "重启服务器主机", iconName: "power", kind: "danger", action: "reboot" })}
            <span class="hint">相当于老脚本的 91 选项，会断开 SSH 连接</span>
          </div>`,
        })}`);

      toolsRoot.querySelectorAll("[data-field]").forEach(node => {
        if (!Object.prototype.hasOwnProperty.call(draft,node.dataset.field)) return;
        if (node.type === "checkbox") node.checked=draft[node.dataset.field]; else node.value=draft[node.dataset.field];
      });
      delegate(root, "click", "[data-action]", async (event, node) => {
        const action = node.dataset.action;
        if (deployment.isBusy() || runtime.isBusy()) return;
        const values = readForm(root);
        try {
          if (action === "recheck") { if (!deployment.isBusy()) return render(); return; }
          if (action === "disk-cleanup") return ctx.navigate("cleanup");
          if (action === "swap-status") {
            const data = await ctx.call("env.swap");
            ctx.modal({ title: "交换空间", body: `<pre>${esc(data.swaps || "未启用交换空间")}</pre>`, footer: `<button class="btn ghost" data-close>关闭</button>` });
            return;
          }
          const maintenance = {
            "swap-enable": ["创建交换空间", "env.swap", "将创建 2GB 交换文件并加入开机挂载，需要 root 或免密 sudo 权限。"],
            "clear-saves": ["清空全部存档", "env.clearSaves", "将关闭全部房间并清空存档目录，原数据移到服务器 ~/.dst-panel/ 下的恢复目录。"],
            "uninstall-game": ["卸载游戏", "env.uninstallGame", "将关闭全部房间并删除游戏服务端程序和已下载的模组，存档保留，可重新安装。"],
          }[action];
          if (maintenance) {
            const [title, method, message] = maintenance;
            if (!await confirmDialog({ title, message, confirmText: title, danger: true, requireText: title })) return;
            await ctx.runOp(title, () => ctx.call(method, { confirm: title, enable: true }));
            await ctx.reloadClusters({ silent: true });
            toast(`${title}完成`, "ok");
            return render();
          }

          if (action === "clear-mod-files") {
            const ok = await confirmDialog({
              title: "清空模组本体文件",
              message: "将删除服务器上已下载的 workshop-* 模组目录（保留下载清单），下次启动或点「下载模组」时重新拉取。",
              confirmText: "清空",
              danger: true,
            });
            if (!ok) return;
            const result = await ctx.runOp("清空模组本体", () => ctx.call("mods.clearFiles"));
            toast(`已删除 ${result.removed} 个模组目录`, "ok");
            return;
          }
          if (action === "screens") {
            const data = await ctx.call("system.screens");
            const rows = (data.sessions || []).map((item) => `<tr><td class="mono-sm">${esc(item.pid)}</td><td>${esc(item.name)}</td><td><span class="badge ${item.state === "Detached" ? "ok" : ""}">${esc(item.state)}</span></td></tr>`).join("");
            ctx.modal({
              title: "screen 会话进程",
              size: "md",
              body: `<div class="table-wrap"><table class="table"><thead><tr><th class="num">PID</th><th>会话名</th><th>状态</th></tr></thead><tbody>${rows || `<tr><td colspan="3">当前没有 screen 会话</td></tr>`}</tbody></table></div>`,
              footer: `<button class="btn ghost" data-close>关闭</button>`,
            });
            return;
          }
          if (action === "install" || action === "install-steamcmd") {
            const steps = action === "install-steamcmd"
              ? ["steamcmd"]
              : ["packages", "steamcmd", "game"].filter((step) => values[`step.${step}`]);
            if (!steps.length) return toast("请至少选择一个安装步骤", "warn");
            node.classList.add("busy");
            const auth=deployment.getAuth(steps.includes("packages") || steps.includes("lua"));
            try {
              await ctx.runOp("安装环境", () => ctx.call("env.install", { steps, force: action === "install-steamcmd", auth }));
            } finally { auth.password="";deployment.clearAuth(); }
            toast("安装流程结束，请查看体检结果", "ok");
            return render();
          }
          if (action === "update") {
            if (node.disabled) return;
            node.disabled = true;
            node.classList.add("busy");
            try {
              if (!await confirmDialog({ title: "更新游戏", message: "将更新所有房间共用的服务端。运行中的世界会先收到 60 秒预告，自动保存并关闭，更新完成后恢复运行。", confirmText: "开始更新" })) return;
              const result = await ctx.runOp("更新服务端", () => ctx.call("game.safeUpdate", { beta: values.beta }));
              toast(result?.ok ? `更新完成：${result.version || ""}` : "更新流程结束，请查看日志", result?.ok ? "ok" : "warn");
              return await render();
            } finally { node.disabled = false; }
          }
          if (action === "reboot") {
            const ok = await confirmDialog({
              title: "重启服务器主机",
              message: "将立即重启整台 Linux 主机，所有房间与 SSH 连接都会断开，约 1 分钟后可重新连接。",
              confirmText: "重启主机",
              danger: true,
              requireText: "重启",
            });
            if (!ok) return;
            await ctx.call("host.reboot", { confirm: true });
            toast("已发送重启指令", "warn");
          }
        } catch (error) {
          toast(error.message, "err", 6000);
        } finally {
          node.classList?.remove("busy");
        }
      });
      delegate(root, "click", "[data-bit]", async (event, node) => {
        const bits = Number(node.dataset.bit);
        try {
          const data = await ctx.runOp("保存运行设置", () => ctx.call("settings.set", { settings: { bits } }));
          settings = data.settings;
          toast(`已切换为 ${bits} 位服务端`, "ok");
          render();
        } catch { /* 已提示 */ }
      });
      delegate(root, "change", '[data-field="useBeta"]', async (event) => {
        try {
          const data = await ctx.runOp("保存运行设置", () => ctx.call("settings.set", { settings: { beta: event.target.checked } }));
          settings = data.settings;
          toast(event.target.checked ? "已切换到测试服分支" : "已切换回正式服分支", "ok");
        } catch { /* 已提示 */ }
      });
    };

    await render();
    return { refresh: () => deployment.isBusy() || runtime.isBusy() ? undefined : render(), destroy() { disposed=true;deployment.destroy();runtime.destroy(); } };
  },
};
