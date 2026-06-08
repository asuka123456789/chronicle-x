import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

import {
  BACKEND_COMMAND_ENV,
  BACKEND_CWD_ENV,
  BACKEND_MODE_ENV,
  BACKEND_READY_TIMEOUT_MS_ENV,
  BACKEND_RESOURCE_DIR_ENV,
  BUNDLED_BACKEND_APP_DIRECTORY,
  BUNDLED_BACKEND_DIRECTORY,
  DEFAULT_BACKEND_COMMAND,
  DEFAULT_BACKEND_READY_TIMEOUT_MS,
  buildManagedBackendLaunchSpec,
  resolveBackendBootstrapConfig,
  resolvePackagedBackendRuntime,
} from "../dist-electron/electron/backend.js";
import {
  DESKTOP_READY_FILE_ENV,
  buildDesktopReadinessErrorMarker,
  buildDesktopReadinessMarker,
  resolveDesktopReadyFile,
  writeDesktopReadyFile,
} from "../dist-electron/electron/readiness.js";
import {
  ELECTRON_MAIN_DIR_ENV,
  RENDERER_DIST_DIR_ENV,
  resolveRendererDistDirectory,
} from "../dist-electron/electron/paths.js";
import {
  DEFAULT_API_BASE_URL,
  SECURE_WEB_PREFERENCES,
  SELECT_DIRECTORY_CHANNEL,
  denyPermissionRequest,
  isAllowedAppNavigation,
  isExternalHttpNavigation,
  normalizeLoopbackHttpOrigin,
  resolveApiBaseUrl,
} from "../dist-electron/electron/security.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendRoot = path.resolve(__dirname, "..");

function testEnv(overrides = {}) {
  return {
    ...overrides,
  };
}

test("BrowserWindow preferences preserve renderer isolation invariants", () => {
  assert.deepEqual(SECURE_WEB_PREFERENCES, {
    nodeIntegration: false,
    contextIsolation: true,
    sandbox: true,
  });
});

test("preload bridge exposes only the fixed native directory-picker channel", () => {
  assert.equal(SELECT_DIRECTORY_CHANNEL, "chroniclex:select-directory");
});

test("renderer permission requests are denied by default", () => {
  let granted = true;

  denyPermissionRequest((permissionGranted) => {
    granted = permissionGranted;
  });

  assert.equal(granted, false);
});

test("API base URL accepts only explicit loopback origins", () => {
  assert.equal(resolveApiBaseUrl(undefined), DEFAULT_API_BASE_URL);
  assert.equal(resolveApiBaseUrl(""), DEFAULT_API_BASE_URL);
  assert.equal(resolveApiBaseUrl("http://localhost:8000/"), "http://localhost:8000");
  assert.equal(resolveApiBaseUrl("http://[::1]:8000"), "http://[::1]:8000");
  assert.equal(normalizeLoopbackHttpOrigin("https://127.0.0.1:8443", "TEST_URL"), "https://127.0.0.1:8443");

  for (const value of [
    "http://0.0.0.0:8000",
    "http://192.168.1.10:8000",
    "https://example.com",
    "file:///tmp/chroniclex",
    "http://localhost.evil.test:8000",
    "http://localhost:8000/api",
    "http://user:pass@localhost:8000",
  ]) {
    assert.throws(() => resolveApiBaseUrl(value), /CHRONICLEX_API_BASE_URL/);
  }
});

test("desktop backend bootstrap defaults to an externally managed loopback API", () => {
  const config = resolveBackendBootstrapConfig({
    env: testEnv(),
    dataRoot: path.join(os.tmpdir(), "chroniclex-user-data"),
  });

  assert.deepEqual(config, {
    mode: "external",
    apiBaseUrl: DEFAULT_API_BASE_URL,
  });
});

test("desktop backend bootstrap stays external when packaged resources are present but mode is unset", () => {
  const config = resolveBackendBootstrapConfig({
    env: testEnv(),
    dataRoot: path.join(os.tmpdir(), "chroniclex-packaged-default-data"),
    resourcesPath: path.join(os.tmpdir(), "chroniclex-packaged-resources"),
    platform: "win32",
  });

  assert.deepEqual(config, {
    mode: "external",
    apiBaseUrl: DEFAULT_API_BASE_URL,
  });
  assert.equal("launch" in config, false);
});

test("desktop backend resource layout is ignored unless managed mode is explicit", () => {
  const config = resolveBackendBootstrapConfig({
    env: testEnv({
      [BACKEND_RESOURCE_DIR_ENV]: path.join(os.tmpdir(), "chroniclex-configured-backend-resources"),
    }),
    dataRoot: path.join(os.tmpdir(), "chroniclex-resource-layout-default-data"),
    resourcesPath: path.join(os.tmpdir(), "chroniclex-packaged-resources"),
    platform: "win32",
  });

  assert.deepEqual(config, {
    mode: "external",
    apiBaseUrl: DEFAULT_API_BASE_URL,
  });
  assert.equal("launch" in config, false);
});

test("desktop managed backend launch spec preserves loopback and runtime data contracts", () => {
  const dataRoot = path.join(os.tmpdir(), "chroniclex-managed-data");
  const backendCwd = path.join(os.tmpdir(), "chroniclex-backend-cwd");
  const config = resolveBackendBootstrapConfig({
    dataRoot,
    env: testEnv({
      [BACKEND_MODE_ENV]: "managed",
      [BACKEND_COMMAND_ENV]: "python3",
      [BACKEND_CWD_ENV]: backendCwd,
      [BACKEND_READY_TIMEOUT_MS_ENV]: "45000",
      CHRONICLEX_API_BASE_URL: "http://[::1]:9123",
      CHRONICLEX_DB: path.join(dataRoot, "custom.sqlite3"),
    }),
  });

  assert.equal(config.mode, "managed");
  assert.equal(config.apiBaseUrl, "http://[::1]:9123");
  assert.equal(config.launch.command, "python3");
  assert.deepEqual(config.launch.args, [
    "-m",
    "chroniclex.cli",
    "serve-api",
    "--host",
    "::1",
    "--port",
    "9123",
  ]);
  assert.equal(config.launch.cwd, path.resolve(backendCwd));
  assert.equal(config.launch.env.CHRONICLEX_HOME, path.resolve(dataRoot));
  assert.equal(config.launch.env.CHRONICLEX_API_BIND_HOST, "::1");
  assert.equal(config.launch.env.CHRONICLEX_API_BASE_URL, "http://[::1]:9123");
  assert.equal(config.launch.env.CHRONICLEX_DB, path.join(dataRoot, "custom.sqlite3"));
  assert.equal(config.launch.healthUrl, "http://[::1]:9123/health");
  assert.equal(config.launch.readyTimeoutMs, 45000);
  assert.equal(config.launch.stdoutLog, path.join(path.resolve(dataRoot), "logs", "desktop-backend.out.log"));
  assert.equal(config.launch.stderrLog, path.join(path.resolve(dataRoot), "logs", "desktop-backend.err.log"));
});

test("desktop managed backend uses packaged userData unless CHRONICLEX_HOME overrides it", () => {
  const packagedUserData = path.join(os.tmpdir(), "chroniclex-electron-user-data");
  const configuredHome = path.join(os.tmpdir(), "chroniclex-configured-home");

  const spec = buildManagedBackendLaunchSpec({
    apiBaseUrl: DEFAULT_API_BASE_URL,
    dataRoot: packagedUserData,
    env: testEnv({ CHRONICLEX_HOME: configuredHome }),
  });

  assert.equal(spec.command, DEFAULT_BACKEND_COMMAND);
  assert.equal(spec.dataRoot, path.resolve(configuredHome));
  assert.equal(spec.env.CHRONICLEX_HOME, path.resolve(configuredHome));
  assert.equal(spec.readyTimeoutMs, DEFAULT_BACKEND_READY_TIMEOUT_MS);
});

test("desktop managed backend can resolve a bundled packaged Python runtime", () => {
  const dataRoot = path.join(os.tmpdir(), "chroniclex-packaged-user-data");
  const resourcesPath = path.join(os.tmpdir(), "chroniclex-packaged-resources");
  const config = resolveBackendBootstrapConfig({
    dataRoot,
    resourcesPath,
    platform: "win32",
    env: testEnv({
      [BACKEND_MODE_ENV]: "managed",
      CHRONICLEX_API_BASE_URL: "http://127.0.0.1:8000",
    }),
  });

  const backendRoot = path.join(path.resolve(resourcesPath), BUNDLED_BACKEND_DIRECTORY);

  assert.equal(config.mode, "managed");
  assert.equal(config.launch.command, path.join(backendRoot, "python", "python.exe"));
  assert.equal(config.launch.cwd, path.join(backendRoot, BUNDLED_BACKEND_APP_DIRECTORY));
  assert.equal(config.launch.env.CHRONICLEX_HOME, path.resolve(dataRoot));
  assert.equal(config.launch.env.CHRONICLEX_API_BASE_URL, "http://127.0.0.1:8000");
});

test("desktop packaged backend resource root can be overridden without changing command env", () => {
  const resourcesPath = path.join(os.tmpdir(), "ignored-electron-resources");
  const configuredResourceRoot = path.join(os.tmpdir(), "configured-backend-resources");
  const backendRoot = path.join(path.resolve(configuredResourceRoot), BUNDLED_BACKEND_DIRECTORY);

  const runtime = resolvePackagedBackendRuntime({
    resourcesPath,
    platform: "linux",
    env: testEnv({ [BACKEND_RESOURCE_DIR_ENV]: configuredResourceRoot }),
  });

  assert.deepEqual(runtime, {
    root: backendRoot,
    command: path.join(backendRoot, "python", "bin", "python3"),
    cwd: path.join(backendRoot, BUNDLED_BACKEND_APP_DIRECTORY),
  });
});

test("desktop packaged backend runtime paths match the release layout manifest", () => {
  const repoRoot = path.resolve(frontendRoot, "..");
  const packageRoot = path.join(os.tmpdir(), "chroniclex-runtime-layout-package");
  const resourcesPath = path.join(packageRoot, "resources");
  const manifestSource = readFileSync(
    path.join(repoRoot, "scripts", "package-desktop-preview.ps1"),
    "utf8",
  );

  const winRuntime = resolvePackagedBackendRuntime({
    resourcesPath,
    platform: "win32",
    env: testEnv(),
  });
  const posixRuntime = resolvePackagedBackendRuntime({
    resourcesPath,
    platform: "linux",
    env: testEnv(),
  });

  const packageRelative = (absolutePath) =>
    path.relative(packageRoot, absolutePath).replaceAll(path.sep, "/");

  assert.equal(packageRelative(winRuntime.command), "resources/backend/python/python.exe");
  assert.equal(packageRelative(posixRuntime.command), "resources/backend/python/bin/python3");
  assert.equal(packageRelative(winRuntime.cwd), "resources/backend/app");
  assert.equal(packageRelative(posixRuntime.cwd), "resources/backend/app");

  assert.match(manifestSource, /python_command_win32\s*=\s*"resources\/backend\/python\/python\.exe"/);
  assert.match(manifestSource, /python_command_posix\s*=\s*"resources\/backend\/python\/bin\/python3"/);
  assert.match(manifestSource, /app_cwd\s*=\s*"resources\/backend\/app"/);
});

test("desktop managed backend rejects ambiguous or unsupported bootstrap settings", () => {
  const dataRoot = path.join(os.tmpdir(), "chroniclex-invalid-bootstrap");

  assert.throws(
    () => resolveBackendBootstrapConfig({ env: testEnv({ [BACKEND_MODE_ENV]: "remote" }), dataRoot }),
    /CHRONICLEX_DESKTOP_BACKEND_MODE/,
  );
  assert.throws(
    () => buildManagedBackendLaunchSpec({ apiBaseUrl: "https://127.0.0.1:8443", dataRoot, env: testEnv() }),
    /requires an http loopback API origin/,
  );
  assert.throws(
    () => buildManagedBackendLaunchSpec({ apiBaseUrl: "http://localhost", dataRoot, env: testEnv() }),
    /requires an explicit API port/,
  );
  assert.throws(
    () =>
      buildManagedBackendLaunchSpec({
        apiBaseUrl: DEFAULT_API_BASE_URL,
        dataRoot,
        env: testEnv({ [BACKEND_READY_TIMEOUT_MS_ENV]: "0" }),
      }),
    /CHRONICLEX_BACKEND_READY_TIMEOUT_MS/,
  );
  assert.throws(
    () =>
      buildManagedBackendLaunchSpec({
        apiBaseUrl: DEFAULT_API_BASE_URL,
        dataRoot,
        env: testEnv({ [BACKEND_COMMAND_ENV]: "   " }),
      }),
    /CHRONICLEX_BACKEND_COMMAND/,
  );
});

test("dev navigation checks exact local origin instead of string prefixes", () => {
  const boundary = {
    devServerUrl: "http://127.0.0.1:5173",
    distDirectory: path.join(frontendRoot, "dist"),
  };

  assert.equal(isAllowedAppNavigation("http://127.0.0.1:5173/src/main.tsx", boundary), true);
  assert.equal(isAllowedAppNavigation("http://127.0.0.1:5173.evil.test/src/main.tsx", boundary), false);
  assert.equal(isAllowedAppNavigation("http://localhost:5173/src/main.tsx", boundary), false);
  assert.equal(isAllowedAppNavigation("https://127.0.0.1:5173/src/main.tsx", boundary), false);
});

test("packaged navigation is limited to the built dist directory", () => {
  const distDirectory = path.join(frontendRoot, "dist");
  const boundary = { distDirectory };

  assert.equal(
    isAllowedAppNavigation(pathToFileURL(path.join(distDirectory, "index.html")).href, boundary),
    true,
  );
  assert.equal(
    isAllowedAppNavigation(pathToFileURL(path.join(distDirectory, "assets", "index.js")).href, boundary),
    true,
  );
  assert.equal(
    isAllowedAppNavigation(pathToFileURL(path.join(frontendRoot, "package.json")).href, boundary),
    false,
  );
  assert.equal(isAllowedAppNavigation("https://example.com", boundary), false);
});

test("source main process resolves renderer dist beside dist-electron", () => {
  const electronMainDirectory = path.join(frontendRoot, "dist-electron", "electron");
  assert.equal(resolveRendererDistDirectory(electronMainDirectory), path.join(frontendRoot, "dist"));
});

test("packaged main process resolves renderer dist from app path", () => {
  const packagedAppPath = path.win32.join("E:\\", "颜ai", "release", "ChronicleX", "resources", "app");
  const electronMainDirectory = path.win32.join(packagedAppPath, "dist-electron", "electron");

  assert.equal(
    resolveRendererDistDirectory({
      electronMainDirectory,
      appPath: packagedAppPath,
      isPackaged: true,
    }),
    path.win32.join(packagedAppPath, "dist"),
  );
});

test("packaged launcher can override renderer dist for non-ASCII package paths", () => {
  const packagedAppPath = path.win32.join("E:\\", "棰渁i", "release", "ChronicleX", "resources", "app");
  const launcherDistPath = path.win32.join("E:\\", "颜ai", "release", "ChronicleX", "resources", "app", "dist");
  const electronMainDirectory = path.win32.join(packagedAppPath, "dist-electron", "electron");

  assert.equal(RENDERER_DIST_DIR_ENV, "CHRONICLEX_RENDERER_DIST_DIR");
  assert.equal(ELECTRON_MAIN_DIR_ENV, "CHRONICLEX_ELECTRON_MAIN_DIR");
  assert.equal(
    resolveRendererDistDirectory({
      electronMainDirectory,
      appPath: packagedAppPath,
      isPackaged: true,
      env: { [RENDERER_DIST_DIR_ENV]: launcherDistPath },
    }),
    launcherDistPath,
  );
});

test("denied navigations are opened externally only for http(s) URLs", () => {
  assert.equal(isExternalHttpNavigation("https://example.com"), true);
  assert.equal(isExternalHttpNavigation("http://example.com"), true);
  assert.equal(isExternalHttpNavigation("file:///tmp/chroniclex.txt"), false);
  assert.equal(isExternalHttpNavigation("javascript:alert(1)"), false);
});

test("index document carries a restrictive packaged-app CSP", () => {
  const indexHtml = readFileSync(path.join(frontendRoot, "index.html"), "utf8");

  assert.match(indexHtml, /http-equiv="Content-Security-Policy"/);
  assert.match(indexHtml, /default-src 'self'/);
  assert.match(indexHtml, /object-src 'none'/);
  assert.match(indexHtml, /base-uri 'none'/);
  assert.match(indexHtml, /frame-ancestors 'none'/);
  assert.match(indexHtml, /http:\/\/127\.0\.0\.1:8000/);
  assert.match(indexHtml, /http:\/\/localhost:8000/);
  assert.match(indexHtml, /http:\/\/\[::1\]:8000/);
});

test("vite uses relative asset paths for file-loaded packaged renderer", () => {
  const viteConfig = readFileSync(path.join(frontendRoot, "vite.config.ts"), "utf8");

  assert.match(viteConfig, /base:\s*["']\.\//);
});

test("desktop readiness marker is explicit and machine-readable", () => {
  const readyFilePath = path.join(os.tmpdir(), "chroniclex-desktop-ready", "ready.json");
  const marker = buildDesktopReadinessMarker({
    loadedUrl: "file:///chroniclex/dist/index.html",
    rendererProbe: {
      documentTitle: "Chronicle X",
      headlineText: "Reconstruct your digital life from local evidence.",
      mainTextPreview: "Chronicle X Reconstruct your digital life from local evidence.",
      hasRootElement: true,
    },
    packaged: true,
    pid: 1234,
    now: new Date("2026-01-02T03:04:05.000Z"),
  });

  assert.equal(DESKTOP_READY_FILE_ENV, "CHRONICLEX_DESKTOP_READY_FILE");
  assert.equal(resolveDesktopReadyFile(""), undefined);
  assert.equal(resolveDesktopReadyFile("   "), undefined);
  assert.equal(resolveDesktopReadyFile(readyFilePath), path.resolve(readyFilePath));
  assert.deepEqual(marker, {
    status: "ready",
    loadedUrl: "file:///chroniclex/dist/index.html",
    rendererProbe: {
      documentTitle: "Chronicle X",
      headlineText: "Reconstruct your digital life from local evidence.",
      mainTextPreview: "Chronicle X Reconstruct your digital life from local evidence.",
      hasRootElement: true,
    },
    packaged: true,
    pid: 1234,
    timestampUtc: "2026-01-02T03:04:05.000Z",
  });

  writeDesktopReadyFile({ readyFilePath, marker });
  const writtenMarker = JSON.parse(readFileSync(readyFilePath, "utf8"));
  assert.deepEqual(writtenMarker, marker);
});

test("desktop readiness failures are explicit and machine-readable", () => {
  const marker = buildDesktopReadinessErrorMarker({
    message: "loadFile failed",
    packaged: true,
    pid: 5678,
    now: new Date("2026-01-02T03:04:05.000Z"),
  });

  assert.deepEqual(marker, {
    status: "error",
    message: "loadFile failed",
    packaged: true,
    pid: 5678,
    timestampUtc: "2026-01-02T03:04:05.000Z",
  });
});
