import { contextBridge, ipcRenderer } from "electron";

const selectDirectoryChannel = "chroniclex:select-directory";

contextBridge.exposeInMainWorld("chroniclex", {
  platform: process.platform,
  apiBaseUrl: process.env.CHRONICLEX_API_BASE_URL ?? "http://127.0.0.1:8000",
  selectDirectory: () => ipcRenderer.invoke(selectDirectoryChannel),
});
