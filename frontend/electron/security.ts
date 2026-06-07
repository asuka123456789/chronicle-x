import { isIP } from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type { BrowserWindowConstructorOptions } from "electron";

export const SELECT_DIRECTORY_CHANNEL = "chroniclex:select-directory";
export const DEFAULT_API_BASE_URL = "http://127.0.0.1:8000";

export const SECURE_WEB_PREFERENCES = {
  nodeIntegration: false,
  contextIsolation: true,
  sandbox: true,
} as const satisfies Required<
  Pick<
    NonNullable<BrowserWindowConstructorOptions["webPreferences"]>,
    "nodeIntegration" | "contextIsolation" | "sandbox"
  >
>;

export type NavigationBoundary = {
  readonly devServerUrl?: string;
  readonly distDirectory: string;
};

export function resolveApiBaseUrl(rawValue = process.env.CHRONICLEX_API_BASE_URL): string {
  if (rawValue === undefined || rawValue.trim() === "") {
    return DEFAULT_API_BASE_URL;
  }
  return normalizeLoopbackHttpOrigin(rawValue, "CHRONICLEX_API_BASE_URL");
}

export function normalizeLoopbackHttpOrigin(value: string, settingName: string): string {
  let parsed: URL;
  try {
    parsed = new URL(value.trim());
  } catch (error) {
    throw new Error(`${settingName} must be an explicit loopback http(s) origin`, {
      cause: error,
    });
  }

  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error(`${settingName} must use http or https`);
  }
  if (parsed.username || parsed.password) {
    throw new Error(`${settingName} must not include credentials`);
  }
  if (parsed.pathname !== "/" || parsed.search || parsed.hash) {
    throw new Error(`${settingName} must not include a path, query, or fragment`);
  }
  if (!isLoopbackHost(parsed.hostname)) {
    throw new Error(`${settingName} must use a loopback host`);
  }

  return parsed.origin;
}

export function isAllowedAppNavigation(
  targetUrl: string,
  boundary: NavigationBoundary,
): boolean {
  let target: URL;
  try {
    target = new URL(targetUrl);
  } catch {
    return false;
  }

  if (boundary.devServerUrl !== undefined) {
    let devOrigin: string;
    try {
      devOrigin = normalizeLoopbackHttpOrigin(boundary.devServerUrl, "VITE_DEV_SERVER_URL");
    } catch {
      return false;
    }
    return target.origin === devOrigin;
  }

  if (target.protocol !== "file:") {
    return false;
  }

  try {
    const targetPath = path.resolve(fileURLToPath(target));
    const distPath = path.resolve(boundary.distDirectory);
    const relativePath = path.relative(distPath, targetPath);
    return (
      relativePath === "" ||
      (!relativePath.startsWith(`..${path.sep}`) &&
        relativePath !== ".." &&
        !path.isAbsolute(relativePath))
    );
  } catch {
    return false;
  }
}

export function isExternalHttpNavigation(targetUrl: string): boolean {
  try {
    const target = new URL(targetUrl);
    return target.protocol === "http:" || target.protocol === "https:";
  } catch {
    return false;
  }
}

export function denyPermissionRequest(callback: (permissionGranted: boolean) => void): void {
  callback(false);
}

export function isLoopbackHost(hostname: string): boolean {
  const normalized = stripIpv6Brackets(hostname).toLowerCase();
  if (normalized === "localhost") {
    return true;
  }
  if (isIP(normalized) === 4) {
    return normalized.startsWith("127.");
  }
  if (isIP(normalized) === 6) {
    return normalized === "::1" || normalized === "0:0:0:0:0:0:0:1";
  }
  return false;
}

function stripIpv6Brackets(hostname: string): string {
  const trimmed = hostname.trim();
  if (trimmed.startsWith("[") && trimmed.endsWith("]")) {
    return trimmed.slice(1, -1);
  }
  return trimmed;
}
