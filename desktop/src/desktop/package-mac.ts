import fs from "node:fs";
import path from "node:path";
import { buildDesktopArtifacts } from "./build-desktop.js";

function copyDirRecursive(src: string, dst: string): void {
  if (!fs.existsSync(src)) return;
  fs.mkdirSync(dst, { recursive: true });
  for (const entry of fs.readdirSync(src, { withFileTypes: true })) {
    const srcPath = path.join(src, entry.name);
    const dstPath = path.join(dst, entry.name);
    if (entry.isSymbolicLink()) {
      const target = fs.readlinkSync(srcPath);
      fs.symlinkSync(target, dstPath);
    } else if (entry.isDirectory()) {
      copyDirRecursive(srcPath, dstPath);
    } else if (entry.isFile()) {
      fs.copyFileSync(srcPath, dstPath);
    }
  }
}

async function packageMac(): Promise<void> {
  const root = process.cwd();
  const pkg = JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8")) as {
    version?: string;
  };
  const version = pkg.version ?? "0.1.0";

  await buildDesktopArtifacts(root);

  const arch = process.env.FOGNAS_MAC_ARCH || (process.arch === "arm64" ? "arm64" : "x64");
  const electronApp = path.join(root, "node_modules", "electron", "dist", "Electron.app");
  if (!fs.existsSync(electronApp)) {
    throw new Error(
      `Electron.app not found at ${electronApp}. Run "npm install && npm run package:mac" on macOS (arm64/x64) to bundle FogNAS.app.`,
    );
  }

  const outRoot = path.join(root, "release", `FogNAS-darwin-${arch}`);
  const targetApp = path.join(outRoot, "FogNAS.app");
  fs.rmSync(targetApp, { recursive: true, force: true });
  copyDirRecursive(electronApp, targetApp);

  const resourcesDir = path.join(targetApp, "Contents", "Resources");
  fs.rmSync(path.join(resourcesDir, "default_app.asar"), { force: true });

  const appDir = path.join(resourcesDir, "app");
  fs.mkdirSync(path.join(appDir, "dist", "desktop"), { recursive: true });
  copyDirRecursive(path.join(root, "dist", "desktop"), path.join(appDir, "dist", "desktop"));
  fs.writeFileSync(
    path.join(appDir, "package.json"),
    JSON.stringify(
      {
        name: "fognas-desktop",
        version,
        main: "dist/desktop/electron-main.cjs",
      },
      null,
      2,
    ),
    "utf8",
  );

  // Patch Info.plist bundle display name & identifier
  const plistPath = path.join(targetApp, "Contents", "Info.plist");
  if (fs.existsSync(plistPath)) {
    let plist = fs.readFileSync(plistPath, "utf8");
    plist = plist
      .replace(/(<key>CFBundleDisplayName<\/key>\s*<string>)[^<]*/g, "$1FogNAS")
      .replace(/(<key>CFBundleName<\/key>\s*<string>)[^<]*/g, "$1FogNAS")
      .replace(/(<key>CFBundleIdentifier<\/key>\s*<string>)[^<]*/g, "$1com.fogidc.fognas.desktop")
      .replace(/(<key>CFBundleShortVersionString<\/key>\s*<string>)[^<]*/g, `$1${version}`);
    fs.writeFileSync(plistPath, plist, "utf8");
  }

  console.log(`[package:mac] Packaged macOS receiver bundle at ${targetApp}`);
}

void packageMac();
