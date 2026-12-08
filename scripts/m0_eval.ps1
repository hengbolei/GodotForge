# M0 capability evaluation: real model (DeepSeek) drives the headless editor on standard tasks.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m0_eval.ps1 [-Repeat 3]
param([int]$Repeat = 3)
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$godot = Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64_console.exe"
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$m0 = Join-Path $root "docs\m0"
$report = Join-Path $m0 "eval_deepseek.json"
$instance = "m0test"
$disc = Join-Path $env:LOCALAPPDATA "GodotForge\runtime\$instance.json"

if (-not $env:DEEPSEEK_API_KEY) { $env:DEEPSEEK_API_KEY = [Environment]::GetEnvironmentVariable('DEEPSEEK_API_KEY', 'User') }
if (-not $env:DEEPSEEK_API_KEY) { throw "DEEPSEEK_API_KEY is not set" }
if (Test-Path $report) { Remove-Item $report }
if (Test-Path $disc) { Remove-Item $disc }

# Test isolation: the editor restores the previous session's open scenes from editor_layout.cfg.
$edState = Join-Path $root "editor\.godot\editor"
if (Test-Path $edState) {
    Remove-Item (Join-Path $edState "editor_layout.cfg") -ErrorAction SilentlyContinue
    Get-ChildItem $edState -Filter "*.cfg" | Where-Object { $_.Name -match '^(T\d_\d|m0_roundtrip)\.tscn-(editstate|folding)-' } | Remove-Item
}

$env:GODOTFORGE_RECORD = Join-Path $root "tests\contract\recordings\m0_eval_deepseek.jsonl"
$rt = Start-Process -FilePath $py -ArgumentList "-m","godotforge_runtime","--mode","eval","--instance",$instance,"--repeat",$Repeat,"--project","`"$(Join-Path $root 'editor')`"","--report","`"$report`"" `
    -WorkingDirectory (Join-Path $root "runtime") -NoNewWindow -PassThru `
    -RedirectStandardError (Join-Path $m0 "eval_runtime_stderr.log") -RedirectStandardOutput (Join-Path $m0 "eval_runtime_stdout.log")
$deadline = (Get-Date).AddSeconds(15)
while (-not (Test-Path $disc)) {
    if ((Get-Date) -gt $deadline) { $rt.Kill(); throw "runtime did not start" }
    Start-Sleep -Milliseconds 200
}

$env:GODOTFORGE_M0_AUTOQUIT = "1"
$env:GODOTFORGE_TEST_TOOLS = "1"   # this run drives the editor with the debug.* tools
$env:GODOTFORGE_INSTANCE = $instance
$ed = Start-Process -FilePath $godot -ArgumentList "--headless","--editor","--path","`"$(Join-Path $root 'editor')`"" `
    -NoNewWindow -PassThru -RedirectStandardOutput (Join-Path $m0 "eval_editor_stdout.log") -RedirectStandardError (Join-Path $m0 "eval_editor_stderr.log")
if (-not $ed.WaitForExit(900000)) { $ed.Kill(); Write-Host "editor TIMEOUT" }
if (-not $rt.WaitForExit(15000)) { $rt.Kill(); Write-Host "runtime TIMEOUT" }

if (-not (Test-Path $report)) { Write-Host "NO REPORT"; Get-Content (Join-Path $m0 "eval_runtime_stderr.log"); exit 1 }
$r = Get-Content $report -Raw -Encoding UTF8 | ConvertFrom-Json
Write-Host "model: $($r.model)   pass: $($r.pass_rate)   tokens in/out: $($r.tokens.prompt)/$($r.tokens.completion)"
foreach ($p in $r.summary.PSObject.Properties) {
    $s = $p.Value
    Write-Host ("{0}  {1}/{2}  calls {3}  errors {4}  {5}s  {6}" -f $p.Name, $s.passed, $s.total, $s.avg_tool_calls, $s.tool_errors, $s.avg_seconds, $s.task)
}
foreach ($run in $r.runs) { if (-not $run.ok) { Write-Host ("  FAIL {0}#{1}: {2} stop={3}" -f $run.task, $run.run, $run.detail, $run.stop) } }
