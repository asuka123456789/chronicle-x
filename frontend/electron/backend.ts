import { spawn, type ChildProcess } from "node:child_process";
import { createWriteStream, mkdirSync, type WriteStream } from "node:fs";
import http from "node:http";
import https from "node:https";
import path from "node:path";

import { resolveApiBaseUrl } from "./security.js";

export const BACKEND_MODE_ENV = "CHRONICLEX_DESKTOP_BACKEND_MODE";
export const BACKEND_COMMAND_ENV = "CHRONICLEX_BACKEND_COMMAND";
export const BACKEND_CWD_ENV = "CHRONICLEX_BACKEND_CWD";
export const BACKEND_RESOURCE_DIR_ENV = "CHRONICLEX_BACKEND_RESOURCE_DIR";
export const BACKEND_READY_TIMEOUT_MS_ENV = "CHRONICLEX_BACKEND_READY_TIMEOUT_MS";
export const DEFAULT_BACKEND_COMMAND = "python";
export const DEFAULT_BACKEND_READY_TIMEOUT_MS = 30_000;
export const BUNDLED_BACKEND_DIRECTORY = "backend";
export const BUNDLED_BACKEND_APP_DIRECTORY = "app";

export type BackendBootstrapMode = "external" | "managed";

export type BackendBootstrapOptions = {
  readonly env?: NodeJS.ProcessEnv;
  readonly dataRoot: string;
  readonly resourcesPath?: string;
  readonly platform?: NodeJS.Platform;
};

export type ExternalBackendBootstrapConfig = {
  readonly mode: "external";
  readonly apiBaseUrl: string;
};

export type ManagedBackendLaunchSpec = {
  readonly command: string;
  readonly args: readonly string[];
  readonly cwd: string;
  readonly env: NodeJS.ProcessEnv;
  readonly apiBaseUrl: string;
  readonly healthUrl: string;
  readonly dataRoot: string;
  readonly stdoutLog: string;
  readonly stderrLog: string;
  readonly readyTimeoutMs: number;
};

export type PackagedBackendRuntime = {
  readonly root: string;
  readonly command: string;
  readonly cwd: string;
};

export type ManagedBackendBootstrapConfig = {
  readonly mode: "managed";
  readonly apiBaseUrl: string;
  readonly launch: ManagedBackendLaunchSpec;
};

export type BackendBootstrapConfig =
  | ExternalBackendBootstrapConfig
  | ManagedBackendBootstrapConfig;

export type ManagedBackendProcess = {
  readonly child: ChildProcess;
  readonly stdoutLog: string;
  readonly stderrLog: string;
  stop: () => void;
};

export function resolveBackendBootstrapConfig({
  env = process.env,
  dataRoot,
  resourcesPath,
  platform = process.platform,
}: BackendBootstrapOptions): BackendBootstrapConfig {
  const apiBaseUrl = resolveApiBaseUrl(env.CHRONICLEX_API_BASE_URL);
  const mode = parseBackendMode(env[BACKEND_MODE_ENV]);

  if (mode === "external") {
    return { mode, apiBaseUrl };
  }

  return {
    mode,
    apiBaseUrl,
    launch: buildManagedBackendLaunchSpec({ apiBaseUrl, env, dataRoot, resourcesPath, platform }),
  };
}

export function buildManagedBackendLaunchSpec({
  apiBaseUrl,
  env = process.env,
  dataRoot,
  resourcesPath,
  platform = process.platform,
}: {
  readonly apiBaseUrl: string;
  readonly env?: NodeJS.ProcessEnv;
  readonly dataRoot: string;
  readonly resourcesPath?: string;
  readonly platform?: NodeJS.Platform;
}): ManagedBackendLaunchSpec {
  const parsedApiBaseUrl = new URL(apiBaseUrl);
  if (parsedApiBaseUrl.protocol !== "http:") {
    throw new Error("Managed Chronicle X backend startup requires an http loopback API origin");
  }
  if (!parsedApiBaseUrl.port) {
    throw new Error("Managed Chronicle X backend startup requires an explicit API port");
  }

  const packagedRuntime = resolvePackagedBackendRuntime({ env, resourcesPath, platform });
  const rawCommand = env[BACKEND_COMMAND_ENV];
  const command = rawCommand === undefined ? packagedRuntime?.command ?? DEFAULT_BACKEND_COMMAND : rawCommand.trim();
  if (command.trim() === "") {
    throw new Error(`${BACKEND_COMMAND_ENV} must not be blank`);
  }

  const resolvedDataRoot = path.resolve(env.CHRONICLEX_HOME?.trim() || dataRoot);
  const logDirectory = path.join(resolvedDataRoot, "logs");
  const bindHost = hostForBackendCli(parsedApiBaseUrl.hostname);
  const readyTimeoutMs = parseReadyTimeoutMs(env[BACKEND_READY_TIMEOUT_MS_ENV]);

  return {
    command,
    args: [
      "-m",
      "chroniclex.cli",
      "serve-api",
      "--host",
      bindHost,
      "--port",
      parsedApiBaseUrl.port,
    ],
    cwd: resolveManagedBackendCwd({ env, packagedRuntime }),
    env: {
      ...env,
      CHRONICLEX_HOME: resolvedDataRoot,
      CHRONICLEX_API_BIND_HOST: bindHost,
      CHRONICLEX_API_BASE_URL: apiBaseUrl,
    },
    apiBaseUrl,
    healthUrl: `${apiBaseUrl}/health`,
    dataRoot: resolvedDataRoot,
    stdoutLog: path.join(logDirectory, "desktop-backend.out.log"),
    stderrLog: path.join(logDirectory, "desktop-backend.err.log"),
    readyTimeoutMs,
  };
}

export function resolvePackagedBackendRuntime({
  env = process.env,
  resourcesPath,
  platform = process.platform,
}: {
  readonly env?: NodeJS.ProcessEnv;
  readonly resourcesPath?: string;
  readonly platform?: NodeJS.Platform;
}): PackagedBackendRuntime | undefined {
  const rawResourceRoot = env[BACKEND_RESOURCE_DIR_ENV]?.trim() || resourcesPath?.trim();
  if (!rawResourceRoot) {
    return undefined;
  }

  const root = path.resolve(rawResourceRoot, BUNDLED_BACKEND_DIRECTORY);
  return {
    root,
    command: resolveBundledPythonCommand({ backendRoot: root, platform }),
    cwd: path.join(root, BUNDLED_BACKEND_APP_DIRECTORY),
  };
}

export function startManagedBackend(spec: ManagedBackendLaunchSpec): ManagedBackendProcess {
  mkdirSync(path.dirname(spec.stdoutLog), { recursive: true });
  const stdout = createWriteStream(spec.stdoutLog, { flags: "a" });
  const stderr = createWriteStream(spec.stderrLog, { flags: "a" });
  const child = spawn(spec.command, spec.args, {
    cwd: spec.cwd,
    env: spec.env,
    stdio: ["ignore", "pipe", "pipe"],
    windowsHide: true,
  });

  child.stdout?.pipe(stdout);
  child.stderr?.pipe(stderr);

  return {
    child,
    stdoutLog: spec.stdoutLog,
    stderrLog: spec.stderrLog,
    stop: () => {
      if (!child.killed && child.exitCode === null) {
        child.kill();
      }
      closeStream(stdout);
      closeStream(stderr);
    },
  };
}

export async function waitForManagedBackendHealth(
  spec: ManagedBackendLaunchSpec,
  processHandle: Pick<ManagedBackendProcess, "child">,
): Promise<void> {
  const deadline = Date.now() + spec.readyTimeoutMs;
  while (Date.now() < deadline) {
    if (processHandle.child.exitCode !== null) {
      throw new Error(
        `Managed Chronicle X backend exited before becoming healthy; logs: ${spec.stdoutLog} ; ${spec.stderrLog}`,
      );
    }
    if (await requestHealth(spec.healthUrl)) {
      return;
    }
    await delay(250);
  }

  throw new Error(
    `Managed Chronicle X backend did not become healthy within ${spec.readyTimeoutMs}ms; logs: ${spec.stdoutLog} ; ${spec.stderrLog}`,
  );
}

function parseBackendMode(rawValue: string | undefined): BackendBootstrapMode {
  const normalized = rawValue?.trim().toLowerCase();
  if (normalized === undefined || normalized === "" || normalized === "external") {
    return "external";
  }
  if (normalized === "managed") {
    return "managed";
  }
  throw new Error(`${BACKEND_MODE_ENV} must be "external" or "managed"`);
}

function parseReadyTimeoutMs(rawValue: string | undefined): number {
  if (rawValue === undefined || rawValue.trim() === "") {
    return DEFAULT_BACKEND_READY_TIMEOUT_MS;
  }

  const value = Number(rawValue);
  if (!Number.isInteger(value) || value < 1) {
    throw new Error(`${BACKEND_READY_TIMEOUT_MS_ENV} must be a positive integer`);
  }
  return value;
}

function resolveManagedBackendCwd({
  env,
  packagedRuntime,
}: {
  readonly env: NodeJS.ProcessEnv;
  readonly packagedRuntime: PackagedBackendRuntime | undefined;
}): string {
  const rawCwd = env[BACKEND_CWD_ENV]?.trim();
  if (rawCwd) {
    return path.resolve(rawCwd);
  }
  return packagedRuntime?.cwd ?? process.cwd();
}

function resolveBundledPythonCommand({
  backendRoot,
  platform,
}: {
  readonly backendRoot: string;
  readonly platform: NodeJS.Platform;
}): string {
  if (platform === "win32") {
    return path.join(backendRoot, "python", "python.exe");
  }
  return path.join(backendRoot, "python", "bin", "python3");
}

function hostForBackendCli(hostname: string): string {
  const trimmed = hostname.trim();
  if (trimmed.startsWith("[") && trimmed.endsWith("]")) {
    return trimmed.slice(1, -1);
  }
  return trimmed;
}

function requestHealth(healthUrl: string): Promise<boolean> {
  return new Promise((resolve) => {
    const parsed = new URL(healthUrl);
    const client = parsed.protocol === "https:" ? https : http;
    const request = client.get(parsed, (response) => {
      response.resume();
      resolve(response.statusCode === 200);
    });

    request.setTimeout(1_000, () => {
      request.destroy();
      resolve(false);
    });
    request.on("error", () => {
      resolve(false);
    });
  });
}

function delay(milliseconds: number): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, milliseconds);
  });
}

function closeStream(stream: WriteStream): void {
  if (!stream.closed && !stream.destroyed) {
    stream.end();
  }
}
