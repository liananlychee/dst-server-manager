import { delegate, el, esc, setHTML, toast, confirmDialog } from "../lib/dom.js";
import { icon } from "../lib/icons.js";
import { GAME_MODES, INTENTIONS } from "../lib/format.js";
import { buttonHtml, fieldHtml, inputHtml, noteHtml, pageHead, panel, readForm, selectHtml, switchHtml, textareaHtml } from "../lib/widgets.js";

import { mountPlayerLists } from "../lib/player-lists.js";
import { directConnectCode } from "../lib/direct-connect.js";
import { mountRoomLive } from "../lib/room-live.js";

const TABS = [
  ["room", "房间信息", "sliders"],
  ["network", "网络与分片", "link"],
  ["lists", "玩家名单", "shield"],
  ["token", "集群令牌", "key"],
  ["raw", "原始文件", "file"],
];

export default {
  id: "room-settings",
  label: "房间设置",
  icon: "sliders",
  needsSession: true,
  async mount(root, ctx) {
    let tab = "room";
    let config = null;
    let playerLists = null;
    let destroyed = false;
    let live = null;

    const load = async () => {
      const active = ctx.cluster();
      if (!active) return null;
      config = await ctx.call("cluster.config.get", { name: active.name });
      return config;
    };

    const roomTab = () => {
      const c = config.cluster || {};
      return `<div class="stack">
        <div class="field-row c3">
          ${fieldHtml("房间名称", inputHtml("NETWORK.cluster_name", c["NETWORK.cluster_name"] || ""))}
          ${fieldHtml("最大人数", inputHtml("GAMEPLAY.max_players", c["GAMEPLAY.max_players"] ?? 6, { type: "number" }))}
          ${fieldHtml("游戏模式", selectHtml("GAMEPLAY.game_mode", GAME_MODES, c["GAMEPLAY.game_mode"] || "survival"))}
        </div>
        ${fieldHtml("房间简介", inputHtml("NETWORK.cluster_description", c["NETWORK.cluster_description"] || ""))}
        <div class="field-row c3">
          ${fieldHtml("房间密码", inputHtml("NETWORK.cluster_password", c["NETWORK.cluster_password"] || "", { placeholder: "留空即无密码" }))}
          ${fieldHtml("房间意图", selectHtml("NETWORK.cluster_intention", INTENTIONS, c["NETWORK.cluster_intention"] || "cooperative"))}
          ${fieldHtml("白名单预留位数", inputHtml("NETWORK.whitelist_slots", c["NETWORK.whitelist_slots"] ?? 0, { type: "number" }))}
          ${fieldHtml("房间语言", inputHtml("NETWORK.cluster_language", c["NETWORK.cluster_language"] || "zh"))}
          ${fieldHtml("可回档数 max_snapshots", inputHtml("MISC.max_snapshots", c["MISC.max_snapshots"] ?? 5, { type: "number" }), "决定崩溃回档能往回走几步")}
        </div>
        <div class="row wrap mt8">
          ${switchHtml("GAMEPLAY.pvp", Boolean(c["GAMEPLAY.pvp"]), "玩家对战 PvP")}
          ${switchHtml("GAMEPLAY.pause_when_empty", c["GAMEPLAY.pause_when_empty"] !== false, "无人时暂停")}
          ${switchHtml("NETWORK.offline_cluster", Boolean(c["NETWORK.offline_cluster"]), "离线模式")}
          ${switchHtml("NETWORK.lan_only_cluster", Boolean(c["NETWORK.lan_only_cluster"]), "仅局域网")}
          ${switchHtml("MISC.console_enabled", c["MISC.console_enabled"] !== false, "允许玩家控制台")}
          ${switchHtml("GAMEPLAY.vote_enabled", c["GAMEPLAY.vote_enabled"] !== false, "允许投票踢人")}
        </div>
      </div>`;
    };

    const networkTab = () => {
      const c = config.cluster || {};
      const master = config.shards?.Master?.ini || {};
      const caves = config.shards?.Caves?.ini || {};
      const connectCode = directConnectCode(ctx.state, config);
      return `<div class="stack">
        <div class="field-row c3">
          ${fieldHtml("启用洞穴（分片）", switchHtml("SHARD.shard_enabled", c["SHARD.shard_enabled"] !== false, ""))}
          ${fieldHtml("主从互连端口 master_port", inputHtml("SHARD.master_port", c["SHARD.master_port"] ?? 10888, { type: "number" }), "地面与洞穴之间通信，防火墙需放行 UDP")}
          ${fieldHtml("地面服务端口 server_port", inputHtml("master::NETWORK.server_port", master["NETWORK.server_port"] ?? 10999, { type: "number" }), "玩家连接端口（UDP），需在安全组放行")}
        </div>
        <div class="field-row c3">
          ${fieldHtml("主从 IP master_ip", inputHtml("SHARD.master_ip", c["SHARD.master_ip"] || "", { placeholder: "单机留空；跨机器部署洞穴时填地面所在内网 IP" }), "对应老脚本【12.主从IP】")}
          <div class="field">
            <span class="field-label">直连代码</span>
            <div class="row">
              <code class="mono-sm grow" data-connect-code style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(connectCode)}">${esc(connectCode || "服务器地址或端口暂不可用")}</code>
              ${buttonHtml({ label: "复制", iconName: "copy", size: "sm", action: "copy-connect", disabled: !connectCode })}
            </div>
            <span class="field-hint">游戏内按 Ctrl+\` 打开控制台粘贴，可不进大厅直连</span>
          </div>
        </div>
        <div class="field-row c3">
          ${fieldHtml("分片绑定 IP bind_ip", inputHtml("SHARD.bind_ip", c["SHARD.bind_ip"] || "0.0.0.0"))}
          ${fieldHtml("分片集群密钥 cluster_key", inputHtml("SHARD.cluster_key", c["SHARD.cluster_key"] || "", { type: "password" }))}
          ${fieldHtml("地面作为主世界", switchHtml("master::SHARD.is_master", master["SHARD.is_master"] !== false, ""))}
          ${fieldHtml("地面世界 ID", inputHtml("master::SHARD.id", master["SHARD.id"] || "1"))}
          ${fieldHtml("地面 Steam 主端口", inputHtml("master::STEAM.master_server_port", master["STEAM.master_server_port"] ?? 27016, { type: "number" }))}
          ${fieldHtml("地面鉴权端口", inputHtml("master::STEAM.authentication_port", master["STEAM.authentication_port"] ?? 8766, { type: "number" }))}
        </div>
        ${config.shards?.Caves?.exists ? `<div class="field-row c3">
          ${fieldHtml("洞穴作为主世界", switchHtml("caves::SHARD.is_master", Boolean(caves["SHARD.is_master"]), ""))}
          ${fieldHtml("洞穴世界 ID", inputHtml("caves::SHARD.id", caves["SHARD.id"] || "2"))}
          ${fieldHtml("洞穴服务端口", inputHtml("caves::NETWORK.server_port", caves["NETWORK.server_port"] ?? 10998, { type: "number" }))}
          ${fieldHtml("洞穴 Steam 主端口", inputHtml("caves::STEAM.master_server_port", caves["STEAM.master_server_port"] ?? 27017, { type: "number" }))}
          ${fieldHtml("洞穴鉴权端口", inputHtml("caves::STEAM.authentication_port", caves["STEAM.authentication_port"] ?? 8767, { type: "number" }))}
        </div>` : noteHtml("该存档位没有洞穴目录，若需要洞穴请先在世界设置里创建 Caves 分片。", "warn", "alert")}
        ${noteHtml("端口修改后需要重启房间才会生效。同一台机器上多个存档位的端口必须互不相同。", "", "info")}
      </div>`;
    };

    const listsTab = () => `<div data-player-lists></div>`;

    async function renderTab(bodies, active) {
      playerLists?.destroy();
      playerLists = null;
      const body = root.querySelector("[data-tab-body]");
      body.innerHTML = bodies[tab]();
      const saveButton = root.querySelector('[data-action="save"]');
      saveButton.disabled = tab === "lists";
      if (tab === "lists") {
        const holder = body.querySelector("[data-player-lists]");
        const component = await mountPlayerLists(holder, ctx, active.name);
        if (destroyed || !holder.isConnected) component.destroy();
        else playerLists = component;
      }
    }

    const tokenTab = () => `<div class="stack">
      ${noteHtml("集群令牌（cluster token）用于把房间注册到 Steam 服务器列表。没有令牌的房间只能局域网或用直连代码进入。", "", "info")}
      ${fieldHtml("cluster_token.txt", textareaHtml("token", config.token || "", { rows: 3, placeholder: "pds-g^...^...=" }), "在 https://accounts.kleientertainment.com/game-servers 生成")}
      <div class="row wrap">
        <div class="field" style="min-width:220px">
          <span class="field-label">从其它存档位复制令牌</span>
          <select class="select sm" data-token-source>
            <option value="">选择存档位...</option>
            ${(ctx.state.clusters || []).filter((item) => item.name !== config.name && item.tokenSet).map((item) => `<option value="${esc(item.name)}">${esc(item.displayName || item.name)}</option>`).join("")}
          </select>
        </div>
        <div class="field">
          <span class="field-label">&nbsp;</span>
          ${buttonHtml({ label: "复制到本存档位", iconName: "copy", action: "copy-token" })}
        </div>
      </div>
      <div class="row">
        <span class="badge ${config.token ? "ok" : "warn"}">${config.token ? "已配置令牌" : "尚未配置"}</span>
        <span class="hint">令牌按存档位保存，互不影响</span>
      </div>
    </div>`;

    const worldRawField = shard => {
      const file = config.worldFiles?.[shard] || (config.raw?.[`${shard}/worldgenoverride.lua`] != null ? "worldgenoverride.lua" : "leveldataoverride.lua");
      return fieldHtml(`${shard}/${file}（世界设置原始文件）`, textareaHtml(`rawWorld::${shard}`, config.raw?.[`${shard}/${file}`] || "", { rows: 10 }));
    };
    const rawTab = () => `<div class="stack">
      ${noteHtml("直接编辑原始文件，适合高级用户。写错格式可能导致房间无法启动，保存前会自动留一份 <code>.bak</code>；模组配置格式错误会被拒绝写入。", "warn", "alert")}
      ${fieldHtml("cluster.ini", textareaHtml("raw::cluster", config.raw?.["cluster.ini"] || "", { rows: 12 }))}
      ${fieldHtml("Master/server.ini", textareaHtml("raw::Master", config.raw?.["Master/server.ini"] || "", { rows: 8 }))}
      ${config.shards?.Caves?.exists ? fieldHtml("Caves/server.ini", textareaHtml("raw::Caves", config.raw?.["Caves/server.ini"] || "", { rows: 10 })) : ""}
      ${worldRawField("Master")}
      ${fieldHtml("Master/modoverrides.lua（模组配置原始文件）", textareaHtml("rawMods::Master", config.raw?.["Master/modoverrides.lua"] || "", { rows: 8 }))}
      ${config.shards?.Caves?.exists ? worldRawField("Caves") : ""}
      ${config.shards?.Caves?.exists ? fieldHtml("Caves/modoverrides.lua", textareaHtml("rawMods::Caves", config.raw?.["Caves/modoverrides.lua"] || "", { rows: 8 })) : ""}
    </div>`;

    const render = async () => {
      const active = ctx.cluster();
      if (!active) {
        setHTML(root, pageHead({ title: "房间设置" }) + panel({ body: `<div class="empty">${icon("server")}<div class="empty-title">请先在顶部选择一个存档位</div></div>` }));
        return;
      }
      if (!config || config.name !== active.name) await load();
      const bodies = { room: roomTab, network: networkTab, lists: listsTab, token: tokenTab, raw: rawTab };
      playerLists?.destroy();
      playerLists = null;
      setHTML(root, `
        ${pageHead({
          title: "房间设置",
          desc: `${active.displayName} · 目录 ~/.klei/DST_${active.name}/Cluster_1`,
          actions: `${buttonHtml({ label: "角色管理", action: "characters" })}${buttonHtml({ label: "保存修改", iconName: "save", kind: "primary", action: "save" })}${buttonHtml({ label: "保存为房间预设", action: "save-preset" })}${buttonHtml({ label: "应用房间预设", action: "apply-preset" })}${buttonHtml({ label: "重新读取", iconName: "refresh", action: "reload" })}`,
        })}
        <div class="mb12" data-room-preset-help>${noteHtml(`<div class="stack">
          <div><strong>保存预设：</strong>先点「保存修改」，再点「保存为房间预设」。每台服务器保留一份，再保存会覆盖上一份。</div>
          <div><strong>应用预设：</strong>先切换目标存档位，再点「应用房间预设」并确认，配置会立即写入。保留目标的主从互连端口和集群密钥，运行中的房间重启后生效。</div>
          <div class="hint">保存范围：服务器上已保存的房间名称、密码、人数、游戏模式等房间参数；不包含游戏进度、世界生成设置或模组配置。</div>
        </div>`, "", "info")}</div>
        ${panel({
          tight: true,
          body: `<div class="tabs">
            ${TABS.map(([id, label, iconName]) => `<button class="tab ${tab === id ? "active" : ""}" data-tab="${id}">${icon(iconName, "sm")}${esc(label)}</button>`).join("")}
          </div>
          <div class="panel-body" data-tab-body>${bodies[tab]()}</div>`,
        })}
        ${panel({ body: noteHtml(`运行中的房间修改配置后需要重启才会生效。${active.running ? "当前房间正在运行。" : "当前房间未运行，修改后直接启动即可。"}`, active.running ? "warn" : "", active.running ? "alert" : "info") })}<div data-room-live></div>`);
      live?.destroy();
      live=mountRoomLive(root.querySelector('[data-room-live]'),ctx,active.name);

      delegate(root, "click", "[data-tab]", async (event, node) => {
        tab = node.dataset.tab;
        root.querySelectorAll("[data-tab]").forEach((item) => item.classList.toggle("active", item === node));
        await renderTab(bodies, active);
      });
      delegate(root, "click", "[data-action]", async (event, node) => {
        if (node.dataset.action === "characters") {
          const data = await ctx.call("characters.list", { name: active.name });
          const body = el("div", "stack", `
            ${noteHtml("角色重置会丢失角色进度。离线删除需先关闭房间，原文件会移至恢复目录。在线重置按 Klei ID 定位玩家。", "warn", "alert")}
            ${data.characters.map(item => `<div class="row"><span class="grow">${esc(item.label)} <code>${esc(item.id)}</code> · ${esc(item.shards.join(" / "))}</span><button class="btn danger sm" data-character="${esc(item.id)}">离线删除</button></div>`).join("") || '<div class="hint">没有读取到离线角色记录</div>'}
            <div class="row"><input class="input" data-userid placeholder="在线玩家 Klei ID，例如 KU_xxx" /><button class="btn danger" data-online-reset>在线重置角色</button></div>`);
          const modal = ctx.modal({ title: "角色管理", body, footer: `<button class="btn ghost" data-close>关闭</button>`, size: "lg" });
          delegate(body, "click", "[data-character]", async (_event, button) => {
            const character = button.dataset.character;
            if (!await confirmDialog({ title: "离线删除角色", message: `将移走角色 ${character} 的存档文件，角色进度会重置，原文件保留在恢复目录。`, confirmText: "删除角色", danger: true, requireText: character })) return;
            try {
              const result = await ctx.runOp("离线删除角色", () => ctx.call("characters.delete", { name: active.name, character, confirm: character }));
              toast(`已移走角色存档，恢复目录 ${result.recovery}`, "ok", 7000);
              modal.close();
            } catch { /* 已提示 */ }
          });
          body.querySelector("[data-online-reset]").addEventListener("click", async () => {
            const userid = body.querySelector("[data-userid]").value.trim();
            if (!/^KU_[A-Za-z0-9_-]+$/.test(userid)) return toast("请输入有效的 Klei ID", "warn");
            if (!await confirmDialog({ title: "在线重置角色", message: `将先创建备份，再重置 ${userid} 的在线角色，角色进度和随身物品会丢失。`, confirmText: "重置角色", danger: true, requireText: userid })) return;
            try {
              await ctx.runOp("在线重置角色", () => ctx.call("characters.resetOnline", { name: active.name, userid, confirm: userid }));
              toast("已发送在线角色重置指令", "ok");
              modal.close();
            } catch { /* 已提示 */ }
          });
          return;
        }
        if (node.dataset.action === "save-preset") {
          await ctx.runOp("保存房间预设", () => ctx.call("cluster.preset.save", { name: active.name }));
          return toast("已将当前已保存的房间设置存为预设", "ok");
        }
        if (node.dataset.action === "apply-preset") {
          if (!await confirmDialog({ title: "应用房间预设", message: "将覆盖当前存档位的房间设置，保存前保留 .bak，端口和集群密钥沿用本存档位。", confirmText: "应用" })) return;
          config = await ctx.runOp("应用房间预设", () => ctx.call("cluster.preset.apply", { name: active.name }));
          await ctx.reloadClusters({ silent: true });
          return render();
        }
        if (node.dataset.action === "reload") {
          if (tab === "lists" && playerLists) return playerLists.refresh();
          config = await load();
          return render();
        }
        if (node.dataset.action === "copy-connect") {
          const text = directConnectCode(ctx.state, config);
          if (!text) return toast("无法读取服务器地址或游戏端口，请重新连接后重试", "warn");
          try {
            await navigator.clipboard.writeText(text);
            toast("直连代码已复制", "ok");
          } catch {
            ctx.modal({ title: "直连代码", size: "sm", body: `<textarea class="textarea" rows="2">${esc(text)}</textarea>`, footer: `<button class="btn ghost" data-close>关闭</button>` });
          }
          return;
        }
        if (node.dataset.action === "copy-token") {
          const source = root.querySelector("[data-token-source]").value;
          if (!source) return toast("请先选择来源存档位", "warn");
          const sourceConfig = await ctx.call("cluster.config.get", { name: source });
          if (!sourceConfig.token) return toast("来源存档位没有令牌", "warn");
          await ctx.runOp("复制令牌", () => ctx.call("cluster.config.set", { name: config.name, token: sourceConfig.token }));
          toast("令牌已复制，重启房间后生效", "ok");
          config = await load();
          return render();
        }
        if (tab !== "lists") await save();
      });
      await renderTab(bodies, active);
    };

    async function save() {
      const active = ctx.cluster();
      const body = root.querySelector("[data-tab-body]");
      if (!active || !body) return;
      const values = readForm(body);
      const payload = { name: active.name, cluster: {}, shards: { Master: {}, Caves: {} }, lists: { Master: {}, Caves: {} }, raw: {} };
      payload.rawWorld = {};
      payload.rawMods = {};
      for (const [key, value] of Object.entries(values)) {
        if (key === "token") { payload.token = value; continue; }
        if (key.startsWith("raw::")) { payload.raw[key.slice(5)] = value; continue; }
        if (key.startsWith("rawWorld::")) { payload.rawWorld[key.slice(10)] = value; continue; }
        if (key.startsWith("rawMods::")) { payload.rawMods[key.slice(9)] = value; continue; }
        if (key.startsWith("master::")) { payload.shards.Master[key.slice(8)] = value; continue; }
        if (key.startsWith("caves::")) { payload.shards.Caves[key.slice(7)] = value; continue; }
        if (key.includes("::")) {
          const [shard, kind] = key.split("::");
          payload.lists[shard][kind] = String(value).split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
          continue;
        }
        payload.cluster[key] = value;
      }
      if (!Object.keys(payload.raw).length) delete payload.raw;
      if (!Object.keys(payload.rawWorld).length) delete payload.rawWorld;
      if (!Object.keys(payload.rawMods).length) delete payload.rawMods;
      try {
        await ctx.runOp("保存房间设置", () => ctx.call("cluster.config.set", payload));
        toast("已保存", "ok");
        config = await load();
        await ctx.reloadClusters({ silent: true });
      } catch { /* 已提示 */ }
    }

    await render();
    return {
      refresh: async () => { config = null; await render(); },
      refreshStatus: () => live?.refresh(true),
      onPoll: () => live?.refresh(),
      destroy() { destroyed = true; playerLists?.destroy();live?.destroy(); },
    };
  },
};
