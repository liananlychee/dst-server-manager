import test from "node:test";
import assert from "node:assert/strict";
import { readdir } from "node:fs/promises";

// 路由加载模块时尚未创建页面作用域，顶层代码必须可独立执行。
test("所有页面模块均可加载", async () => {
  const pages = new URL("../../src/renderer/pages/", import.meta.url);
  for (const file of await readdir(pages)) {
    if (!file.endsWith(".js")) continue;
    const page = await import(new URL(file, pages));
    assert.equal(typeof page.default.mount, "function", file);
  }
});

test("页面重绘替换已有事件委托", async () => {
  const { delegate } = await import("../../src/renderer/lib/dom.js");
  const listeners = new Set();
  const node = { closest: () => node };
  const root = {
    contains: () => true,
    addEventListener: (_, listener) => listeners.add(listener),
    removeEventListener: (_, listener) => listeners.delete(listener),
  };
  let oldCalls = 0;
  let newCalls = 0;
  const removeOld = delegate(root, "click", "[data-action]", () => oldCalls++);
  delegate(root, "click", "[data-action]", () => newCalls++);
  removeOld();
  for (const listener of listeners) listener({ target: node });
  assert.equal(oldCalls, 0);
  assert.equal(newCalls, 1);
});
