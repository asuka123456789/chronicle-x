import { appendFileSync, mkdirSync, renameSync, writeFileSync } from "node:fs";
import path from "node:path";

export const DESKTOP_READY_FILE_ENV = "CHRONICLEX_DESKTOP_READY_FILE";

export interface DesktopRendererProbe {
  readonly documentTitle: string;
  readonly headlineText: string;
  readonly mainTextPreview: string;
  readonly hasRootElement: boolean;
}

export interface DesktopReadyMarker {
  readonly status: "ready";
  readonly loadedUrl: string;
  readonly rendererProbe: DesktopRendererProbe;
  readonly packaged: boolean;
  readonly pid: number;
  readonly timestampUtc: string;
}

export interface DesktopReadinessErrorMarker {
  readonly status: "error";
  readonly message: string;
  readonly packaged: boolean;
  readonly pid: number;
  readonly timestampUtc: string;
}

export type DesktopReadinessMarker = DesktopReadyMarker | DesktopReadinessErrorMarker;

export function resolveDesktopReadyFile(rawPath = process.env[DESKTOP_READY_FILE_ENV]): string | undefined {
  const trimmedPath = rawPath?.trim();
  if (!trimmedPath) {
    return undefined;
  }
  return path.resolve(trimmedPath);
}

export function buildDesktopReadinessMarker(input: {
  readonly loadedUrl: string;
  readonly rendererProbe: DesktopRendererProbe;
  readonly packaged: boolean;
  readonly pid?: number;
  readonly now?: Date;
}): DesktopReadyMarker {
  return {
    status: "ready",
    loadedUrl: input.loadedUrl,
    rendererProbe: input.rendererProbe,
    packaged: input.packaged,
    pid: input.pid ?? process.pid,
    timestampUtc: (input.now ?? new Date()).toISOString(),
  };
}

export function buildDesktopReadinessErrorMarker(input: {
  readonly message: string;
  readonly packaged: boolean;
  readonly pid?: number;
  readonly now?: Date;
}): DesktopReadinessErrorMarker {
  return {
    status: "error",
    message: input.message,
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

export function appendDesktopReadinessTrace(input: {
  readonly readyFilePath?: string;
  readonly message: string;
  readonly now?: Date;
}): void {
  if (!input.readyFilePath) {
    return;
  }

  const parentDirectory = path.dirname(input.readyFilePath);
  mkdirSync(parentDirectory, { recursive: true });
  appendFileSync(
    `${input.readyFilePath}.log`,
    `${JSON.stringify({
      message: input.message,
      pid: process.pid,
      timestampUtc: (input.now ?? new Date()).toISOString(),
    })}\n`,
    { encoding: "utf8" },
  );
}
