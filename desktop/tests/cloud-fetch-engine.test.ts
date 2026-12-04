import fs from "node:fs";
import http from "node:http";
import type { AddressInfo } from "node:net";
import os from "node:os";
import path from "node:path";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import {
  downloadRemoteUrlToFile,
  extractFilenameFromHeadersAndUrl,
  parseUrlList,
  probeRemoteUrl,
  validateHttpUrl,
} from "../src/engine/cloud-fetch-engine.js";

describe("cloud-fetch-engine helpers", () => {
  it("parses and deduplicates multi-line URL input", () => {
    const urls = parseUrlList("  https://a.test/1.zip \n\n https://b.test/2.mp4\r\nhttps://a.test/1.zip ");
    expect(urls).toEqual(["https://a.test/1.zip", "https://b.test/2.mp4"]);
  });

  it("allows only http and https protocols", () => {
    expect(validateHttpUrl("https://example.com/a.bin").protocol).toBe("https:");
    expect(validateHttpUrl("http://127.0.0.1:8080/f.txt").protocol).toBe("http:");
    expect(() => validateHttpUrl("file:///C:/Windows/win.ini")).toThrow(/HTTP/);
    expect(() => validateHttpUrl("ftp://example.com/a.zip")).toThrow(/HTTP/);
    expect(() => validateHttpUrl("javascript:alert(1)")).toThrow(/HTTP/);
    expect(() => validateHttpUrl("not-a-url")).toThrow(/无效/);
  });

  it("extracts and sanitizes filenames from Content-Disposition, URL path, and MIME type", () => {
    expect(
      extractFilenameFromHeadersAndUrl(
        `attachment; filename*=UTF-8''%E6%B5%8B%E8%AF%95%E8%A7%86%E9%A2%91.mp4`,
        "https://cdn.test/dl?id=1",
      ),
    ).toBe("测试视频.mp4");

    expect(
      extractFilenameFromHeadersAndUrl(
        `attachment; filename="../../evil:name?.zip"`,
        "https://cdn.test/dl",
      ),
    ).toBe("evil_name_.zip");

    expect(
      extractFilenameFromHeadersAndUrl(undefined, "https://cdn.test/files/report", "application/pdf"),
    ).toBe("report.pdf");
  });
});

describe("cloud-fetch-engine HTTP probe & download", () => {
  let server: http.Server;
  let baseUrl: string;
  let tmpDir: string;
  const payload = Buffer.from("FogNAS CloudAdd real streaming payload 1234567890!".repeat(120), "utf8");

  beforeAll(async () => {
    tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "fognas-cloudadd-test-"));
    server = http.createServer((req, res) => {
      const u = req.url || "/";
      if (u === "/direct.bin") {
        res.writeHead(200, {
          "Content-Type": "application/octet-stream",
          "Content-Length": String(payload.byteLength),
          "Accept-Ranges": "bytes",
          "Content-Disposition": `attachment; filename="sample-pack.bin"`,
        });
        if (req.method === "HEAD") {
          res.end();
        } else {
          res.end(payload);
        }
        return;
      }

      if (u === "/redirect-no-head") {
        res.writeHead(302, { Location: "/no-head-target" });
        res.end();
        return;
      }

      if (u === "/no-head-target") {
        if (req.method === "HEAD") {
          res.writeHead(405);
          res.end();
          return;
        }
        const isSingleByte = req.headers.range === "bytes=0-0";
        if (isSingleByte) {
          res.writeHead(206, {
            "Content-Type": "application/zip",
            "Content-Range": `bytes 0-0/${payload.byteLength}`,
            "Content-Length": "1",
            "Accept-Ranges": "bytes",
          });
          res.end(payload.subarray(0, 1));
          return;
        }
        res.writeHead(200, {
          "Content-Type": "application/zip",
          "Content-Length": String(payload.byteLength),
        });
        res.end(payload);
        return;
      }

      if (u === "/login-page") {
        const html = "<html><body>Sign in required</body></html>";
        res.writeHead(200, {
          "Content-Type": "text/html; charset=utf-8",
          "Content-Length": String(Buffer.byteLength(html)),
        });
        res.end(req.method === "HEAD" ? undefined : html);
        return;
      }

      if (u === "/slow-stream") {
        res.writeHead(200, {
          "Content-Type": "application/octet-stream",
          "Content-Length": String(10 * 1024 * 1024),
        });
        res.write(Buffer.alloc(4096, 0x41));
        const timer = setInterval(() => {
          if (res.writableEnded || res.destroyed) {
            clearInterval(timer);
            return;
          }
          res.write(Buffer.alloc(4096, 0x41));
        }, 50);
        res.on("close", () => clearInterval(timer));
        return;
      }

      res.writeHead(404);
      res.end("Not Found");
    });

    await new Promise<void>((resolve) => {
      server.listen(0, "127.0.0.1", () => resolve());
    });
    const addr = server.address() as AddressInfo;
    baseUrl = `http://127.0.0.1:${addr.port}`;
  });

  afterAll(async () => {
    await new Promise<void>((resolve) => server.close(() => resolve()));
    fs.rmSync(tmpDir, { recursive: true, force: true });
  });

  it("probes direct HEAD links with filename, size, and range support", async () => {
    const item = await probeRemoteUrl(`${baseUrl}/direct.bin`);
    expect(item.ok).toBe(true);
    expect(item.fileName).toBe("sample-pack.bin");
    expect(item.sizeBytes).toBe(payload.byteLength);
    expect(item.supportsRange).toBe(true);
    expect(item.isHtmlWarning).toBe(false);
  });

  it("follows redirects and falls back to 1-byte Range GET when HEAD returns 405", async () => {
    const item = await probeRemoteUrl(`${baseUrl}/redirect-no-head`);
    expect(item.ok).toBe(true);
    expect(item.finalUrl).toBe(`${baseUrl}/no-head-target`);
    expect(item.fileName).toBe("no-head-target.zip");
    expect(item.sizeBytes).toBe(payload.byteLength);
    expect(item.supportsRange).toBe(true);
  });

  it("warns when a URL returns text/html", async () => {
    const item = await probeRemoteUrl(`${baseUrl}/login-page`);
    expect(item.ok).toBe(true);
    expect(item.isHtmlWarning).toBe(true);
  });

  it("downloads full remote file cleanly and reports progress", async () => {
    const seenProgress: number[] = [];
    const ctrl = new AbortController();
    const res = await downloadRemoteUrlToFile({
      url: `${baseUrl}/direct.bin`,
      destDir: tmpDir,
      preferredFileName: "custom-output.bin",
      signal: ctrl.signal,
      onProgress: (p) => seenProgress.push(p.downloadedBytes),
    });

    expect(res.fileName).toBe("custom-output.bin");
    expect(res.totalBytes).toBe(payload.byteLength);
    expect(fs.readFileSync(res.filePath).equals(payload)).toBe(true);
    expect(seenProgress[seenProgress.length - 1]).toBe(payload.byteLength);
  });

  it("cleans up partial file when download is aborted", async () => {
    const abortDir = path.join(tmpDir, "aborted");
    const ctrl = new AbortController();
    setTimeout(() => ctrl.abort(), 80);

    await expect(
      downloadRemoteUrlToFile({
        url: `${baseUrl}/slow-stream`,
        destDir: abortDir,
        preferredFileName: "cancelled.bin",
        signal: ctrl.signal,
      }),
    ).rejects.toThrow(/aborted/);

    const leftovers = fs.existsSync(abortDir) ? fs.readdirSync(abortDir) : [];
    expect(leftovers).toEqual([]);
  });
});
