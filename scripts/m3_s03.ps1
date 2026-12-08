# M3 exit criteria S-03 and S-04 with a real model in the real editor (m3/s03_live_test.gd):
# a feature of three or more steps in execute mode - a design question, a confirmed plan, every step reviewed -
# and, between two steps, the developer edits a planned script by hand: the change must be noticed and kept.
# A scripted developer answers with the recommended option, confirms the plan and applies every step.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m3_s03.ps1 [-Provider deepseek|local]
#   deepseek: needs DEEPSEEK_API_KEY (user environment variable or credential store). Project content of the
#             dev editor project is sent to it; the egress confirmation is clicked in the Dock, inside a
#             throw-away data directory (the developer's own grants are untouched).
#   local:    starts llama-server on 127.0.0.1 only and stops it afterwards (GODOTFORGE_LLAMA_SERVER,
#             GODOTFORGE_LOCAL_GGUF).
# The model may add an input action: editor/project.godot is saved byte for byte and restored afterwards.
param([string]$Provider = "deepseek", [ValidateSet("manual", "plan", "auto")][string]$Level = "plan")
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$godot = Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64_console.exe"
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$m3 = Join-Path $root "docs\m3"
$report = Join-Path $m3 "s03_report.json"
$instance = "s03test"
$data = Join-Path $env:TEMP ("gf_s03_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$work = Join-Path $data "work"
New-Item -ItemType Directory -Force $work, $m3 | Out-Null
if (Test-Path $report) { Remove-Item $report }
Remove-Item (Join-Path $root "editor\.godot\editor\editor_layout.cfg") -ErrorAction SilentlyContinue
Remove-Item (Join-Path $root "editor\m3_s03") -Recurse -Force -ErrorAction SilentlyContinue
$projectGodot = Join-Path $root "editor\project.godot"
$projectGodotBytes = [System.IO.File]::ReadAllBytes($projectGodot)

if (-not $env:DEEPSEEK_API_KEY) { $env:DEEPSEEK_API_KEY = [Environment]::GetEnvironmentVariable("DEEPSEEK_API_KEY", "User") }
$llama = $null; $rt = $null; $ed = $null
. (Join-Path $PSScriptRoot "dev_project_guard.ps1")
$devGuard = Save-DevProject $root   # put back after the run (M10)
try {
    if ($Provider -eq "local") {
        $server = $env:GODOTFORGE_LLAMA_SERVER; $gguf = $env:GODOTFORGE_LOCAL_GGUF
        if (-not $server) { $server = [Environment]::GetEnvironmentVariable("GODOTFORGE_LLAMA_SERVER", "User") }
        if (-not $gguf) { $gguf = [Environment]::GetEnvironmentVariable("GODOTFORGE_LOCAL_GGUF", "User") }
        if (-not ($server -and $gguf -and (Test-Path $server) -and (Test-Path $gguf))) { throw "local: set GODOTFORGE_LLAMA_SERVER and GODOTFORGE_LOCAL_GGUF" }
        $llama = Start-Process -FilePath $server -ArgumentList "-m","`"$gguf`"","--host","127.0.0.1","--port","18080","-c","32768","-ngl","99","-np","1","--jinja" `
            -PassThru -WindowStyle Hidden -RedirectStandardError (Join-Path $work "llama_err.log") -RedirectStandardOutput (Join-Path $work "llama_out.log")
        $ready = $false
        for ($i = 0; $i -lt 120 -and -not $ready; $i++) {
            Start-Sleep -Seconds 1
            try { $ready = (Invoke-RestMethod "http://127.0.0.1:18080/health" -TimeoutSec 2).status -eq "ok" } catch {}
        }
        if (-not $ready) { throw "llama-server did not become ready" }
        $env:GODOTFORGE_LOCAL_BASE_URL = "http://127.0.0.1:18080/v1"
        $env:GODOTFORGE_LOCAL_MODEL = "qwen3.5-4b-q4km"
    }
    $env:GODOTFORGE_DATA_DIR = $data
    $env:GODOTFORGE_DEFAULT_PROVIDER = $Provider
    $env:GODOTFORGE_RECORD = Join-Path $root "tests\contract\recordings\m3_s03_$Provider.jsonl"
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
    $env:GODOTFORGE_TEST_S03 = $Provider
    $env:GODOTFORGE_TEST_LEVEL = $Level   # M8: the execute permission level
    $ed = Start-Process -FilePath $godot -NoNewWindow -ArgumentList "--headless","--editor","--path","`"$(Join-Path $root 'editor')`"" -PassThru `
        -RedirectStandardOutput (Join-Path $work "editor_stdout.log") -RedirectStandardError (Join-Path $work "editor_stderr.log")
    $null = $ed.Handle
    if (-not $ed.WaitForExit(900000)) { $ed.Kill(); Write-Host "editor TIMEOUT" }
} finally {
    if ($ed -and -not $ed.HasExited) { $ed.Kill() }
    if ($rt -and -not $rt.HasExited) { $rt.Kill() }
    if ($llama -and -not $llama.HasExited) { Stop-Process -Id $llama.Id -Force; $llama.WaitForExit(15000) | Out-Null }   # GPU memory freed before the next run
    [System.IO.File]::WriteAllBytes($projectGodot, $projectGodotBytes)
    Remove-Item (Join-Path $root "editor\m3_s03") -Recurse -Force -ErrorAction SilentlyContinue
}

Restore-DevProject $devGuard
if (-not (Test-Path $report)) { Write-Host "NO REPORT"; Get-Content (Join-Path $work "editor_stdout.log") -Tail 20; exit 1 }
$r = Get-Content $report -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($line in $r.trail) { Write-Host ("    " + $line) }
foreach ($c in $r.checks) { Write-Host ("[{0}] {1}" -f $(if ($c.ok) { "PASS" } else { "FAIL" }), $c.name) }
Write-Host ("{0}: {1:N0}s, {2} question(s), plan of {3} step(s), {4} step card(s), developer edit in the {5}" -f `
    $r.provider, $r.seconds, $r.questions, $r.plan_steps, $r.steps, $r.developer_edit)
Write-Host ("overall: {0}" -f $(if ($r.ok) { "PASS" } else { "FAIL" }))
if ($env:GODOTFORGE_KEEP_DATA) { Write-Host "data kept (GODOTFORGE_KEEP_DATA): $data" } else { Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue }
if ($r.ok) { exit 0 } else { exit 1 }
