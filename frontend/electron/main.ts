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
  appendDesktopReadinessTrace,
  buildDesktopReadinessErrorMarker,
  buildDesktopReadinessMarker,
  resolveDesktopReadyFile,
  type DesktopRendererProbe,
  writeDesktopReadyFile,
} from "./readiness.js";
import { ELECTRON_MAIN_DIR_ENV, resolveRendererDistDirectory } from "./paths.js";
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
const configuredElectronMainDirectory = process.env[ELECTRON_MAIN_DIR_ENV]?.trim();
const electronMainDirectory = configuredElectronMainDirectory
  ? path.resolve(configuredElectronMainDirectory)
  : __dirname;
let managedBackendProcess: ManagedBackendProcess | undefined;

function openExternalHttp(url: string): void {
  if (isExternalHttpNavigation(url)) {
    void shell.openExternal(url);
  }
}

function reportFatalStartupError(title: string, error: unknown): void {
  const message = error instanceof Error ? error.message : String(error);
  const readyFilePath = resolveDesktopReadyFile();
  appendDesktopReadinessTrace({ readyFilePath, message: `${title}: ${message}` });
  writeDesktopReadyFile({
    readyFilePath,
    marker: buildDesktopReadinessErrorMarker({
      message,
      packaged: app.isPackaged,
    }),
  });
  if (!readyFilePath) {
    dialog.showErrorBox(title, message);
  }
  app.quit();
}

async function collectRendererProbe(window: BrowserWindow): Promise<DesktopRendererProbe> {
  return window.webContents.executeJavaScript(
    `new Promise((resolve) => {
      const deadline = Date.now() + 5000;
      const snapshot = () => {
        const headline = document.querySelector("main h1");
        const main = document.querySelector("main");
        return {
          documentTitle: document.title,
          headlineText: headline?.textContent?.trim() ?? "",
          mainTextPreview: main?.textContent?.replace(/\\s+/g, " ").trim().slice(0, 500) ?? "",
          hasRootElement: Boolean(document.getElementById("root"))
        };
      };
      const poll = () => {
        const probe = snapshot();
        if (probe.headlineText || Date.now() >= deadline) {
          resolve(probe);
          return;
        }
        setTimeout(poll, 100);
      };
      poll();
    })`,
    true,
  );
}

async function createWindow() {
  const readyFilePath = resolveDesktopReadyFile();
  const appDistDirectory = resolveRendererDistDirectory({
    electronMainDirectory,
    appPath: app.getAppPath(),
    isPackaged: app.isPackaged,
    env: process.env,
  });
  appendDesktopReadinessTrace({ readyFilePath, message: "createWindow:start" });
  const window = new BrowserWindow({
    width: 1280,
    height: 860,
    minWidth: 960,
    minHeight: 720,
    title: "Chronicle X",
    backgroundColor: "#020617",
    webPreferences: {
      preload: path.join(electronMainDirectory, "preload.js"),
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

  let readinessWritten = false;
  const writeReadyMarker = async (stage: string): Promise<void> => {
    if (readinessWritten) {
      return;
    }
    readinessWritten = true;
    const rendererProbe = await collectRendererProbe(window);
    appendDesktopReadinessTrace({
      readyFilePath,
      message: `createWindow:ready:${stage}:${window.webContents.getURL()}`,
    });
    writeDesktopReadyFile({
      readyFilePath,
      marker: buildDesktopReadinessMarker({
        loadedUrl: window.webContents.getURL(),
        rendererProbe,
        packaged: app.isPackaged,
      }),
    });
  };

  let rejectReadiness: (error: Error) => void = () => {};
  const readinessPromise = new Promise<void>((resolve, reject) => {
    rejectReadiness = reject;
    window.webContents.once("dom-ready", () => {
      appendDesktopReadinessTrace({
        readyFilePath,
        message: `createWindow:dom-ready:${window.webContents.getURL()}`,
      });
    });
    window.webContents.once("did-finish-load", () => {
      appendDesktopReadinessTrace({
        readyFilePath,
        message: `createWindow:did-finish-load:${window.webContents.getURL()}`,
      });
      void writeReadyMarker("did-finish-load").then(resolve, reject);
    });
    window.webContents.on(
      "did-fail-load",
      (_event, errorCode, errorDescription, validatedUrl, isMainFrame) => {
        appendDesktopReadinessTrace({
          readyFilePath,
          message: `createWindow:did-fail-load:${errorCode}:${errorDescription}:${validatedUrl}`,
        });
        if (isMainFrame) {
          reject(new Error(`Renderer failed to load ${validatedUrl}: ${errorDescription} (${errorCode})`));
        }
      },
    );
  });

  const loadDescription = devServerUrl ?? path.join(appDistDirectory, "index.html");
  appendDesktopReadinessTrace({ readyFilePath, message: `createWindow:load:${loadDescription}` });
  const loadPromise = devServerUrl ? window.loadURL(devServerUrl) : window.loadFile(loadDescription);
  void loadPromise
    .then(() => {
      appendDesktopReadinessTrace({
        readyFilePath,
        message: `createWindow:load-promise-resolved:${window.webContents.getURL()}`,
      });
    })
    .catch((error: unknown) => {
      const message = error instanceof Error ? error.message : String(error);
      rejectReadiness(new Error(message));
    });
  await readinessPromise;
}

app.whenReady().then(async () => {
  appendDesktopReadinessTrace({
    readyFilePath: resolveDesktopReadyFile(),
    message: "app:whenReady",
  });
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
    reportFatalStartupError("Chronicle X backend startup failed", error);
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

  void createWindow().catch((error: unknown) => {
    reportFatalStartupError("Chronicle X desktop startup failed", error);
  });

  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      void createWindow().catch((error: unknown) => {
        reportFatalStartupError("Chronicle X desktop startup failed", error);
      });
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
