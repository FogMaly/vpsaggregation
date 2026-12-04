import path from "node:path";
import { clearDaemonStateIfOwned, generateAuthToken, writeDaemonState } from "./auth.js";
import { FogNasDaemonManager } from "./manager.js";
import { startFogNasDaemonServer } from "./server.js";
import { ReceiverStore, defaultDataHome } from "./store.js";
import { DAEMON_BUILD_HASH, DAEMON_VERSION } from "./version.js";

function parseFlag(args: string[], flag: string): string | undefined {
  const idx = args.indexOf(flag);
  if (idx >= 0 && idx + 1 < args.length) return args[idx + 1];
  const prefix = `${flag}=`;
  const eq = args.find((a) => a.startsWith(prefix));
  return eq ? eq.slice(prefix.length) : undefined;
}

async function main(): Promise<void> {
  const args = process.argv.slice(2);
  const homeRoot = path.resolve(parseFlag(args, "--home") ?? defaultDataHome());
  const port = Number(parseFlag(args, "--port") ?? process.env.FOGNAS_PORT ?? 14510);
  const authToken = generateAuthToken();

  const store = new ReceiverStore(homeRoot);
  const manager = new FogNasDaemonManager(store, port);

  let closing = false;
  const doShutdown = async () => {
    if (closing) return;
    closing = true;
    clearDaemonStateIfOwned(homeRoot, process.pid);
    await manager.shutdown();
    await started.close();
    process.exit(0);
  };

  const started = await startFogNasDaemonServer({
    manager,
    port,
    authToken,
    onShutdownRequested: () => void doShutdown(),
  });

  writeDaemonState(homeRoot, {
    pid: process.pid,
    port: started.port,
    authToken,
    version: DAEMON_VERSION,
    buildHash: DAEMON_BUILD_HASH,
    startedAt: new Date().toISOString(),
  });

  manager.start();

  process.on("SIGINT", () => void doShutdown());
  process.on("SIGTERM", () => void doShutdown());
}

void main().catch((err) => {
  console.error("[fognasd] fatal:", err);
  process.exit(1);
});
