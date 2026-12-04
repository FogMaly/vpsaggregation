import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

export interface DaemonStateFile {
  pid: number;
  port: number;
  authToken: string;
  version: string;
  buildHash: string;
  startedAt: string;
}

export function getDaemonStatePath(homeRoot: string): string {
  return path.join(homeRoot, "state", "daemon-state.json");
}

export function generateAuthToken(): string {
  return crypto.randomBytes(32).toString("hex");
}

export function readDaemonState(homeRoot: string): DaemonStateFile | null {
  const filePath = getDaemonStatePath(homeRoot);
  if (!fs.existsSync(filePath)) return null;
  try {
    const parsed = JSON.parse(fs.readFileSync(filePath, "utf8")) as Partial<DaemonStateFile>;
    if (
      typeof parsed.pid === "number" &&
      typeof parsed.port === "number" &&
      typeof parsed.authToken === "string" &&
      parsed.authToken.length >= 16
    ) {
      return {
        pid: parsed.pid,
        port: parsed.port,
        authToken: parsed.authToken,
        version: typeof parsed.version === "string" ? parsed.version : "0.1.0",
        buildHash: typeof parsed.buildHash === "string" ? parsed.buildHash : "dev",
        startedAt: typeof parsed.startedAt === "string" ? parsed.startedAt : new Date().toISOString(),
      };
    }
    return null;
  } catch {
    return null;
  }
}

export function writeDaemonState(homeRoot: string, state: DaemonStateFile): void {
  const filePath = getDaemonStatePath(homeRoot);
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  const tmp = `${filePath}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(state, null, 2), { encoding: "utf8", mode: 0o600 });
  fs.renameSync(tmp, filePath);
}

export function clearDaemonStateIfOwned(homeRoot: string, pid: number): void {
  const current = readDaemonState(homeRoot);
  if (current && current.pid === pid) {
    try {
      fs.rmSync(getDaemonStatePath(homeRoot), { force: true });
    } catch {
      // ignore
    }
  }
}
