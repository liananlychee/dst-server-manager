import fs from "node:fs";
import path from "node:path";

const TITLE_RE = /<div class="workshopItemTitle"[^>]*>([\s\S]*?)<\/div>/i;
const AUTHOR_RE = /<div class="workshopItemAuthorName"[^>]*>([\s\S]*?)<\/div>/i;
export function parseDetail(html) {
  const title = TITLE_RE.exec(html);
  const author = AUTHOR_RE.exec(html);
  return { name: title ? stripTags(title[1]) : null, author: author ? stripTags(author[1]) : null };
}

function unescapeJson(text) {
  try {
    return JSON.parse(`"${text}"`);
  } catch {
    return text.replace(/\\"/g, '"').replace(/\\\\/g, "\\");
  }
}

/** 搜索页把结果以内嵌 JSON 的形式给出（引号被转义），同时兼容老版 HTML 结构。 */
export function parseBrowse(html) {
  const items = [];
  const seen = new Set();
  const push = (id, name) => {
    if (!id || seen.has(id) || !name) return;
    seen.add(id);
    items.push({ id, name: stripTags(name) });
  };
  const jsonTitleRe = /\\"title\\":\\"([\s\S]*?)\\"/g;
  let match;
  while ((match = jsonTitleRe.exec(html)) !== null) {
    const before = html.slice(Math.max(0, match.index - 500), match.index);
    const idMatches = [...before.matchAll(/\\"(?:publishedfileid|id)\\":\\?"(\d+)/g)];
    push(idMatches.length ? idMatches[idMatches.length - 1][1] : null, unescapeJson(match[1]));
    if (items.length >= 30) break;
  }
  if (!items.length) {
    const htmlTitleRe = /sharedfiles\/filedetails\/\?id=(\d+)[\s\S]{0,900}?workshopItemTitle[^>]*>([^<]*)</g;
    while ((match = htmlTitleRe.exec(html)) !== null) {
      push(match[1], match[2]);
      if (items.length >= 30) break;
    }
  }
  return items;
}

function stripTags(html) {
  return String(html || "")
    .replace(/<[^>]+>/g, "")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .trim();
}

/** 创意工坊模组名缓存：先查本地缓存，再联网抓取标题。 */
export function createWorkshopLookup({ cacheFile, fetchImpl = globalThis.fetch }) {
  const memory = new Map();
  const pending = new Map();
  if (cacheFile && fs.existsSync(cacheFile)) {
    try {
      for (const [id, info] of Object.entries(JSON.parse(fs.readFileSync(cacheFile, "utf8")))) {
        if (/^\d+$/.test(id) && typeof info?.name === "string" && info.name.trim()) memory.set(id, { ...info, id });
      }
    } catch { /* 缓存损坏时忽略 */ }
  }
  const persist = () => {
    if (!cacheFile) return;
    try {
      fs.mkdirSync(path.dirname(cacheFile), { recursive: true });
      fs.writeFileSync(cacheFile, JSON.stringify(Object.fromEntries(memory), null, 0), "utf8");
    } catch { /* 只读环境下忽略 */ }
  };

  async function fetchText(url) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetchImpl(url, {
        signal: controller.signal,
        headers: { "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8" },
      });
      if (!response.ok) throw new Error(`Steam HTTP ${response.status}`);
      return await response.text();
    } finally {
      clearTimeout(timer);
    }
  }

  async function fetchOne(id) {
    try {
      const html = await fetchText(`https://steamcommunity.com/workshop/filedetails/?id=${id}`);
      if (!html) throw new Error("empty response");
      const detail = parseDetail(html);
      return { id, name: detail.name, author: detail.author, status: detail.name ? "found" : "not-found" };
    } catch {
      return { id, name: null, author: null, status: "unavailable" };
    }
  }

  function resolveOne(id) {
    if (!pending.has(id)) {
      pending.set(id, fetchOne(id).then((info) => {
        if (info.name) memory.set(id, info);
        return info;
      }).finally(() => pending.delete(id)));
    }
    return pending.get(id);
  }

  async function mapLimit(items, limit, worker) {
    const results = new Array(items.length);
    let cursor = 0;
    const runners = Array.from({ length: Math.min(limit, items.length || 1) }, async () => {
      while (cursor < items.length) {
        const index = cursor;
        cursor += 1;
        results[index] = await worker(items[index], index);
      }
    });
    await Promise.all(runners);
    return results;
  }

  return {
    async lookup(ids) {
      const wanted = [...new Set((ids || []).map((id) => String(id).replace(/\D/g, "")).filter(Boolean))];
      const missing = wanted.filter((id) => !memory.has(id));
      const fetched = await mapLimit(missing.slice(0, 40), 6, resolveOne);
      const results = new Map(fetched.map((info) => [info.id, info]));
      if (fetched.some((info) => info.name)) persist();
      return wanted.map((id) => memory.get(id) || results.get(id) || { id, name: null, author: null, status: "limited" });
    },
    async search(text) {
      const keyword = String(text || "").trim();
      if (!keyword) return [];
      const url = `https://steamcommunity.com/workshop/browse/?appid=322330&searchtext=${encodeURIComponent(keyword)}&browsesort=textsearch&actualsort=textsearch&page=1`;
      let html;
      try { html = await fetchText(url); } catch { return []; }
      if (!html) return [];
      const items = parseBrowse(html);
      for (const item of items) {
        if (item.name && !memory.has(item.id)) memory.set(item.id, { id: item.id, name: item.name, author: null });
      }
      if (items.length) persist();
      return items;
    },
  };
}
