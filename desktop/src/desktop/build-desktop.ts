import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import * as esbuild from "esbuild";

export async function buildDesktopArtifacts(root = process.cwd()): Promise<{
  buildHash: string;
  outDir: string;
}> {
  const outDir = path.join(root, "dist", "desktop");
  fs.mkdirSync(outDir, { recursive: true });

  // Deterministic daemon build hash across non-renderer source files (FogAgent pattern)
  const rendererDir = path.join("src", "desktop", "renderer");
  const hashFiles: string[] = [];
  const walk = (rel: string) => {
    const abs = path.join(root, rel);
    if (!fs.existsSync(abs)) return;
    for (const entry of fs.readdirSync(abs, { withFileTypes: true })) {
      const child = path.join(rel, entry.name);
      if (entry.isDirectory()) {
        if (child !== rendererDir) walk(child);
      } else if (entry.name.endsWith(".ts") && !entry.name.endsWith(".d.ts")) {
        hashFiles.push(child.split(path.sep).join("/"));
      }
    }
  };
  walk("src");
  hashFiles.sort();
  const hasher = crypto.createHash("sha256");
  for (const rel of hashFiles) {
    hasher.update(rel).update(fs.readFileSync(path.join(root, rel)));
  }
  // Phase 3: Legacy Python provider-agent is retired; clean up any stale copy in dist.
  const staleProviderOutput = path.join(outDir, "provider-agent");
  if (fs.existsSync(staleProviderOutput)) {
    fs.rmSync(staleProviderOutput, { recursive: true, force: true });
  }
  // Bundle compiled Rust fognas-sidecar binary into dist/desktop/bin/ when available
  const sidecarExe = process.platform === "win32" ? "fognas-sidecar.exe" : "fognas-sidecar";
  const sidecarSrc = process.env.FOGNAS_SIDECAR_SRC?.trim()
    ? path.resolve(process.env.FOGNAS_SIDECAR_SRC.trim())
    : path.resolve(root, "..", "rust", "target", "release", sidecarExe);
  if (fs.existsSync(sidecarSrc)) {
    const binDir = path.join(outDir, "bin");
    fs.mkdirSync(binDir, { recursive: true });
    fs.copyFileSync(sidecarSrc, path.join(binDir, sidecarExe));
    console.log(`[fognas-desktop] Bundled Rust sidecar -> ${path.join(binDir, sidecarExe)}`);
  }
  const buildHash = hasher.digest("hex").slice(0, 12);

  const cjsDefines = {
    __FOGNAS_DAEMON_BUILD_HASH__: JSON.stringify(buildHash),
    __FOGNAS_BUNDLED_CJS__: "true",
  };

  await Promise.all([
    esbuild.build({
      entryPoints: [path.join(root, "src", "desktop", "preload.ts")],
      outfile: path.join(outDir, "preload.cjs"),
      bundle: true,
      platform: "node",
      format: "cjs",
      target: ["node22"],
      external: ["electron"],
    }),
    esbuild.build({
      entryPoints: [path.join(root, "src", "desktop", "electron-main.ts")],
      outfile: path.join(outDir, "electron-main.cjs"),
      bundle: true,
      platform: "node",
      format: "cjs",
      target: ["node22"],
      external: ["electron"],
      define: cjsDefines,
    }),
    esbuild.build({
      entryPoints: [path.join(root, "src", "daemon", "main.ts")],
      outfile: path.join(outDir, "fognasd.cjs"),
      bundle: true,
      platform: "node",
      format: "cjs",
      target: ["node22"],
      external: ["electron"],
      define: cjsDefines,
    }),
    esbuild.build({
      entryPoints: [path.join(root, "src", "desktop", "renderer", "main.tsx")],
      outfile: path.join(outDir, "renderer.js"),
      bundle: true,
      platform: "browser",
      format: "esm",
      target: ["chrome124"],
      jsx: "automatic",
      jsxImportSource: "preact",
    }),
  ]);

  fs.copyFileSync(
    path.join(root, "src", "desktop", "renderer", "desktop.css"),
    path.join(outDir, "desktop.css"),
  );

  const indexHtml = `<!doctype html>
<html lang="zh-CN" data-theme="vibe-matte">
<head>
  <meta charset="utf-8" />
  <meta http-equiv="Content-Security-Policy" content="default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' data: http://127.0.0.1:*; media-src 'self' http://127.0.0.1:*;" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>FogNAS Receiver</title>
  <link rel="stylesheet" href="./desktop.css" />
</head>
<body>
  <div id="root"></div>
  <script type="module" src="./renderer.js"></script>
</body>
</html>
`;
  fs.writeFileSync(path.join(outDir, "index.html"), indexHtml, "utf8");

  console.log(`[fognas-desktop] Built desktop bundles in ${outDir} (buildHash=${buildHash})`);
  return { buildHash, outDir };
}

if (process.argv[1] && path.resolve(process.argv[1]).endsWith("build-desktop.ts")) {
  void buildDesktopArtifacts();
}
