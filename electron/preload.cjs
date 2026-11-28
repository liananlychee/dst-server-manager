const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("dst", {
  invoke: (channel, payload) => ipcRenderer.invoke("dst:invoke", { channel, payload }),
  onEvent: (callback) => {
    const listener = (_event, data) => callback(data);
    ipcRenderer.on("dst:event", listener);
    return () => ipcRenderer.removeListener("dst:event", listener);
  },
  platform: process.platform,
});
