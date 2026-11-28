/** 界面与主进程之间的唯一通道，全部走 preload 暴露的 window.dst。 */
const listeners = new Set();

function native() {
  return typeof window !== "undefined" && window.dst && typeof window.dst.invoke === "function" ? window.dst : null;
}

function emit(event) {
  for (const listener of listeners) listener(event);
}

export function onEvent(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export async function init() {
  const bridge = native();
  if (!bridge) return { mode: "browser", info: null };
  bridge.onEvent(emit);
  const info = await bridge.invoke("app.info");
  return { mode: "electron", info: info.ok ? info.data : null };
}

export async function invoke(channel, payload) {
  const bridge = native();
  if (!bridge) throw new Error("界面需要在客户端里运行：请双击 Linux_DST服务管理.exe 打开");
  const result = await bridge.invoke(channel, payload);
  if (!result || result.ok !== true) {
    const error = result?.error || {};
    throw Object.assign(new Error(error.message || "请求失败"), { code: error.code });
  }
  return result.data;
}

export const call = (method, params) => invoke("session.call", { method, params });
