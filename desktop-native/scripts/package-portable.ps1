# Packages FogNAS Native (Phase 1+) into a clean standalone portable directory:
#   desktop-native/release/FogNAS-Native-win32-x64/
#     ├── FogNAS-Native.exe
#     ├── libmpv-2.dll           (custom LGPL-2.1+, zero GPL)
#     ├── libheif.dll            (custom LGPL-3.0, built-in libde265 + dav1d)
#     └── THIRD_PARTY_LICENSES.md

$ErrorActionPreference = "Stop"
$env:PATH = "$env:USERPROFILE\.cargo\bin;$env:PATH"

$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    Write-Host "==> Running release unit & LGPL verification tests..."
    cargo test --release -- --nocapture
    if ($LASTEXITCODE -ne 0) { throw "cargo test --release failed ($LASTEXITCODE)" }

    Write-Host "==> Building release binary..."
    cargo build --release
    if ($LASTEXITCODE -ne 0) { throw "cargo build --release failed ($LASTEXITCODE)" }

    $exeSrc = Join-Path $root "target\release\fognas-native.exe"
    $mpvDll = Join-Path $root "vendor\lgpl-media\libmpv-2.dll"
    $heifDll = Join-Path $root "vendor\lgpl-media\libheif.dll"
    $licDoc = Join-Path $root "THIRD_PARTY_LICENSES.md"

    foreach ($req in @($exeSrc, $mpvDll, $heifDll, $licDoc)) {
        if (-not (Test-Path $req)) { throw "Missing required artifact: $req" }
    }

    $stage = Join-Path $root "release\FogNAS-Native-win32-x64"
    New-Item -ItemType Directory -Force -Path $stage | Out-Null

    Copy-Item -Force $exeSrc (Join-Path $stage "FogNAS-Native.exe")
    Copy-Item -Force $mpvDll (Join-Path $stage "libmpv-2.dll")
    Copy-Item -Force $heifDll (Join-Path $stage "libheif.dll")
    Copy-Item -Force $licDoc (Join-Path $stage "THIRD_PARTY_LICENSES.md")

    Write-Host "==> Portable bundle ready at: $stage"
    Get-ChildItem $stage | Select-Object Name, @{N="MiB";E={[math]::Round($_.Length/1MB, 2)}} | Format-Table -AutoSize
} finally {
    Pop-Location
}
