import assert from "node:assert/strict";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { startStaticServer } from "../../electron/backend/static-server.mjs";

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "src");

test("静态服务提供界面并阻止越权路径", async () => {
  const server = await startStaticServer(root, { port: 0 });
  try {
    const index = await fetch(server.url);
    assert.equal(index.status, 200);
    const html = await index.text();
    assert.match(html, /<title>Linux_DST服务管理<\/title>/);

    const css = await fetch(`${server.url.replace("index.html", "")}styles/app.css`);
    assert.equal(css.status, 200);
    assert.match(css.headers.get("content-type"), /text\/css/);

    const traversal = await fetch(`${server.url.split("/renderer/")[0]}/../etc/passwd`);
    assert.ok([403, 404].includes(traversal.status));

    const missing = await fetch(`${server.url.replace("index.html", "nope.js")}`);
    assert.equal(missing.status, 404);
  } finally {
    await server.close();
  }
});
