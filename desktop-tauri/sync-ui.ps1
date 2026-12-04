# Sync compiled Preact UI bundle from desktop/dist/desktop into desktop-tauri/ui/
$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Src = Join-Path $RepoRoot "desktop\dist\desktop"
$Dst = Join-Path $PSScriptRoot "ui"

if (-not (Test-Path (Join-Path $Src "renderer.js"))) {
  throw "Missing $Src\renderer.js — run 'npm run build' in desktop/ first."
}

Copy-Item (Join-Path $Src "renderer.js") (Join-Path $Dst "renderer.js") -Force
Copy-Item (Join-Path $Src "desktop.css") (Join-Path $Dst "desktop.css") -Force
Write-Host "[desktop-tauri] Synced Preact UI (renderer.js + desktop.css) into $Dst"
