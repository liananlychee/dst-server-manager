import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { createWorldProfiles } from "../../electron/backend/world-profiles.mjs";

function fixture(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "dst-world-profiles-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const file = path.join(dir, "world-profiles.json");
  return { file, store: createWorldProfiles({ file }) };
}

const worlds = () => ({
  Master: { preset: "SURVIVAL_TOGETHER", overrideEnabled: false,
    overrides: { deerclops: "never", number: 0, enabled: false, extra: { __raw__: "{custom=1}" } }, raw: "not copied" },
  Caves: { preset: "DST_CAVE", overrideEnabled: true, overrides: { task_set: "cave_default" } },
});

test("世界配置持久化保留分片和值类型，且与连接档案无关", t => {
  const { file, store } = fixture(t);
  assert.deepEqual(store.list(), { profiles: [] });
  const input = worlds();
  const saved = store.save({ name: "  轻松生存  ", worlds: input, token: "never-copy" });
  input.Master.overrides.deerclops = "always";
  const reloaded = createWorldProfiles({ file }).list().profiles[0];
  assert.equal(reloaded.id, saved.id);
  assert.equal(reloaded.name, "轻松生存");
  assert.equal(reloaded.worlds.Master.overrides.deerclops, "never");
  assert.equal(reloaded.worlds.Master.overrides.number, 0);
  assert.equal(reloaded.worlds.Master.overrides.enabled, false);
  assert.deepEqual(reloaded.worlds.Master.overrides.extra, { __raw__: "{custom=1}" });
  assert.equal(reloaded.worlds.Master.overrideEnabled, false);
  assert.equal(reloaded.worlds.Caves.preset, "DST_CAVE");
  assert.equal(reloaded.worlds.Master.raw, undefined);
  assert.equal(fs.readFileSync(file, "utf8").includes("never-copy"), false);
});

test("改名不改配置内容；显式覆盖保留 ID；删除前备份", t => {
  const { file, store } = fixture(t);
  const saved = store.save({ name: "原配置", worlds: worlds() });
  const renamed = store.rename({ id: saved.id, name: "新名称" });
  assert.deepEqual(renamed.worlds, saved.worlds);
  assert.equal(JSON.parse(fs.readFileSync(`${file}.bak`)).profiles[0].name, "原配置");
  const caves = { Caves: worlds().Caves };
  const updated = store.save({ id: saved.id, name: "新名称", worlds: caves });
  assert.equal(updated.id, saved.id);
  assert.equal(updated.createdAt, saved.createdAt);
  assert.deepEqual(updated.worlds, caves);
  assert.equal(store.list().profiles.length, 1);
  store.remove(saved.id);
  assert.deepEqual(store.list(), { profiles: [] });
  assert.equal(JSON.parse(fs.readFileSync(`${file}.bak`)).profiles[0].id, saved.id);
  assert.deepEqual(fs.readdirSync(path.dirname(file)).sort(), ["world-profiles.json", "world-profiles.json.bak"]);
});

test("同名、失效 ID、无效数据均拒绝，保留原文件", t => {
  const { file, store } = fixture(t);
  const saved = store.save({ name: "Test", worlds: worlds() });
  const before = fs.readFileSync(file, "utf8");
  const invalid = [
    { name: " test ", worlds: worlds() }, { id: "missing", name: "其他", worlds: worlds() },
    { name: "", worlds: worlds() }, { name: "a\nb", worlds: worlds() }, { name: "a".repeat(61), worlds: worlds() },
    { name: "坏配置", worlds: {} }, { name: "坏配置", worlds: { Other: worlds().Master } },
    { name: "坏配置", worlds: { Master: { ...worlds().Master, overrideEnabled: "false" } } },
    ...[null, [], { other: 1 }, NaN, Infinity].map(value => ({ name: "坏配置", worlds: {
      Master: { ...worlds().Master, overrides: { bad: value } },
    } })),
  ];
  for (const input of invalid) assert.throws(() => store.save(input));
  assert.throws(() => store.rename({ id: "missing", name: "名称" }));
  assert.throws(() => store.remove("missing"));
  assert.equal(fs.readFileSync(file, "utf8"), before);
  assert.equal(store.list().profiles[0].id, saved.id);
});

test("配置库损坏时拒绝覆盖，不当成空库重建", t => {
  const { file, store } = fixture(t);
  for (const text of ['{"version":', '{"version":2,"profiles":[]}', '{"version":1,"profiles":[{}]}']) {
    fs.writeFileSync(file, text);
    assert.throws(() => store.list(), /原文件已保留/);
    assert.throws(() => store.save({ name: "新配置", worlds: worlds() }), /原文件已保留/);
    assert.equal(fs.readFileSync(file, "utf8"), text);
  }
});
