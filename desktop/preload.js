const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("desktopBridge", {
  getInfo: () => ipcRenderer.invoke("desktop:getInfo"),
  pickDirectory: (title) => ipcRenderer.invoke("desktop:pickDirectory", title || "选择目录"),
  pickFile: (title) => ipcRenderer.invoke("desktop:pickFile", title || "选择聊天导出 JSON 文件"),
  setDataDir: (dir) => ipcRenderer.invoke("desktop:setDataDir", dir),
  setCloseToTray: (enabled) => ipcRenderer.invoke("desktop:setCloseToTray", Boolean(enabled)),
  setHideExcerpts: (v) => ipcRenderer.invoke("desktop:setHideExcerpts", v),
  setTheme: (mode, appearance, chrome) => ipcRenderer.invoke("desktop:setTheme", mode, appearance, chrome),
  getWindowState: () => ipcRenderer.invoke("desktop:getWindowState"),
  toggleMaximize: () => ipcRenderer.invoke("desktop:toggleMaximize"),
  openPath: (targetPath) => ipcRenderer.invoke("desktop:openPath", targetPath),
  onNavigateBack: (listener) => {
    const handler = () => listener();
    ipcRenderer.on("desktop:navigateBack", handler);
    return () => ipcRenderer.removeListener("desktop:navigateBack", handler);
  },
});
