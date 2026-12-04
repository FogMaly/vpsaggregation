import { describe, expect, it } from "vitest";
import { buildProviderInstallCommand, normalizeControlBase, shellQuote } from "../src/shared/provider-command.js";

describe("provider-command builder (Stage 1 public-IP external transport node)", () => {
  it("normalizes control-plane URLs consistently", () => {
    expect(normalizeControlBase("https://v.fogidc.com/")).toBe("https://v.fogidc.com");
    expect(normalizeControlBase("https://v.fogidc.com/api")).toBe("https://v.fogidc.com");
    expect(normalizeControlBase("https://v.fogidc.com/api/")).toBe("https://v.fogidc.com");
  });

  it("generates safe token-stdin install command with zero inline secrets", () => {
    const cmd = buildProviderInstallCommand({
      controlUrl: "https://v.fogidc.com/api",
      nodeId: "ext-jp-01",
      nodeName: "Tokyo Node 01",
      publicHost: "203.0.113.20",
      tlsPort: 18444,
      region: "jp",
      authMode: "token-stdin",
      allowUpload: false,
    });
    expect(cmd).toContain("curl -fsSL https://v.fogidc.com/install-provider.sh | sudo bash -s --");
    expect(cmd).toContain("-e https://v.fogidc.com/api");
    expect(cmd).toContain("--token-stdin");
    expect(cmd).toContain("--node-id ext-jp-01");
    expect(cmd).toContain("--node-name 'Tokyo Node 01'");
    expect(cmd).toContain("--public-host 203.0.113.20");
    expect(cmd).toContain("--region JP");
    expect(cmd).not.toContain("--allow-upload");
    expect(cmd).not.toContain("--tls-port");
  });

  it("supports enrollment-key-stdin, custom port/root, allow-upload, and shell-escapes metacharacters", () => {
    const cmd = buildProviderInstallCommand({
      controlUrl: "https://v.fogidc.com",
      nodeId: "ext-cn-home",
      nodeName: "Home's $(whoami) Box",
      publicHost: "home.example.com",
      tlsPort: 28444,
      region: "cn",
      dataRoot: "/data/fognas storage",
      authMode: "enrollment-key-stdin",
      allowUpload: true,
    });
    expect(cmd).toContain("--enrollment-key-stdin");
    expect(cmd).toContain("--tls-port 28444");
    expect(cmd).toContain("--root '/data/fognas storage'");
    expect(cmd).toContain("--allow-upload");
    expect(shellQuote("Home's $(whoami)")).toBe("'Home'\\''s $(whoami)'");
  });
});
