import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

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
