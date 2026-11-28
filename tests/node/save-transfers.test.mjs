import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createSaveTransfers } from "../../electron/backend/save-transfers.mjs";

function fixture(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dst-transfer-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const local = path.join(dir, "local.zip"), remote = path.join(dir, "remote.zip"), downloaded = path.join(dir, "download.zip");
  fs.writeFileSync(local, "archive fixture");
  fs.writeFileSync(remote, "remote archive");
  const calls = [], events = [];
  let session = { state: "ready", conn: {}, async call(method, params) {
    calls.push({ method, params });
    if (method === "backups.uploadPrepare") return { ticket: "ticket", path: remote };
    if (method === "backups.uploadCommit") return { cluster: "2", displayName: "原存档房间", warnings: [] };
    if (method === "backups.downloadInfo") return { path: remote, sizeBytes: fs.statSync(remote).size };
    if (method === "backups.create") return { file: "DST_1_local.tar.gz" };
    return {};
  } };
  const sftp = { end() {}, fastPut(source, target, options, done) { fs.copyFileSync(source, target); options.step(fs.statSync(source).size, 1, fs.statSync(source).size); done(); },
    fastGet(source, target, options, done) { fs.copyFileSync(source, target); options.step(fs.statSync(source).size, 1, fs.statSync(source).size); done(); } };
  const options = { getSession: () => session, chooseUpload: async () => local, chooseDownload: async () => downloaded, onEvent: e => events.push(e), sftpFactory: async () => sftp };
  return { dir, local, remote, downloaded, calls, events, sftp, options, setSession: value => { session = value; } };
}

test("上传无需目标存档位，SFTP 后导入新房间，并释放临时上传凭证", async t => {
  const f = fixture(t), transfers = createSaveTransfers(f.options);
  const result = await transfers.upload();
  assert.equal(result.cluster, "2");
  assert.equal(result.displayName, "原存档房间");
  assert.deepEqual(f.calls[0].params, { createNew: true, sourceName: "local.zip", sizeBytes: fs.statSync(f.local).size, extension: ".zip" });
  assert.equal(fs.readFileSync(f.remote, "utf8"), "archive fixture");
  assert.deepEqual(f.calls.map(c => c.method), ["backups.uploadPrepare", "backups.uploadCommit", "backups.uploadDiscard"]);
  assert.equal(f.events.some(e => e.phase === "uploading" && e.transferred === e.total), true);
  assert.equal(transfers.busy, false);
});

test("下载原备份不触发关服，新文件原子安装且旧本地文件留备份", async t => {
  const f = fixture(t); fs.writeFileSync(f.downloaded, "old local save");
  const transfers = createSaveTransfers(f.options);
  await transfers.download({ file: "saved.zip" });
  assert.deepEqual(f.calls.map(c => c.method), ["backups.downloadInfo"]);
  assert.equal(fs.readFileSync(f.downloaded, "utf8"), "remote archive");
  assert.equal(fs.readFileSync(f.downloaded + ".bak", "utf8"), "old local save");
  assert.equal(fs.readdirSync(f.dir).some(name => name.endsWith(".part")), false);
});

test("取消选文件不修改服务器；当前存档先选本地位置再打包", async t => {
  const f = fixture(t);
  const cancelled = createSaveTransfers({ ...f.options, chooseDownload: async () => null, chooseUpload: async () => null });
  assert.deepEqual(await cancelled.download({ name: "1" }), { cancelled: true });
  assert.deepEqual(await cancelled.upload({ name: "1" }), { cancelled: true });
  assert.equal(f.calls.length, 0);
  await createSaveTransfers(f.options).download({ name: "1" });
  assert.equal(f.calls[0].method, "backups.create");
  assert.equal(f.calls[0].params.stopFirst, false);
  await createSaveTransfers(f.options).download({ name: "1", stopFirst: true });
  assert.equal(f.calls.filter(call => call.method === "backups.create").at(-1).params.stopFirst, true);
});

test("传输失败保留本地原文件并清理半成品，上传失败清理远端凭证", async t => {
  const f = fixture(t); fs.writeFileSync(f.downloaded, "keep original");
  f.sftp.fastGet = (_source, target, _options, done) => { fs.writeFileSync(target, "partial"); done(new Error("network")); };
  f.sftp.fastPut = (_source, _target, _options, done) => done(new Error("network"));
  const transfers = createSaveTransfers(f.options);
  await assert.rejects(transfers.download({ file: "saved.zip" }), /network/);
  assert.equal(fs.readFileSync(f.downloaded, "utf8"), "keep original");
  assert.equal(fs.readdirSync(f.dir).some(name => name.endsWith(".part")), false);
  await assert.rejects(transfers.upload({ name: "1" }), /network/);
  assert.equal(f.calls.at(-1).method, "backups.uploadDiscard");
  assert.equal(f.calls.some(c => c.method === "backups.uploadCommit"), false);
});

test("重复传输与连接切换被拒绝，取消只关闭传输通道", async t => {
  const f = fixture(t); let started, finish;
  const ready = new Promise(resolve => { started = resolve; });
  f.sftp.fastGet = (_s, _t, options, done) => { finish = done; options.step(1, 1, 100); started(); };
  f.sftp.end = () => finish?.(new Error("cancel"));
  const transfers = createSaveTransfers(f.options);
  const pending = transfers.download({ file: "saved.zip" }); await ready;
  assert.equal(transfers.status.phase, "downloading");
  await assert.rejects(transfers.upload({ name: "1" }), /已有文件/);
  transfers.cancel();
  assert.deepEqual(await pending, { cancelled: true });
  const changed = createSaveTransfers({ ...f.options, chooseUpload: async () => { f.setSession({ state: "ready" }); return f.local; } });
  await assert.rejects(changed.upload({ name: "1" }), /连接已改变/);
});
