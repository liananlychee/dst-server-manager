#!/usr/bin/env node
/** 在独立临时目录构建 Linux AppImage 与 DEB，默认 x64；--arm64 可选择 ARM64。 */
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

if (!["darwin", "linux"].includes(process.platform)) throw new Error("Linux 包请在 macOS 或 Linux 上构建");
const project = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const stage = fs.mkdtempSync(path.join(process.platform === "darwin" ? "/tmp" : os.tmpdir(), "dst-linux-"));
const output = path.resolve(process.env.OUTPUT_DIR || path.join(project, "dist"));
const version = JSON.parse(fs.readFileSync(path.join(project, "package.json"), "utf8")).version;
const arch = process.argv.includes("--arm64") ? "arm64" : "x64";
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
    run(process.env.PNPM || "pnpm", ["install", "--frozen-lockfile"], {
      env: { ...process.env, ELECTRON_SKIP_BINARY_DOWNLOAD: "1" },
    });
  }
  run(process.execPath, [path.join(stage, "node_modules", "electron-builder", "cli.js"), "--linux", "AppImage", "deb", `--${arch}`, "--config", "electron-builder.yml", "--publish", "never"]);
  fs.mkdirSync(output, { recursive: true });
  for (const extension of ["AppImage", "deb"]) {
    const packageArch = extension === "deb" ? (arch === "x64" ? "amd64" : "arm64") : (arch === "x64" ? "x86_64" : "arm_aarch64");
    const name = `DST-Server-Manager-Linux-${packageArch}-v${version}.${extension}`;
    const destination = path.join(output, name);
    fs.copyFileSync(path.join(stage, "dist", name), destination);
    if (extension === "AppImage") fs.chmodSync(destination, 0o755);
    console.log(`已输出：${destination}`);
  }
} finally {
  fs.rmSync(stage, { recursive: true, force: true });
}
