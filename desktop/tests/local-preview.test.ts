import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { FogNasDaemonManager } from "../src/daemon/manager.js";
import { startFogNasDaemonServer, type StartedDaemonServer } from "../src/daemon/server.js";
import { ReceiverStore } from "../src/daemon/store.js";

function httpRequest(
  port: number,
  reqPath: string,
  opts: { method?: string; headers?: Record<string, string>; body?: string } = {},
): Promise<{ status: number; headers: http.IncomingHttpHeaders; body: Buffer }> {
  return new Promise((resolve, reject) => {
    const req = http.request(
      {
        hostname: "127.0.0.1",
        port,
        path: reqPath,
        method: opts.method || "GET",
        headers: opts.headers,
      },
      (res) => {
        const chunks: Buffer[] = [];
        res.on("data", (c: Buffer) => chunks.push(c));
        res.on("end", () => {
          resolve({
            status: res.statusCode ?? 0,
            headers: res.headers,
            body: Buffer.concat(chunks),
          });
        });
      },
    );
    req.on("error", reject);
    if (opts.body) req.write(opts.body);
    req.end();
  });
}

describe("local file preview & file notes/tags persistence", () => {
  let tmpHome: string;
  let store: ReceiverStore;
  let manager: FogNasDaemonManager;
  let daemon: StartedDaemonServer;
  const authToken = "test-daemon-token-123456";
  const videoBytes = Buffer.from("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz".repeat(40), "utf8");
  let videoPath: string;
  let textPath: string;
  let bigTextPath: string;
  let svgPath: string;

  beforeAll(async () => {
    tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "fognas-preview-test-"));
    videoPath = path.join(tmpHome, "clip.mp4");
    textPath = path.join(tmpHome, "notes.md");
    bigTextPath = path.join(tmpHome, "big.log");
    svgPath = path.join(tmpHome, "vector.svg");

    fs.writeFileSync(videoPath, videoBytes);
    fs.writeFileSync(textPath, "# Hello FogNAS\nLine 2 中文预览", "utf8");
    fs.writeFileSync(bigTextPath, "A".repeat(160 * 1024), "utf8");
    fs.writeFileSync(svgPath, "<svg><script>alert(1)</script></svg>", "utf8");

    store = new ReceiverStore(tmpHome);
    store.appendHistory({
      planId: "p_video",
      requestId: "r_video",
      direction: "upload",
      fileName: "clip.mp4",
      savedPath: videoPath,
      contentHash: "sha256:videohash",
      actualHash: "sha256:videohash",
      sizeBytes: videoBytes.byteLength,
      durationMs: 1000,
      avgMbps: 20,
      status: "completed",
      completedAt: new Date().toISOString(),
      reassignedChunks: 0,
      hedgesWon: 0,
      providersUsed: {},
    });
    store.appendHistory({
      planId: "p_text",
      requestId: "r_text",
      direction: "download",
      fileName: "notes.md",
      savedPath: textPath,
      contentHash: "sha256:texthash",
      actualHash: "sha256:texthash",
      sizeBytes: 32,
      durationMs: 100,
      avgMbps: 5,
      status: "completed",
      completedAt: new Date().toISOString(),
      reassignedChunks: 0,
      hedgesWon: 0,
      providersUsed: {},
    });
    store.appendHistory({
      planId: "p_big",
      requestId: "r_big",
      direction: "download",
      fileName: "big.log",
      savedPath: bigTextPath,
      contentHash: "sha256:bighash",
      actualHash: "sha256:bighash",
      sizeBytes: 160 * 1024,
      durationMs: 100,
      avgMbps: 5,
      status: "completed",
      completedAt: new Date().toISOString(),
      reassignedChunks: 0,
      hedgesWon: 0,
      providersUsed: {},
    });
    store.appendHistory({
      planId: "p_svg",
      requestId: "r_svg",
      direction: "download",
      fileName: "vector.svg",
      savedPath: svgPath,
      contentHash: "sha256:svghash",
      actualHash: "sha256:svghash",
      sizeBytes: 36,
      durationMs: 100,
      avgMbps: 5,
      status: "completed",
      completedAt: new Date().toISOString(),
      reassignedChunks: 0,
      hedgesWon: 0,
      providersUsed: {},
    });

    manager = new FogNasDaemonManager(store, 0);
    daemon = await startFogNasDaemonServer({
      manager,
      port: 0,
      authToken,
    });
  });

  afterAll(async () => {
    await daemon.close();
    await manager.shutdown();
    fs.rmSync(tmpHome, { recursive: true, force: true });
  });

  it("persists fileNotes and fileTags safely in drive-catalog.json", () => {
    const state = manager.updateDriveCatalog({
      fileTags: { "sha256:videohash": ["精选", "待剪辑"] },
      fileNotes: { "sha256:videohash": "片头候选素材" },
    });
    expect(state.driveCatalog.fileTags?.["sha256:videohash"]).toEqual(["精选", "待剪辑"]);
    expect(state.driveCatalog.fileNotes?.["sha256:videohash"]).toBe("片头候选素材");

    const reloaded = store.loadDriveCatalog();
    expect(reloaded.fileTags?.["sha256:videohash"]).toEqual(["精选", "待剪辑"]);
    expect(reloaded.fileNotes?.["sha256:videohash"]).toBe("片头候选素材");
  });

  it("reads bounded UTF-8 text preview and rejects unlisted hashes or SVG inline rendering", () => {
    const missing = manager.getLocalPreviewInfo("sha256:unknown");
    expect(missing.available).toBe(false);
    expect(missing.reason).toBe("not_local");

    const svg = manager.getLocalPreviewInfo("sha256:svghash");
    expect(svg.available).toBe(false);
    expect(svg.reason).toBe("unsupported_type");

    const txt = manager.getLocalPreviewInfo("sha256:texthash");
    expect(txt.available).toBe(true);
    expect(txt.kind).toBe("text");
    expect(txt.truncated).toBe(false);
    expect(txt.textPreview).toContain("Hello FogNAS");

    const big = manager.getLocalPreviewInfo("sha256:bighash");
    expect(big.available).toBe(true);
    expect(big.kind).toBe("text");
    expect(big.truncated).toBe(true);
    expect(big.textPreview?.length).toBe(128 * 1024);
  });

  it("serves tokenized local video with HTTP 200 and 206 Range scrubbing while rejecting invalid tokens", async () => {
    const infoRes = await httpRequest(daemon.port, "/api/files/preview-info", {
      method: "POST",
      headers: {
        Authorization: `Bearer ${authToken}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ contentHash: "sha256:videohash" }),
    });
    expect(infoRes.status).toBe(200);
    const info = JSON.parse(infoRes.body.toString("utf8"));
    expect(info.available).toBe(true);
    expect(info.kind).toBe("video");
    expect(info.mimeType).toBe("video/mp4");
    expect(typeof info.mediaToken).toBe("string");
    expect(info.mediaToken.length).toBe(64);

    // Invalid token -> 403
    const badRes = await httpRequest(daemon.port, "/api/files/media?token=deadbeef");
    expect(badRes.status).toBe(403);

    // Full GET -> 200
    const fullRes = await httpRequest(daemon.port, `/api/files/media?token=${info.mediaToken}`);
    expect(fullRes.status).toBe(200);
    expect(fullRes.headers["x-content-type-options"]).toBe("nosniff");
    expect(fullRes.body.equals(videoBytes)).toBe(true);

    // Range GET -> 206 Partial Content
    const rangeRes = await httpRequest(daemon.port, `/api/files/media?token=${info.mediaToken}`, {
      headers: { Range: "bytes=10-29" },
    });
    expect(rangeRes.status).toBe(206);
    expect(rangeRes.headers["content-range"]).toBe(`bytes 10-29/${videoBytes.byteLength}`);
    expect(rangeRes.body.equals(videoBytes.subarray(10, 30))).toBe(true);
  });
});
