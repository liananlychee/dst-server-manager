import fs from "node:fs";
import path from "node:path";
import { randomUUID } from "node:crypto";

const SHARDS = new Set(["Master", "Caves"]);

function profileName(value) {
  if (typeof value !== "string") throw new Error("请填写配置名称");
  const name = value.trim().normalize("NFC");
  if (!name || name.length > 60 || /[\u0000-\u001f\u007f]/u.test(name)) throw new Error("配置名称须为 1–60 个字符，不能包含换行");
  return name;
}

function worldSettings(input) {
  if (!input || typeof input !== "object" || Array.isArray(input)) throw new Error("世界配置格式不正确");
  const entries = Object.entries(input);
  if (!entries.length || entries.some(([shard]) => !SHARDS.has(shard))) throw new Error("请选择地面或洞穴设置");
  return Object.fromEntries(entries.map(([shard, world]) => {
    if (!world || typeof world.preset !== "string" || !world.preset || world.preset.length > 256
      || typeof world.overrideEnabled !== "boolean" || !world.overrides || typeof world.overrides !== "object" || Array.isArray(world.overrides)) {
      throw new Error("世界配置缺少预设或自定义设置");
    }
    const overrides = Object.fromEntries(Object.entries(world.overrides).map(([key, value]) => {
      const scalar = typeof value === "boolean" || typeof value === "string" || (typeof value === "number" && Number.isFinite(value));
      const raw = value && typeof value === "object" && !Array.isArray(value)
        && Object.keys(value).length === 1 && typeof value.__raw__ === "string";
      if (!key || key.length > 256 || (!scalar && !raw)) throw new Error(`世界设置 ${key} 的值不受支持`);
      return [key, raw ? { __raw__: value.__raw__ } : value];
    }));
    return [shard, { preset: world.preset, overrideEnabled: world.overrideEnabled, overrides }];
  }));
}

/** 独立于连接档案的本机配置库；只保存世界设置，不复制令牌或房间身份。 */
export function createWorldProfiles({ file }) {
  function read() {
    if (!fs.existsSync(file)) return { version: 1, profiles: [] };
    try {
      const data = JSON.parse(fs.readFileSync(file, "utf8"));
      if (data.version !== 1 || !Array.isArray(data.profiles)) throw new Error("未知版本");
      const ids = new Set();
      const names = new Set();
      for (const item of data.profiles) {
        const name = profileName(item.name).toLocaleLowerCase();
        if (typeof item.id !== "string" || !item.id || ids.has(item.id) || names.has(name)
          || !Number.isFinite(item.createdAt) || !Number.isFinite(item.updatedAt)) throw new Error("配置记录格式不正确");
        ids.add(item.id);
        names.add(name);
        item.worlds = worldSettings(item.worlds);
      }
      return data;
    } catch (error) {
      throw new Error(`无法读取世界配置库，原文件已保留：${error.message}`);
    }
  }

  function write(data) {
    const text = JSON.stringify(data, null, 2);
    if (Buffer.byteLength(text) > 32 * 1024 * 1024) throw new Error("世界配置库过大，请先删除不再使用的配置");
    fs.mkdirSync(path.dirname(file), { recursive: true });
    const temporary = `${file}.${randomUUID()}.tmp`;
    try {
      fs.writeFileSync(temporary, text, { encoding: "utf8", mode: 0o600 });
      if (fs.existsSync(file)) fs.copyFileSync(file, `${file}.bak`);
      fs.renameSync(temporary, file);
    } finally {
      fs.rmSync(temporary, { force: true });
    }
  }

  function find(data, id) {
    const profile = data.profiles.find(item => item.id === id);
    if (!profile) throw new Error("该配置已不存在，请重新读取配置库");
    return profile;
  }

  function uniqueName(data, input, id) {
    const name = profileName(input);
    if (data.profiles.some(item => item.id !== id && item.name.toLocaleLowerCase() === name.toLocaleLowerCase())) {
      throw new Error("已有同名配置，请换个名称或在管理中更新原配置");
    }
    return name;
  }

  return {
    list: () => ({ profiles: read().profiles }),
    save(input) {
      const data = read();
      const existing = input.id ? find(data, input.id) : null;
      const name = uniqueName(data, input.name, input.id);
      const worlds = worldSettings(input.worlds);
      if (Buffer.byteLength(JSON.stringify(worlds)) > 2 * 1024 * 1024) throw new Error("单个世界配置不能超过 2 MiB");
      const record = { id: existing?.id || randomUUID(), name, worlds,
        createdAt: existing?.createdAt || Date.now(), updatedAt: Date.now() };
      if (existing) Object.assign(existing, record);
      else data.profiles.push(record);
      write(data);
      return record;
    },
    rename(input) {
      const data = read();
      const profile = find(data, input.id);
      profile.name = uniqueName(data, input.name, input.id);
      profile.updatedAt = Date.now();
      write(data);
      return profile;
    },
    remove(id) {
      const data = read();
      find(data, id);
      data.profiles = data.profiles.filter(item => item.id !== id);
      write(data);
      return { removed: id };
    },
  };
}
