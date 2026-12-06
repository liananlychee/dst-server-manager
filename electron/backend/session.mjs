import { connectSsh, execCommand } from "./ssh.mjs";
import { deployAgent, startAgentRpc } from "./agent.mjs";
import { ensurePython } from "./bootstrap.mjs";
import { inspectRootRuntime, installRootRuntime, rootCommand } from "./root-runtime.mjs";
import { openRootFiles } from "./root-files.mjs";
import { fetchLegacyModDetails } from "./workshop.mjs";

/** 一台远程服务器的会话：SSH 连接 + agent RPC + 事件转发。 */
export class ServerSession {
  constructor({ record, onEvent, bootstrapAuth, rootAuth, connect = connectSsh, legacyModDetails = fetchLegacyModDetails }) {
    this.record = record;
    this.connectTransport = connect;
    this.legacyModDetails = legacyModDetails;
    this.onEvent = onEvent || (() => {});
    this.conn = null;
    this.rpc = null;
    this.agent = null;
    this.state = "idle";
    this.system = null;
    this.bootstrapAuth = bootstrapAuth;
    this.rootAuth = rootAuth;
    this.runtimeBusy = false;
  }

  log(text) {
    this.onEvent({ type: "session.log", text: `[${new Date().toLocaleTimeString("zh-CN", { hour12: false })}] ${text}` });
  }

  status() {
    return {
      state: this.state,
      id: this.record?.id,
      label: this.record?.label,
      host: this.record ? `${this.record.username}@${this.record.host}:${this.record.port}` : null,
      serverHost: this.record?.host || null,
      agent: this.agent ? { version: this.agent.version, python: this.agent.python, path: this.agent.remoteFile } : null,
      system: this.system,
      sshUser: this.record?.username,
      runAsRoot: Boolean(this.agent?.root || this.record?.username === "root"),
    };
  }

  async connect() {
    this.state = "connecting";
    this.onEvent({ type: "session.state", state: this.state });
    try {
      this.conn = await this.connectTransport(this.record, { onLog: (text) => this.log(text) });
      this.log("SSH 已连接");
      this.conn.on("close", () => {
        this.state = "closed";
        this.onEvent({ type: "session.state", state: this.state });
        this.onEvent({ type: "session.closed", reason: "SSH 连接已断开" });
      });
      this.conn.on("error", (error) => this.log(`SSH 错误：${error.message}`));
      if (this.record.runAsRoot && this.record.username !== "root") {
        await ensurePython(this.conn, { onLog:text=>this.log(text), auth:this.rootAuth || this.bootstrapAuth });
        if (!await inspectRootRuntime(this.conn)) {
          if (!this.rootAuth) throw Object.assign(new Error("需要为此 SSH 用户安装 sudo 并授权 root 管理"), {code:"root_runtime_privilege"});
          await installRootRuntime(this.conn,this.record.username,{auth:this.rootAuth,onLog:text=>this.log(text)});
        }
      }
      this.agent = await deployAgent(this.conn, { onLog: (text) => this.log(text), bootstrapAuth:this.bootstrapAuth, runAsRoot:this.record.runAsRoot && this.record.username !== "root" });
      this.bootstrapAuth = null;
      this.rootAuth = null;
      this.rpc = await startAgentRpc(this.conn, this.agent, { onEvent: this.onEvent });
      this.state = "ready";
      this.system = await this.call("system.info");
      this.onEvent({ type: "session.state", state: this.state, status: this.status() });
      return this.status();
    } catch (error) {
      if (this.record.runAsRoot && error.code === "bootstrap_privilege") error.code="root_runtime_privilege";
      this.log(`连接失败：${error.message}`);
      this.bootstrapAuth = null;
      this.rootAuth = null;
      this.state = "error";
      this.onEvent({ type: "session.state", state: this.state, error: error.message });
      await this.close().catch(() => {});
      throw error;
    }
  }

  async call(method, params = {}) {
    if (this.runtimeBusy) throw new Error("正在切换运行账号，请等待完成");
    if (!this.rpc) throw new Error("尚未连接到服务器");
    const rpc = this.rpc;
    if (method === "mods.download" || method === "mods.repair" ||
        (method === "server.start" && params.options?.downloadMods)) {
      const list = await rpc.call("mods.list", { name: params.name });
      const ids = [...(list.setup || []), ...Object.values(list.worlds || {}).flatMap(world => (world.mods || []).map(mod => mod.id))];
      try {
        this.log("正在从本机读取 Steam 模组文件信息...");
        const legacyDetails = await this.legacyModDetails(ids);
        params = { ...params, legacyDetails };
      } catch (error) {
        this.log(`本机读取 Steam 文件信息失败，继续由服务器下载：${error.message}`);
      }
      if (this.rpc !== rpc || this.runtimeBusy) throw new Error("连接已变更，请重新下载模组");
    }
    const result = await rpc.call(method, params);
    if (method === "system.info") this.system = result;
    return result;
  }

  async configureRoot(enabled, auth) {
    if (this.runtimeBusy || this.state !== "ready") throw new Error("连接尚未就绪或正在切换账号");
    if (this.record.username === "root") throw new Error("当前已直接以 root 登录，无需安装 sudo");
    if (this.rpc.pending.size) throw new Error("有操作正在执行，请完成后再切换运行账号");
    this.runtimeBusy = true;
    let switching = false;
    try {
      if (enabled) await installRootRuntime(this.conn,this.record.username,{auth,onLog:text=>this.log(text)});
      else {
        const result = await execCommand(this.conn,rootCommand("revoke"));
        if (result.code !== 0) throw new Error(result.stderr || "撤销 root 授权失败");
      }
      this.record.runAsRoot = enabled;
      switching = true;
      await this.rpc.close();
      this.agent = await deployAgent(this.conn,{onLog:text=>this.log(text),runAsRoot:enabled});
      this.rpc = await startAgentRpc(this.conn,this.agent,{onEvent:this.onEvent});
      this.system = await this.rpc.call("system.info");
      this.onEvent({type:"session.state",state:"ready",status:this.status()});
      return this.status();
    } catch (error) {
      if (switching) { await this.close();this.state="error";this.onEvent({type:"session.state",state:"error"}); }
      throw error;
    } finally { this.runtimeBusy=false;if(auth)auth.password=""; }
  }

  async openFiles() {
    return this.agent?.root ? openRootFiles(this.conn) : null;
  }

  async shell(command) {
    if (this.runtimeBusy) throw new Error("正在切换运行账号，请等待完成");
    if (!this.conn) throw new Error("尚未连接到服务器");
    const result = await execCommand(this.conn, this.agent?.root ? rootCommand("shell",Buffer.from(command).toString("base64")) : command, {
      onOutput: (text) => this.onEvent({ type: "shell.output", text }),
      timeout: 120000,
    });
    return result;
  }

  async close() {
    const hadRpc = this.rpc;
    this.rpc = null;
    if (hadRpc) await hadRpc.close().catch(() => {});
    if (this.conn) {
      try { this.conn.end(); } catch { /* 已关闭 */ }
      this.conn = null;
    }
    this.state = "idle";
    this.onEvent({ type: "session.state", state: this.state });
  }
}
