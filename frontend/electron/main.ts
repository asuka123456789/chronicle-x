import { BrowserWindow, app, dialog, ipcMain, shell, type OpenDialogOptions } from "electron";
import { fileURLToPath } from "node:url";
import path from "node:path";
import {
  resolveBackendBootstrapConfig,
  startManagedBackend,
  waitForManagedBackendHealth,
  type ManagedBackendProcess,
} from "./backend.js";
import {
  buildDesktopReadinessMarker,
  resolveDesktopReadyFile,
  writeDesktopReadyFile,
} from "./readiness.js";
import { resolveRendererDistDirectory } from "./paths.js";
import {
  SECURE_WEB_PREFERENCES,
  SELECT_DIRECTORY_CHANNEL,
  denyPermissionRequest,
  isAllowedAppNavigation,
  isExternalHttpNavigation,
  normalizeLoopbackHttpOrigin,
} from "./security.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const devServerUrl =
  process.env.VITE_DEV_SERVER_URL === undefined
    ? undefined
    : normalizeLoopbackHttpOrigin(process.env.VITE_DEV_SERVER_URL, "VITE_DEV_SERVER_URL");
const appDistDirectory = resolveRendererDistDirectory(__dirname);
let managedBackendProcess: ManagedBackendProcess | undefined;

function openExternalHttp(url: string): void {
  if (isExternalHttpNavigation(url)) {
    void shell.openExternal(url);
  }
}

async function createWindow() {
  const window = new BrowserWindow({
    width: 1280,
    height: 860,
    minWidth: 960,
    minHeight: 720,
    title: "Chronicle X",
    backgroundColor: "#020617",
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      ...SECURE_WEB_PREFERENCES,
    },
  });

  window.webContents.setWindowOpenHandler(({ url }) => {
    openExternalHttp(url);
    return { action: "deny" };
  });
  window.webContents.session.setPermissionRequestHandler((_webContents, _permission, callback) => {
    denyPermissionRequest(callback);
  });
  window.webContents.on("will-navigate", (event, url) => {
    if (!isAllowedAppNavigation(url, { devServerUrl, distDirectory: appDistDirectory })) {
      event.preventDefault();
      openExternalHttp(url);
    }
  });

  if (devServerUrl) {
    await window.loadURL(devServerUrl);
  } else {
    await window.loadFile(path.join(appDistDirectory, "index.html"));
  }
  writeDesktopReadyFile({
    readyFilePath: resolveDesktopReadyFile(),
    marker: buildDesktopReadinessMarker({
      loadedUrl: window.webContents.getURL(),
      packaged: app.isPackaged,
    }),
  });
}

app.whenReady().then(async () => {
  try {
    const backendBootstrap = resolveBackendBootstrapConfig({
      dataRoot: app.getPath("userData"),
      resourcesPath: app.isPackaged ? process.resourcesPath : undefined,
    });
    if (backendBootstrap.mode === "managed") {
      managedBackendProcess = startManagedBackend(backendBootstrap.launch);
      await waitForManagedBackendHealth(backendBootstrap.launch, managedBackendProcess);
    }
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    dialog.showErrorBox("Chronicle X backend startup failed", message);
    app.quit();
    return;
  }

  ipcMain.handle(SELECT_DIRECTORY_CHANNEL, async (event) => {
    const owner = BrowserWindow.fromWebContents(event.sender) ?? undefined;
    const options: OpenDialogOptions = {
      title: "Choose a Chronicle X scan root",
      buttonLabel: "Use this folder",
      properties: ["openDirectory", "dontAddToRecent"],
    };
    const result = owner
      ? await dialog.showOpenDialog(owner, options)
      : await dialog.showOpenDialog(options);

    return {
      canceled: result.canceled,
      path: result.filePaths[0] ?? null,
    };
  });

  void createWindow();

  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      void createWindow();
    }
  });
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") {
    app.quit();
  }
});

app.on("before-quit", () => {
  managedBackendProcess?.stop();
  managedBackendProcess = undefined;
});
