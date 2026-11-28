import { esc } from "./dom.js";

function percent(value) {
  return typeof value === "number" && Number.isFinite(value) ? Math.max(0, Math.min(100, value)) : null;
}

function meter(value, label) {
  const amount = percent(value);
  return `<div class="meter cpu-meter ${amount >= 85 ? "red" : ""}" ${amount === null ? 'aria-hidden="true"' : `role="progressbar" aria-label="${esc(label)}" aria-valuenow="${amount}" aria-valuemin="0" aria-valuemax="100"`}><span style="width:${amount ?? 0}%"></span></div>`;
}

export function cpuUsageHtml(data, { failed = false, stale = false } = {}) {
  const total = percent(data?.usage);
  const cores = data?.cores || [];
  let status = "正在采样 CPU 占用…";
  if (failed) status = data ? "刷新失败，显示上次采样" : "暂时无法读取，正在重试…";
  else if (stale) status = "更新延迟，显示上次采样";
  else if (data?.available) status = `每 2 秒更新 · ${cores.length} 个逻辑核心`;
  else if (data) status = data.reason || "等待有效采样…";
  return `<div class="cpu-total"><span>CPU 总占用</span><strong data-cpu-total>${total === null ? "—" : `${total.toFixed(1)}%`}</strong></div>
    ${meter(total, "CPU 总占用")}
    <div class="cpu-core-grid">${cores.map(core => {
      const value = percent(core.usage);
      return `<div class="cpu-core" data-cpu-id="${esc(core.id)}"><div class="cpu-core-head"><span>${esc(core.label)}</span><strong data-cpu-usage>${value === null ? "—" : `${value.toFixed(1)}%`}</strong></div>${meter(value, `${core.label} 占用`)}</div>`;
    }).join("")}</div>
    <div class="cpu-status ${failed || stale ? "delayed" : ""}" role="status">${esc(status)}</div>`;
}

/** 只更新占用区域；离开首页停止轮询，失败时明确标注旧数据。 */
export function createCpuMonitor(ctx) {
  let target = null;
  let data = null;
  let receivedAt = 0;
  let failed = false;
  let pending = false;
  let destroyed = false;
  let timer = null;

  function paint() {
    if (destroyed || !target?.isConnected) return;
    target.innerHTML = cpuUsageHtml(data, { failed, stale: Boolean(receivedAt && Date.now() - receivedAt > 10000) });
  }

  async function refresh() {
    if (destroyed || !target?.isConnected || document.hidden) return;
    if (pending) { paint(); return; }
    pending = true;
    try {
      const next = await ctx.call("system.cpu");
      if (destroyed) return;
      data = next;
      receivedAt = Date.now();
      failed = false;
    } catch {
      if (!destroyed) failed = true;
    } finally {
      pending = false;
      paint();
    }
  }

  function onVisibility() { if (!document.hidden) refresh(); }

  return {
    attach(node) {
      if (destroyed) return;
      target = node;
      paint();
      if (timer === null) {
        timer = setInterval(refresh, 2000);
        document.addEventListener("visibilitychange", onVisibility);
      }
      refresh();
    },
    refresh,
    destroy() {
      destroyed = true;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
      target = null;
    },
  };
}
