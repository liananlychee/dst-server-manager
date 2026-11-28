import fs from "node:fs";
import path from "node:path";

/**
 * 服务器连接档案的本地存储。密码与私钥口令交给 Electron safeStorage 加密，
 * 不可用时退回明文并在档案里标记，界面上会提示风险。
 */
export function createStore({ file, encrypt, decrypt }) {
  const ensure = () => {
    const dir = path.dirname(file);
    if (!fs.existsSync(dir)) fs.mkdirSync(dir, { recursive: true });
  };
  const read = () => {
    ensure();
    if (!fs.existsSync(file)) return { version: 1, connections: [], activeId: null, ui: {} };
    try {
      const data = JSON.parse(fs.readFileSync(file, "utf8"));
      data.connections = data.connections || [];
      return data;
    } catch {
      return { version: 1, connections: [], activeId: null, ui: {} };
    }
  };
  const write = (data) => {
    ensure();
    const tmp = `${file}.tmp`;
    try {
      fs.writeFileSync(tmp, JSON.stringify(data, null, 2), { encoding: "utf8", mode: 0o600 });
      if (fs.existsSync(file)) fs.copyFileSync(file, `${file}.bak`);
      fs.renameSync(tmp, file);
    } finally {
      fs.rmSync(tmp, { force: true });
    }
  };
  const publicView = (conn) => {
    const copy = { ...conn };
    delete copy.password;
    delete copy.passphrase;
    delete copy.privateKey;
    copy.hasPassword = Boolean(conn.password);
    copy.hasPrivateKey = Boolean(conn.privateKey);
    return copy;
  };

  return {
    file,
    list() {
      const data = read();
      return { connections: data.connections.map(publicView), activeId: data.activeId, ui: data.ui || {} };
    },
    get(id) {
      return read().connections.find((item) => item.id === id) || null;
    },
    save(input) {
      const data = read();
      const id = input.id || `srv-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
      const existing = data.connections.find((item) => item.id === id);
      // 密钥字段：只有本次明确填写的才重新加密，未填写时沿用已保存的密文
      const secretFields = ["password", "passphrase", "privateKey"];
      const secrets = {};
      for (const field of secretFields) {
        const provided = Object.prototype.hasOwnProperty.call(input, field) && input[field] !== "";
        secrets[field] = provided ? String(input[field]) : (existing?.[field] || "");
        secrets[`${field}Provided`] = provided;
      }
      const record = {
        id,
        label: input.label || `${input.username || "root"}@${input.host}`,
        host: input.host,
        port: Number(input.port) || 22,
        username: input.username || "root",
        authType: input.authType || (secrets.privateKey ? "key" : "password"),
        privateKey: secrets.privateKey,
        password: secrets.password,
        passphrase: secrets.passphrase,
        dstUser: input.dstUser || input.username || "root",
        runAsRoot: typeof input.runAsRoot === "boolean" ? input.runAsRoot : Boolean(existing?.runAsRoot),
        note: input.note || "",
        createdAt: existing?.createdAt || Date.now(),
        updatedAt: Date.now(),
      };
      if (encrypt) {
        for (const field of secretFields) {
          if (secrets[`${field}Provided`] && record[field]) record[field] = encrypt(record[field]);
        }
        record.encrypted = true;
      } else {
        record.encrypted = false;
      }
      if (existing) Object.assign(existing, record);
      else data.connections.push(record);
      if (!data.activeId) data.activeId = id;
      write(data);
      return publicView(record);
    },
    remove(id) {
      const data = read();
      data.connections = data.connections.filter((item) => item.id !== id);
      if (data.activeId === id) data.activeId = data.connections[0]?.id || null;
      write(data);
      return { removed: id };
    },
    setRuntime(id, enabled) {
      const data = read();
      const record = data.connections.find(item=>item.id===id);
      if (!record) throw new Error("找不到服务器档案");
      record.runAsRoot = Boolean(enabled);
      record.updatedAt = Date.now();
      write(data);
      return publicView(record);
    },
    setActive(id) {
      const data = read();
      data.activeId = id;
      write(data);
      return { activeId: id };
    },
    saveUi(ui) {
      const data = read();
      data.ui = { ...(data.ui || {}), ...ui };
      write(data);
      return data.ui;
    },
    decryptRecord(record) {
      if (!record) return null;
      const copy = { ...record };
      if (record.encrypted && decrypt) {
        for (const field of ["password", "passphrase", "privateKey"]) {
          if (copy[field]) copy[field] = decrypt(copy[field]);
        }
      }
      return copy;
    },
  };
}
