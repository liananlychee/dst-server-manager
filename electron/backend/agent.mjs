import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { StringDecoder } from "node:string_decoder";
import { execCommand, openChannel, openSftp, uploadText } from "./ssh.mjs";

import { ensurePython } from "./bootstrap.mjs";
import { deployRootAgent, rootCommand } from "./root-runtime.mjs";

const REMOTE_DIR_NAME = ".dst-panel";
const REMOTE_FILE_NAME = "dst_agent.py";

const LONG_TIMEOUT = 3 * 60 * 60 * 1000;
const LONG_OPS = new Set([
  "env.install", "env.deploy", "game.update", "game.safeUpdate", "server.start", "server.stop", "server.restart", "server.save",
  "mods.download", "backups.create", "backups.restore", "backups.uploadCommit", "saves.rollback",
  "clusters.delete", "clusters.create", "backups.import", "env.clearSaves", "env.uninstallGame", "env.swap", "world.reset", "characters.delete", "mods.repair", "mods.deleteFiles", "characters.resetOnline", "disk.clean", "system.optimize", "system.optimizationRestore",
]);

export function localAgentPath() {
  const here = path.dirname(fileURLToPath(import.meta.url));
  const candidates = [
    path.join(here, "..", "..", "agent", REMOTE_FILE_NAME),
    path.join(process.resourcesPath || "", "app.asar.unpacked", "agent", REMOTE_FILE_NAME),
    path.join(process.resourcesPath || "", "app", "agent", REMOTE_FILE_NAME),
  ];
  for (const candidate of candidates) {
    if (candidate && fs.existsSync(candidate)) return candidate;
  }
  return null;
}

export function agentSource() {
  const file = localAgentPath();
  if (!file) throw new Error("找不到 agent 文件 dst_agent.py，安装包可能损坏");
  return { file, text: fs.readFileSync(file, "utf8") };
}

/** 首次连接时把 agent 放到服务器上，之后按内容哈希增量更新。 */
export async function deployAgent(conn, { onLog, bootstrapAuth, runAsRoot = false } = {}) {
  if (runAsRoot) {
    const agent = await deployRootAgent(conn, agentSource().text, { onLog });
    const version = await execCommand(conn, rootCommand("version"));
    if (version.code !== 0) throw new Error(version.stderr || "root 管理脚本启动失败");
    return { ...agent, version: version.stdout.trim() };
  }
  const home = (await execCommand(conn, 'sh -lc \'printf "%s" "$HOME"\'')).stdout.trim() || "/root";
  const remoteDir = `${home}/${REMOTE_DIR_NAME}`;
  const remoteFile = `${remoteDir}/${REMOTE_FILE_NAME}`;
  const { text } = agentSource();
  const localHash = crypto.createHash("sha256").update(text, "utf8").digest("hex");
  const remote = await execCommand(conn, `sh -lc 'sha256sum ${remoteFile} 2>/dev/null | cut -d" " -f1'`);
  const remoteHash = remote.stdout.trim();
  if (remoteHash !== localHash) {
    onLog?.(remoteHash ? "检测到面板脚本有更新，正在上传..." : "首次连接，正在部署面板脚本...");
    await execCommand(conn, `sh -lc 'mkdir -p ${remoteDir}'`);
    const sftp = await openSftp(conn);
    await uploadText(sftp, remoteFile, text);
    await execCommand(conn, `sh -lc 'chmod 755 ${remoteFile}'`);
    onLog?.("面板脚本已部署");
  }
  const python = await ensurePython(conn, { onLog, auth:bootstrapAuth });
  const versionResult = await execCommand(conn, `sh -lc '${python} ${remoteFile} version'`);
  return { home, python, remoteFile, version: versionResult.stdout.trim(), hash: localHash };
}

/** agent 的 JSON-RPC 会话：一行一个请求，事件与响应共用同一条通道。 */
export class AgentRpc {
  constructor(stream, { onEvent } = {}) {
    this.stream = stream;
    this.onEvent = onEvent;
    this.buffer = "";
    this.seq = 0;
    this.pending = new Map();
    this.closed = false;
    const stdout = new StringDecoder("utf8"), stderr = new StringDecoder("utf8");
    stream.on("data", (chunk) => this.onData(stdout.write(chunk)));
    stream.stderr.on("data", (chunk) => {
      const text = stderr.write(chunk).trim();
      if (text) this.onEvent?.({ type: "agent.stderr", text });
    });
    stream.on("close", () => this.shutdown("通道已关闭"));
    stream.on("error", (error) => this.shutdown(String(error?.message || error)));
  }

  onData(text) {
    this.buffer += text;
    let index = this.buffer.indexOf("\n");
    while (index >= 0) {
      const line = this.buffer.slice(0, index).trim();
      this.buffer = this.buffer.slice(index + 1);
      index = this.buffer.indexOf("\n");
      if (!line) continue;
      let payload;
      try {
        payload = JSON.parse(line);
      } catch {
        this.onEvent?.({ type: "agent.raw", text: line });
        continue;
      }
      if (payload && Object.prototype.hasOwnProperty.call(payload, "id") && this.pending.has(payload.id)) {
        const entry = this.pending.get(payload.id);
        this.pending.delete(payload.id);
        clearTimeout(entry.timer);
        if (payload.ok) entry.resolve(payload.data);
        else entry.reject(Object.assign(new Error(payload.error?.message || "远程执行失败"), {
          code: payload.error?.code, detail: payload.error,
        }));
      } else if (payload) {
        this.onEvent?.({ type: payload.event === "log" ? "agent.log" : "agent.event", payload });
      }
    }
  }

  shutdown(reason) {
    if (this.closed) return;
    this.closed = true;
    for (const [, entry] of this.pending) {
      clearTimeout(entry.timer);
      entry.reject(new Error(reason || "连接已断开"));
    }
    this.pending.clear();
    this.onEvent?.({ type: "agent.closed", reason: reason || "连接已断开" });
  }

  call(method, params = {}, { timeout } = {}) {
    if (this.closed) return Promise.reject(new Error("连接已断开"));
    const limit = timeout ?? (LONG_OPS.has(method) ? LONG_TIMEOUT : 60000);
    this.seq += 1;
    const id = this.seq;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        if (this.pending.has(id)) {
          this.pending.delete(id);
          reject(new Error(`${method} 超时（${Math.round(limit / 1000)} 秒）`));
        }
      }, limit);
      this.pending.set(id, { resolve, reject, timer });
      this.stream.write(`${JSON.stringify({ id, method, params })}\n`);
    });
  }

  async close() {
    if (this.closed) return;
    try {
      this.stream.write(`${JSON.stringify({ id: ++this.seq, method: "shutdown" })}\n`);
    } catch { /* 忽略关闭异常 */ }
    setTimeout(() => {
      try { this.stream.close(); } catch { /* 已关闭 */ }
      this.shutdown("主动断开");
    }, 300);
  }
}

export async function startAgentRpc(conn, agent, { onEvent } = {}) {
  const command = agent.root ? rootCommand("serve") : `sh -lc '${agent.python} ${agent.remoteFile} serve'`;
  const stream = await openChannel(conn, command, { onError: (error) => onEvent?.({ type: "agent.error", text: String(error?.message || error) }) });
  return new AgentRpc(stream, { onEvent });
}
