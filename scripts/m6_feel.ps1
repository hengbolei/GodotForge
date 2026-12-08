# M6 exit criteria in the real editor (m6/feel_test.gd): a heavy jump (benchmarks/fixtures/m6_feel) explained from the
# running game's curves, tuned at runtime and written back only through a reviewed step; an independent judge measures
# the jump before and after. The Runtime is real; the probe is installed for the run and removed afterwards.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m6_feel.ps1 [-Provider fake|deepseek] [-Window]
#   fake:     the Fake Provider plays tests/fixtures/m6_feel_fake_script.json (no model, no cost; CI editor layer)
#   deepseek: needs DEEPSEEK_API_KEY (user environment variable or credential store); project content of the dev
#             editor project is sent to it; the egress confirmation is clicked in the Dock, inside a throw-away
#             data directory (the developer's own grants are untouched)
#   -Window:  the game runs with a window (screenshots work); default: headless game
# editor/project.godot is saved byte for byte and restored afterwards; editor/m6_feel is removed.
param([string]$Provider = "fake", [switch]$Window)
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$editorDir = if ($env:GODOTFORGE_TEST_PROJECT) { $env:GODOTFORGE_TEST_PROJECT } else { Join-Path $root "editor" }   # ci.ps1 runs suites side by side, each lane on its own copy of the project
$godot = Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64_console.exe"
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$m6 = Join-Path $root "docs\m6"
$report = Join-Path $m6 ("feel_report_" + $Provider + ".json")
$instance = "m6feel"
$data = Join-Path $env:TEMP ("gf_m6feel_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$work = Join-Path $data "work"
$feel = Join-Path $editorDir "m6_feel"
New-Item -ItemType Directory -Force $work, $m6 | Out-Null
if (Test-Path $report) { Remove-Item $report }
Remove-Item (Join-Path $editorDir ".godot\editor\editor_layout.cfg") -ErrorAction SilentlyContinue
Remove-Item $feel -Recurse -Force -ErrorAction SilentlyContinue
Copy-Item (Join-Path $root "benchmarks\fixtures\m6_feel") $feel -Recurse
$projectGodot = Join-Path $editorDir "project.godot"
$projectGodotBytes = [System.IO.File]::ReadAllBytes($projectGodot)

if ($Provider -eq "deepseek" -and -not $env:DEEPSEEK_API_KEY) { $env:DEEPSEEK_API_KEY = [Environment]::GetEnvironmentVariable("DEEPSEEK_API_KEY", "User") }
$rt = $null; $ed = $null
try {
    $env:GODOTFORGE_DATA_DIR = $data
    $env:GODOTFORGE_DEFAULT_PROVIDER = $Provider
    if ($Provider -eq "fake") { $env:GODOTFORGE_FAKE_SCRIPT = Join-Path $root "tests\fixtures\m6_feel_fake_script.json" }
    $env:GODOTFORGE_RECORD = Join-Path $root "tests\contract\recordings\m6_feel_$Provider.jsonl"
    $rt = Start-Process -FilePath $py -ArgumentList "-m","godotforge_runtime","--mode","serve","--instance",$instance `
        -WorkingDirectory (Join-Path $root "runtime") -NoNewWindow -PassThru `
        -RedirectStandardError (Join-Path $work "runtime_stderr.log") -RedirectStandardOutput (Join-Path $work "runtime_stdout.log")
    $disc = Join-Path $data "runtime\$instance.json"
    $deadline = (Get-Date).AddSeconds(15)
    while (-not (Test-Path $disc)) {
        if ((Get-Date) -gt $deadline) { throw "runtime did not write discovery file" }
        Start-Sleep -Milliseconds 200
    }
    $env:GODOTFORGE_INSTANCE = $instance
    $env:GODOTFORGE_TEST_M6_FEEL = $Provider
    if ($Window) { $env:GODOTFORGE_TEST_M6_WINDOW = "1" } else { Remove-Item Env:GODOTFORGE_TEST_M6_WINDOW -ErrorAction SilentlyContinue }
    $ed = Start-Process -FilePath $godot -NoNewWindow -ArgumentList "--headless","--editor","--path","`"$($editorDir)`"" -PassThru `
        -RedirectStandardOutput (Join-Path $work "editor_stdout.log") -RedirectStandardError (Join-Path $work "editor_stderr.log")
    $null = $ed.Handle
    if (-not $ed.WaitForExit(1800000)) { $ed.Kill(); Write-Host "editor TIMEOUT" }
} finally {
    if ($ed -and -not $ed.HasExited) { $ed.Kill() }
    if ($rt -and -not $rt.HasExited) { $rt.Kill() }
    [System.IO.File]::WriteAllBytes($projectGodot, $projectGodotBytes)
    Remove-Item $feel -Recurse -Force -ErrorAction SilentlyContinue
}

if (-not (Test-Path $report)) { Write-Host "NO REPORT"; Get-Content (Join-Path $work "editor_stdout.log") -Tail 30; exit 1 }
$r = Get-Content $report -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($line in $r.trail) { Write-Host ("    " + $line) }
foreach ($c in $r.checks) { Write-Host ("[{0}] {1}" -f $(if ($c.ok) { "PASS" } else { "FAIL" }), $c.name) }
Write-Host ("{0}: {1:N0}s, {2} step(s), jump peak {3:N0} px -> {4:N0} px, gravity {5}, jump_velocity {6}" -f `
    $r.provider, $r.seconds, $r.steps, $r.before_px, $r.after_px, $r.gravity, $r.jump_velocity)
Write-Host ("overall: {0}" -f $(if ($r.ok) { "PASS" } else { "FAIL" }))
Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue
if ($r.ok) { exit 0 } else { exit 1 }
