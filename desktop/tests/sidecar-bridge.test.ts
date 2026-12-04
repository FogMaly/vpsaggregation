import fs from "node:fs";
import http from "node:http";
import type { AddressInfo } from "node:net";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { FogNasSidecarBridge, resolveSidecarBinaryPath } from "../src/engine/sidecar-bridge.js";

const cleanups: Array<() => Promise<void>> = [];

afterEach(async () => {
  while (cleanups.length > 0) {
    const fn = cleanups.pop()!;
    await fn();
  }
});

describe("Rust fognas-sidecar bridge integration", () => {
  it("spawns real compiled fognas-sidecar, checks health, previews FGMB bundles, and uploads batch", async () => {
    const bin = resolveSidecarBinaryPath();
    if (!bin) {
      // Skip cleanly only if Rust binary has not been built in this environment
      return;
    }

    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "fognas-sc-bridge-"));
    cleanups.push(async () => fs.rmSync(tmp, { recursive: true, force: true }));

    const bigFile = path.join(tmp, "video.bin");
    fs.writeFileSync(bigFile, Buffer.alloc(3 * 1024 * 1024, 0x33));
    const smallA = path.join(tmp, "doc-a.txt");
    fs.writeFileSync(smallA, "FogNAS Rust sidecar micro-bundle test\n".repeat(100));
    const smallB = path.join(tmp, "doc-b.json");
    fs.writeFileSync(smallB, JSON.stringify({ ok: true, engine: "rust" }).repeat(80));

    // Mock relay-v2 control plane + relay provider: accepts every chunk PUT and reports each
    // session landed once all of its chunks arrived. The retired v1 upload API must stay unused.
    const uploadedNames: string[] = [];
    let completedCount = 0;
    let v1Calls = 0;
    const sessions = new Map<string, { total: number; got: Set<number>; landed: boolean }>();
    let port = 0;
    const server = http.createServer((req, res) => {
      const bufs: Buffer[] = [];
      req.on("data", (c: Buffer) => bufs.push(c));
      req.on("end", () => {
        const url = req.url || "";
        const json = (code: number, body: unknown) => {
          res.writeHead(code, { "Content-Type": "application/json" });
          res.end(JSON.stringify(body));
        };
        if (url.startsWith("/api/desktop/uploads/")) {
          v1Calls += 1;
          json(410, { detail: "desktop_upload_v1_disabled" });
          return;
        }
        if (req.method === "POST" && url === "/api/desktop/relay-v2/init") {
          const body = JSON.parse(Buffer.concat(bufs).toString("utf8")) as {
            file_name: string;
            size_bytes: number;
            content_hash: string;
            target_node_id: string;
          };
          uploadedNames.push(body.file_name);
          const tid = `r2_test_${uploadedNames.length}`;
          const chunkSize = 1024 * 1024;
          const total = Math.max(1, Math.ceil(body.size_bytes / chunkSize));
          sessions.set(tid, { total, got: new Set(), landed: false });
          json(201, {
            transfer_id: tid,
            mode: "relay_v2",
            file_name: body.file_name,
            size_bytes: body.size_bytes,
            content_hash: body.content_hash,
            chunk_size: chunkSize,
            total_chunks: total,
            target_node_id: body.target_node_id,
            status: "streaming",
            relay_chunk_ttl_seconds: 3600,
            providers: [
              {
                provider_id: "p-test",
                put_url_template: `http://127.0.0.1:${port}/relay/${tid}/chunks/{chunk_index}`,
                relay_put_token: "put-tok",
              },
            ],
            chunk_routes: Array.from({ length: total }, (_, i) => ({
              chunk_index: i,
              offset: i * chunkSize,
              length: Math.min(chunkSize, body.size_bytes - i * chunkSize),
              provider_ids: ["p-test"],
            })),
          });
          return;
        }
        const put = /^\/relay\/([^/]+)\/chunks\/(\d+)$/.exec(url);
        if (req.method === "PUT" && put) {
          const sess = sessions.get(decodeURIComponent(put[1]));
          sess?.got.add(Number(put[2]));
          if (sess && !sess.landed && sess.got.size === sess.total) {
            sess.landed = true;
            completedCount += 1;
          }
          json(200, { ok: true });
          return;
        }
        const stat = /^\/api\/desktop\/relay-v2\/([^/]+)$/.exec(url);
        if (req.method === "GET" && stat) {
          const sess = sessions.get(decodeURIComponent(stat[1]));
          if (!sess) {
            json(404, { detail: "Relay v2 session not found" });
            return;
          }
          json(200, { transfer_id: decodeURIComponent(stat[1]), status: sess.landed ? "landed" : "streaming" });
          return;
        }
        res.writeHead(404);
        res.end();
      });
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", () => resolve()));
    port = (server.address() as AddressInfo).port;
    cleanups.push(async () => {
      await new Promise<void>((resolve) => server.close(() => resolve()));
    });

    const bridge = new FogNasSidecarBridge(bin);
    cleanups.push(async () => bridge.stop());

    expect(bridge.isAvailable()).toBe(true);
    const health = await bridge.health();
    expect(health.ok).toBe(true);
    expect(health.engine).toBe("fognas-sidecar-rs");

    const fileSpecs = [
      { local_path: bigFile, rel_path: "video.bin" },
      { local_path: smallA, rel_path: "notes/doc-a.txt" },
      { local_path: smallB, rel_path: "notes/doc-b.json" },
    ];
    const preview = await bridge.planBundles(fileSpecs);
    expect(preview.bundle_count).toBe(1);
    expect(preview.bundled_file_count).toBe(2);
    expect(preview.standalone_file_count).toBe(1);

    const results = await bridge.uploadBatch({
      control_url: `http://127.0.0.1:${port}`,
      node_token: "test-node-tok",
      target_node_id: "fs-cn-synology-sa6400",
      enable_micro_bundles: true,
      max_concurrent_uploads: 3,
      chunk_concurrency_per_file: 2,
      files: fileSpecs,
    });
    expect(results).toHaveLength(2);
    expect(results.every((r) => r.status === "completed")).toBe(true);
    expect(results.some((r) => r.is_micro_bundle && r.bundled_file_count === 2)).toBe(true);
    expect(completedCount).toBe(2);
    expect(uploadedNames.some((n) => n.endsWith(".fgmb"))).toBe(true);
    expect(uploadedNames).toContain("video.bin");
    expect(results.every((r) => r.mode === "relay_v2")).toBe(true);
    expect(v1Calls).toBe(0);
  });

  it("fetchFile reports the control plane's refusal (NAS receiver offline) as a failed download", async () => {
    const bin = resolveSidecarBinaryPath();
    if (!bin) return;

    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "fognas-sc-fetch-"));
    cleanups.push(async () => fs.rmSync(tmp, { recursive: true, force: true }));
    const seen: string[] = [];
    const server = http.createServer((req, res) => {
      req.resume();
      req.on("end", () => {
        const url = (req.url || "").split("?")[0];
        seen.push(`${req.method} ${url}`);
        res.setHeader("content-type", "application/json");
        if (req.method === "GET" && url === "/api/desktop/relay-v2/pending") {
          res.end("[]");
        } else if (req.method === "POST" && url === "/api/desktop/relay-v2/fetch") {
          res.statusCode = 409;
          res.end(JSON.stringify({ detail: "source_relay_v2_offline" }));
        } else {
          res.statusCode = 404;
          res.end("{}");
        }
      });
    });
    await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
    cleanups.push(async () => new Promise<void>((r) => server.close(() => r())));
    const port = (server.address() as AddressInfo).port;

    const bridge = new FogNasSidecarBridge(bin);
    cleanups.push(async () => bridge.stop());
    const snap = await bridge.fetchFile({
      control_url: `http://127.0.0.1:${port}`,
      node_id: "fs-win-test",
      node_token: "test-node-tok",
      content_hash: `sha256:${"ab".repeat(32)}`,
      output_dir: tmp,
    });
    expect(snap.status).toBe("failed");
    expect(snap.error).toContain("source_relay_v2_offline");
    // Heartbeat first (so the control plane accepts this device as a receiver), then the request
    expect(seen.slice(0, 2)).toEqual(["GET /api/desktop/relay-v2/pending", "POST /api/desktop/relay-v2/fetch"]);
    expect((await bridge.listFetches()).map((f) => f.task_id)).toContain(snap.task_id);
    expect(fs.readdirSync(tmp)).toEqual([]);
  });

  it("abort() kills the running sidecar but a later call restarts it", async () => {
    const bin = resolveSidecarBinaryPath();
    if (!bin) return;

    const bridge = new FogNasSidecarBridge(bin);
    cleanups.push(async () => bridge.stop());

    const first = await bridge.ensureStarted();
    expect((await bridge.health()).ok).toBe(true);

    await bridge.abort();
    expect(bridge.isAvailable()).toBe(true);

    const second = await bridge.ensureStarted();
    // Fresh process => fresh per-session token
    expect(second.token).not.toBe(first.token);
    expect((await bridge.health()).ok).toBe(true);
  });
});
