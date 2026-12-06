import assert from "node:assert/strict";
import test from "node:test";
import { fetchLegacyModDetails } from "../../electron/backend/workshop.mjs";
import { ServerSession } from "../../electron/backend/session.mjs";

const legacy = { publishedfileid: "123", consumer_app_id: 322330, result: 1,
  file_url: "https://cdn.steamusercontent.com/ugc/fixture/", file_size: "42" };

test("本机读取官方文件信息，过滤其他游戏和现代模组并合并重复 ID", async () => {
  const details = await fetchLegacyModDetails(["123", "123", "456", "789", "bad"], { fetchImpl: async (url, options) => {
    assert.equal(url, "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/");
    assert.equal(options.method, "POST");
    assert.equal(options.body.get("itemcount"), "3");
    return Response.json({ response: { publishedfiledetails: [legacy,
      { ...legacy, publishedfileid: "456", file_url: "" },
      { ...legacy, publishedfileid: "789", consumer_app_id: 999 },
      { ...legacy, publishedfileid: "999" }] } });
  } });
  assert.deepEqual(details, { "123": legacy });
});

test("大量模组按 100 个一组读取，网络或响应错误能返回给调用者", async () => {
  let requests = 0;
  await fetchLegacyModDetails(Array.from({ length: 101 }, (_, index) => index + 1), { fetchImpl: async (_url, options) => {
    assert.equal(options.body.get("itemcount"), requests++ ? "1" : "100");
    return Response.json({ response: { publishedfiledetails: [] } });
  } });
  assert.equal(requests, 2);
  await assert.rejects(fetchLegacyModDetails(["123"], { fetchImpl: async () => new Response("failure", { status: 503 }) }), /503/);
  await assert.rejects(fetchLegacyModDetails(["123"], { fetchImpl: async () => Response.json({}) }), /无效/);
});

test("正常下载入口自动附带本机获得的信息并保留选择的分片", async () => {
  const calls = [];
  const session = new ServerSession({ record: {}, legacyModDetails: async ids => {
    assert.deepEqual(ids, ["123", "456"]);
    return { "123": legacy };
  } });
  session.rpc = { call: async (method, params) => {
    calls.push({ method, params });
    return method === "mods.list" ? { setup: ["123"], worlds: { Master: { mods: [{ id: "456" }] } } } : { results: [] };
  } };
  const params = { name: "3", shards: ["Caves"] };
  await session.call("mods.download", params);
  assert.deepEqual(calls[1], { method: "mods.download", params: { ...params, legacyDetails: { "123": legacy } } });
  assert.equal(params.legacyDetails, undefined);
});

test("本机网络也失败时仍尝试服务器原生下载", async () => {
  const session = new ServerSession({ record: {}, legacyModDetails: async () => { throw Error("offline"); } });
  const calls = [];
  session.rpc = { call: async (method, params) => { calls.push({ method, params }); return {}; } };
  await session.call("mods.download", { name: "3" });
  assert.deepEqual(calls[1], { method: "mods.download", params: { name: "3" } });
});

test("启动前下载和修复模组使用相同的本机文件信息", async () => {
  for (const method of ["server.start", "mods.repair"]) {
    const session = new ServerSession({ record: {}, legacyModDetails: async () => ({ "123": legacy }) });
    const calls = [];
    session.rpc = { call: async (method, params) => {
      calls.push({ method, params });
      return method === "mods.list" ? { setup: ["123"] } : {};
    } };
    await session.call(method, { name: "3", options: { downloadMods: true } });
    assert.equal(calls[1].method, method);
    assert.deepEqual(calls[1].params.legacyDetails, { "123": legacy });
  }
});

test("关闭启动前下载选项时保留原有启动流程", async () => {
  const session = new ServerSession({ record: {}, legacyModDetails: () => assert.fail("无需读取文件信息") });
  session.rpc = { call: async (method, params) => {
    assert.equal(method, "server.start");
    assert.equal(params.options.downloadMods, false);
    return "started";
  } };
  assert.equal(await session.call("server.start", { name: "3", options: { downloadMods: false } }), "started");
});

test("读取文件信息期间换服务器会中止操作", async () => {
  let release;
  const waiting = new Promise(resolve => { release = resolve; });
  const session = new ServerSession({ record: {}, legacyModDetails: () => waiting });
  session.rpc = { call: async method => { assert.equal(method, "mods.list"); return {}; } };
  const operation = session.call("mods.download", { name: "3" });
  await new Promise(resolve => setImmediate(resolve));
  session.rpc = { call: () => assert.fail("不能向另一服务器发送下载指令") };
  release({});
  await assert.rejects(operation, /连接已变更/);
});
