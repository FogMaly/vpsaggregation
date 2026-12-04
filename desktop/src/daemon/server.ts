import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import type { AddressInfo } from "node:net";
import type {
  AccountRegisterPayload,
  AutoBackupRule,
  AutoBackupRuleCreatePayload,
  CloudAddStartPayload,
  CredentialBundleImport,
  DriveCatalogState,
  ReceiverConfig,
  ReverseProviderConfigurePayload,
} from "../shared/types.js";
import type { FogNasDaemonManager } from "./manager.js";

function readJsonBody<T>(req: http.IncomingMessage): Promise<T> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = [];
    let total = 0;
    req.on("data", (buf: Buffer) => {
      total += buf.byteLength;
      if (total > 4 * 1024 * 1024) {
        req.destroy(new Error("Request body too large"));
        return;
      }
      chunks.push(buf);
    });
    req.on("error", reject);
    req.on("end", () => {
      const text = Buffer.concat(chunks).toString("utf8").trim();
      if (!text) {
        resolve({} as T);
        return;
      }
      try {
        resolve(JSON.parse(text) as T);
      } catch (err) {
        reject(new Error(`Invalid JSON body: ${(err as Error).message}`));
      }
    });
  });
}

function sendJson(res: http.ServerResponse, statusCode: number, data: unknown): void {
  const body = Buffer.from(JSON.stringify(data), "utf8");
  res.writeHead(statusCode, {
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": String(body.byteLength),
    "Cache-Control": "no-store",
  });
  res.end(body);
}

function constantTimeTokenMatch(supplied: string, expected: string): boolean {
  const a = Buffer.from(supplied, "utf8");
  const b = Buffer.from(expected, "utf8");
  if (a.length !== b.length) return false;
  return crypto.timingSafeEqual(a, b);
}

export interface StartedDaemonServer {
  server: http.Server;
  port: number;
  close: () => Promise<void>;
}

export async function startFogNasDaemonServer(opts: {
  manager: FogNasDaemonManager;
  port: number;
  authToken: string;
  onShutdownRequested?: () => void;
}): Promise<StartedDaemonServer> {
  const { manager, authToken, onShutdownRequested } = opts;

  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url || "/", "http://127.0.0.1");
    const method = (req.method || "GET").toUpperCase();

    // Unauthenticated health probe (non-sensitive status only, matches FogAgent pattern)
    if (method === "GET" && url.pathname === "/health") {
      sendJson(res, 200, manager.getHealth());
      return;
    }

    // Ephemeral single-file preview token stream (supports HTTP Range for <video>/<audio> scrubbing)
    if ((method === "GET" || method === "HEAD") && url.pathname === "/api/files/media") {
      const token = url.searchParams.get("token") || "";
      const media = manager.resolvePreviewMediaToken(token);
      if (!media) {
        sendJson(res, 403, { error: "Invalid or expired media preview token" });
        return;
      }
      const total = media.sizeBytes;
      const commonHeaders: Record<string, string> = {
        "Content-Type": media.mimeType,
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
      };
      const rangeHeader = typeof req.headers.range === "string" ? req.headers.range.trim() : "";
      if (rangeHeader && rangeHeader.startsWith("bytes=")) {
        const rangeSpec = rangeHeader.slice(6).split(",")[0]?.trim() || "";
        const [rawStart, rawEnd] = rangeSpec.split("-");
        let start = rawStart ? Number(rawStart) : NaN;
        let end = rawEnd ? Number(rawEnd) : NaN;
        if (Number.isNaN(start) && !Number.isNaN(end)) {
          start = Math.max(0, total - end);
          end = total - 1;
        } else if (!Number.isNaN(start) && Number.isNaN(end)) {
          end = total - 1;
        }
        if (Number.isNaN(start) || Number.isNaN(end) || start < 0 || start > end || end >= total) {
          res.writeHead(416, {
            ...commonHeaders,
            "Content-Range": `bytes */${total}`,
          });
          res.end();
          return;
        }
        const chunkLen = end - start + 1;
        res.writeHead(206, {
          ...commonHeaders,
          "Content-Range": `bytes ${start}-${end}/${total}`,
          "Content-Length": String(chunkLen),
        });
        if (method === "HEAD") {
          res.end();
          return;
        }
        const stream = fs.createReadStream(media.filePath, { start, end });
        res.on("close", () => stream.destroy());
        stream.on("error", () => {
          if (!res.writableEnded) res.end();
        });
        stream.pipe(res);
        return;
      }

      res.writeHead(200, {
        ...commonHeaders,
        "Content-Length": String(total),
      });
      if (method === "HEAD") {
        res.end();
        return;
      }
      const stream = fs.createReadStream(media.filePath);
      res.on("close", () => stream.destroy());
      stream.on("error", () => {
        if (!res.writableEnded) res.end();
      });
      stream.pipe(res);
      return;
    }

    // All other endpoints require local Bearer auth token
    const authHeader = req.headers.authorization || "";
    const supplied = authHeader.startsWith("Bearer ") ? authHeader.slice(7).trim() : "";
    if (!supplied || !constantTimeTokenMatch(supplied, authToken)) {
      sendJson(res, 401, { error: "Unauthorized daemon request" });
      return;
    }

    try {
      if (method === "GET" && url.pathname === "/api/state") {
        sendJson(res, 200, manager.getFullState());
        return;
      }

      if (method === "GET" && url.pathname === "/api/events") {
        res.writeHead(200, {
          "Content-Type": "text/event-stream; charset=utf-8",
          "Cache-Control": "no-cache, no-store",
          Connection: "keep-alive",
        });
        res.write(`event: snapshot\ndata: ${JSON.stringify(manager.getFullState())}\n\n`);
        const unsub = manager.subscribe((eventType, payload) => {
          if (!res.writableEnded) {
            res.write(`event: ${eventType}\ndata: ${JSON.stringify(payload)}\n\n`);
          }
        });
        const keepalive = setInterval(() => {
          if (!res.writableEnded) res.write(": keepalive\n\n");
        }, 20_000);
        req.on("close", () => {
          clearInterval(keepalive);
          unsub();
        });
        return;
      }

      if (method === "POST" && url.pathname === "/api/poll") {
        const result = await manager.pollOnce();
        sendJson(res, 200, result);
        return;
      }

      if (method === "POST" && url.pathname === "/api/heartbeat") {
        await manager.sendHeartbeat();
        sendJson(res, 200, manager.getHealth());
        return;
      }

      if (method === "POST" && url.pathname === "/api/pause") {
        const body = await readJsonBody<{ paused?: boolean }>(req);
        sendJson(res, 200, manager.setPaused(Boolean(body.paused)));
        return;
      }

      if (method === "POST" && url.pathname === "/api/settings") {
        const body = await readJsonBody<Partial<ReceiverConfig> & { providerCaPem?: string }>(req);
        sendJson(res, 200, manager.updateSettings(body));
        return;
      }

      if (method === "POST" && url.pathname === "/api/onboard/bundle") {
        const body = await readJsonBody<CredentialBundleImport>(req);
        const result = await manager.importCredentials(body);
        sendJson(res, 200, result);
        return;
      }

      if (method === "POST" && url.pathname === "/api/onboard/account") {
        const body = await readJsonBody<AccountRegisterPayload>(req);
        const result = await manager.registerWithAccount(body);
        sendJson(res, 200, result);
        return;
      }

      if (method === "POST" && url.pathname === "/api/nas/browse") {
        const body = await readJsonBody<{ path?: string }>(req);
        sendJson(res, 200, await manager.browseNasStorage(String(body.path ?? "")));
        return;
      }

      if (method === "POST" && url.pathname === "/api/workspace/sync") {
        const synced = await manager.syncCloudWorkspace();
        sendJson(res, 200, synced);
        return;
      }

      if (method === "POST" && url.pathname === "/api/drive/catalog") {
        const body = await readJsonBody<Partial<DriveCatalogState>>(req);
        sendJson(res, 200, manager.updateDriveCatalog(body));
        return;
      }

      if (method === "POST" && url.pathname === "/api/drive/organize") {
        const body = await readJsonBody<{ force?: boolean }>(req);
        sendJson(res, 200, manager.autoOrganizeDriveCatalog(body.force !== false));
        return;
      }

      if (method === "POST" && url.pathname === "/api/drive/vault/setup") {
        const body = await readJsonBody<{ passcode?: string; currentPasscode?: string }>(req);
        sendJson(res, 200, manager.setupVaultPasscode(String(body.passcode ?? ""), body.currentPasscode));
        return;
      }

      if (method === "POST" && url.pathname === "/api/drive/vault/verify") {
        const body = await readJsonBody<{ passcode?: string }>(req);
        try {
          sendJson(res, 200, manager.verifyVaultPasscode(String(body.passcode ?? "")));
        } catch (err) {
          sendJson(res, 403, { error: (err as Error).message });
        }
        return;
      }

      if (method === "POST" && url.pathname === "/api/backup/rules") {
        const body = await readJsonBody<AutoBackupRuleCreatePayload>(req);
        sendJson(res, 201, manager.addBackupRule(body));
        return;
      }

      if (method === "POST" && url.pathname === "/api/backup/rules/update") {
        const body = await readJsonBody<{
          id?: string;
          patch?: Partial<
            Pick<
              AutoBackupRule,
              "label" | "targetNodeId" | "targetFolderId" | "intervalMinutes" | "enabled" | "ignoreHidden" | "maxFileSizeMb"
            >
          >;
        }>(req);
        if (!body.id) {
          sendJson(res, 400, { error: "id is required" });
          return;
        }
        sendJson(res, 200, manager.updateBackupRule(body.id, body.patch ?? {}));
        return;
      }

      if (method === "POST" && url.pathname === "/api/backup/rules/delete") {
        const body = await readJsonBody<{ id?: string }>(req);
        if (!body.id) {
          sendJson(res, 400, { error: "id is required" });
          return;
        }
        sendJson(res, 200, manager.deleteBackupRule(body.id));
        return;
      }

      if (method === "POST" && url.pathname === "/api/backup/rules/scan") {
        const body = await readJsonBody<{ id?: string; dryRun?: boolean }>(req);
        if (!body.id) {
          sendJson(res, 400, { error: "id is required" });
          return;
        }
        sendJson(res, 200, manager.scanBackupRule(body.id, Boolean(body.dryRun)));
        return;
      }

      if (method === "POST" && url.pathname === "/api/uploads/plan-bundles") {
        const body = await readJsonBody<{ filePaths?: string[] }>(req);
        const preview = await manager.planUploadBundles(body.filePaths ?? []);
        sendJson(res, 200, preview);
        return;
      }

      if (method === "POST" && url.pathname === "/api/cloud-add/probe") {
        const body = await readJsonBody<{ urls?: string[] }>(req);
        const items = await manager.probeCloudAddUrls(body.urls ?? []);
        sendJson(res, 200, { items });
        return;
      }

      if (method === "POST" && url.pathname === "/api/cloud-add/start") {
        const body = await readJsonBody<CloudAddStartPayload>(req);
        const started = manager.startCloudAdd(body);
        sendJson(res, 202, started);
        return;
      }

      if (method === "POST" && url.pathname === "/api/files/preview-info") {
        const body = await readJsonBody<{ contentHash?: string }>(req);
        sendJson(res, 200, manager.getLocalPreviewInfo(String(body.contentHash ?? "")));
        return;
      }

      if (method === "GET" && url.pathname === "/api/external-nodes/readiness") {
        sendJson(res, 200, await manager.getExternalNodesReadiness());
        return;
      }

      if (method === "GET" && url.pathname === "/api/reverse-provider/status") {
        sendJson(res, 200, manager.getReverseProviderStatus());
        return;
      }

      if (method === "POST" && url.pathname === "/api/reverse-provider/keygen") {
        const body = await readJsonBody<{ force?: boolean }>(req);
        sendJson(res, 200, manager.generateReverseProviderKeypair(Boolean(body.force)));
        return;
      }

      if (method === "POST" && url.pathname === "/api/reverse-provider/configure") {
        const body = await readJsonBody<ReverseProviderConfigurePayload>(req);
        sendJson(res, 200, manager.configureReverseProvider(body));
        return;
      }

      if (method === "POST" && url.pathname === "/api/reverse-provider/toggle") {
        const body = await readJsonBody<{ enabled?: boolean }>(req);
        sendJson(res, 200, manager.setReverseProviderEnabled(Boolean(body.enabled)));
        return;
      }

      if (method === "POST" && url.pathname === "/api/workspace/dispatch") {
        const body = await readJsonBody<{ contentHash?: string; targetNodeId?: string }>(req);
        if (!body.contentHash) {
          sendJson(res, 400, { error: "contentHash is required" });
          return;
        }
        const dispatched = await manager.dispatchTransfer({
          contentHash: body.contentHash,
          targetNodeId: body.targetNodeId,
        });
        sendJson(res, 201, dispatched);
        return;
      }

      if (method === "POST" && url.pathname === "/api/uploads/start") {
        const body = await readJsonBody<{
          filePaths?: string[];
          targetNodeId?: string;
          targetFolderId?: string | null;
          concurrency?: number;
        }>(req);
        if (!Array.isArray(body.filePaths) || body.filePaths.length === 0) {
          sendJson(res, 400, { error: "filePaths is required" });
          return;
        }
        const started = manager.startUploads({
          filePaths: body.filePaths,
          targetNodeId: body.targetNodeId,
          targetFolderId: body.targetFolderId,
          concurrency: body.concurrency,
        });
        sendJson(res, 202, started);
        return;
      }

      if (method === "POST" && url.pathname === "/api/transfers/cancel") {
        const body = await readJsonBody<{ planId?: string }>(req);
        if (!body.planId) {
          sendJson(res, 400, { error: "planId is required" });
          return;
        }
        sendJson(res, 200, { ok: manager.cancelTransfer(body.planId) });
        return;
      }

      if (method === "POST" && url.pathname === "/api/shutdown") {
        sendJson(res, 200, { ok: true, shuttingDown: true });
        setTimeout(() => {
          onShutdownRequested?.();
        }, 50);
        return;
      }

      sendJson(res, 404, { error: `Unknown daemon route: ${method} ${url.pathname}` });
    } catch (err) {
      sendJson(res, 400, { error: (err as Error).message });
    }
  });

  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(opts.port, "127.0.0.1", () => {
      server.removeListener("error", reject);
      resolve();
    });
  });

  const addr = server.address() as AddressInfo;
  return {
    server,
    port: addr.port,
    close: async () => {
      await new Promise<void>((resolve) => server.close(() => resolve()));
    },
  };
}
