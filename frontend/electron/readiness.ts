import { mkdirSync, renameSync, writeFileSync } from "node:fs";
import path from "node:path";

export const DESKTOP_READY_FILE_ENV = "CHRONICLEX_DESKTOP_READY_FILE";

export interface DesktopReadinessMarker {
  readonly status: "ready";
  readonly loadedUrl: string;
  readonly packaged: boolean;
  readonly pid: number;
  readonly timestampUtc: string;
}

export function resolveDesktopReadyFile(rawPath = process.env[DESKTOP_READY_FILE_ENV]): string | undefined {
  const trimmedPath = rawPath?.trim();
  if (!trimmedPath) {
    return undefined;
  }
  return path.resolve(trimmedPath);
}

export function buildDesktopReadinessMarker(input: {
  readonly loadedUrl: string;
  readonly packaged: boolean;
  readonly pid?: number;
  readonly now?: Date;
}): DesktopReadinessMarker {
  return {
    status: "ready",
    loadedUrl: input.loadedUrl,
    packaged: input.packaged,
    pid: input.pid ?? process.pid,
    timestampUtc: (input.now ?? new Date()).toISOString(),
  };
}

export function writeDesktopReadyFile(input: {
  readonly readyFilePath?: string;
  readonly marker: DesktopReadinessMarker;
}): void {
  if (!input.readyFilePath) {
    return;
  }

  const parentDirectory = path.dirname(input.readyFilePath);
  mkdirSync(parentDirectory, { recursive: true });
  const temporaryPath = `${input.readyFilePath}.${process.pid}.tmp`;
  writeFileSync(temporaryPath, `${JSON.stringify(input.marker, null, 2)}\n`, { encoding: "utf8" });
  renameSync(temporaryPath, input.readyFilePath);
}
