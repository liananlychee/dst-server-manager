import { createHash } from "node:crypto";
import ssh2 from "ssh2";

const { Client } = ssh2;

export async function connectVerifiedSsh(config, { store, confirmHost, connect = connectSsh, onLog }) {
  const host = String(config.host).trim().toLowerCase();
  const port = Number(config.port) || 22;
  const endpoint = JSON.stringify([host, port]);
  const previous = store.hostKey(endpoint);
  try {
    return await connect(config, { onLog, fingerprint: previous });
  } catch (error) {
    if (error.code !== "ssh_host_key") throw error;
    if (!await confirmHost({ host, port, previous, fingerprint: error.fingerprint })) {
      throw new Error("已取消连接，服务器指纹未获确认");
    }
    store.trustHost(endpoint, previous, error.fingerprint);
    return connect(config, { onLog, fingerprint: error.fingerprint });
  }
}

export function connectSsh(config, { onLog, fingerprint } = {}) {
  return new Promise((resolve, reject) => {
    const conn = new Client();
    let rejectedKey;
    const options = {
      host: config.host,
      port: Number(config.port) || 22,
      username: config.username,
      hostVerifier(key) {
        const actual = "SHA256:" + createHash("sha256").update(key).digest("base64").replace(/=+$/, "");
        if (actual === fingerprint) return true;
        rejectedKey = actual;
        return false;
      },
      readyTimeout: 25000,
      keepaliveInterval: 15000,
      keepaliveCountMax: 3,
    };
    if (config.authType === "key" && config.privateKey) {
      options.privateKey = config.privateKey;
      if (config.passphrase) options.passphrase = config.passphrase;
    } else if (config.password) {
      options.password = config.password;
    }
    let settled = false;
    const timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        conn.end();
        reject(new Error("连接超时（25 秒）"));
      }
    }, 30000);
    conn.on("ready", () => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve(conn);
    });
    conn.on("error", (error) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      if (rejectedKey) {
        reject(Object.assign(new Error("SSH 服务器指纹尚未确认"), { code: "ssh_host_key", fingerprint: rejectedKey }));
      } else {
        reject(Object.assign(new Error(translateError(error)), { code: error.code }));
      }
    });
    onLog?.(`正在连接 ${options.username}@${options.host}:${options.port} ...`);
    conn.connect(options);
  });
}

export function translateError(error, platform = process.platform) {
  const message = String(error?.message || error);
  if (/All configured authentication methods failed/i.test(message)) return "认证失败：用户名或密码/密钥不正确";
  if (/ECONNREFUSED/i.test(message)) return "连接被拒绝：请检查 IP 与端口，以及服务器是否开放 SSH";
  if (/ETIMEDOUT|Timed out/i.test(message)) return "连接超时：请检查 IP、端口与防火墙/安全组";
  if (/ENOTFOUND|getaddrinfo/i.test(message)) return "无法解析主机名";
  if (/EHOSTUNREACH/i.test(message)) return platform === "darwin"
    ? "主机不可达：请检查 IP 和网络；若终端 SSH 可连接，请在「系统设置 → 隐私与安全性 → 本地网络」允许 Linux_DST服务管理，然后重新连接"
    : "主机不可达：请检查 IP、网络连接与防火墙";
  if (/HANDLER|KEY_EXCHANGE|no matching/i.test(message)) return `SSH 协商失败：${message}`;
  return message;
}

export function execCommand(conn, command, { onOutput, timeout = 60000, cwd } = {}) {
  return new Promise((resolve, reject) => {
    conn.exec(command, cwd ? { cwd } : {}, (error, stream) => {
      if (error) return reject(error);
      let stdout = "";
      let stderr = "";
      const timer = timeout ? setTimeout(() => {
        reject(Object.assign(new Error("SSH 命令执行超时"), { code: "ETIMEDOUT" }));
        stream.close();
      }, timeout) : null;
      stream.on("data", (chunk) => {
        const text = chunk.toString();
        stdout += text;
        onOutput?.(text, "stdout");
      });
      stream.stderr.on("data", (chunk) => {
        const text = chunk.toString();
        stderr += text;
        onOutput?.(text, "stderr");
      });
      stream.on("close", (code) => {
        if (timer) clearTimeout(timer);
        if (!Number.isInteger(code)) reject(new Error("SSH 通道已关闭，未收到命令退出状态"));
        else resolve({ code, stdout, stderr });
      });
      stream.on("error", (streamError) => {
        if (timer) clearTimeout(timer);
        reject(streamError);
      });
    });
  });
}

export function openSftp(conn) {
  return new Promise((resolve, reject) => {
    conn.sftp((error, sftp) => (error ? reject(error) : resolve(sftp)));
  });
}

export function uploadText(sftp, remotePath, text) {
  return new Promise((resolve, reject) => {
    const stream = sftp.createWriteStream(remotePath);
    stream.on("close", () => resolve(remotePath));
    stream.on("error", reject);
    stream.end(text, "utf8");
  });
}

/** 打开一个长驻通道，返回可读写的 stream，用于 agent 的 JSON-RPC 会话。 */
export function openChannel(conn, command, { onError } = {}) {
  return new Promise((resolve, reject) => {
    conn.exec(command, (error, stream) => {
      if (error) return reject(error);
      stream.on("error", (streamError) => onError?.(streamError));
      resolve(stream);
    });
  });
}
