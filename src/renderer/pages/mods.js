import { delegate, el, esc, setHTML, toast, confirmDialog } from "../lib/dom.js";
import { icon } from "../lib/icons.js";
import { buttonHtml, fieldHtml, inputHtml, noteHtml, pageHead, panel } from "../lib/widgets.js";
import { createRoomOperations, operationText } from "../lib/room-operations.js";

export default {
  id: "mods",
  label: "模组管理",
  icon: "package",
  needsSession: true,
  async mount(root, ctx) {
    let data = null;
    let names = {};
    let target = "both";
    let idsDraft = "";
    let previewTimer;
    let previewVersion = 0;
    let destroyed = false;
    let adding = false;
    let previewResults = new Map();
    const operations=ctx.roomOps || createRoomOperations(ctx);
    const pendingWrites=new Set();
    let restarting=false;
    function syncRestartButton(){
      if(destroyed)return;
      const active=ctx.cluster(),op=active&&operations.get(active.name),pending=op?.status==='running';
      const button=root.querySelector('[data-action="save-restart"]');
      if(!button)return;
      button.disabled=Boolean(restarting||pending||pendingWrites.size||ctx.state.busy||!active?.running);
      button.setAttribute('aria-busy',String(restarting||pending));
      button.innerHTML=icon('rotate')+'<span>'+(pending?operationText(op):pendingWrites.size?'正在保存模组…':'保存并重启服务器')+'</span>';
      root.querySelector('[data-mod-restart-status]').textContent=pending?op.message:!active?.running?'房间未运行，请到房间管理启动。':'模组修改会自动保存；此操作先校验配置、保存游戏进度，再重启当前房间的地面和洞穴。';
      root.querySelector('[data-mod-editor]').disabled=Boolean(restarting||pending||ctx.state.busy);
    }
    function modCall(method,params){
      const task=ctx.call(method,params);
      pendingWrites.add(task);syncRestartButton();
      task.then(()=>{pendingWrites.delete(task);syncRestartButton();},()=>{pendingWrites.delete(task);syncRestartButton();});
      return task;
    }
    const offOperations=operations.subscribe(syncRestartButton);
    const offState=ctx.subscribe?.((_state,patch)=>{if(patch.busy!==undefined||patch.roomOperations||patch.clusters)syncRestartButton();});

    const shardsFor = (active) => (target === "both" ? (active.hasCaves ? ["Master", "Caves"] : ["Master"]) : [target]);

    const load = async () => {
      const active = ctx.cluster();
      if (!active) return null;
      data = await ctx.call("mods.list", { name: active.name });
      for (const world of Object.values(data?.worlds || {})) {
        for (const mod of world.mods || []) if (mod.name) names[mod.id] = mod.name;
      }
      return data;
    };

    const modRow = (mod, shard) => `
      <div class="mod-row" data-mod="${esc(mod.id)}" data-shard="${shard}">
        <label class="switch" title="启用/停用">
          <input type="checkbox" data-toggle ${mod.enabled ? "checked" : ""} />
          <span class="track"></span>
        </label>
        <div class="grow" style="min-width:0">
          <div class="mod-name">${esc(names[mod.id] || mod.name || `Workshop ${mod.id}`)}</div>
          <div class="mod-id">workshop-${esc(mod.id)}${mod.options ? ` · ${mod.options} 项配置` : ""}</div>
        </div>
        ${mod.installed ? "" : '<span class="badge warn">未下载</span>'}
        ${mod.enabled ? '<span class="badge ok">启用</span>' : '<span class="badge">停用</span>'}
        <button class="btn sm ghost" data-config title="配置模组选项">${icon("sliders")}配置</button>
        <button class="btn sm ghost" data-remove title="从该世界移除">${icon("trash")}</button>
      </div>`;

    const shardPanel = (shard, active) => {
      const world = data?.worlds?.[shard];
      const label = shard === "Master" ? "地面 Master" : "洞穴 Caves";
      if (shard === "Caves" && !active.hasCaves) {
        return panel({ title: label, body: `<div class="empty">${icon("folder")}<div class="empty-title">该存档位没有洞穴</div></div>` });
      }
      const mods = world?.mods || [];
      return panel({
        title: label,
        sub: `${mods.filter(mod=>mod.enabled).length} 个已启用 / ${mods.length} 个配置${world?.error ? " · 配置解析失败" : ""}`,
        actions: `${buttonHtml({ label: "清空", iconName: "trash", size: "sm", action: `clear:${shard}` })}`,
        tight: true,
        body: world?.error
          ? `<div class="panel-body">${noteHtml(esc(world.error) + "，请先到「房间设置 → 原始文件」修正。", "danger", "alert")}</div>`
          : (mods.length ? `<div class="mod-list">${mods.map((mod) => modRow(mod, shard)).join("")}</div>`
            : `<div class="empty">${icon("package")}<div class="empty-title">还没有添加模组</div><div class="empty-hint">在上方输入创意工坊 ID 添加</div></div>`),
      });
    };

    const render = async () => {
      if (destroyed) return;
      const active = ctx.cluster();
      if (!active) {
        setHTML(root, pageHead({ title: "模组管理" }) + panel({ body: `<div class="empty">${icon("package")}<div class="empty-title">请先选择存档位</div></div>` }));
        return;
      }
      if (!data || data.name !== active.name) await load();
      if (destroyed) return;
      if (!active.hasCaves && target === "Caves") target = "both";
      setHTML(root, `
        ${pageHead({
          title: "模组管理",
          desc: "管理 modoverrides.lua 与下载清单 dedicated_server_mods_setup.lua。",
          actions: `${buttonHtml({ label: "重新读取", iconName: "refresh", action: "reload" })}
            ${buttonHtml({ label: "同步下载清单", iconName: "list", action: "sync" })}
            ${buttonHtml({ label: "下载模组", iconName: "download", kind: "primary", action: "download" })}`,
        })}
        <fieldset class="plain-fieldset" data-mod-editor>${panel({
          title: "添加创意工坊模组",
          sub: "支持一次粘贴多个 ID，用逗号、空格或换行分隔",
          body: `<div class="row wrap">
            <div class="grow" style="min-width:280px">
              <input class="input" data-ids aria-label="创意工坊模组 ID" value="${esc(idsDraft)}" placeholder="例如 375850593, 1207269058" style="font-family:var(--mono)" />
            </div>
            <div class="segmented" data-target>
              <button class="${target === "both" ? "active" : ""}" data-t="both">地面+洞穴</button>
              <button class="${target === "Master" ? "active" : ""}" data-t="Master">仅地面</button>
              <button class="${target === "Caves" ? "active" : ""}" data-t="Caves" ${active.hasCaves ? "" : "disabled"}>仅洞穴</button>
            </div>
            ${buttonHtml({ label: "添加", iconName: "plus", kind: "primary", action: "add", disabled: adding })}
          </div>
          <div data-mod-preview class="mod-id-preview mt12" aria-live="polite" hidden></div>
          <div class="mt12">${noteHtml("新添加的模组默认关闭。点击「下载模组」只下载文件；下载完成并配置后，在下方列表手动开启，再重启房间生效。仅客户端模组（Client Mod）对专用服务器无效。", "", "info")}</div>`,
        })}
        ${panel({
          title: "按名称搜索模组",
          sub: "从 Steam 创意工坊（饥荒联机版分区）检索，点「添加」直接加入当前目标",
          body: `<div class="row wrap">
              <div class="grow" style="min-width:240px">
                <input class="input" data-search placeholder="输入模组名，中英文均可，例如：几何、血量、小地图、geometric" />
              </div>
              ${buttonHtml({ label: "搜索", iconName: "search", kind: "primary", action: "search" })}
            </div>
            <div class="mod-list mt12" data-search-results hidden></div>
            <div class="hint mt8" data-search-hint>搜索与名称显示都依赖 Steam 创意工坊网页，网络不通时会只显示 ID。</div>`,
        })}
        <div class="split">
          <div>${shardPanel("Master", active)}</div>
          <div>${shardPanel("Caves", active)}</div>
        </div>
        ${panel({
          title: "模组同步",
          body: `<div class="row wrap">
            ${buttonHtml({ label: "地面配置复制到洞穴", iconName: "copy", action: "copy-to-caves", disabled: !active.hasCaves })}
            ${buttonHtml({ label: "洞穴配置复制到地面", iconName: "copy", action: "copy-to-master", disabled: !active.hasCaves })}
            <span class="hint">下载清单当前 ${(data?.setup || []).length} 个模组</span>
          </div>`,
        })}</fieldset>
        ${panel({title:"保存并应用模组",body:`<div class="mod-restart-footer"><button class="btn primary" data-action="save-restart">${icon('rotate')}保存并重启服务器</button><span class="hint" data-mod-restart-status></span></div>`})}`);
      bind(active);
      schedulePreview();
      syncRestartButton();
    };

    function parseIds(text) {
      return [...new Set(String(text).split(/[\s,;，、]+/).map((item) => item.replace(/\D/g, "")).filter(Boolean))];
    }

    function drawPreview() {
      const box = root.querySelector("[data-mod-preview]");
      if (!box || destroyed) return;
      const ids = parseIds(idsDraft);
      box.hidden = !idsDraft.trim();
      if (box.hidden) { box.innerHTML = ""; return; }
      if (!ids.length) { box.innerHTML = '<div class="hint">请输入数字 ID，多个 ID 可用逗号或空格分隔。</div>'; return; }
      const shown = ids.slice(0, 40);
      const failed = shown.some((id) => !names[id] && previewResults.get(id)?.status === "unavailable");
      box.innerHTML = `<div class="hint">已识别 ${ids.length} 个模组 ID${ids.length > 40 ? "，仅预览前 40 个名称，添加时包含全部 ID" : "，添加前可在下方核对名称"}</div>
        <div class="mod-id-preview-list mt8">${shown.map((id) => {
          const item = previewResults.get(id);
          const name = names[id];
          const label = name || (item?.status === "not-found" ? "未找到名称，请核对 ID；仍可按 ID 添加" : item?.status === "unavailable" ? "名称查询失败，仍可按 ID 添加" : "正在查询名称…");
          return `<div class="mod-id-preview-row" data-preview-id="${esc(id)}"><code>${esc(id)}</code><span class="${name ? "" : "hint"}">${esc(label)}</span></div>`;
        }).join("")}</div>
        ${failed ? '<div class="row wrap mt8"><span class="hint">请检查 Steam 创意工坊的网络连接。</span><button class="btn sm ghost" data-action="retry-names">重试</button></div>' : ""}`;
    }

    function schedulePreview(retry = false) {
      clearTimeout(previewTimer);
      const version = ++previewVersion;
      if (retry) previewResults = new Map();
      drawPreview();
      const ids = parseIds(idsDraft).slice(0, 40).filter((id) => !names[id] && !previewResults.has(id));
      if (!ids.length || destroyed) return;
      previewTimer = setTimeout(async () => {
        let results;
        try {
          results = await ctx.invoke("workshop.lookup", { ids });
        } catch {
          results = ids.map((id) => ({ id, status: "unavailable" }));
        }
        if (destroyed || version !== previewVersion) return;
        const byId = new Map(results.map((item) => [item.id, item]));
        for (const id of ids) {
          const item = byId.get(id) || { id, status: "unavailable" };
          previewResults.set(id, item);
          if (item.name) names[id] = item.name;
        }
        drawPreview();
        refreshNames();
      }, 450);
    }

    const displayValue = (value) => {
      if (value === null || value === undefined) return "";
      if (typeof value === "boolean") return value ? "true" : "false";
      if (typeof value === "object") return value.__raw__ ?? JSON.stringify(value);
      return String(value);
    };

    async function openConfig(mod, shard, active) {
      let configData;
      try {
        configData = await ctx.call("mods.configGet", { name: active.name, shard, id: mod.id });
      } catch (error) {
        return toast(error.message, "err");
      }
      const schema = Array.isArray(configData.schema) ? configData.schema : [];
      const current = configData.current || {};
      const shardLabel = shard === "Master" ? "地面" : "洞穴";

      const fieldFor = (item) => {
        const hasValue = Object.prototype.hasOwnProperty.call(current, item.key);
        const value = current[item.key];
        if (item.options && item.options.length) {
          const choices = [["__default__", `默认（${displayValue(item.default) || "作者设定"}）`]];
          item.options.forEach((opt, index) => choices.push([String(index), opt.label || displayValue(opt.value)]));
          let selected = "__default__";
          if (hasValue) {
            const index = item.options.findIndex((opt) => JSON.stringify(opt.value) === JSON.stringify(value));
            selected = index >= 0 ? String(index) : "__current__";
            if (index < 0) choices.push(["__current__", `当前值（${displayValue(value)}）`]);
          }
          return `<div class="world-item"><span class="lbl">${esc(item.label)} <code>${esc(item.key)}</code></span>
            <select class="select sm" data-cfg="${esc(item.key)}" data-kind="select">
              ${choices.map(([itemValue, label]) => `<option value="${esc(itemValue)}" ${itemValue === selected ? "selected" : ""}>${esc(label)}</option>`).join("")}
            </select></div>`;
        }
        const effective = hasValue ? value : item.default;
        if (typeof effective === "boolean") {
          const choices = [["__default__", "默认"], ["true", "是 true"], ["false", "否 false"]];
          const selected = hasValue ? String(value) : "__default__";
          return `<div class="world-item"><span class="lbl">${esc(item.label)} <code>${esc(item.key)}</code></span>
            <select class="select sm" data-cfg="${esc(item.key)}" data-kind="bool">
              ${choices.map(([itemValue, label]) => `<option value="${esc(itemValue)}" ${itemValue === selected ? "selected" : ""}>${esc(label)}</option>`).join("")}
            </select></div>`;
        }
        if (effective && typeof effective === "object") {
          return `<div class="world-item"><span class="lbl">${esc(item.label)} <code>${esc(item.key)}</code></span>
            <input class="input sm" data-cfg="${esc(item.key)}" data-kind="lua" value="${hasValue ? esc(displayValue(value)) : ""}" placeholder="默认 ${esc(displayValue(item.default))}" /></div>`;
        }
        if (typeof effective === "number") {
          return `<div class="world-item"><span class="lbl">${esc(item.label)} <code>${esc(item.key)}</code></span>
            <input class="input sm" type="number" data-cfg="${esc(item.key)}" data-kind="number" value="${hasValue ? esc(value) : ""}" placeholder="默认 ${esc(displayValue(item.default))}" /></div>`;
        }
        return `<div class="world-item"><span class="lbl">${esc(item.label)} <code>${esc(item.key)}</code></span>
          <input class="input sm" data-cfg="${esc(item.key)}" data-kind="text" value="${hasValue ? esc(displayValue(value)) : ""}" placeholder="默认 ${esc(displayValue(item.default))}" /></div>`;
      };

      const body = el("div", "", `
        <div class="stack">
          ${!configData.installed ? noteHtml("模组文件还不在服务器上（未下载）。配置会先写入 modoverrides.lua，等「下载模组」后生效。", "warn", "alert") : ""}
          ${configData.schemaWarning ? noteHtml(esc(configData.schemaWarning), "warn", "alert") : ""}
          ${schema.length ? `<div class="world-grid">${schema.map(fieldFor).join("")}</div>`
            : noteHtml("该模组没有声明可配置项（或尚未下载无法读取 modinfo.lua），可以用下面的原始编辑。", "", "info")}
          <details>
            <summary class="hint" style="cursor:pointer">高级：直接编辑 configuration_options（Lua）</summary>
            <textarea class="textarea mt8" data-raw rows="6">${esc(configData.rawOptions || "")}</textarea>
          </details>
        </div>`);
      const footer = el("div", "");
      footer.innerHTML = `<button class="btn ghost" data-close>取消</button>
        ${configData.installed ? `<button class="btn" data-repair-mod>重新下载</button><button class="btn danger" data-delete-mod-files>删除本体</button>` : ""}
        ${configData.schemaWarning ? `<button class="btn" data-install-reader>安装配置解析支持</button>` : ""}
        ${!configData.installed ? `<button class="btn" data-download-mod>下载模组并读取</button>` : ""}
        <button class="btn" data-reset>${icon("undo")}恢复默认</button>
        <button class="btn primary" data-save>${icon("save")}保存配置</button>`;
      const modal = ctx.modal({
        title: `模组配置 · ${names[mod.id] || mod.name || mod.id}（${shardLabel}）`,
        body, footer, size: "lg",
      });

      const collectOptions = () => {
        const options = {};
        body.querySelectorAll("[data-cfg]").forEach((node) => {
          const key = node.dataset.cfg;
          const kind = node.dataset.kind;
          const rawValue = node.value;
          if (kind === "select") {
            if (rawValue === "__current__") return;
            if (rawValue === "__default__") { options[key] = null; return; }
            const item = schema.find((entry) => entry.key === key);
            options[key] = item.options[Number(rawValue)].value;
            return;
          }
          if (kind === "bool") {
            options[key] = rawValue === "__default__" ? null : rawValue === "true";
            return;
          }
          if (kind === "number") {
            options[key] = rawValue === "" ? null : Number(rawValue);
            return;
          }
          options[key] = rawValue === "" ? null : kind === "lua" ? { __raw__: rawValue } : rawValue;
        });
        return options;
      };

      for (const [selector, method, title] of [["[data-repair-mod]", "mods.repair", "重新下载模组"], ["[data-delete-mod-files]", "mods.deleteFiles", "删除模组本体"]]) {
        footer.querySelector(selector)?.addEventListener("click", async () => {
          if (!await confirmDialog({ title, message: "需要先关闭同机全部房间。此操作处理共享模组文件，房间中的启停状态与配置项保留。", confirmText: title, danger: true, requireText: mod.id })) return;
          try {
            await ctx.runOp(title, () => ctx.call(method, { name: active.name, id: mod.id, confirm: mod.id }));
            modal.close();
            data = await load();
            await render();
          } catch { /* 已提示 */ }
        });
      }
      footer.querySelector("[data-install-reader]")?.addEventListener("click", async () => {
        await ctx.runOp("安装模组配置解析支持", () => ctx.call("env.install", { steps: ["lua"] })).then(async () => {
          modal.close();
          await openConfig(mod, shard, active);
        }).catch(() => {});
      });
      footer.querySelector("[data-download-mod]")?.addEventListener("click", async () => {
        await ctx.runOp("下载模组", () => ctx.call("mods.download", { name: active.name })).then(async () => {
          modal.close();
          data = await load();
          await render();
          await openConfig(mod, shard, active);
        }).catch(() => {});
      });
      footer.querySelector("[data-reset]").addEventListener("click", async () => {
        const options = {};
        for (const key of new Set([...schema.map(item => item.key), ...Object.keys(current)])) options[key] = null;
        try {
          await ctx.runOp("恢复模组默认配置", () => modCall("mods.configSet", { name: active.name, shard, id: mod.id, options }));
          toast("已恢复默认配置", "ok");
          modal.close();
          data = await ctx.call("mods.list", { name: active.name });
          await render();
        } catch { /* 已提示 */ }
      });
      footer.querySelector("[data-save]").addEventListener("click", async () => {
        const rawNode = body.querySelector("[data-raw]");
        const rawChanged = rawNode && rawNode.value.trim() !== (configData.rawOptions || "").trim();
        const payload = { name: active.name, shard, id: mod.id };
        if (rawChanged) payload.rawOptions = rawNode.value;
        else payload.options = collectOptions();
        try {
          await ctx.runOp("保存模组配置", () => modCall("mods.configSet", payload));
          toast("模组配置已保存，重启房间后生效", "ok");
          modal.close();
          data = await ctx.call("mods.list", { name: active.name });
          await render();
        } catch { /* 已提示 */ }
      });
    }

    function bind(active) {
      delegate(root, "input", "[data-ids]", (_event, node) => {
        idsDraft = node.value;
        schedulePreview();
      });
      delegate(root, "click", "[data-t]", (event, node) => {
        if (node.disabled) return;
        target = node.dataset.t;
        root.querySelectorAll("[data-t]").forEach((item) => item.classList.toggle("active", item === node));
      });
      delegate(root, "change", "[data-toggle]", async (event, node) => {
        if(restarting||ctx.state.busy||operations.get(active.name)?.status==='running')return;
        const row = node.closest("[data-mod]");
        const id = row.dataset.mod;
        const shard = row.dataset.shard;
        const enable = node.checked;
        try {
          node.disabled = true;
          const result = await modCall("mods.set", { name: active.name, action: enable ? "enable" : "disable", ids: [id], shards: [shard] });
          data = result.mods || result;
          toast(`${enable ? "已启用" : "已停用"} ${names[id] || id}，重启对应世界后生效`, "ok");
          await ctx.reloadClusters({silent:true});
          await render();
        } catch (error) {
          node.checked = !enable;
          node.disabled = false;
          toast(error.message, "err");
        }
      });
      delegate(root, "click", "[data-remove]", async (event, node) => {
        const row = node.closest("[data-mod]");
        const id = row.dataset.mod;
        const shard = row.dataset.shard;
        const ok = await confirmDialog({ title: "移除模组", message: `从「${shard === "Master" ? "地面" : "洞穴"}」移除 ${names[id] || id}？`, confirmText: "移除", danger: true });
        if (!ok) return;
        try {
          data = await modCall("mods.set", { name: active.name, action: "remove", ids: [id], shards: [shard] });
          toast("已移除", "ok");
          await render();
        } catch (error) { toast(error.message, "err"); }
      });
      delegate(root, "click", "[data-action]", async (event, node) => {
        const action = node.dataset.action;
        try {
          if(action==='save-restart'){
            if(node.disabled||restarting||ctx.state.busy||operations.get(active.name)?.status==='running')return;
            restarting=true;syncRestartButton();
            try{
              const ok=await confirmDialog({title:'保存模组并重启房间',message:`将确认「${active.displayName}」的模组修改已保存并校验配置，保存当前游戏进度后，关闭并重新启动该房间的地面${active.hasCaves?'和洞穴':''}。校验或保存失败时不重启。`,confirmText:'保存并重启'});
              if(!ok||destroyed||ctx.cluster()?.name!==active.name)return;
              await operations.run('restart',{name:active.name,shards:active.hasCaves?['Master','Caves']:['Master'],saveFirst:true,validateMods:true,before:()=>Promise.all([...pendingWrites])});
              if(!destroyed){toast('模组配置已应用，房间重启完成','ok');data=null;await render();}
            }finally{restarting=false;syncRestartButton();}
            return;
          }
          if(restarting||ctx.state.busy||operations.get(active.name)?.status==='running')return;
          if (action === "reload") { data = await load(); return render(); }
          if (action === "add") {
            if (adding) return;
            const ids = parseIds(root.querySelector("[data-ids]").value);
            if (!ids.length) return toast("请输入创意工坊 ID", "warn");
            const submitted = idsDraft;
            adding = true;
            node.disabled = true;
            node.classList.add("busy");
            try {
              data = await modCall("mods.set", { name: active.name, action: "add", ids, shards: shardsFor(active) });
              if (destroyed) return;
              if (idsDraft === submitted) idsDraft = "";
              toast(`已添加 ${ids.length} 个模组，新添加的模组默认关闭`, "ok");
            } finally {
              adding = false;
              node.disabled = false;
            }
            await render();
            lookupNames(ids).then(refreshNames);
            return;
          }
          if (action === "retry-names") return schedulePreview(true);
          if (action === "search") {
            const keyword = root.querySelector("[data-search]").value.trim();
            if (!keyword) return toast("请输入要搜索的模组名", "warn");
            const box = root.querySelector("[data-search-results]");
            box.hidden = false;
            box.innerHTML = `<div class="loading"><span class="spinner"></span><span>正在搜索创意工坊...</span></div>`;
            node.classList.add("busy");
            try {
              const items = await ctx.invoke("workshop.search", { text: keyword });
              if (!items.length) {
                box.innerHTML = `<div class="empty">${icon("search")}<div class="empty-title">没有搜到相关模组</div><div class="empty-hint">换个关键词，或直接粘贴创意工坊 ID 添加</div></div>`;
                return;
              }
              for (const item of items) if (item.name) names[item.id] = item.name;
              box.innerHTML = items.map((item) => `
                <div class="mod-row">
                  <div class="grow" style="min-width:0">
                    <div class="mod-name">${esc(item.name || `Workshop ${item.id}`)}</div>
                    <div class="mod-id">workshop-${esc(item.id)}</div>
                  </div>
                  <button class="btn sm primary" data-add-search="${esc(item.id)}">${icon("plus")}添加</button>
                </div>`).join("");
            } catch (error) {
              box.innerHTML = `<div class="panel-body"><div class="section-note danger">${icon("alert")}<div>${esc(error.message)}</div></div></div>`;
            } finally {
              node.classList.remove("busy");
            }
            return;
          }
          if (action === "sync") {
            const result = await ctx.runOp("同步下载清单", () => modCall("mods.syncSetup", { name: active.name }));
            toast(`下载清单已同步（${result.count} 个）`, "ok");
            data = await load();
            return render();
          }
          if (action === "download") {
            await ctx.runOp("下载模组", () => ctx.call("mods.download", { name: active.name, shards: shardsFor(active) }));
            toast("模组下载完成；需在列表中开启，再重启房间生效", "ok");
            data = await load();
            return render();
          }
          if (action.startsWith("clear:")) {
            const shard = action.split(":")[1];
            const ok = await confirmDialog({ title: "清空模组", message: `将清空「${shard === "Master" ? "地面" : "洞穴"}」的全部模组配置。`, confirmText: "清空", danger: true });
            if (!ok) return;
            data = await modCall("mods.clear", { name: active.name, shards: [shard] });
            toast("已清空", "ok");
            return render();
          }
          if (action === "copy-to-caves" || action === "copy-to-master") {
            const from = action === "copy-to-caves" ? "Master" : "Caves";
            const to = action === "copy-to-caves" ? "Caves" : "Master";
            if (!await confirmDialog({ title: "复制模组配置", message: `将用${from === "Master" ? "地面" : "洞穴"}的完整配置覆盖目标世界，包含启停状态和各模组选项。`, confirmText: "复制并覆盖", danger: true })) return;
            data = await modCall("mods.copy", { name: active.name, source: from, target: to, confirm: true });
            toast("已复制完整模组配置", "ok");
            return render();
          }
        } catch (error) {
          toast(error.message, "err");
        } finally {
          node.classList?.remove("busy");
        }
      });
      delegate(root, "click", "[data-add-search]", async (event, node) => {
        const id = node.dataset.addSearch;
        node.classList.add("busy");
        try {
          data = await modCall("mods.set", { name: active.name, action: "add", ids: [id], shards: shardsFor(active) });
          toast(`已添加 ${names[id] || id}，新添加的模组默认关闭`, "ok");
          await render();
        } catch (error) {
          toast(error.message, "err");
          node.classList.remove("busy");
        }
      });
      delegate(root, "keydown", "[data-search]", (event) => {
        if (event.key === "Enter") root.querySelector('[data-action="search"]').click();
      });
    }

    async function lookupNames(ids) {
      const missing = [...new Set(ids)].filter((id) => !names[id]);
      if (destroyed || !missing.length) return;
      try {
        const list = await ctx.invoke("workshop.lookup", { ids: missing });
        if (destroyed) return;
        for (const item of list) if (item.name) names[item.id] = item.name;
      } catch { /* 离线时忽略，界面回退显示 ID */ }
    }

    function refreshNames() {
      if (destroyed) return;
      root.querySelectorAll("[data-mod]").forEach((row) => {
        const label = names[row.dataset.mod];
        const nameNode = row.querySelector(".mod-name");
        if (label && nameNode) nameNode.textContent = label;
      });
    }

    delegate(root, "click", "[data-config]", (event, node) => {
      const active = ctx.cluster();
      if (!active) return;
      const row = node.closest("[data-mod]");
      const shard = row.dataset.shard;
      const mod = (data?.worlds?.[shard]?.mods || []).find((item) => item.id === row.dataset.mod);
      if (mod) openConfig(mod, shard, active);
    });

    await render();
    lookupNames([...(data?.worlds?.Master?.mods || []), ...(data?.worlds?.Caves?.mods || [])].map((mod) => mod.id)).then(refreshNames);
    return {
      refresh: async () => { data = null; await render(); },
      destroy: () => { destroyed = true; clearTimeout(previewTimer); ++previewVersion;offOperations();offState?.();if(!ctx.roomOps)operations.destroy(); },
    };
  },
};
