import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { WindowsProviderController } from "../src/daemon/provider-sidecar.js";
import {
  buildNasSshJumpConfig,
  buildReverseRelayRosterJson,
  normalizeKnownHostsText,
  normalizeReverseRelayConfig,
  normalizeUnadornedEd25519PublicKey,
  suggestReverseRelayNodeId,
  suggestReverseRelayUser,
} from "../src/shared/reverse-relay-config.js";

function makeSyntheticEd25519Key(comment = "user@host"): string {
  const prefix = Buffer.from([
    0x00, 0x00, 0x00, 0x0b, 0x73, 0x73, 0x68, 0x2d, 0x65, 0x64, 0x32, 0x35, 0x35, 0x31, 0x39, 0x00,
    0x00, 0x00, 0x20,
  ]);
  const keyBytes = Buffer.alloc(32, 0x42);
  const b64 = Buffer.concat([prefix, keyBytes]).toString("base64");
  return comment ? `ssh-ed25519 ${b64} ${comment}` : `ssh-ed25519 ${b64}`;
}

describe("reverse-relay-config validators & generators", () => {
  it("accepts canonical reverse relay config and strips trailing slashes", () => {
    const cfg = normalizeReverseRelayConfig({
      controlUrl: "https://v.fogidc.com/",
      nodeId: "home-win-01",
      relayOrigin: "HTTPS://NAS.FOGIDC.COM/",
      sshHost: "NAS.FOGIDC.COM",
      sshUser: "fog-r-win01",
      sshPort: 22,
      remotePort: 34201,
    });
    expect(cfg).toEqual({
      control_url: "https://v.fogidc.com",
      node_id: "home-win-01",
      relay_origin: "https://nas.fogidc.com",
      ssh_host: "nas.fogidc.com",
      ssh_user: "fog-r-win01",
      ssh_port: 22,
      remote_port: 34201,
    });
  });

  it("rejects bare IP sshHost, non-HTTPS controlUrl, invalid sshUser, and NAS-reserved ports", () => {
    const base = {
      controlUrl: "https://v.fogidc.com",
      nodeId: "home-win-01",
      relayOrigin: "https://nas.fogidc.com",
      sshHost: "nas.fogidc.com",
      sshUser: "fog-r-win01",
      sshPort: 22,
      remotePort: 34201,
    };

    expect(() => normalizeReverseRelayConfig({ ...base, controlUrl: "http://v.fogidc.com" })).toThrow(/https:\/\//);
    expect(() => normalizeReverseRelayConfig({ ...base, sshHost: "140.210.12.189" })).toThrow(/规范域名/);
    expect(() => normalizeReverseRelayConfig({ ...base, sshUser: "root" })).toThrow(/fog-r-/);
    expect(() => normalizeReverseRelayConfig({ ...base, nodeId: "Home_PC" })).toThrow(/小写字母/);
    for (const reserved of [34179, 34180, 34182, 34183]) {
      expect(() => normalizeReverseRelayConfig({ ...base, remotePort: reserved })).toThrow(/群晖独立入口占用/);
    }
  });

  it("normalizes unadorned ssh-ed25519 public keys identically to render_reverse_relay.py", () => {
    const withComment = makeSyntheticEd25519Key("fognas-reverse-provider");
    const clean = normalizeUnadornedEd25519PublicKey(withComment);
    expect(clean.split(" ")).toHaveLength(2);
    expect(clean.startsWith("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5")).toBe(true);

    expect(() => normalizeUnadornedEd25519PublicKey("ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABgQ==")).toThrow(/ssh-ed25519/);
    expect(() => normalizeUnadornedEd25519PublicKey("ssh-ed25519 AAAA")).toThrow(/长度无效/);
  });

  it("builds exact render_reverse_relay.py roster JSON and NAS SSH ProxyJump config", () => {
    const pub = makeSyntheticEd25519Key("win-desktop");
    const rosterText = buildReverseRelayRosterJson({
      relayOrigin: "https://nas.fogidc.com",
      nodeId: "home-win-01",
      sshUser: "fog-r-win01",
      remotePort: 34201,
      publicKey: pub,
      allowUpload: true,
    });
    const parsed = JSON.parse(rosterText) as {
      origin: string;
      origin_ip: string;
      safeline_ip: string;
      origin_port: number;
      nodes: Array<{ node_id: string; ssh_user: string; remote_port: number; public_key: string; allow_upload: boolean }>;
    };
    expect(parsed.origin).toBe("https://nas.fogidc.com");
    expect(parsed.origin_ip).toBe("172.17.0.1");
    expect(parsed.nodes).toHaveLength(1);
    expect(parsed.nodes[0].public_key.split(" ")).toHaveLength(2);
    expect(parsed.nodes[0].allow_upload).toBe(true);

    const sshCfg = buildNasSshJumpConfig({ nasUser: "admin" });
    expect(sshCfg).toContain("Host fognas-sa6400-cn");
    expect(sshCfg).toContain("Host fognas-sa6400-us");
    expect(sshCfg).toContain("User fog-j-sa6400");
    expect(sshCfg).toContain("HostName 140.210.12.189");
    expect(sshCfg).toContain("HostName 104.224.159.15");
    expect(sshCfg).toContain("Port 34183");
    expect(sshCfg).toContain("User admin");

    expect(suggestReverseRelayNodeId("FogNAS_Win_PC")).toBe("fognas-win-pc");
    expect(suggestReverseRelayUser("home-win-01")).toBe("fog-r-home-win-01");
    expect(normalizeKnownHostsText("# comment\nnas.fogidc.com ssh-ed25519 AAAAC3Nza...\n")).toBe(
      "nas.fogidc.com ssh-ed25519 AAAAC3Nza...\n",
    );
  });

  it("manages provider-relay files, keypair generation, and disabled state without exposing private keys", () => {
    const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "fognas-rev-test-"));
    try {
      const ctrl = new WindowsProviderController({ homeRoot: tmpHome });
      const initial = ctrl.getStatus();
      expect(initial.runState).toBe("unconfigured");
      expect(initial.files.relayJson).toBe(false);
      expect(initial.publicKey).toBe("");

      const afterKeygen = ctrl.generateKeypair(false);
      expect(afterKeygen.files.privateKey).toBe(true);
      expect(afterKeygen.files.publicKey).toBe(true);
      expect(afterKeygen.publicKey.startsWith("ssh-ed25519 ")).toBe(true);
      expect(afterKeygen.publicKey.split(" ")).toHaveLength(2);

      // Save configuration in disabled state so no real ssh.exe is launched during unit tests
      const afterCfg = ctrl.configure(
        {
          controlUrl: "https://v.fogidc.com",
          nodeId: "home-win-test",
          relayOrigin: "https://nas.fogidc.com",
          sshHost: "nas.fogidc.com",
          sshUser: "fog-r-wintest",
          sshPort: 22,
          remotePort: 34205,
          knownHosts: `nas.fogidc.com ${afterKeygen.publicKey}`,
          useDaemonToken: true,
          enabled: false,
        },
        {
          controlUrl: "https://v.fogidc.com",
          nodeToken: "secret-node-token-for-test",
          providerCaPath: "",
        },
      );
      expect(afterCfg.enabled).toBe(false);
      expect(afterCfg.runState).toBe("disabled");
      expect(afterCfg.files.relayJson).toBe(true);
      expect(afterCfg.files.nodeToken).toBe(true);
      expect(afterCfg.files.knownHosts).toBe(true);
      expect(afterCfg.config?.node_id).toBe("home-win-test");
      expect(JSON.stringify(afterCfg)).not.toContain("PRIVATE KEY");
      expect(JSON.stringify(afterCfg)).not.toContain("secret-node-token-for-test");
    } finally {
      fs.rmSync(tmpHome, { recursive: true, force: true });
    }
  });
});
