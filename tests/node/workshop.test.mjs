import assert from "node:assert/strict";
import test from "node:test";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createWorkshopLookup, parseBrowse, parseDetail } from "../../electron/backend/workshop.mjs";

// 真实页面里的内嵌 JSON 是「反斜杠 + 引号」的转义形式
const ESCAPED_JSON = '<html><script>var x = "{\\"eresult\\":1,\\"results\\":[{\\"publishedfileid\\":\\"351325790\\",\\"title\\":\\"Geometric Placement\\",\\"short_description\\":\\"grid\\"},{\\"publishedfileid\\":\\"3343140219\\",\\"title\\":\\"建筑几何学中文汉化\\",\\"short_description\\":\\"\\"}]}</script></html>';

const OLD_HTML = `<html><div class="workshopItemBox"><a href="https://steamcommunity.com/sharedfiles/filedetails/?id=1207269058"><div class="workshopItemTitle">Show Health</div></a></div></html>`;

test("解析搜索页内嵌 JSON（转义引号）", () => {
  const items = parseBrowse(ESCAPED_JSON);
  assert.equal(items.length, 2);
  assert.equal(items[0].id, "351325790");
  assert.equal(items[0].name, "Geometric Placement");
  assert.equal(items[1].name, "建筑几何学中文汉化");
});

test("解析老版搜索页 HTML 结构", () => {
  const items = parseBrowse(OLD_HTML);
  assert.equal(items.length, 1);
  assert.equal(items[0].id, "1207269058");
  assert.equal(items[0].name, "Show Health");
});

test("解析详情页标题", () => {
  const detail = parseDetail('<div class="workshopItemTitle">简易血条DST</div><div class="workshopItemAuthorName">作者甲</div>');
  assert.equal(detail.name, "简易血条DST");
  assert.equal(detail.author, "作者甲");
});

test("名称缓存重启后可用，旧空名称缓存允许重新查询", async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dst-workshop-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const cacheFile = path.join(dir, "cache.json");
  fs.writeFileSync(cacheFile, JSON.stringify({ "123": { id: "123", name: "已有名称" }, "456": { id: "456", name: null } }));
  let requests = 0;
  const lookup = createWorkshopLookup({ cacheFile, fetchImpl: async () => {
    requests++;
    return new Response('<div class="workshopItemTitle">恢复名称</div>');
  } });
  const result = await lookup.lookup(["123", "456", "456"]);
  assert.equal(requests, 1);
  assert.deepEqual(result.map((item) => item.name), ["已有名称", "恢复名称"]);
  const restored = createWorkshopLookup({ cacheFile, fetchImpl: () => { throw Error("无需联网"); } });
  assert.equal((await restored.lookup(["456"]))[0].name, "恢复名称");
});

test("网络错误与没有名称分别提示，失败不写入缓存，重试可恢复", async () => {
  let mode = "network";
  const lookup = createWorkshopLookup({ fetchImpl: async () => {
    if (mode === "network") throw Error("offline");
    if (mode === "http") return new Response("blocked", { status: 503 });
    if (mode === "missing") return new Response("<html>不存在</html>");
    return new Response('<div class="workshopItemTitle">新名称</div>');
  } });
  for (const [value, status] of [["network", "unavailable"], ["http", "unavailable"], ["missing", "not-found"], ["success", "found"]]) {
    mode = value;
    assert.equal((await lookup.lookup(["123"]))[0].status, status);
  }
  mode = "network";
  assert.equal((await lookup.lookup(["123"]))[0].name, "新名称");
  assert.deepEqual(await lookup.search("测试"), []);
});

test("并发查询相同 ID 共用请求，单批最多联网查询四十项", async () => {
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  let count = 0;
  const lookup = createWorkshopLookup({ fetchImpl: async () => {
    count++;
    await gate;
    return new Response('<div class="workshopItemTitle">名称</div>');
  } });
  const first = lookup.lookup(["123"]);
  const second = lookup.lookup(["123"]);
  release();
  await Promise.all([first, second]);
  assert.equal(count, 1);
  const result = await lookup.lookup(Array.from({ length: 41 }, (_, i) => String(1000 + i)));
  assert.equal(count, 41);
  assert.equal(result.at(-1).status, "limited");
});
