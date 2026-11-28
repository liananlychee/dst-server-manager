function address(value, display = false) {
  let host = String(value || "").trim();
  const at = host.lastIndexOf("@");
  if (at !== -1) host = host.slice(at + 1);
  const bracketed = host.match(/^\[([^\]]+)\](?::\d+)?$/);
  if (bracketed) return bracketed[1];
  if (display || at !== -1 || host.split(":").length === 2) host = host.replace(/:\d+$/, "");
  return host;
}

function luaString(value) {
  return `"${String(value).replace(/\\/g, "\\\\").replace(/"/g, '\\"')
    .replace(/[\x00-\x1f\x7f]/g, char => `\\${char.charCodeAt(0).toString().padStart(3, "0")}`)}"`;
}

/** 只使用当前会话地址或匹配的连接档案，不把 SSH 端口放进游戏直连代码。 */
export function directConnectCode(state, config) {
  const session = state.session?.status || state.session || {};
  const id = session.id || state.session?.id;
  const profile = (state.connections || []).find(item => item.id === (id || state.activeConnectionId));
  const host = address(session.serverHost || profile?.host) || address(session.host, true);
  const port = Number(config.shards?.Master?.ini?.["NETWORK.server_port"] ?? 10999);
  if (!host || !Number.isInteger(port) || port < 1 || port > 65535) return null;
  const password = config.cluster?.["NETWORK.cluster_password"] || "";
  return `c_connect(${luaString(host)}, ${port}${password ? `, ${luaString(password)}` : ""})`;
}
