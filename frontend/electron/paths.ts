import path from "node:path";

export const RENDERER_DIST_DIR_ENV = "CHRONICLEX_RENDERER_DIST_DIR";
export const ELECTRON_MAIN_DIR_ENV = "CHRONICLEX_ELECTRON_MAIN_DIR";

export interface RendererDistDirectoryInput {
  readonly electronMainDirectory: string;
  readonly appPath?: string;
  readonly isPackaged?: boolean;
  readonly env?: NodeJS.ProcessEnv;
}

function resolveNativeOrWindowsPath(pathValue: string): string {
  if (/^[A-Za-z]:[\\/]/.test(pathValue) || pathValue.startsWith("\\\\")) {
    return path.win32.resolve(pathValue);
  }
  return path.resolve(pathValue);
}

export function resolveRendererDistDirectory(
  input: string | RendererDistDirectoryInput,
): string {
  if (typeof input === "string") {
    return resolveNativeOrWindowsPath(path.join(input, "../../dist"));
  }

  const configuredDistDirectory = input.env?.[RENDERER_DIST_DIR_ENV]?.trim();
  if (configuredDistDirectory) {
    return resolveNativeOrWindowsPath(configuredDistDirectory);
  }

  if (input.isPackaged && input.appPath) {
    return resolveNativeOrWindowsPath(path.join(input.appPath, "dist"));
  }

  return resolveNativeOrWindowsPath(path.join(input.electronMainDirectory, "../../dist"));
}
