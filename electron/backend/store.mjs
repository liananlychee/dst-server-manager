import fs from "node:fs";
import path from "node:path";

const secretFields = ["password", "passphrase", "privateKey"];

export function createStore({ file, encrypt, decrypt, legacyPlaintext }) {
  const temporaryCredentials = new Map();
  const backup = file + ".bak";

  function parse(pathname) {
    const data = JSON.parse(fs.readFileSync(pathname, "utf8"));
    if (!data || !Array.isArray(data.connections) ||
        data.connections.some(record => !record || typeof record.id !== "string")) {
      throw new Error("连接档案格式无效");
    }
    return data;
  }

  function replace(pathname, data) {
    fs.mkdirSync(path.dirname(pathname), { recursive: true });
    const tmp = pathname + ".tmp";
    try {
      fs.writeFileSync(tmp, JSON.stringify(data, null, 2), { encoding: "utf8", mode: 0o600 });
      fs.renameSync(tmp, pathname);
    } finally {
      fs.rmSync(tmp, { force: true });
    }
  }

  function seal(record, field, value, cache) {
    const ciphertext = encrypt?.(value);
    if (ciphertext) {
      record[field] = ciphertext;
      if (cache) delete cache[field];
    } else {
      record[field] = "";
      if (cache) cache[field] = value;
    }
  }

  function migrate(data, remember) {
    let changed = false;
    for (const record of data.connections) {
      if (record.credentialVersion === 2) continue;
      let recordChanged = false;
      const cache = temporaryCredentials.get(record.id) || {};
      for (const field of secretFields) {
        if (!record[field] || (record.encrypted && !legacyPlaintext?.(record[field]))) continue;
        seal(record, field, record[field], remember ? cache : null);
        recordChanged = true;
      }
      if (remember && Object.keys(cache).length) temporaryCredentials.set(record.id, cache);
      if (recordChanged) {
        changed = true;
        record.encrypted = true;
        record.credentialVersion = 2;
      }
    }
    return changed;
  }

  let checkedBackup = false;
  function read() {
    let data;
    if (fs.existsSync(file)) {
      try { data = parse(file); }
      catch {
        try { data = parse(backup); }
        catch { throw new Error("连接档案损坏，无法从备份恢复。请检查 connections.json 和 .bak"); }
        migrate(data, true);
        replace(file, data);
      }
    } else if (fs.existsSync(backup)) {
      data = parse(backup);
      migrate(data, true);
      replace(file, data);
    } else {
      return { version: 1, connections: [], activeId: null, ui: {} };
    }
    if (migrate(data, true)) replace(file, data);
    if (!checkedBackup && fs.existsSync(backup)) {
      let previous;
      try { previous = parse(backup); } catch { /* A valid primary is available. */ }
      if (previous && migrate(previous, false)) replace(backup, previous);
      checkedBackup = true;
    }
    return data;
  }

  function write(data) {
    if (fs.existsSync(file)) {
      const old = parse(file);
      migrate(old, false);
      replace(backup, old);
    }
    replace(file, data);
  }

  const publicView = (conn) => {
    const copy = { ...conn };
    delete copy.password;
    delete copy.passphrase;
    delete copy.privateKey;
    const cache = temporaryCredentials.get(conn.id) || {};
    copy.temporaryCredentials = Object.keys(cache).length > 0;
    copy.hasPassword = Boolean(conn.password || cache.password);
    copy.hasPrivateKey = Boolean(conn.privateKey || cache.privateKey);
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
      const cache = { ...temporaryCredentials.get(id) };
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
      for (const field of secretFields) {
        if (secrets[`${field}Provided`]) seal(record, field, secrets[field], cache);
      }
      record.encrypted = true;
      record.credentialVersion = 2;
      if (existing) Object.assign(existing, record);
      else data.connections.push(record);
      if (!data.activeId) data.activeId = id;
      write(data);
      temporaryCredentials.set(id, cache);
      return publicView(record);
    },
    remove(id) {
      const data = read();
      data.connections = data.connections.filter((item) => item.id !== id);
      if (data.activeId === id) data.activeId = data.connections[0]?.id || null;
      write(data);
      temporaryCredentials.delete(id);
      return { removed: id };
    },
    hostKey(endpoint) {
      return read().hostKeys?.[endpoint] || null;
    },
    trustHost(endpoint, previous, fingerprint) {
      const data = read();
      const known = data.hostKeys?.[endpoint] || null;
      if (known === fingerprint) return;
      if (known !== previous) throw new Error("服务器指纹已变更，请重新连接并核对");
      data.hostKeys = { ...data.hostKeys, [endpoint]: fingerprint };
      write(data);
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
      return Object.assign(copy, temporaryCredentials.get(record.id));
    },
  };
}
