# Runs the Editor Settings prototype (docs/design/FRONTEND.md section 6) in the pinned Godot editor.
# Usage: powershell -ExecutionPolicy Bypass -File tools/prototypes/editor_settings/run.ps1 [-Headless]
# Writes report.json (and dialog.png with a window) next to this script; prints the report.
# -Advanced 0|1: what the "Advanced Settings" toggle was before (the prototype switches it and sets it back to this).
param([switch]$Headless, [ValidateSet("", "0", "1")][string]$Advanced = "")
$ErrorActionPreference = "Stop"
$here = $PSScriptRoot
$root = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $here))
$godot = Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64_console.exe"
$report = Join-Path $here "report.json"
Remove-Item $report, (Join-Path $here "dialog.png") -ErrorAction SilentlyContinue
$env:GF_PROTO = "1"
if ($Advanced) { $env:GF_PROTO_ADVANCED = $Advanced }
$a = @("--editor", "--path", "`"$here`"")
if ($Headless) { $a = @("--headless") + $a }
$ed = Start-Process -FilePath $godot -NoNewWindow -ArgumentList $a -PassThru `
    -RedirectStandardOutput (Join-Path $env:TEMP "gf_proto_stdout.log") -RedirectStandardError (Join-Path $env:TEMP "gf_proto_stderr.log")
$null = $ed.Handle
if (-not $ed.WaitForExit(120000)) { $ed.Kill(); Write-Host "editor TIMEOUT" }
Remove-Item Env:GF_PROTO
Remove-Item Env:GF_PROTO_ADVANCED -ErrorAction SilentlyContinue
if (-not (Test-Path $report)) { Write-Host "NO REPORT"; Get-Content (Join-Path $env:TEMP "gf_proto_stderr.log") -Tail 30; exit 1 }
Get-Content $report -Raw -Encoding UTF8
