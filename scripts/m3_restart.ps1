# M3 exit criterion: a session waiting for the developer survives a Runtime restart and an editor restart,
# in the real editor. The model is the Fake Provider (tests/fixtures/m3_restart_fake_script.json, picking its
# turn from the conversation so a resumed Runtime goes on correctly); nothing leaves the machine.
#   1. Runtime #1 + editor #1: execute mode, a question card waits -> this script kills Runtime #1 and starts
#      Runtime #2 on the same data -> the editor reconnects, the card comes back, it is answered -> the plan
#      card waits -> editor #1 quits.
#   2. Editor #2 (a new process; Runtime #2 keeps running): the plan card comes back -> confirm -> apply -> done.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m3_restart.ps1
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$editorDir = if ($env:GODOTFORGE_TEST_PROJECT) { $env:GODOTFORGE_TEST_PROJECT } else { Join-Path $root "editor" }   # ci.ps1 runs suites side by side, each lane on its own copy of the project
$godot = Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64_console.exe"
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$m3 = Join-Path $root "docs\m3"
$instance = "restarttest"
$data = Join-Path $env:TEMP ("gf_restart_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$work = Join-Path $data "work"
New-Item -ItemType Directory -Force $m3, $work | Out-Null
foreach ($n in "restart_report_phase1.json", "restart_report_phase2.json") { Remove-Item (Join-Path $m3 $n) -ErrorAction SilentlyContinue }
Remove-Item (Join-Path $editorDir ".godot\editor\editor_layout.cfg") -ErrorAction SilentlyContinue
Remove-Item (Join-Path $editorDir "m3_restart") -Recurse -Force -ErrorAction SilentlyContinue

$env:GODOTFORGE_DATA_DIR = $data
$env:GODOTFORGE_FAKE_SCRIPT = Join-Path $root "tests\fixtures\m3_restart_fake_script.json"
$env:GODOTFORGE_FAKE_BY_HISTORY = "1"
$env:GODOTFORGE_DEFAULT_PROVIDER = "fake"
$env:GODOTFORGE_RECORD = Join-Path $root "tests\contract\recordings\m3_restart.jsonl"
$disc = Join-Path $data "runtime\$instance.json"

function Start-Runtime([string]$tag) {
    if (Test-Path $disc) { Remove-Item $disc }
    $p = Start-Process -FilePath $py -ArgumentList "-m","godotforge_runtime","--mode","serve","--instance",$instance `
        -WorkingDirectory (Join-Path $root "runtime") -NoNewWindow -PassThru `
        -RedirectStandardError (Join-Path $work "runtime_$tag.err.log") -RedirectStandardOutput (Join-Path $work "runtime_$tag.out.log")
    $deadline = (Get-Date).AddSeconds(15)
    while (-not (Test-Path $disc)) {
        if ((Get-Date) -gt $deadline) { $p.Kill(); throw "runtime $tag did not write its discovery file" }
        Start-Sleep -Milliseconds 200
    }
    return $p
}

function Start-Editor([string]$phase) {
    $env:GODOTFORGE_TEST_RESTART_PHASE = $phase
    $p = Start-Process -FilePath $godot -NoNewWindow -ArgumentList "--headless","--editor","--path","`"$($editorDir)`"" -PassThru `
        -RedirectStandardOutput (Join-Path $work "editor_$phase.out.log") -RedirectStandardError (Join-Path $work "editor_$phase.err.log")
    $null = $p.Handle
    return $p
}

$env:GODOTFORGE_INSTANCE = $instance
$env:GODOTFORGE_TEST_WORK = $work
$rt = $null; $ed = $null
try {
    # the second Runtime appends to the same recording (the first one's traffic is checked too)
    $rt = Start-Runtime "1"
    $ed = Start-Editor "1"
    $deadline = (Get-Date).AddSeconds(90)
    while (-not (Test-Path (Join-Path $work "q_waiting"))) {
        if ((Get-Date) -gt $deadline -or $ed.HasExited) { throw "phase 1 never reached the question" }
        Start-Sleep -Milliseconds 200
    }
    Start-Sleep -Milliseconds 500
    $rt.Kill(); $rt.WaitForExit(10000) | Out-Null
    Copy-Item $env:GODOTFORGE_RECORD (Join-Path $work "recording_runtime1.jsonl")
    $rt = Start-Runtime "2"
    if (-not $ed.WaitForExit(120000)) { $ed.Kill(); throw "editor 1 did not finish" }
    $ed = Start-Editor "2"
    if (-not $ed.WaitForExit(120000)) { $ed.Kill(); throw "editor 2 did not finish" }
} finally {
    if ($ed -and -not $ed.HasExited) { $ed.Kill() }
    if ($rt -and -not $rt.HasExited) { $rt.Kill() }
}

$ok = $true
foreach ($phase in "1", "2") {
    $report = Join-Path $m3 "restart_report_phase$phase.json"
    if (-not (Test-Path $report)) { Write-Host "NO REPORT for phase $phase"; Get-Content (Join-Path $work "editor_$phase.err.log") -Tail 15; $ok = $false; continue }
    $r = Get-Content $report -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($c in $r.checks) { Write-Host ("[{0}] {1}" -f $(if ($c.ok) { "PASS" } else { "FAIL" }), $c.name) }
    $ok = $ok -and [bool]$r.ok
}
Remove-Item (Join-Path $editorDir "m3_restart") -Recurse -Force -ErrorAction SilentlyContinue
if ($ok) { Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue }
Write-Host ("overall: {0}" -f $(if ($ok) { "PASS" } else { "FAIL (logs in the temp work folder)" }))
if ($ok) { exit 0 } else { exit 1 }
