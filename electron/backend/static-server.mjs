import http from "node:http";
import { readFile } from "node:fs/promises";
import path from "node:path";

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".ico": "image/x-icon",
  ".woff2": "font/woff2",
};

/**
 * 在回环地址上提供渲染层静态文件。Electron 与浏览器调试走同一条路径，
 * 因此同一套界面既能在客户端里跑，也能用无头浏览器验证。
 */
export function startStaticServer(rootDir, { host = "127.0.0.1", port = 0, index = "/renderer/index.html" } = {}) {
  const root = path.resolve(rootDir);
  const server = http.createServer(async (req, res) => {
    let urlPath = decodeURIComponent((req.url || "/").split("?")[0]);
    if (urlPath === "/") urlPath = index;
    const filePath = path.normalize(path.join(root, urlPath));
    if (!filePath.startsWith(root)) {
      res.writeHead(403).end("Forbidden");
      return;
    }
    try {
      const body = await readFile(filePath);
      const type = MIME[path.extname(filePath).toLowerCase()] || "application/octet-stream";
      res.writeHead(200, { "Content-Type": type, "Cache-Control": "no-store" }).end(body);
    } catch {
      res.writeHead(404, { "Content-Type": "text/plain; charset=utf-8" }).end("Not Found");
    }
  });
  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(port, host, () => {
      const address = server.address();
      resolve({
        port: address.port,
        host: address.address,
        url: `http://${address.address}:${address.port}/renderer/index.html`,
        close: () => new Promise((done) => server.close(done)),
      });
    });
  });
}
