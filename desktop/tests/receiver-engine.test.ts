import fs from "node:fs";
import http from "node:http";
import type { AddressInfo } from "node:net";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { FogNasDaemonManager } from "../src/daemon/manager.js";
import { onboardWithAccountLogin, onboardWithCredentialBundle } from "../src/daemon/onboarding.js";
import { startFogNasDaemonServer } from "../src/daemon/server.js";
import { ReceiverStore } from "../src/daemon/store.js";
import { createDirectAgentPool, directJsonRequest } from "../src/engine/direct-http.js";
import { resolveUniqueOutputPath, sanitizeFilename } from "../src/engine/filename.js";

const cleanups: Array<() => Promise<void>> = [];

afterEach(async () => {
  while (cleanups.length > 0) {
    const fn = cleanups.pop()!;
    await fn();
  }
});

async function startHttpServer(
  handler: http.RequestListener,
): Promise<{ server: http.Server; baseUrl: string }> {
  const server = http.createServer(handler);
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", () => resolve()));
  const { port } = server.address() as AddressInfo;
  cleanups.push(async () => {
    await new Promise<void>((resolve) => server.close(() => resolve()));
  });
  return { server, baseUrl: `http://127.0.0.1:${port}` };
}

describe("filename sanitization & collision handling", () => {
  it("strips traversal, illegal chars, and guards Windows reserved names", () => {
    expect(sanitizeFilename("10.zip")).toBe("10.zip");
    expect(sanitizeFilename("../../etc/pikpak-10.zip")).toBe("pikpak-10.zip");
    expect(sanitizeFilename("F:\\sp\\pikpak\\10:bad*?.zip")).toBe("10_bad__.zip");
    expect(sanitizeFilename("CON.txt")).toBe("_CON.txt");
    expect(sanitizeFilename("..")).toBeNull();
  });

  it("preserves real filename and deduplicates colliding files", () => {
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "fognas-fn-"));
    cleanups.push(async () => fs.rmSync(tmp, { recursive: true, force: true }));

    const hash = `sha256:${"a".repeat(64)}`;
    const first = resolveUniqueOutputPath(tmp, "10.zip", hash, true);
    expect(first.fileName).toBe("10.zip");
    fs.writeFileSync(first.fullPath, "first");

    const second = resolveUniqueOutputPath(tmp, "10.zip", hash, true);
    expect(second.fileName).toBe("10 (1).zip");
  });
});

describe("dual-mode onboarding & standalone daemon server", () => {
  it("supports both credential bundle import and account auto-registration with Provider CA sync", async () => {
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "fognas-onboard-"));
    cleanups.push(async () => fs.rmSync(tmp, { recursive: true, force: true }));

    const fakeCa = "-----BEGIN CERTIFICATE-----\nMIIBFakeTestCA\n-----END CERTIFICATE-----\n";
    const control = await startHttpServer((req, res) => {
      const bufs: Buffer[] = [];
      req.on("data", (c: Buffer) => bufs.push(c));
      req.on("end", () => {
        const body = bufs.length ? JSON.parse(Buffer.concat(bufs).toString("utf8")) : {};
        if (req.url === "/api/nodes/self" && req.headers["x-node-token"] === "bundle-tok") {
          res.writeHead(200, { "Content-Type": "application/json" });
          res.end(JSON.stringify({ node_id: "fs-win-imported" }));
          return;
        }
        if (req.url === "/api/auth/login" && body.username === "admin") {
          res.writeHead(200, { "Content-Type": "application/json" });
          res.end(JSON.stringify({ access_token: "admin-jwt-123" }));
          return;
        }
        if (req.url === "/api/nodes/" && req.headers.authorization === "Bearer admin-jwt-123") {
          res.writeHead(201, { "Content-Type": "application/json" });
          // Real control plane NodeRegistrationResponse returns `access_token`
          res.end(JSON.stringify({ node_id: body.node_id, access_token: "issued-node-tok" }));
          return;
        }
        if (req.method === "PUT" && req.url === "/api/nodes/self/data-plane-status") {
          res.writeHead(200, { "Content-Type": "application/json" });
          res.end(JSON.stringify({ ok: true, consumer_verified_up: true, sequence: body.sequence }));
          return;
        }
        if (req.url === "/api/transfers/provider-ca") {
          res.writeHead(200, { "Content-Type": "application/json" });
          res.end(JSON.stringify({ ca_pem: fakeCa, sha256: "sha256:test" }));
          return;
        }
        res.writeHead(401);
        res.end();
      });
    });

    const store = new ReceiverStore(tmp);
    const pool = createDirectAgentPool();
    cleanups.push(async () => pool.destroyAll());

    // Mode A: Credential bundle import
    const bundleRes = await onboardWithCredentialBundle(store, pool, {
      controlUrl: control.baseUrl,
      nodeId: "fs-win-imported",
      nodeToken: "bundle-tok",
    });
    expect(bundleRes.config.nodeId).toBe("fs-win-imported");
    expect(bundleRes.caFetched).toBe(true);
    expect(fs.readFileSync(bundleRes.config.providerCaPath, "utf8")).toContain("BEGIN CERTIFICATE");

    // Mode B: Admin account login + auto device registration (with real `access_token` + anti-collision)
    const synologyAttempt = await onboardWithAccountLogin(store, pool, {
      controlUrl: control.baseUrl,
      username: "admin",
      password: "secret",
      deviceName: "fs-cn-synology-sa6400",
    });
    expect(synologyAttempt.config.nodeId).not.toBe("fs-cn-synology-sa6400");
    expect(synologyAttempt.config.nodeId).toMatch(/^fs-(win|mac|lin)-/);
    expect(synologyAttempt.config.nodeToken).toBe("issued-node-tok");

    const acctRes = await onboardWithAccountLogin(store, pool, {
      controlUrl: control.baseUrl,
      username: "admin",
      password: "secret",
      deviceName: "Office-Laptop",
    });
    expect(acctRes.config.nodeToken).toBe("issued-node-tok");
    expect(acctRes.config.nodeId).toContain("office-laptop");
    expect(acctRes.caFetched).toBe(true);

    // Daemon loopback server requires Bearer auth for /api/state and reports consumer data-plane status
    const manager = new FogNasDaemonManager(store, 0);
    expect(await manager.reportDataPlaneStatus()).toBe(true);
    const started = await startFogNasDaemonServer({
      manager,
      port: 0,
      authToken: "test-daemon-bearer-secret",
    });
    cleanups.push(async () => {
      await manager.shutdown();
      await started.close();
    });

    const healthRes = await directJsonRequest<{ ok: boolean; service: string }>(
      `http://127.0.0.1:${started.port}/health`,
      { pool },
    );
    expect(healthRes.data.ok).toBe(true);
    expect(healthRes.data.service).toBe("fognasd");

    await expect(
      directJsonRequest(`http://127.0.0.1:${started.port}/api/state`, { pool }),
    ).rejects.toThrow("401");

    const stateRes = await directJsonRequest<{ health: { nodeId: string } }>(
      `http://127.0.0.1:${started.port}/api/state`,
      { headers: { Authorization: "Bearer test-daemon-bearer-secret" }, pool },
    );
    expect(stateRes.data.health.nodeId).toBe(acctRes.config.nodeId);
  });

  it("syncs real desktop devices, files, traffic and rejects retired v1 remote dispatch & plan polling", async () => {
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "fognas-ws-"));
    cleanups.push(async () => fs.rmSync(tmp, { recursive: true, force: true }));

    const v1Hits: string[] = [];
    const contentHash = `sha256:${"c".repeat(64)}`;
    const control = await startHttpServer((req, res) => {
      const bufs: Buffer[] = [];
      req.on("data", (c: Buffer) => bufs.push(c));
      req.on("end", () => {
        if (req.url === "/api/desktop/devices") {
          res.writeHead(200, { "Content-Type": "application/json" });
          res.end(
            JSON.stringify([
              {
                node_id: "fs-cn-synology-sa6400",
                name: "群晖 SA6400",
                kind: "nas",
                online: true,
                is_current_device: false,
                is_default_target: true,
                storage_free_gb: 6144,
                storage_total_gb: 8192,
                last_seen_at: "实时在线",
              },
              {
                node_id: "fs-win-test",
                name: "Jimmy Windows",
                kind: "windows",
                online: true,
                is_current_device: true,
                is_default_target: false,
                last_seen_at: "当前设备",
              },
            ]),
          );
          return;
        }
        if (req.url?.startsWith("/api/desktop/files")) {
          res.writeHead(200, { "Content-Type": "application/json" });
          res.end(
            JSON.stringify([
              {
                content_hash: contentHash,
                file_name: "10.zip",
                size_bytes: 3_101_530_620,
                updated_at: "2026-12-01T15:09:30Z",
                stored_on_label: "群晖 SA6400",
                category: "archive",
                available: true,
              },
            ]),
          );
          return;
        }
        if (req.url?.startsWith("/api/desktop/traffic")) {
          res.writeHead(200, { "Content-Type": "application/json" });
          res.end(
            JSON.stringify({
              days: 7,
              total_bytes: 4 * 1024 ** 3,
              total_gb: 4.0,
              total_transfers: 2,
              avg_mbps: 85.67,
              online_devices: 2,
              total_devices: 2,
              daily: [{ date: "2026-12-01", label: "今日", bytes: 4 * 1024 ** 3, gb: 4.0, transfers: 2, avg_mbps: 85.67 }],
            }),
          );
          return;
        }
        if (req.method === "PUT" && req.url === "/api/nodes/self/data-plane-status") {
          res.writeHead(200, { "Content-Type": "application/json" });
          res.end(JSON.stringify({ ok: true }));
          return;
        }
        if (req.url === "/api/desktop/dispatch" || req.url?.startsWith("/api/transfers/plans")) {
          v1Hits.push(req.url);
          res.writeHead(410, { "Content-Type": "application/json" });
          res.end(JSON.stringify({ detail: "desktop_v1_disabled" }));
          return;
        }
        res.writeHead(404);
        res.end();
      });
    });

    const store = new ReceiverStore(tmp);
    store.saveConfig({
      ...store.defaultConfig(),
      controlUrl: control.baseUrl,
      nodeId: "fs-win-test",
      nodeToken: "tok-123",
    });
    const manager = new FogNasDaemonManager(store, 0);
    cleanups.push(async () => manager.shutdown());

    const synced = await manager.syncCloudWorkspace();
    expect(synced.devices.length).toBe(2);
    expect(synced.devices[0].name).toBe("群晖 SA6400");
    expect(synced.cloudFiles.length).toBe(1);
    expect(synced.cloudFiles[0].fileName).toBe("10.zip");
    expect(synced.traffic?.totalGb).toBe(4.0);

    await expect(
      manager.dispatchTransfer({
        contentHash,
        targetNodeId: "fs-cn-synology-sa6400",
      }),
    ).rejects.toThrow("旧版 v1 远程推送已下线");

    const polled = await manager.pollOnce();
    expect(polled.queued).toBe(0);
    expect(v1Hits).toEqual([]);
  });
});
