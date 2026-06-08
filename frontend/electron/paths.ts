import path from "node:path";

export const RENDERER_DIST_DIR_ENV = "CHRONICLEX_RENDERER_DIST_DIR";
export const ELECTRON_MAIN_DIR_ENV = "CHRONICLEX_ELECTRON_MAIN_DIR";

export interface RendererDistDirectoryInput {
  readonly electronMainDirectory: string;
  readonly appPath?: string;
  readonly isPackaged?: boolean;
  readonly env?: NodeJS.ProcessEnv;
}

export function resolveRendererDistDirectory(
  input: string | RendererDistDirectoryInput,
): string {
  if (typeof input === "string") {
    return path.resolve(input, "../../dist");
  }

  const configuredDistDirectory = input.env?.[RENDERER_DIST_DIR_ENV]?.trim();
  if (configuredDistDirectory) {
    return path.resolve(configuredDistDirectory);
  }

  if (input.isPackaged && input.appPath) {
    return path.resolve(input.appPath, "dist");
  }

  return path.resolve(input.electronMainDirectory, "../../dist");
}
