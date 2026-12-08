# M0 minimal round trip: Python Runtime (demo mode) <-> headless Godot editor with the GodotForge plugin.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m0_roundtrip.ps1
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$editorDir = if ($env:GODOTFORGE_TEST_PROJECT) { $env:GODOTFORGE_TEST_PROJECT } else { Join-Path $root "editor" }   # ci.ps1 runs suites side by side, each lane on its own copy of the project
$godot = Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64_console.exe"
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$m0 = Join-Path $root "docs\m0"
$report = Join-Path $m0 "roundtrip_report.json"
$instance = "m0test"
$disc = Join-Path $env:LOCALAPPDATA "GodotForge\runtime\$instance.json"

New-Item -ItemType Directory -Force $m0 | Out-Null
if (Test-Path $report) { Remove-Item $report }
if (Test-Path $disc) { Remove-Item $disc }

# Test isolation: the editor restores the previous session's open scenes from editor_layout.cfg.
$edState = Join-Path $editorDir ".godot\editor"
if (Test-Path $edState) {
    Remove-Item (Join-Path $edState "editor_layout.cfg") -ErrorAction SilentlyContinue
    Get-ChildItem $edState -Filter "*.cfg" | Where-Object { $_.Name -match '^(T\d_\d|m0_roundtrip)\.tscn-(editstate|folding)-' } | Remove-Item
}

# Fresh throwaway scene for every run.
$utf8 = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText((Join-Path $editorDir "scenes\m0_roundtrip.tscn"), "[gd_scene format=3]`n`n[node name=`"Player`" type=`"CharacterBody2D`"]`n", $utf8)

# The M3 project.godot checks write the real project.godot: keep its exact bytes and put them back afterwards.
$projectGodot = Join-Path $editorDir "project.godot"
$projectGodotBytes = [System.IO.File]::ReadAllBytes($projectGodot)

$env:GODOTFORGE_RECORD = Join-Path $root "tests\contract\recordings\m0_roundtrip.jsonl"
$rt = Start-Process -FilePath $py -ArgumentList "-m","godotforge_runtime","--mode","demo","--instance",$instance,"--report","`"$report`"" `
    -WorkingDirectory (Join-Path $root "runtime") -NoNewWindow -PassThru `
    -RedirectStandardError (Join-Path $m0 "runtime_stderr.log") -RedirectStandardOutput (Join-Path $m0 "runtime_stdout.log")

$deadline = (Get-Date).AddSeconds(15)
while (-not (Test-Path $disc)) {
    if ((Get-Date) -gt $deadline) { $rt.Kill(); throw "runtime did not write discovery file" }
    Start-Sleep -Milliseconds 200
}

$env:GODOTFORGE_M0_AUTOQUIT = "1"
$env:GODOTFORGE_TEST_TOOLS = "1"   # this run drives the editor with the debug.* tools
$env:GODOTFORGE_INSTANCE = $instance
$ed = Start-Process -FilePath $godot -ArgumentList "--headless","--editor","--path","`"$($editorDir)`"" `
    -NoNewWindow -PassThru -RedirectStandardOutput (Join-Path $m0 "editor_stdout.log") -RedirectStandardError (Join-Path $m0 "editor_stderr.log")
if (-not $ed.WaitForExit(120000)) { $ed.Kill(); Write-Host "editor TIMEOUT" }
if (-not $rt.WaitForExit(15000)) { $rt.Kill(); Write-Host "runtime TIMEOUT" }
[System.IO.File]::WriteAllBytes($projectGodot, $projectGodotBytes)

if (-not (Test-Path $report)) { Write-Host "NO REPORT"; Get-Content (Join-Path $m0 "runtime_stderr.log"); exit 1 }
$r = Get-Content $report -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($s in $r.steps) {
    $mark = if ($s.ok) { "PASS" } else { "FAIL" }
    $ms = if ($null -ne $s.roundtrip_ms) { "{0,8} ms" -f $s.roundtrip_ms } else { "          " }
    Write-Host ("[{0}] {1}  {2}" -f $mark, $ms, $s.step)
}
Write-Host ("overall: {0}   latency avg {1} ms (min {2}, max {3})" -f ($(if ($r.ok) { "PASS" } else { "FAIL" })), $r.latency_ms.avg, $r.latency_ms.min, $r.latency_ms.max)
if ($r.ok) { exit 0 } else { exit 1 }
