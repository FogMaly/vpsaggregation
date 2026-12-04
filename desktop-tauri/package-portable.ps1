# Build & package FogNAS pure-Rust Tauri v2 portable app (single executable, zero Electron / zero Node.js)
$ErrorActionPreference = "Stop"
$env:PATH = "$env:USERPROFILE\.cargo\bin;$env:PATH"

$TauriRoot = $PSScriptRoot
$SrcTauri = Join-Path $TauriRoot "src-tauri"
$ReleaseDir = Join-Path $TauriRoot "release\FogNAS-win32-x64"

Write-Host "[desktop-tauri] Building release pure-Rust FogNAS Tauri v2 executable..."
Push-Location $SrcTauri
try {
  cargo build --release
  if ($LASTEXITCODE -ne 0) {
    throw "cargo build --release failed with exit code $LASTEXITCODE"
  }
} finally {
  Pop-Location
}

$BuiltExe = Join-Path $SrcTauri "target\release\fognas-desktop-tauri.exe"
if (-not (Test-Path $BuiltExe)) {
  throw "Expected built executable not found: $BuiltExe"
}

New-Item -ItemType Directory -Force -Path $ReleaseDir | Out-Null
$OutExe = Join-Path $ReleaseDir "FogNAS.exe"
$PrevExe = Join-Path $TauriRoot "release\.prev-FogNAS.exe"
if (Test-Path $PrevExe) {
  Remove-Item $PrevExe -Force -ErrorAction SilentlyContinue
}
try {
  Copy-Item $BuiltExe $OutExe -Force -ErrorAction Stop
} catch {
  # If the user currently has FogNAS.exe open, atomically rename the running binary aside on the same volume
  if (Test-Path $OutExe) {
    Move-Item -LiteralPath $OutExe -Destination $PrevExe -Force
  }
  Copy-Item $BuiltExe $OutExe -Force
  Write-Host "[desktop-tauri] Note: previous running FogNAS.exe moved to $PrevExe; restart app from tray to load new binary."
}

$Item = Get-Item $OutExe
$Hash = (Get-FileHash $OutExe -Algorithm SHA256).Hash
$SizeMb = [math]::Round($Item.Length / 1MB, 2)
Write-Host "[desktop-tauri] Portable release ready:"
Write-Host "  Path   : $OutExe"
Write-Host "  Size   : $SizeMb MB ($($Item.Length) bytes)"
Write-Host "  SHA256 : $Hash"
