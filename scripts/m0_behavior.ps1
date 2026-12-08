# M0 editor API behaviour tests (ROADMAP G0-3).
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m0_behavior.ps1 [-Gui]
#   -Gui  run in the normal (windowed) editor instead of headless; the window closes by itself.
param([switch]$Gui)
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$editorDir = if ($env:GODOTFORGE_TEST_PROJECT) { $env:GODOTFORGE_TEST_PROJECT } else { Join-Path $root "editor" }   # ci.ps1 runs suites side by side, each lane on its own copy of the project
$godot = Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64_console.exe"
$m0 = Join-Path $root "docs\m0"
$report = Join-Path $m0 "behavior_report.json"
$utf8 = New-Object System.Text.UTF8Encoding($false)

if (Test-Path $report) { Remove-Item $report }
[System.IO.File]::WriteAllText((Join-Path $editorDir "scenes\m0_behavior.tscn"), "[gd_scene format=3]`n`n[node name=`"Player`" type=`"CharacterBody2D`"]`n", $utf8)
$edState = Join-Path $editorDir ".godot\editor"
if (Test-Path $edState) { Remove-Item (Join-Path $edState "editor_layout.cfg") -ErrorAction SilentlyContinue }

$env:GODOTFORGE_M0_BEHAVIOR = "1"
$env:GODOTFORGE_INSTANCE = "behavior"
$env:GODOTFORGE_M0_PROBE_QUIT = "1"
$args = @("--editor", "--path", "`"$($editorDir)`"")
if (-not $Gui) { $args = @("--headless") + $args }
$ed = Start-Process -FilePath $godot -ArgumentList $args -NoNewWindow -PassThru `
    -RedirectStandardOutput (Join-Path $m0 "behavior_stdout.log") -RedirectStandardError (Join-Path $m0 "behavior_stderr.log")
if (-not $ed.WaitForExit(180000)) { $ed.Kill(); Write-Host "editor TIMEOUT" }
if (-not (Test-Path $report)) { Write-Host "NO REPORT"; Get-Content (Join-Path $m0 "behavior_stderr.log") -Tail 30; exit 1 }
Get-Content $report -Raw -Encoding UTF8
