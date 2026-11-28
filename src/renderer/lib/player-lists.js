import { confirmDialog, delegate, esc, setHTML, toast } from "./dom.js";
import { icon } from "./icons.js";
import { noteHtml } from "./widgets.js";

const LISTS = [
  { key: "adminlist", label: "管理员", add: "设为管理员", remove: "取消管理员" },
  { key: "whitelist", label: "白名单", add: "加入白名单", remove: "移出白名单" },
  { key: "blocklist", label: "黑名单", add: "加入黑名单", remove: "移出黑名单" },
];

export async function mountPlayerLists(root, ctx, name) {
  let data = { players: [], lists: {} };
  let query = "";
  let filter = "";
  let disposed = false;
  let busy = false;
  let loading = false;

  setHTML(root, `<div class="stack">
    ${noteHtml("从历史玩家中选择即可操作。名单点击后立即保存，运行中的房间需重启后应用。白名单预留位数在「房间信息」设置。", "", "info")}
    <div class="row wrap">
      <input class="input grow" data-player-search aria-label="搜索历史玩家" placeholder="搜索玩家昵称或 Klei ID" />
      <select class="select" data-player-filter aria-label="筛选玩家名单" style="width:auto;min-width:140px">
        <option value="">全部历史玩家</option>
        ${LISTS.map(item => `<option value="${item.key}">${item.label}</option>`).join("")}
      </select>
      <button class="btn" data-player-refresh>${icon("refresh")}重新读取</button>
    </div>
    <div class="hint" data-player-count>正在读取历史玩家...</div>
    <div data-player-rows></div>
    <details>
      <summary class="hint" style="cursor:pointer">手动添加尚无历史记录的玩家</summary>
      <div class="row wrap mt12">
        <input class="input grow" data-player-id aria-label="手动输入玩家 ID" placeholder="Klei ID，例如 KU_xxxxxxxx" />
        <select class="select" data-manual-kind aria-label="手动添加到名单" style="width:auto">
          ${LISTS.map(item => `<option value="${item.key}">${item.label}</option>`).join("")}
        </select>
        <button class="btn" data-player-add>添加</button>
      </div>
    </details>
  </div>`);

  function renderRows() {
    if (disposed) return;
    const needle = query.trim().toLocaleLowerCase();
    const players = data.players.filter(player => {
      const matches = !needle || [player.name, player.klei, ...(player.aliases || [])]
        .some(value => String(value || "").toLocaleLowerCase().includes(needle));
      return matches && (!filter || (data.lists[filter] || []).includes(player.klei));
    });
    root.querySelector("[data-player-count]").textContent = `显示 ${players.length} 位，共 ${data.players.length} 位历史玩家`;
    const body = root.querySelector("[data-player-rows]");
    if (!players.length) {
      body.innerHTML = `<div class="empty"><div class="empty-title">${data.players.length ? "没有匹配的玩家" : "暂未找到历史玩家"}</div>
        <div class="empty-hint">${data.players.length ? "可以更换昵称、ID 或名单筛选条件" : "会读取地面、洞穴的当前日志、历史日志和旧玩家记录，也可在下方手动添加"}</div></div>`;
      return;
    }
    body.innerHTML = `<div class="table-wrap"><table class="table">
      <thead><tr><th>玩家</th>${LISTS.map(item => `<th>${item.label}</th>`).join("")}</tr></thead>
      <tbody>${players.map(player => `<tr data-history-player="${esc(player.klei)}">
        <td><div>${esc(player.name || "未记录昵称")}</div><div class="mono-sm" style="color:var(--mute)">${esc(player.klei)}</div></td>
        ${LISTS.map(item => {
          const selected = (data.lists[item.key] || []).includes(player.klei);
          const label = selected ? item.remove : item.add;
          return `<td><button class="btn sm ${selected ? item.key === "blocklist" ? "danger" : "good" : ""}"
            data-player-membership="${item.key}" data-klei="${esc(player.klei)}" data-enabled="${!selected}"
            aria-pressed="${selected}" aria-label="${esc(player.name || player.klei)} ${label}" ${busy || loading ? "disabled" : ""}>${esc(label)}</button></td>`;
        }).join("")}
      </tr>`).join("")}</tbody></table></div>`;
  }

  async function refresh() {
    if (busy || disposed || loading) return;
    loading = true;
    root.querySelector("[data-player-add]").disabled = true;
    root.querySelectorAll("[data-player-membership]").forEach(button => { button.disabled = true; });
    const button = root.querySelector("[data-player-refresh]");
    button.disabled = true;
    try {
      const next = await ctx.call("players.history", { name });
      if (disposed) return;
      data = next;
      renderRows();
    } catch (error) {
      if (!disposed) {
        root.querySelector("[data-player-count]").textContent = "历史玩家读取失败，可点击重新读取重试";
        toast(error.message, "err");
      }
    } finally {
      loading = false;
      if (!disposed) {
        button.disabled = false;
        root.querySelector("[data-player-add]").disabled = false;
        root.querySelectorAll("[data-player-membership]").forEach(button => { button.disabled = busy; });
      }
    }
  }

  async function updateList(kind, userid, enabled) {
    if (busy || disposed || loading) return;
    if (!/^(KU|OU)_[A-Za-z0-9_-]{1,64}$/.test(userid)) return toast("请输入有效的 Klei ID", "warn");
    if (kind === "blocklist" && enabled) {
      const player = data.players.find(item => item.klei === userid);
      if (!await confirmDialog({ title: "加入黑名单", message: `将 ${player?.name || userid} 加入当前房间黑名单，运行中的房间需重启后应用。`, confirmText: "加入黑名单", danger: true })) return;
      if (disposed || busy) return;
    }
    busy = true;
    renderRows();
    try {
      const result = await ctx.runOp("保存玩家名单", () => ctx.call("players.setList", { name, kind, klei: userid, enabled }));
      if (disposed) return;
      data.lists = result.lists;
      if (!data.players.some(player => player.klei === userid)) data.players.push({ klei: userid, name: "", aliases: [] });
      toast(result.restartRequired ? "名单已保存，重启房间后生效" : "名单已保存，下次启动房间时应用", "ok");
    } catch { /* runOp 已显示错误，名单状态保留。 */ }
    finally {
      busy = false;
      renderRows();
    }
  }

  root.querySelector("[data-player-search]").addEventListener("input", event => {
    query = event.target.value;
    renderRows();
  });
  root.querySelector("[data-player-filter]").addEventListener("change", event => {
    filter = event.target.value;
    renderRows();
  });
  root.querySelector("[data-player-refresh]").addEventListener("click", refresh);
  delegate(root, "click", "[data-player-membership]", (_event, button) => {
    updateList(button.dataset.playerMembership, button.dataset.klei, button.dataset.enabled === "true");
  });
  root.querySelector("[data-player-add]").addEventListener("click", () => {
    updateList(root.querySelector("[data-manual-kind]").value, root.querySelector("[data-player-id]").value.trim(), true);
  });
  await refresh();
  return { refresh, destroy() { disposed = true; } };
}
