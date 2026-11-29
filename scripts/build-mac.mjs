#!/usr/bin/env node
/** 构建支持 Apple Silicon / Intel 的拖拽安装 DMG，打包中间文件始终在临时目录。 */
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

if (process.platform !== "darwin") throw new Error("macOS DMG 请在 Mac 上构建");
const project = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const releaseDate = process.env.RELEASE_DATE || "";
if (releaseDate && !/^\d{8}$/.test(releaseDate)) throw new Error("RELEASE_DATE 必须是 YYYYMMDD 格式");
const stage = fs.mkdtempSync(path.join(os.tmpdir(), "dst-mac-release-"));
const outputs = path.resolve(process.env.OUTPUT_DIR || path.join(project, "dist"));
const version = JSON.parse(fs.readFileSync(path.join(project, "package.json"), "utf8")).version;
const run = (command, args, options = {}) => execFileSync(command, args, { stdio: "inherit", cwd: stage, ...options });
try {
  for (const item of ["electron", "src", "agent", "build", "package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "electron-builder.yml"]) {
    fs.cpSync(path.join(project, item), path.join(stage, item), { recursive: true, verbatimSymlinks: true });
  }
  const cached = process.env.BUILD_NODE_MODULES_DIR;
  if (cached) {
    fs.cpSync(path.resolve(cached), path.join(stage, "node_modules"), { recursive: true, verbatimSymlinks: true, mode: fs.constants.COPYFILE_FICLONE });
  } else {
    run(process.env.PNPM || "pnpm", ["install", "--frozen-lockfile"], {
      env: { ...process.env, ELECTRON_SKIP_BINARY_DOWNLOAD: "1" },
    });
  }
  run(process.execPath, [path.join(stage, "node_modules", "electron-builder", "cli.js"), "--mac", "dmg", "--universal", "--config", "electron-builder.yml", "--publish", "never"], {
    env: { ...process.env, CSC_IDENTITY_AUTO_DISCOVERY: "false" },
  });
  const name = `Linux_DST服务管理-${version}-universal.dmg`;
  const file = path.join(stage, "dist", name);
  if (!fs.existsSync(file)) throw new Error(`缺少产物：${name}`);
  fs.mkdirSync(outputs, { recursive: true });
  const destination = path.join(outputs, releaseDate ? `DST-Server-Manager-macOS-universal-${releaseDate}.dmg` : name);
  fs.copyFileSync(file, destination);
  console.log(`已输出：${destination}`);
} finally {
  fs.rmSync(stage, { recursive: true, force: true });
}
