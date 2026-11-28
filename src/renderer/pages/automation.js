import { delegate, esc, setHTML, toast } from "../lib/dom.js";
import { icon } from "../lib/icons.js";
import { buttonHtml, fieldHtml, noteHtml, pageHead, panel, readForm, selectHtml, switchHtml } from "../lib/widgets.js";

const TASK_TYPES = {
  backup: "备份存档",
  restart: "重启房间",
  stop: "关闭房间",
  start: "启动房间",
  update: "更新游戏与模组",
};

const DAY_OPTIONS = [
  ["*", "每天"],
  ["1-5", "工作日"],
  ["0,6", "周末"],
  ["0", "周日"], ["1", "周一"], ["2", "周二"], ["3", "周三"], ["4", "周四"], ["5", "周五"], ["6", "周六"],
];

const HOURS = Array.from({ length: 24 }, (_, index) => [String(index), `${String(index).padStart(2, "0")} 时`]);
const MINUTES = [0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55].map((value) => [String(value), `${String(value).padStart(2, "0")} 分`]);

export default {
  id: "automation",
  label: "自动化",
  icon: "zap",
  needsSession: true,
  async mount(root, ctx) {
    let state = null;

    const load = async () => {
      state = await ctx.call("automation.get");
      return state;
    };

    const taskRow = (task, index) => {
      const clusters = (ctx.state.clusters || []).map((item) => [item.name, item.displayName || `存档位 ${item.name}`]);
      return `<div class="task-row" data-index="${index}">
        <div class="row">
          ${selectHtml(`task.${index}.type`, TASK_TYPES, task.type, { className: "sm" })}
          ${selectHtml(`task.${index}.cluster`, clusters, task.cluster, { className: "sm" })}
        </div>
        ${selectHtml(`task.${index}.hour`, HOURS, String(task.hour ?? 4), { className: "sm" })}
        ${selectHtml(`task.${index}.minute`, MINUTES, String(task.minute ?? 0), { className: "sm" })}
        ${selectHtml(`task.${index}.days`, DAY_OPTIONS, String(task.days ?? "*"), { className: "sm" })}
        ${switchHtml(`task.${index}.enabled`, task.enabled !== false, "")}
        <button class="btn sm danger" data-remove="${index}" title="删除任务">${icon("trash")}</button>
      </div>`;
    };

    const render = async () => {
      if (!state) await load();
      const tasks = state.automation?.tasks || [];
      const watchdog = state.automation?.watchdog || { enabled: false, clusters: [], interval: 5 };
      const clusters = ctx.state.clusters || [];
      const updateCheck = state.automation?.updateCheck || { enabled: false, interval: 15, clusters: [] };

      setHTML(root, `
        ${pageHead({
          title: "自动化",
          desc: "定时备份、定时重启、崩溃看门狗，全部通过服务器 crontab 执行，客户端关闭后依然生效。",
          actions: `${buttonHtml({ label: "重新读取", iconName: "refresh", action: "reload" })}
            ${buttonHtml({ label: "保存并生效", iconName: "save", kind: "primary", action: "save" })}`,
        })}
        ${!state.available ? noteHtml("服务器上没有 crontab，定时任务无法生效。可在「环境安装」页面安装 cron。", "danger", "alert") : ""}
        ${panel({
          title: "定时任务",
          sub: `${tasks.length} 条任务`,
          actions: buttonHtml({ label: "添加任务", iconName: "plus", size: "sm", action: "add" }),
          tight: true,
          body: `<div class="task-row head"><div>类型 / 存档位</div><div>小时</div><div>分钟</div><div>周期</div><div>启用</div><div></div></div>
            ${tasks.length ? tasks.map(taskRow).join("") : `<div class="empty">${icon("calendar")}<div class="empty-title">还没有定时任务</div><div class="empty-hint">建议至少加一条每日备份</div></div>`}`,
        })}
        ${panel({
          title: "检测游戏更新",
          body: `<div class="stack">
            <div class="row wrap">${switchHtml("updateCheck.enabled", Boolean(updateCheck.enabled), "检测到新版本时自动更新并恢复房间")}
              ${selectHtml("updateCheck.interval", [[5, "每 5 分钟"], [10, "每 10 分钟"], [15, "每 15 分钟"], [20, "每 20 分钟"], [30, "每 30 分钟"]], String(updateCheck.interval || 15))}
            </div>
            <div class="row wrap">${clusters.map(item => `<label class="switch"><input type="checkbox" data-update-cluster="${esc(item.name)}" ${(updateCheck.clusters || []).includes(item.name) ? "checked" : ""} /><span class="track"></span><span class="label">${esc(item.displayName || item.name)}</span></label>`).join("")}</div>
            <div class="hint">有新版本时：游戏内提前 60 秒公告 → 等待倒计时 → 自动保存进度 → 关闭房间更新 → 恢复原来运行的世界。公告或保存失败时取消更新；没有新版本时不打扰玩家。</div>
            <div class="hint">选中的房间同步下载模组，留空时处理全部房间。游戏服务端由同机所有房间共用，更新时统一按上述流程处理。</div>
          </div>`,
        })}
        <div class="split">
          ${panel({
            title: "崩溃看门狗",
            sub: "定时检查房间是否掉线，自动拉起",
            body: `<div class="stack">
              <div class="row">${switchHtml("watchdog.enabled", Boolean(watchdog.enabled), "启用看门狗")}</div>
              ${fieldHtml("检查间隔", selectHtml("watchdog.interval", [[1, "每 1 分钟"], [2, "每 2 分钟"], [5, "每 5 分钟"], [10, "每 10 分钟"], [15, "每 15 分钟"], [30, "每 30 分钟"]], String(watchdog.interval || 5)), "间隔越短，crontab 记录越多")}
              <div class="field">
                <span class="field-label">监控的存档位</span>
                <div class="row wrap">
                  ${clusters.map((item) => `<label class="switch"><input type="checkbox" data-watch="${esc(item.name)}" ${(watchdog.clusters || []).includes(item.name) ? "checked" : ""} /><span class="track"></span><span class="label">${esc(item.displayName || item.name)}</span></label>`).join("") || '<span class="hint">还没有存档位</span>'}
                </div>
              </div>
            </div>`,
          })}
          ${panel({
            title: "执行记录",
            sub: "~/.dst-panel/cron.log 最近 200 行",
            tight: true,
            body: `<div class="log-body" style="height:230px">${(state.log || []).map((line) => `<div class="log-line">${esc(line)}</div>`).join("") || '<div class="log-line" style="color:var(--mute)">暂无记录</div>'}</div>`,
          })}
        </div>
        ${panel({
          title: "生成的 crontab",
          sub: "只会替换面板自己的区块，不影响你已有的定时任务",
          tight: true,
          body: `<div class="log-body" style="height:150px">${(state.crontab || []).map((line) => `<div class="log-line">${esc(line)}</div>`).join("") || '<div class="log-line" style="color:var(--mute)">尚未写入</div>'}</div>`,
        })}`);

      delegate(root, "click", "[data-remove]", (event, node) => {
        const index = Number(node.dataset.remove);
        collectForm();
        state.automation.tasks.splice(index, 1);
        render();
      });
      delegate(root, "click", "[data-action]", async (event, node) => {
        const action = node.dataset.action;
        if (action === "reload") { state = null; return render(); }
        if (action === "add") {
          collectForm();
          state.automation.tasks.push({
            id: `t-${Date.now().toString(36)}`,
            type: "backup",
            cluster: ctx.state.clusters[0]?.name || "",
            hour: 4, minute: 0, days: "*", enabled: true,
          });
          return render();
        }
        if (action === "save") {
          collectForm();
          try {
            await ctx.runOp("保存自动化设置", () => ctx.call("automation.set", {
              tasks: state.automation.tasks,
              watchdog: state.automation.watchdog,
              updateCheck: state.automation.updateCheck,
            }));
            toast("已保存到 crontab", "ok");
            state = null;
            return render();
          } catch { /* 已提示 */ }
        }
      });
    };

    function collectForm() {
      const body = root;
      if (!body) return;
      const values = readForm(body);
      const tasks = state.automation?.tasks || [];
      tasks.forEach((task, index) => {
        const prefix = `task.${index}.`;
        for (const [key, value] of Object.entries(values)) {
          if (!key.startsWith(prefix)) continue;
          const field = key.slice(prefix.length);
          if (field === "enabled") task.enabled = Boolean(value);
          else if (field === "hour" || field === "minute") task[field] = Number(value);
          else task[field] = value;
        }
      });
      state.automation.tasks = tasks;
      state.automation.updateCheck = {
        enabled: Boolean(values["updateCheck.enabled"]),
        interval: Number(values["updateCheck.interval"]) || 15,
        clusters: [...root.querySelectorAll("[data-update-cluster]:checked")].map(node => node.dataset.updateCluster),
      };
      state.automation.watchdog = {
        enabled: Boolean(values["watchdog.enabled"]),
        interval: Number(values["watchdog.interval"]) || 5,
        clusters: [...root.querySelectorAll("[data-watch]:checked")].map((node) => node.dataset.watch),
      };
    }

    await render();
    return { refresh: async () => { state = null; await render(); } };
  },
};
