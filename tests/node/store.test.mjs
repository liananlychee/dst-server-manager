import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { createStore } from "../../electron/backend/store.mjs";

const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dst-store-"));
const file = path.join(dir, "connections.json");
const codec = {
  encrypt: (value) => Buffer.from(`enc:${value}`, "utf8").toString("base64"),
  decrypt: (value) => Buffer.from(value, "base64").toString("utf8").replace(/^enc:/, ""),
};
const store = createStore({ file, encrypt: codec.encrypt, decrypt: codec.decrypt });

test("保存后不再回传明文密码", () => {
  const saved = store.save({ host: "10.0.0.1", username: "dst", password: "secret" });
  assert.equal(saved.hasPassword, true);
  assert.equal(saved.password, undefined);
  const raw = JSON.parse(fs.readFileSync(file, "utf8"));
  assert.ok(!JSON.stringify(raw).includes("secret"));
});

test("读取时可解密回原文", () => {
  const [record] = store.list().connections;
  const decrypted = store.decryptRecord(store.get(record.id));
  assert.equal(decrypted.password, "secret");
});

test("更新保留未填写的密码", () => {
  const [record] = store.list().connections;
  store.save({ id: record.id, label: "改名", host: "10.0.0.2" });
  const decrypted = store.decryptRecord(store.get(record.id));
  assert.equal(decrypted.password, "secret");
  assert.equal(decrypted.label, "改名");
});

test("删除与激活", () => {
  const second = store.save({ host: "10.0.0.9", username: "root", password: "x" });
  store.setActive(second.id);
  assert.equal(store.list().activeId, second.id);
  store.remove(second.id);
  assert.equal(store.list().connections.length, 1);
});

test("主题偏好持久化保留连接与已有设置，写入前备份", () => {
  store.saveUi({ logOpen: false });
  const before = fs.readFileSync(file, "utf8");
  const previous = JSON.parse(before);
  const appearance = { themeStyle: "windows-xp", theme: "light", accent: "#2368d8", colorIntensity: 65 };
  store.saveUi(appearance);
  const loaded = createStore({ file }).list();
  assert.deepEqual(loaded.ui, { logOpen: false, ...appearance });
  assert.deepEqual(JSON.parse(fs.readFileSync(file, "utf8")).connections, previous.connections);
  assert.equal(fs.readFileSync(`${file}.bak`, "utf8"), before);
  assert.equal(fs.existsSync(`${file}.tmp`), false);
});

test("私钥不回传到列表，留空编辑保留原密文和口令", () => {
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "dst-key-store-"));
  try {
    const keyStore = createStore({file:path.join(scratch,"connections.json"), ...codec});
    const original = keyStore.save({host:"key.example.test",username:"dst",authType:"key",privateKey:"test-private-key",passphrase:"test-key-passphrase"});
    const encrypted = keyStore.get(original.id).privateKey;
    assert.equal(original.hasPrivateKey,true);
    assert.equal(original.privateKey,undefined);
    assert.equal(keyStore.list().connections[0].privateKey,undefined);
    keyStore.save({id:original.id,host:"key.example.test",username:"dst",authType:"key",privateKey:"",passphrase:"",label:"新的备注"});
    assert.equal(keyStore.get(original.id).privateKey,encrypted);
    const decrypted=keyStore.decryptRecord(keyStore.get(original.id));
    assert.equal(decrypted.privateKey,"test-private-key");
    assert.equal(decrypted.passphrase,"test-key-passphrase");
  } finally { fs.rmSync(scratch,{recursive:true,force:true}); }
});

test("root 运行模式单独保存，编辑连接保留模式和密文凭据", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dst-runtime-store-"));
  try {
    const store = createStore({file:path.join(dir,"connections.json"),encrypt:v=>"sealed:"+v,decrypt:v=>v.slice(7)});
    const record = store.save({host:"vm",username:"muxue",password:"fixture-secret"});
    store.setRuntime(record.id,true);
    const before = JSON.parse(fs.readFileSync(store.file)).connections[0].password;
    const updated = store.save({id:record.id,host:"vm",username:"muxue",label:"edited"});
    assert.equal(updated.runAsRoot,true);
    assert.equal(JSON.parse(fs.readFileSync(store.file)).connections[0].password,before);
    assert.equal(updated.password,undefined);
    store.setRuntime(record.id,false);
    assert.equal(store.get(record.id).runAsRoot,false);
    assert.throws(()=>store.setRuntime("missing",true),/找不到/);
  } finally { fs.rmSync(dir,{recursive:true,force:true}); }
});
