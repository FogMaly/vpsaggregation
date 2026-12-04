export interface ProviderInstallCommandOptions {
  controlUrl: string;
  nodeId: string;
  nodeName?: string;
  publicHost: string;
  tlsPort?: number;
  region?: string;
  dataRoot?: string;
  authMode?: "token-stdin" | "enrollment-key-stdin" | "reuse-agent";
  allowUpload?: boolean;
  certPath?: string;
  keyPath?: string;
  caPath?: string;
}

export function shellQuote(value: string): string {
  const clean = value.replace(/[\r\n\0]/g, "").trim();
  if (/^[A-Za-z0-9_./:@%+=,-]+$/.test(clean)) {
    return clean;
  }
  return `'${clean.replace(/'/g, "'\\''")}'`;
}

export function normalizeControlBase(controlUrl: string): string {
  const raw = (controlUrl || "https://v.fogidc.com").trim().replace(/\/+$/, "");
  return raw.endsWith("/api") ? raw.slice(0, -4) : raw;
}

export function buildProviderInstallCommand(opts: ProviderInstallCommandOptions): string {
  const controlBase = normalizeControlBase(opts.controlUrl);
  const apiEndpoint = `${controlBase}/api`;
  const tlsPort = Math.max(1, Math.min(65535, Math.floor(Number(opts.tlsPort || 18444))));
  const dataRoot = (opts.dataRoot || "/srv/fognas-provider").trim() || "/srv/fognas-provider";
  const publicHost = (opts.publicHost || "<PUBLIC_IP_OR_DOMAIN>").trim();
  const nodeId = (opts.nodeId || "").trim();
  const nodeName = (opts.nodeName || "").trim();
  const region = (opts.region || "").trim().toUpperCase();
  const authMode = opts.authMode || "token-stdin";

  const args: string[] = ["-e", shellQuote(apiEndpoint)];
  if (authMode === "token-stdin") {
    args.push("--token-stdin");
  } else if (authMode === "enrollment-key-stdin") {
    args.push("--enrollment-key-stdin");
  }
  if (nodeId) {
    args.push("--node-id", shellQuote(nodeId));
  }
  if (nodeName) {
    args.push("--node-name", shellQuote(nodeName));
  }
  args.push("--public-host", shellQuote(publicHost));
  if (tlsPort !== 18444) {
    args.push("--tls-port", String(tlsPort));
  }
  if (region) {
    args.push("--region", shellQuote(region));
  }
  if (dataRoot !== "/srv/fognas-provider") {
    args.push("--root", shellQuote(dataRoot));
  }
  if (opts.certPath && opts.certPath.trim()) {
    args.push("--cert", shellQuote(opts.certPath));
  }
  if (opts.keyPath && opts.keyPath.trim()) {
    args.push("--key", shellQuote(opts.keyPath));
  }
  if (opts.caPath && opts.caPath.trim()) {
    args.push("--ca-file", shellQuote(opts.caPath));
  }
  if (opts.allowUpload) {
    args.push("--allow-upload");
  }

  return `curl -fsSL ${shellQuote(`${controlBase}/install-provider.sh`)} | sudo bash -s -- ${args.join(" ")}`;
}
