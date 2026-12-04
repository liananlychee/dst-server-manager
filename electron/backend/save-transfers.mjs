import fs from "node:fs";
import path from "node:path";
import { randomUUID } from "node:crypto";
import { openSftp } from "./ssh.mjs";

const LIMIT = 8 * 1024 ** 3;

/** 原生选文件与 SSH 传输分离，渲染层不接受任意本地/远端路径。 */
export function createSaveTransfers({ getSession, chooseUpload, chooseDownload, onEvent = () => {}, sftpFactory = openSftp }) {
  let transfer = null;
  const progress = (job, phase, done = 0, total = 0) => {
    const now = Date.now();
    if (phase !== job.phase || done === total || now - (job.last || 0) >= 150) {
      job.phase = phase; job.last = now;
      job.transferred = done; job.total = total;
      onEvent({ type: "transfer.progress", id: job.id, phase, transferred: done, total });
    }
  };
  const check = (job, session) => {
    if (job.cancelled) throw new Error("已取消文件传输");
    if (getSession() !== session || session.state !== "ready") throw new Error("连接已改变，请重新传输");
  };
  async function run(task) {
    if (transfer) throw new Error("已有文件正在传输，请等待完成或取消");
    const session = getSession();
    if (!session || session.state !== "ready") throw new Error("请先连接服务器");
    const job = { id: randomUUID(), cancelled: false, sftp: null };
    transfer = job;
    try { return await task(job, session); }
    catch (error) { if (job.cancelled) return { cancelled: true }; throw error; }
    finally {
      job.sftp?.end();
      if (transfer === job) transfer = null;
      onEvent({ type: "transfer.progress", id: job.id, phase: "idle", transferred: 0, total: 0 });
    }
  }
  async function copy(job, session, method, source, destination, size, legacyBackup = false) {
    check(job, session);
    job.sftp = await session.openFiles?.() || await sftpFactory(session.conn);
    check(job, session);
    const phase = method === "fastPut" ? "uploading" : "downloading";
    progress(job, phase, 0, size);
    await new Promise((resolve, reject) => job.sftp[method](source, destination, {
      mode: 0o600,
      expectedSize: size,
      legacyBackup,
      step: (done, _chunk, total) => progress(job, phase, done, total),
    }, error => error ? reject(error) : resolve()));
    check(job, session);
  }
  return {
    get busy() { return Boolean(transfer); },
    get status() { return transfer ? { id: transfer.id, phase: transfer.phase || "choosing", transferred: transfer.transferred || 0, total: transfer.total || 0 } : { phase: "idle" }; },
    cancel() {
      if (transfer && !["uploading", "downloading"].includes(transfer.phase)) throw new Error("正在准备或校验存档，请等待该阶段完成");
      if (transfer) { transfer.cancelled = true; transfer.sftp?.end(); }
      return { cancelled: Boolean(transfer) };
    },
    upload() {
      return run(async (job, session) => {
        const file = await chooseUpload();
        if (!file) return { cancelled: true };
        check(job, session);
        const info = fs.statSync(file);
        const extension = /\.zip$/i.test(file) ? ".zip" : /\.(?:tar\.gz|tgz)$/i.test(file) ? ".tar.gz" : null;
        if (!info.isFile() || !extension || info.size <= 0 || info.size > LIMIT) throw new Error("请选择不超过 8 GiB 的 ZIP 或 TAR.GZ 存档包");
        const target = await session.call("backups.uploadPrepare", { createNew: true, sourceName: path.basename(file), sizeBytes: info.size, extension });
        try {
          await copy(job, session, "fastPut", file, target.path, info.size);
          progress(job, "validating");
          const result = await session.call("backups.uploadCommit", { ticket: target.ticket });
          check(job, session);
          return { ...result, sourceName: path.basename(file) };
        } finally {
          await session.call("backups.uploadDiscard", { ticket: target.ticket }).catch(() => {});
        }
      });
    },
    download(payload) {
      return run(async (job, session) => {
        const suggested = payload.file || `DST_${payload.name}_local.tar.gz`;
        const destination = await chooseDownload(path.basename(suggested));
        if (!destination) return { cancelled: true };
        check(job, session);
        let file = payload.file;
        if (!file) {
          progress(job, "packing");
          const result = await session.call("backups.create", { name: payload.name, tag: "local", stopFirst: payload.stopFirst === true });
          file = result.file;
        }
        check(job, session);
        const source = await session.call("backups.downloadInfo", { file });
        if (fs.statfsSync) {
          const disk = fs.statfsSync(path.dirname(destination));
          if (disk.bavail * disk.bsize < source.sizeBytes + 32 * 1024 ** 2) throw new Error("本地磁盘空间不足，无法下载该存档");
        }
        const temporary = path.join(path.dirname(destination), `.dst-download-${job.id}.part`);
        try {
          await copy(job, session, "fastGet", source.path, temporary, source.sizeBytes, source.legacy);
          if (fs.statSync(temporary).size !== source.sizeBytes) throw new Error("下载文件大小不一致，请重试");
          if (fs.existsSync(destination)) fs.copyFileSync(destination, `${destination}.bak`);
          fs.renameSync(temporary, destination);
          return { file, path: destination, sizeBytes: source.sizeBytes };
        } finally { fs.rmSync(temporary, { force: true }); }
      });
    },
  };
}
