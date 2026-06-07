import { contextBridge, ipcRenderer } from "electron";
import { SELECT_DIRECTORY_CHANNEL, resolveApiBaseUrl } from "./security.js";

contextBridge.exposeInMainWorld("chroniclex", {
  platform: process.platform,
  apiBaseUrl: resolveApiBaseUrl(),
  selectDirectory: () => ipcRenderer.invoke(SELECT_DIRECTORY_CHANNEL),
});
