import path from "node:path";

export function resolveRendererDistDirectory(electronMainDirectory: string): string {
  return path.resolve(electronMainDirectory, "../../dist");
}
