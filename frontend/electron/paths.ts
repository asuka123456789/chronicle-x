import path from "node:path";

export const RENDERER_DIST_DIR_ENV = "CHRONICLEX_RENDERER_DIST_DIR";
export const ELECTRON_MAIN_DIR_ENV = "CHRONICLEX_ELECTRON_MAIN_DIR";

export interface RendererDistDirectoryInput {
  readonly electronMainDirectory: string;
  readonly appPath?: string;
  readonly isPackaged?: boolean;
  readonly env?: NodeJS.ProcessEnv;
}

function isWindowsPath(pathValue: string): boolean {
  return /^[A-Za-z]:[\\/]/.test(pathValue) || pathValue.startsWith("\\\\");
}

function resolveNativeOrWindowsPath(pathValue: string): string {
  if (isWindowsPath(pathValue)) {
    return path.win32.resolve(pathValue);
  }
  return path.resolve(pathValue);
}

function resolveNativeOrWindowsChildPath(basePath: string, ...childSegments: string[]): string {
  if (isWindowsPath(basePath)) {
    return path.win32.resolve(basePath, ...childSegments);
  }
  return path.resolve(basePath, ...childSegments);
}

export function resolveRendererDistDirectory(
  input: string | RendererDistDirectoryInput,
): string {
  if (typeof input === "string") {
    return resolveNativeOrWindowsChildPath(input, "../../dist");
  }

  const configuredDistDirectory = input.env?.[RENDERER_DIST_DIR_ENV]?.trim();
  if (configuredDistDirectory) {
    return resolveNativeOrWindowsPath(configuredDistDirectory);
  }

  if (input.isPackaged && input.appPath) {
    return resolveNativeOrWindowsChildPath(input.appPath, "dist");
  }

  return resolveNativeOrWindowsChildPath(input.electronMainDirectory, "../../dist");
}
