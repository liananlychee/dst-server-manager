import { app, BrowserWindow, Menu, ipcMain, safeStorage, shell, dialog } from "electron";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { startStaticServer } from "./backend/static-server.mjs";
import { createStore } from "./backend/store.mjs";
import { createWorldProfiles } from "./backend/world-profiles.mjs";
import { connectVerifiedSsh } from "./backend/ssh.mjs";
import { ServerSession } from "./backend/session.mjs";
import { createWorkshopLookup } from "./backend/workshop.mjs";
import { createSaveTransfers } from "./backend/save-transfers.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const projectRoot = path.join(here, "..");
const srcRoot = path.join(projectRoot, "src");
const appIcon = path.join(srcRoot, "renderer", "assets", "app-icon.png");

// 产品改名后保留原内部名称与数据目录，继续读取既有连接、外观和系统加密凭据。
app.setName("DST开服面板");
app.setPath("userData", path.join(app.getPath("appData"), "DST开服面板"));

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
}

let mainWindow = null;
let staticServer = null;
let session = null;
let store = null;
let worldProfiles = null;
let workshop = null;
let saveTransfers = null;
function send(data) {
  if (mainWindow && !mainWindow.isDestroyed()) mainWindow.webContents.send("dst:event", data);
}

function encryptionAvailable() {
  return safeStorage.isEncryptionAvailable() &&
    (process.platform !== "linux" || safeStorage.getSelectedStorageBackend() !== "basic_text");
}

async function confirmHost({ host, port, previous, fingerprint }) {
  const result = await dialog.showMessageBox(mainWindow, {
    type: previous ? "warning" : "question",
    title: previous ? "SSH 服务器指纹已改变" : "首次连接 SSH 服务器",
    message: "请核对 " + host + ":" + port + " 的服务器指纹",
    detail: (previous ? "上次指纹  " + previous + "\n" : "") + "本次指纹  " + fingerprint +
      "\n可在服务器控制台与 SSH 主机公钥的 SHA256 指纹核对。",
    buttons: ["取消", previous ? "信任新指纹并连接" : "信任并连接"],
    defaultId: 0, cancelId: 0, noLink: true,
  });
  return result.response === 1;
}

function encryptText(value) {
  if (!encryptionAvailable()) return null;
  return safeStorage.encryptString(String(value)).toString("base64");
}

function decryptText(value) {
  if (!encryptionAvailable()) throw new Error("系统钥匙串暂不可用，请解锁后重试，或重新填写本次连接的凭据");
  try {
    return safeStorage.decryptString(Buffer.from(value, "base64"));
  } catch {
    throw new Error("无法解密已保存的凭据，请编辑服务器并重新填写");
  }
}

function buildMenu() {
  const template = [
    { role: "editMenu", label: "编辑" },
    {
      label: "视图",
      submenu: [
        { role: "reload", label: "重新加载" },
        { role: "toggleDevTools", label: "开发者工具" },
        { type: "separator" },
        { role: "resetZoom", label: "实际大小" },
        { role: "zoomIn", label: "放大" },
        { role: "zoomOut", label: "缩小" },
        { type: "separator" },
        { role: "togglefullscreen", label: "全屏" },
      ],
    },
    { role: "windowMenu", label: "窗口" },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

async function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1440,
    height: 920,
    minWidth: 1080,
    minHeight: 680,
    backgroundColor: "#1c1c1e",
    title: "Linux_DST服务管理",
    icon: appIcon,
    autoHideMenuBar: false,
    ...(process.platform === "darwin" ? {
      titleBarStyle: "hiddenInset",
      trafficLightPosition: { x: 18, y: 18 },
      roundedCorners: true,
    } : {}),
    webPreferences: {
      preload: path.join(here, "preload.cjs"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      spellcheck: false,
    },
  });
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:/i.test(url)) shell.openExternal(url);
    return { action: "deny" };
  });
  const target = staticServer ? staticServer.url : `file://${path.join(srcRoot, "renderer", "index.html")}`;
  await mainWindow.loadURL(target);
}

function activeBackend() {
  return session ? { kind: "ssh" } : { kind: "none" };
}

function registerIpc() {
  ipcMain.handle("dst:invoke", async (_event, message) => {
    const { channel, payload } = message || {};
    try {
      switch (channel) {
        case "app.info":
          return {
            ok: true,
            data: {
              version: app.getVersion(),
              platform: process.platform,
              backend: activeBackend().kind,
              electron: process.versions.electron,
            },
          };
        case "connections.list":
          return { ok: true, data: store.list() };
        case "connections.save":
          return { ok: true, data: store.save(payload || {}) };
        case "connections.delete":
          return { ok: true, data: store.remove(payload.id) };
        case "connections.setActive":
          return { ok: true, data: store.setActive(payload.id) };
        case "session.connect": {
          if (session?.runtimeBusy) throw new Error("正在安装 sudo 或切换运行账号，请等待完成");
          if (saveTransfers.busy) throw new Error("存档正在传输，请先完成或取消");
          const record = payload?.id ? store.decryptRecord(store.get(payload.id)) : payload?.record;
          if (!record) throw new Error("找不到该服务器档案");
          if (session) await session.close();
          session = new ServerSession({ record, onEvent: send,
            connect: (config, options) => connectVerifiedSsh(config, { ...options, store, confirmHost }),
            bootstrapAuth:payload?.bootstrapAuth, rootAuth:payload?.rootAuth });
          try {
            const status = await session.connect();
            return { ok: true, data: status };
          } finally {
            if (payload?.bootstrapAuth) payload.bootstrapAuth.password="";
            if (payload?.rootAuth) payload.rootAuth.password="";
          }
        }
        case "session.disconnect":
          if (session?.runtimeBusy) throw new Error("正在安装 sudo 或切换运行账号，请等待完成");
          if (saveTransfers.busy) throw new Error("存档正在传输，请先完成或取消");
          if (session) await session.close();
          session = null;
          return { ok: true, data: { disconnected: true } };
        case "session.status":
          return { ok: true, data: session ? session.status() : { state: "idle" } };
        case "session.configureRoot": {
          if (!session) throw new Error("尚未连接服务器");
          if (saveTransfers.busy) throw new Error("存档正在传输，请等待传输结束");
          const before = Boolean(session.record.runAsRoot);
          try {
            return {ok:true,data:await session.configureRoot(payload?.enabled === true,payload?.auth)};
          } finally {
            if (payload?.auth) payload.auth.password="";
            if (before !== Boolean(session.record.runAsRoot) && store.get(session.record.id)) store.setRuntime(session.record.id,session.record.runAsRoot);
          }
        }
        case "session.call": {
          if (!session) throw new Error("尚未连接服务器");
          return { ok: true, data: await session.call(payload.method, payload.params || {}) };
        }
        case "session.shell": {
          if (!session) throw new Error("尚未连接服务器");
          return { ok: true, data: await session.shell(payload.command) };
        }
        case "workshop.lookup":
          return { ok: true, data: await workshop.lookup(payload?.ids || []) };
        case "workshop.search":
          return { ok: true, data: await workshop.search(payload?.text || "") };
        case "ui.save":
          return { ok: true, data: store.saveUi(payload || {}) };
        case "worldProfiles.list":
          return { ok: true, data: worldProfiles.list() };
        case "worldProfiles.save":
          return { ok: true, data: worldProfiles.save(payload || {}) };
        case "worldProfiles.rename":
          return { ok: true, data: worldProfiles.rename(payload || {}) };
        case "worldProfiles.delete":
          return { ok: true, data: worldProfiles.remove(payload?.id) };
        case "saves.upload":
          return { ok: true, data: await saveTransfers.upload(payload || {}) };
        case "saves.download":
          return { ok: true, data: await saveTransfers.download(payload || {}) };
        case "saves.cancelTransfer":
          return { ok: true, data: saveTransfers.cancel() };
        case "saves.transferStatus":
          return { ok: true, data: saveTransfers.status };
        default:
          throw new Error(`未知通道：${channel}`);
      }
    } catch (error) {
      return { ok: false, error: { message: String(error?.message || error), code: error?.code } };
    }
  });
}

app.on("second-instance", () => {
  if (mainWindow) {
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.focus();
  }
});

app.whenReady().then(async () => {
  if (process.platform === "darwin") app.dock?.setIcon(appIcon);
  const userData = app.getPath("userData");
  store = createStore({
    file: path.join(userData, "connections.json"),
    encrypt: encryptText,
    decrypt: decryptText,
    // Older releases labelled their plaintext fallback as encrypted. Chromium uses
    // versioned ciphertext, or the Windows DPAPI header on older installations.
    legacyPlaintext(value) {
      const bytes = Buffer.from(value, "base64");
      return !/^v[0-9]{2}/.test(bytes.toString("latin1", 0, 3)) &&
        !bytes.subarray(0, 8).equals(Buffer.from("01000000d08c9ddf", "hex"));
    },
  });
  workshop = createWorkshopLookup({ cacheFile: path.join(userData, "workshop-cache.json") });
  worldProfiles = createWorldProfiles({ file: path.join(userData, "world-profiles.json") });
  saveTransfers = createSaveTransfers({ getSession: () => session, onEvent: send,
    chooseUpload: async () => {
      const result = await dialog.showOpenDialog(mainWindow, { title: "选择本地存档包", properties: ["openFile"],
        filters: [{ name: "存档压缩包", extensions: ["zip", "gz", "tgz"] }] });
      return result.canceled ? null : result.filePaths[0];
    },
    chooseDownload: async file => {
      const result = await dialog.showSaveDialog(mainWindow, { title: "下载存档到本地", defaultPath: path.join(app.getPath("downloads"), file),
        filters: [{ name: "存档压缩包", extensions: [file.endsWith(".zip") ? "zip" : "gz"] }] });
      return result.canceled ? null : result.filePath;
    },
  });
  buildMenu();
  registerIpc();
  try {
    staticServer = await startStaticServer(srcRoot);
  } catch (error) {
    console.error("静态服务启动失败", error);
  }
  await createWindow();
  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on("window-all-closed", async () => {
  if (session) await session.close().catch(() => {});
  // macOS 关闭最后一个窗口后仍可从 Dock 重开，保留页面服务以免重开白屏。
  if (process.platform !== "darwin") app.quit();
});

app.on("before-quit", async () => {
  if (session) await session.close().catch(() => {});
  if (staticServer) await staticServer.close().catch(() => {});
});
