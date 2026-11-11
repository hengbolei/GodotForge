# Build the GDExtension EditorHost and copy it into the dev project.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/build_editor_host.ps1 [-Debug]
param([switch]$Debug)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$env:PATH = "$env:USERPROFILE\.cargo\bin;$env:PATH"
Push-Location (Join-Path $root "editor_host")
try {
    if ($Debug) { cargo build } else { cargo build --release }
    if ($LASTEXITCODE -ne 0) { throw "cargo build failed" }
} finally { Pop-Location }
$profile = if ($Debug) { "debug" } else { "release" }
$bin = Join-Path $root "editor\addons\godotforge\bin"
New-Item -ItemType Directory -Force $bin | Out-Null
Copy-Item (Join-Path $root "editor_host\target\$profile\editor_host.dll") $bin -Force
Write-Host "copied editor_host.dll ($profile) -> $bin"
