import fs from "node:fs";
import path from "node:path";
import * as ResEdit from "resedit";
import { buildDesktopArtifacts } from "./build-desktop.js";

function copyDirRecursive(src: string, dst: string): void {
  if (!fs.existsSync(src)) return;
  fs.mkdirSync(dst, { recursive: true });
  for (const entry of fs.readdirSync(src, { withFileTypes: true })) {
    const srcPath = path.join(src, entry.name);
    const dstPath = path.join(dst, entry.name);
    if (entry.isDirectory()) copyDirRecursive(srcPath, dstPath);
    else if (entry.isFile()) fs.copyFileSync(srcPath, dstPath);
  }
}

function stampWindowsVersionMetadata(exePath: string, version: string): void {
  const exeBuf = fs.readFileSync(exePath);
  const exe = ResEdit.NtExecutable.from(exeBuf, { ignoreCert: true });
  const res = ResEdit.NtExecutableResource.from(exe);
  const [maj = 0, min = 1, patch = 0] = version.split(".").map((n) => Number.parseInt(n, 10) || 0);
  const viList = ResEdit.Resource.VersionInfo.fromEntries(res.entries);
  const vi = viList.length > 0 ? viList[0] : ResEdit.Resource.VersionInfo.createEmpty();
  const langs = vi.getAvailableLanguages();
  const targetLang = langs.length > 0 ? langs[0] : { lang: 1033, codepage: 1200 };
  vi.setFileVersion(maj, min, patch, 0, targetLang.lang);
  vi.setProductVersion(maj, min, patch, 0, targetLang.lang);
  vi.setStringValues(targetLang, {
    CompanyName: "FogNAS",
    FileDescription: "FogNAS Desktop Receiver (Windows)",
    FileVersion: version,
    InternalName: "FogNAS",
    OriginalFilename: "FogNAS.exe",
    ProductName: "FogNAS Receiver",
    ProductVersion: version,
  });
  vi.outputToResourceEntries(res.entries);
  res.outputResource(exe);

  const tmp = `${exePath}.tmp`;
  fs.writeFileSync(tmp, Buffer.from(exe.generate()));
  fs.rmSync(exePath, { force: true });
  fs.renameSync(tmp, exePath);
}

async function packageWindows(): Promise<void> {
  const root = process.cwd();
  const pkg = JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8")) as {
    version?: string;
  };
  const version = pkg.version ?? "0.1.0";

  await buildDesktopArtifacts(root);

  const electronDist = path.resolve(
    process.env.FOGNAS_ELECTRON_DIST || path.join(root, "node_modules", "electron", "dist"),
  );
  const rawElectronExe = path.join(electronDist, "electron.exe");
  if (!fs.existsSync(rawElectronExe)) {
    throw new Error(
      `Electron Windows runtime missing at ${electronDist}. Run "node node_modules/electron/install.js" or set FOGNAS_ELECTRON_DIST.`,
    );
  }

  const outDir = path.join(root, "release", "FogNAS-win32-x64");
  const targetExe = path.join(outDir, "FogNAS.exe");

  if (!fs.existsSync(targetExe)) {
    if (fs.existsSync(outDir)) fs.rmSync(outDir, { recursive: true, force: true });
    copyDirRecursive(electronDist, outDir);
    fs.renameSync(path.join(outDir, "electron.exe"), targetExe);
    fs.rmSync(path.join(outDir, "resources", "default_app.asar"), { force: true });
  }

  // Prune unused Chromium locales (keeps zh-CN.pak & en-US.pak; saves ~45 MB)
  const localesDir = path.join(outDir, "locales");
  if (fs.existsSync(localesDir)) {
    const keep = new Set(["zh-cn.pak", "en-us.pak"]);
    for (const entry of fs.readdirSync(localesDir, { withFileTypes: true })) {
      if (entry.isFile() && !keep.has(entry.name.toLowerCase())) {
        try {
          fs.rmSync(path.join(localesDir, entry.name), { force: true });
        } catch {
          // ignore
        }
      }
    }
  }

  // Embed compiled app bundle under resources/app
  const appDir = path.join(outDir, "resources", "app");
  fs.rmSync(appDir, { recursive: true, force: true });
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

  try {
    stampWindowsVersionMetadata(targetExe, version);
  } catch (err) {
    console.warn(`[package:win] version stamp skipped: ${(err as Error).message}`);
  }

  console.log(`[package:win] Packaged portable Windows receiver at ${targetExe}`);
}

void packageWindows();
