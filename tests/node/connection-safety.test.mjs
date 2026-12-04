import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { createStore } from "../../electron/backend/store.mjs";
import { connectVerifiedSsh, execCommand } from "../../electron/backend/ssh.mjs";

function freshFile(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dst-connection-test-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  return path.join(dir, "connections.json");
}

test("系统加密不可用时凭据只留在本次会话", t => {
  const file = freshFile(t);
  const store = createStore({ file, encrypt: () => null });
  const record = store.save({ host: "vm", password: "fixture-password" });
  store.saveUi({ theme: "dark" });
  for (const location of [file, file + ".bak"]) {
    assert.equal(fs.readFileSync(location, "utf8").includes("fixture-password"), false);
  }
  assert.equal(store.decryptRecord(store.get(record.id)).password, "fixture-password");
  assert.equal(createStore({ file }).list().connections[0].hasPassword, false);
});

test("旧明文档案和备份在首次读取时同时迁移", t => {
  const file = freshFile(t);
  const data = JSON.stringify({ connections: [{ id: "vm", password: "fixture-old", encrypted: true }] });
  for (const pathname of [file, file + ".bak"]) fs.writeFileSync(pathname, data);
  const store = createStore({ file, encrypt: () => null, legacyPlaintext: () => true });
  assert.equal(store.decryptRecord(store.get("vm")).password, "fixture-old");
  for (const pathname of [file, file + ".bak"]) {
    assert.equal(fs.readFileSync(pathname, "utf8").includes("fixture-old"), false);
  }
});

test("主档损坏时恢复备份，两份都损坏时保留原文件", t => {
  const file = freshFile(t);
  const store = createStore({ file });
  const record = store.save({ host: "vm" });
  store.saveUi({ theme: "dark" });
  fs.writeFileSync(file, "truncated");
  assert.equal(createStore({ file }).get(record.id).host, "vm");
  fs.writeFileSync(file, "broken-primary");
  fs.writeFileSync(file + ".bak", "broken-backup");
  assert.throws(() => createStore({ file }).save({ host: "vm2" }), /损坏/);
  assert.equal(fs.readFileSync(file, "utf8"), "broken-primary");
  assert.equal(fs.readFileSync(file + ".bak", "utf8"), "broken-backup");
});

test("首次指纹需要确认，换钥取消时保留此前信任", async t => {
  const file = freshFile(t);
  const config = { host: "VM", port: 2222 };
  let offered = "first";
  const prompts = [];
  let accept = true;
  const options = {
    store: createStore({ file }),
    confirmHost: async details => { prompts.push(details); return accept; },
    connect: async (_config, { fingerprint }) => {
      if (fingerprint === offered) return "connected";
      throw Object.assign(new Error("untrusted"), { code: "ssh_host_key", fingerprint: offered });
    },
  };
  assert.equal(await connectVerifiedSsh(config, options), "connected");
  options.store = createStore({ file });
  assert.equal(await connectVerifiedSsh(config, options), "connected");
  assert.equal(prompts.length, 1);
  offered = "second";
  accept = false;
  await assert.rejects(connectVerifiedSsh(config, options), /取消/);
  assert.deepEqual(prompts[1], { host: "vm", port: 2222, previous: "first", fingerprint: "second" });
  assert.equal(options.store.hostKey(JSON.stringify(["vm", 2222])), "first");
});

test("SSH 通道未返回退出码或执行超时时不会报告成功", async () => {
  const stream = new EventEmitter();
  stream.stderr = new EventEmitter();
  stream.close = () => stream.emit("close");
  const conn = { exec: (_cmd, _options, ready) => ready(null, stream) };
  const closed = execCommand(conn, "fixture");
  stream.close();
  await assert.rejects(closed, /退出状态/);
  await assert.rejects(execCommand(conn, "fixture", { timeout: 10 }), { code: "ETIMEDOUT" });
  const exited = execCommand(conn, "fixture");
  stream.emit("close", 3);
  assert.equal((await exited).code, 3);
});
