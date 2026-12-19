import { delegate, esc, setHTML, toast, confirmDialog, openModal } from "../lib/dom.js";
import { icon } from "../lib/icons.js";
import { buttonHtml, noteHtml, pageHead, panel, selectHtml } from "../lib/widgets.js";

const PHASE_LABELS = { worldgen: "地图生成", worldsettings: "世界运行", custom: "已有自定义项" };
const SHARD_LABELS = { Master: "地面", Caves: "洞穴" };
const defaultPreset = shard => shard === "Master" ? "SURVIVAL_TOGETHER" : "DST_CAVE";

export default {
  id: "world",
  label: "世界设置",
  icon: "map",
  needsSession: true,
  async mount(root, ctx) {
    let shard = "Master";
    let catalog = await ctx.call("world.catalog");
    let worlds = {};
    let loadedName = null;
    let query = "";
    let phase = "";
    let saving = false;
    let destroyed = false;
    let profiles = [];
    let selectedProfile = "";
    let profileError = "";
    let profileModal = null;
    let profileEditor = null;
    let profileConfirm = null;
    let profileBusy = false;
    const changes = {};
    const roomChanges = {};
    const resets = new Set();

    function clearDrafts() {
      for (const key of Object.keys(changes)) delete changes[key];
      for (const key of Object.keys(roomChanges)) delete roomChanges[key];
      resets.clear();
    }

    async function load() {
      const active = ctx.cluster();
      if (!active) return;
      const result = await ctx.call("cluster.world.get", { name: active.name });
      worlds = result.worlds || {};
      if (loadedName !== active.name) clearDrafts();
      loadedName = active.name;
      if (!active.hasCaves) shard = "Master";
    }

    // 配置和界面均读取当前草稿；恢复默认及套用配置后的删除项不会重新混入旧值。
    function currentWorld(target) {
      const data = { ...(worlds[target] || {}), ...(roomChanges[target] || {}) };
      const overrides = { ...(resets.has(target) ? {} : worlds[target]?.overrides), ...(changes[target] || {}) };
      for (const [key, value] of Object.entries(overrides)) if (value === null) delete overrides[key];
      return { preset: data.preset || defaultPreset(target), overrideEnabled: data.overrideEnabled !== false, overrides };
    }

    const selected = () => profiles.find(profile => profile.id === selectedProfile);
    const shardSummary = profile => Object.keys(profile.worlds).map(key => SHARD_LABELS[key]).join(" + ");
    const snapshot = targets => structuredClone(Object.fromEntries(targets.map(target => [target, currentWorld(target)])));

    async function loadProfiles() {
      try {
        profiles = (await ctx.invoke("worldProfiles.list")).profiles || [];
        profileError = "";
        if (!selected()) selectedProfile = profiles[0]?.id || "";
      } catch (error) { profileError = error.message || String(error); }
    }

    function profilesHtml() {
      if (profileError) return panel({ title: "世界配置库", body: noteHtml(esc(profileError), "danger", "alert"),
        actions: buttonHtml({ label: "重新读取配置库", iconName: "refresh", action: "profiles-reload", size: "sm" }) });
      const profile = selected();
      const counts = profile ? Object.values(profile.worlds).reduce((sum, world) => sum + Object.keys(world.overrides).length, 0) : 0;
      return panel({ title: "世界配置库", sub: "保存在本机，可在其他存档位和服务器重复使用。", body: `
        <div class="world-profiles-row">
          <select class="select" data-profile-select aria-label="已保存的世界配置" ${profiles.length ? "" : "disabled"}>
            ${profiles.length ? profiles.map(item => `<option value="${esc(item.id)}" ${item.id === selectedProfile ? "selected" : ""}>${esc(item.name)}</option>`).join("") : '<option value="">还没有配置，先保存一份</option>'}
          </select>
          ${buttonHtml({ label: "套用配置", iconName: "copy", action: "profile-apply", disabled: !profile })}
          ${buttonHtml({ label: "保存为配置", iconName: "save", action: "profile-save", kind: "primary" })}
          ${buttonHtml({ label: "管理配置库", iconName: "sliders", action: "profile-manage", title: `查看全部 ${profiles.length} 份配置` })}
        </div>
        <div class="world-profile-hint hint" data-profile-hint>${profile
          ? `${esc(shardSummary(profile))} · ${counts} 项自定义 · 更新于 ${esc(new Date(profile.updatedAt).toLocaleString("zh-CN"))}。套用后点击「保存设置」写入服务器。`
          : "可保存当前未提交的调整，包含世界预设、自定义开关和全部自定义项。"}</div>` });
    }

    function updateProfiles() {
      const container = root.querySelector("[data-profiles]");
      if (!destroyed && container) container.innerHTML = profilesHtml();
    }

    function draftTargets() {
      return [...new Set([...Object.keys(changes), ...Object.keys(roomChanges), ...resets])];
    }

    function updateDraftHint() {
      const hint = root.querySelector("[data-draft-hint]");
      if (hint) {
        const targets = draftTargets();
        hint.textContent = targets.length ? `${targets.map(key => SHARD_LABELS[key]).join("、")}有未保存的修改` : "设置已与服务器同步";
        hint.classList.toggle("pending", targets.length > 0);
      }
    }

    function askProfile(title, message, label, danger = false) {
      return new Promise(resolve => {
        profileConfirm = openModal({ title, size: "sm", body: `<div class="confirm-text">${esc(message)}</div>`,
          footer: `<button class="btn ghost" data-cancel>取消</button><button class="btn ${danger ? "danger" : "primary"}" data-ok>${esc(label)}</button>`,
          onClose: result => { profileConfirm = null; resolve(result === true); } });
        const modal = profileConfirm;
        modal.node.querySelector("[data-cancel]").onclick = () => modal.close();
        modal.node.querySelector("[data-ok]").onclick = () => modal.close(true);
      });
    }

    async function profileOperation(modal, task) {
      if (profileBusy) return;
      profileBusy = true;
      modal.setBusy?.(true);
      if (modal !== profileModal) profileModal?.setBusy?.(true);
      const buttons = [...modal.node.querySelectorAll(".modal-foot button")].map(node => [node, node.disabled]);
      buttons.forEach(([node]) => { node.disabled = true; });
      modal.body.querySelector("[data-profile-error]").textContent = "";
      try { await task(); }
      catch (error) {
        if (modal.node.isConnected) modal.body.querySelector("[data-profile-error]").textContent = error.message || String(error);
      } finally {
        profileBusy = false;
        buttons.forEach(([node, disabled]) => { node.disabled = disabled; });
        modal.setBusy?.(false);
        if (modal !== profileModal) profileModal?.setBusy?.(false);
      }
    }

    function saveProfileDialog() {
      if (profileModal || profileBusy) return;
      const name = loadedName;
      const targets = ctx.cluster().hasCaves ? ["Master", "Caves"] : ["Master"];
      const captured = snapshot(targets);
      profileModal = openModal({ title: "保存世界配置", size: "sm", body: `
        <div class="field mb12"><label class="field-label" for="world-profile-name">配置名称</label>
          <input id="world-profile-name" class="input" data-profile-name maxlength="60" placeholder="例如：轻松生存、建筑世界" /></div>
        <div class="field mb12"><label class="field-label" for="world-profile-scope">保存范围</label>
          <select id="world-profile-scope" class="select" data-profile-scope>
            ${targets.length === 2 ? '<option value="both">地面 + 洞穴</option>' : ""}
            ${targets.map(target => `<option value="${target}">${SHARD_LABELS[target]}</option>`).join("")}
          </select></div>
        <p class="hint">包含当前页面尚未保存的调整。保存配置不会修改服务器。</p>
        <div class="world-profile-error" role="alert" data-profile-error></div>`,
        footer: '<button class="btn ghost" data-cancel>取消</button><button class="btn primary" data-profile-submit>保存配置</button>',
        onClose: () => { profileModal = null; } });
      const modal = profileModal;
      const submit = () => profileOperation(modal, async () => {
        if (destroyed || loadedName !== name) throw new Error("存档位已切换，请重新保存配置");
        const scope = modal.body.querySelector("[data-profile-scope]").value;
        const record = await ctx.invoke("worldProfiles.save", { name: modal.body.querySelector("[data-profile-name]").value,
          worlds: Object.fromEntries((scope === "both" ? targets : [scope]).map(target => [target, captured[target]])) });
        if (destroyed) return;
        selectedProfile = record.id;
        await loadProfiles();
        updateProfiles();
        modal.close();
        toast("世界配置已保存在本机", "ok");
      });
      modal.node.querySelector("[data-cancel]").onclick = () => modal.close();
      modal.node.querySelector("[data-profile-submit]").onclick = submit;
      const input = modal.body.querySelector("[data-profile-name]");
      input.onkeydown = event => { if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); submit(); } };
      input.focus();
    }

    function manageProfileDialog() {
      if (profileModal || profileBusy) return;
      profileModal = openModal({ title: "世界配置库管理", size: "lg", body: `
        <div class="world-profile-manager-toolbar mb12">
          <input class="input" type="search" data-profile-search placeholder="搜索配置名称" aria-label="搜索世界配置" />
          <select class="select" data-profile-filter aria-label="按世界范围筛选"><option value="all">全部范围</option><option value="Master">包含地面</option><option value="Caves">包含洞穴</option><option value="both">地面 + 洞穴</option></select>
          <button class="btn sm" data-profile-refresh>${icon("refresh")}刷新列表</button>
        </div>
        <div class="hint mb12" data-profile-list-count></div>
        <div class="world-profile-manager-list table-wrap" data-profile-list></div>
        <p class="hint">套用配置只替换世界设置草稿，点击「保存设置」后才写入服务器。改名、覆盖和删除只管理本机配置库。</p>
        <div class="world-profile-error" role="alert" data-profile-error></div>`,
        footer: '<button class="btn ghost" data-close>关闭</button>',
        onClose: () => { profileConfirm?.close(); profileEditor?.close(); profileModal = null; } });
      const modal = profileModal;
      const search = modal.body.querySelector("[data-profile-search]");
      const filter = modal.body.querySelector("[data-profile-filter]");
      const canUpdate = profile => !profile.worlds.Caves || ctx.cluster()?.hasCaves;
      const canApply = profile => Boolean(profile.worlds.Master || ctx.cluster()?.hasCaves);
      function drawRows() {
        if (destroyed || !modal.node.isConnected) return;
        const query = search.value.trim().normalize("NFC").toLocaleLowerCase();
        const visible = profiles.filter(profile => profile.name.toLocaleLowerCase().includes(query)
          && (filter.value === "all" || (filter.value === "both" ? profile.worlds.Master && profile.worlds.Caves : profile.worlds[filter.value])))
          .sort((a, b) => b.updatedAt - a.updatedAt || a.name.localeCompare(b.name, "zh-CN"));
        modal.body.querySelector("[data-profile-list-count]").textContent = `共 ${profiles.length} 份配置 · 当前显示 ${visible.length} 份`;
        modal.body.querySelector("[data-profile-list]").innerHTML = visible.length ? `<table class="table world-profile-manager-table">
          <colgroup><col style="width:26%"><col style="width:14%"><col style="width:8%"><col style="width:22%"><col style="width:30%"></colgroup>
          <thead><tr><th>配置名称</th><th>世界范围</th><th class="num">自定义</th><th>更新时间</th><th>操作</th></tr></thead>
          <tbody>${visible.map(profile => `<tr data-profile-id="${esc(profile.id)}" class="${selectedProfile === profile.id ? "selected" : ""}">
            <td class="world-profile-list-name">${esc(profile.name)}</td><td>${esc(shardSummary(profile))}</td>
            <td class="num">${Object.values(profile.worlds).reduce((sum, world) => sum + Object.keys(world.overrides).length, 0)}</td>
            <td class="world-profile-list-time">${esc(new Date(profile.updatedAt).toLocaleString("zh-CN"))}</td>
            <td><div class="actions"><button class="btn sm" data-profile-act="apply" ${profileBusy || !canApply(profile) ? "disabled" : ""} title="${canApply(profile) ? "套用到世界设置草稿" : "当前存档位没有洞穴，无法套用仅含洞穴的配置"}">套用</button>
              <button class="btn sm" data-profile-act="rename" ${profileBusy ? "disabled" : ""}>改名</button>
              <button class="btn sm" data-profile-act="update" ${profileBusy || !canUpdate(profile) ? "disabled" : ""} title="${canUpdate(profile) ? "用当前世界设置草稿覆盖这份配置" : "当前存档位没有洞穴，无法覆盖包含洞穴的配置"}">覆盖</button>
              <button class="btn sm danger" data-profile-act="delete" ${profileBusy ? "disabled" : ""}>删除</button></div></td>
          </tr>`).join("")}</tbody></table>`
          : `<div class="empty">${icon("folder")}<div class="empty-title">${profiles.length ? "没有匹配的配置" : "还没有保存的世界配置"}</div><div class="empty-hint">${profiles.length ? "调整搜索词或世界范围后重试" : "关闭此窗口后，点击「保存为配置」创建第一份配置"}</div></div>`;
      }
      modal.setBusy = busy => {
        search.disabled = filter.disabled = busy;
        modal.body.querySelector("[data-profile-refresh]").disabled = busy;
        drawRows();
      };
      modal.refreshList = async () => {
        await loadProfiles();
        if (destroyed) return;
        if (profileError) throw new Error(profileError);
        updateProfiles();
        drawRows();
      };
      search.oninput = drawRows;
      filter.onchange = drawRows;
      modal.body.querySelector("[data-profile-refresh]").onclick = () => profileOperation(modal, modal.refreshList);
      delegate(modal.body, "click", "[data-profile-act]", async (_event, button) => {
        if (profileBusy || button.disabled) return;
        const profile = profiles.find(item => item.id === button.closest("[data-profile-id]").dataset.profileId);
        if (!profile) return;
        selectedProfile = profile.id;
        updateProfiles();
        const action = button.dataset.profileAct;
        if (action === "rename") return renameProfileDialog(profile, modal);
        if (action === "apply") {
          if (await applyProfile()) modal.close();
          return;
        }
        return profileOperation(modal, async () => {
          if (action === "delete") {
            if (!await askProfile("删除世界配置", `删除本机配置「${profile.name}」？已套用到服务器的设置会保留。`, "删除配置", true)) return;
            if (destroyed || !modal.node.isConnected) return;
            await ctx.invoke("worldProfiles.delete", { id: profile.id });
          } else if (action === "update") {
            if (!canUpdate(profile)) return;
            const captured = snapshot(Object.keys(profile.worlds));
            const name = loadedName;
            if (!await askProfile("覆盖世界配置", `用当前${shardSummary(profile)}设置覆盖「${profile.name}」？服务器设置不会随此操作改变。`, "覆盖配置")) return;
            if (destroyed || !modal.node.isConnected || loadedName !== name) return;
            await ctx.invoke("worldProfiles.save", { id: profile.id, name: profile.name, worlds: captured });
          }
          await modal.refreshList();
          toast(action === "delete" ? "配置已删除" : "配置内容已更新", "ok");
        });
      });
      drawRows();
      profileOperation(modal, modal.refreshList);
      search.focus();
    }

    function renameProfileDialog(profile, manager) {
      if (profileEditor || profileBusy) return;
      profileEditor = openModal({ title: "重命名世界配置", size: "sm", body: `
        <div class="field"><label class="field-label" for="world-profile-rename">配置名称</label>
          <input id="world-profile-rename" class="input" data-profile-name maxlength="60" value="${esc(profile.name)}" /></div>
        <p class="hint">只修改名称，保留地面、洞穴及全部配置内容。</p>
        <div class="world-profile-error" role="alert" data-profile-error></div>`,
        footer: '<button class="btn ghost" data-cancel>取消</button><button class="btn primary" data-profile-rename>保存名称</button>',
        onClose: () => { profileEditor = null; } });
      const modal = profileEditor;
      const submit = () => profileOperation(modal, async () => {
        if (destroyed || !manager.node.isConnected) return;
        await ctx.invoke("worldProfiles.rename", { id: profile.id, name: modal.body.querySelector("[data-profile-name]").value });
        await manager.refreshList();
        modal.close();
        toast("配置已重命名", "ok");
      });
      modal.node.querySelector("[data-cancel]").onclick = () => modal.close();
      modal.node.querySelector("[data-profile-rename]").onclick = submit;
      const input = modal.body.querySelector("[data-profile-name]");
      input.onkeydown = event => { if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); submit(); } };
      input.focus();
      input.select();
    }

    async function applyProfile() {
      const profile = selected();
      if (!profile || profileBusy || profileConfirm) return;
      const name = loadedName;
      const targets = Object.keys(profile.worlds).filter(target => target !== "Caves" || ctx.cluster().hasCaves);
      if (!targets.length) return toast("这份配置只有洞穴设置，请选择有洞穴的存档位", "info");
      const hasDraft = targets.some(target => draftTargets().includes(target));
      const skipsCaves = targets.length !== Object.keys(profile.worlds).length;
      profileBusy = true;
      profileModal?.setBusy?.(true);
      try {
        if ((hasDraft || skipsCaves) && !await askProfile("套用世界配置",
          `${skipsCaves ? "当前存档位没有洞穴，将只套用地面设置。" : ""}${hasDraft ? "对应世界尚未保存的修改将被这份配置替换。" : ""}套用后仍需点击「保存设置」。`, "套用配置")) return;
        if (destroyed || name !== loadedName) return;
        for (const target of targets) {
          const config = structuredClone(profile.worlds[target]);
          roomChanges[target] = { preset: config.preset, overrideEnabled: config.overrideEnabled };
          changes[target] = config.overrides;
          resets.add(target);
        }
        updateBody();
        toast(`已套用「${profile.name}」，请检查后保存设置`, "ok");
        return true;
      } finally { profileBusy = false; profileModal?.setBusy?.(false); }
    }

    const optionsFor = item => item.shardOptions?.[shard === "Master" ? "master" : "caves"]
      || item.options || (item.type === "bool" ? [[true, "开启"], [false, "关闭"]] : []);

    function itemControl(item, value) {
      const choices = [["__default__", "使用预设默认"]];
      let selected = "__default__";
      optionsFor(item).forEach(([option, label], index) => {
        choices.push([String(index), label]);
        if (value !== undefined && value !== null && JSON.stringify(option) === JSON.stringify(value)) selected = String(index);
      });
      if (value !== undefined && value !== null && selected === "__default__") {
        choices.push(["__current__", `保留当前值 ${typeof value === "object" ? value.__raw__ : value}`]);
        selected = "__current__";
      }
      return `<select class="select sm" data-world-key="${esc(item.key)}" aria-label="${esc(item.label)}" ${saving ? "disabled" : ""}>
        ${choices.map(([key, label]) => `<option value="${esc(key)}" ${key === selected ? "selected" : ""}>${esc(label)}</option>`).join("")}</select>`;
    }

    function groupsForShard() {
      const target = shard === "Master" ? "master" : "caves";
      const groups = catalog.catalog.map(group => ({ ...group, items: group.items.filter(item => item.shard === "both" || item.shard === target) }));
      const known = new Set(groups.flatMap(group => group.items.map(item => item.key)));
      const custom = Object.keys(currentWorld(shard).overrides).filter(key => !known.has(key));
      if (custom.length) groups.push({ group: "已有自定义项", phase: "custom", items: custom.map(key => ({ key, label: key, options: [] })) });
      return groups;
    }

    function renderBody() {
      const settings = currentWorld(shard);
      const overrides = settings.overrides;
      const needle = query.trim().toLocaleLowerCase();
      const groups = groupsForShard().filter(group => !phase || group.phase === phase)
        .map(group => ({ ...group, items: group.items.filter(item => !needle || `${item.label} ${item.key} ${group.group}`.toLocaleLowerCase().includes(needle)) }))
        .filter(group => group.items.length);
      const count = groups.reduce((total, group) => total + group.items.length, 0);
      const heading = `<div class="row wrap mb12">
        <div class="field" style="min-width:220px"><span class="field-label">世界预设</span>
          ${selectHtml("preset", catalog.presets, settings.preset || (shard === "Master" ? "SURVIVAL_TOGETHER" : "DST_CAVE"))}
        </div>
        <div class="field"><span class="field-label">自定义设置</span>
          ${selectHtml("overrideEnabled", [["true", "启用"], ["false", "停用"]], settings.overrideEnabled === false ? "false" : "true")}
        </div>
        <span class="hint">显示 ${count} 项设置</span>
        <div class="grow"></div>
        ${buttonHtml({ label: "恢复预设默认", iconName: "undo", size: "sm", action: "reset" })}
      </div>`;
      return heading + (groups.length ? groups.map(group => `<div class="world-group">
        <div class="world-group-title">${esc(PHASE_LABELS[group.phase] || "世界设置")} · ${esc(group.group)}</div>
        <div class="world-grid">${group.items.map(item => `<div class="world-item">
          <span class="lbl">${esc(item.label)} <code>${esc(item.key)}</code></span>
          ${itemControl(item, overrides[item.key])}
        </div>`).join("")}</div>
      </div>`).join("") : '<div class="empty">没有匹配的设置，请更换关键词或类别</div>');
    }

    function updateBody() {
      if (!destroyed && root.querySelector("[data-body]")) {
        root.querySelector("[data-body]").innerHTML = renderBody();
        updateDraftHint();
      }
    }

    async function render() {
      const active = ctx.cluster();
      if (!active) {
        setHTML(root, pageHead({ title: "世界设置" }) + panel({ body: '<div class="empty">请先选择存档位</div>' }));
        return;
      }
      if (loadedName !== active.name) await load();
      if (destroyed) return;
      setHTML(root, `${pageHead({ title: "世界设置", desc: `${catalog.source === "installed" ? "已读取当前服务端" : "使用内置兼容列表"}的 ${catalog.count} 项设置。地图生成类在生成新世界时应用，世界运行类保存并重启后应用。`,
        actions: `${buttonHtml({ label: "重置并重新生成世界", iconName: "trash", kind: "danger", action: "regenerate" })}
          ${buttonHtml({ label: "重新读取", iconName: "refresh", action: "reload" })}
          ${buttonHtml({ label: "保存设置", iconName: "save", kind: "primary", action: "save" })}` })}
        ${catalog.warning ? noteHtml(esc(catalog.warning), "warn", "alert") : ""}
        <div data-profiles>${profilesHtml()}</div>
        <div class="world-draft-hint hint mb12" data-draft-hint></div>
        <div class="row wrap mb12">
          <input class="input grow" data-world-search aria-label="搜索世界设置" placeholder="搜索设置名称或键名，例如活动、猎犬、deerclops" value="${esc(query)}" />
          <select class="select" data-world-phase aria-label="筛选设置类别" style="width:auto">
            ${[["", "全部设置"], ["worldsettings", "世界运行"], ["worldgen", "地图生成"]].map(([key, label]) => `<option value="${key}" ${phase === key ? "selected" : ""}>${label}</option>`).join("")}
          </select>
        </div>
        ${panel({ tight: true, body: `<div class="tabs">
          <button class="tab ${shard === "Master" ? "active" : ""}" data-shard="Master">${icon("map", "sm")}地面</button>
          <button class="tab ${shard === "Caves" ? "active" : ""}" data-shard="Caves" ${active.hasCaves ? "" : "disabled"}>${icon("folder", "sm")}洞穴</button>
        </div><div class="panel-body" data-body>${renderBody()}</div>` })}`);
      updateDraftHint();
    }

    delegate(root, "change", "[data-world-key]", (_event, node) => {
      const item = groupsForShard().flatMap(group => group.items).find(item => item.key === node.dataset.worldKey);
      if (!item || node.value === "__current__") return;
      const value = node.value === "__default__" ? null : optionsFor(item)[Number(node.value)][0];
      changes[shard] ||= {};
      changes[shard][item.key] = value;
      updateDraftHint();
    });
    delegate(root, "change", "[data-field]", (_event, node) => {
      roomChanges[shard] ||= {};
      if (node.dataset.field === "preset") roomChanges[shard].preset = node.value;
      if (node.dataset.field === "overrideEnabled") roomChanges[shard].overrideEnabled = node.value === "true";
      updateDraftHint();
    });
    delegate(root, "change", "[data-profile-select]", (_event, node) => {
      selectedProfile = node.value;
      updateProfiles();
    });
    delegate(root, "input", "[data-world-search]", (_event, node) => {
      if (saving) return;
      query = node.value;
      updateBody();
    });
    delegate(root, "change", "[data-world-phase]", (_event, node) => {
      phase = node.value;
      updateBody();
    });
    delegate(root, "click", "[data-shard]", (_event, node) => {
      if (node.disabled || saving) return;
      shard = node.dataset.shard;
      root.querySelectorAll("[data-shard]").forEach(item => item.classList.toggle("active", item === node));
      updateBody();
    });
    delegate(root, "click", "[data-action]", async (_event, node) => {
      if (saving) return;
      const active = ctx.cluster();
      const action = node.dataset.action;
      if (action === "profile-save") return saveProfileDialog();
      if (action === "profile-manage") return manageProfileDialog();
      if (action === "profile-apply") return applyProfile();
      if (action === "profiles-reload") { await loadProfiles(); return updateProfiles(); }
      if (action === "reload") {
        catalog = await ctx.call("world.catalog");
        clearDrafts();
        await load();
        return render();
      }
      if (action === "reset") {
        if (!await confirmDialog({ title: "恢复预设默认", message: "将清空当前世界的自定义覆盖值，点击保存设置后应用。", confirmText: "恢复默认" })) return;
        changes[shard] = {};
        resets.add(shard);
        return updateBody();
      }
      if (action === "regenerate") {
        if (!await confirmDialog({ title: "重置世界", message: "将关闭房间并把原存档移至恢复目录，下次启动生成新世界。请先保存需要使用的世界设置。", confirmText: "重置世界", danger: true, requireText: active.name })) return;
        await ctx.runOp("重置世界", () => ctx.call("world.reset", { name: active.name, confirm: active.name })).then(async () => {
          await ctx.reloadClusters({ silent: true });
          toast("已重置，启动房间后重新生成世界", "ok");
        }).catch(() => {});
        return;
      }
      if (action !== "save") return;
      const targets = draftTargets();
      if (!targets.length) return toast("没有待保存的修改", "info");
      saving = true;
      const controls = [...root.querySelectorAll("button, select, input")].map(node => ({ node, disabled: node.disabled }));
      controls.forEach(({ node }) => { node.disabled = true; });
      try {
        await ctx.runOp("保存世界设置", async () => {
          for (const target of targets) {
            const config = currentWorld(target);
            const result = await ctx.call("cluster.world.set", { name: active.name, shards: [target],
              preset: config.preset, overrideEnabled: config.overrideEnabled !== false,
              overrides: changes[target] || {}, resetOverrides: resets.has(target) });
            if (result.worlds) worlds = result.worlds;
            delete changes[target];
            delete roomChanges[target];
            resets.delete(target);
          }
        });
        toast("世界设置已保存", "ok");
      } catch { /* 已提示，未保存的修改仍保留。 */ }
      finally {
        saving = false;
        controls.forEach(({ node, disabled }) => { node.disabled = disabled; });
        updateBody();
      }
    });

    await loadProfiles();
    await render();
    return { refresh: async () => { profileConfirm?.close(); profileEditor?.close(); profileModal?.close(); loadedName = null; await render(); },
      destroy() { destroyed = true; profileConfirm?.close(); profileEditor?.close(); profileModal?.close(); } };
  },
};
