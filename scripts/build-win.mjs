#!/usr/bin/env node
/** 在独立临时目录构建 Windows x64 发行包；--installer-only 仅构建 NSIS 安装程序。 */
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const project = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const releaseDate = process.env.RELEASE_DATE || "";
if (releaseDate && !/^\d{8}$/.test(releaseDate)) throw new Error("RELEASE_DATE 必须是 YYYYMMDD 格式");
const temporaryRoot = process.platform === "darwin" ? "/tmp" : os.tmpdir();
const stage = fs.mkdtempSync(path.join(temporaryRoot, "dst-win-"));
const output = path.resolve(process.env.OUTPUT_DIR || path.join(project, "dist"));
const version = JSON.parse(fs.readFileSync(path.join(project, "package.json"), "utf8")).version;
const installerOnly = process.argv.includes("--installer-only");
const run = (command, args, options = {}) => execFileSync(command, args, { cwd: stage, stdio: "inherit", ...options });
try {
  for (const item of ["electron", "src", "agent", "build", "package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "electron-builder.yml"]) {
    fs.cpSync(path.join(project, item), path.join(stage, item), { recursive: true, verbatimSymlinks: true });
  }
  if (process.env.BUILD_NODE_MODULES_DIR) {
    fs.cpSync(path.resolve(process.env.BUILD_NODE_MODULES_DIR), path.join(stage, "node_modules"), {
      recursive: true, verbatimSymlinks: true, mode: fs.constants.COPYFILE_FICLONE,
    });
  } else {
    run(process.env.PNPM || (process.platform === "win32" ? "pnpm.cmd" : "pnpm"), ["install", "--frozen-lockfile"], {
      shell: process.platform === "win32", env: { ...process.env, ELECTRON_SKIP_BINARY_DOWNLOAD: "1" },
    });
  }
  run(process.execPath, [path.join(stage, "node_modules", "electron-builder", "cli.js"), "--win", ...(installerOnly ? ["nsis"] : []), "--x64", "--config", "electron-builder.yml", "--publish", "never"]);
  const names = [`Linux_DST服务管理-安装程序-${version}.exe`, ...(!installerOnly ? [`Linux_DST服务管理-便携版-${version}.exe`] : [])];
  fs.mkdirSync(output, { recursive: true });
  for (const name of names) {
    const outputName = releaseDate ? `DST-Server-Manager-Windows-x64${name.includes("便携版") ? "-portable" : ""}-${releaseDate}.exe` : name;
    fs.copyFileSync(path.join(stage, "dist", name), path.join(output, outputName));
    console.log(`已输出：${path.join(output, outputName)}`);
  }
} finally {
  fs.rmSync(stage, { recursive: true, force: true });
}
