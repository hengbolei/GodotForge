# M7 exit, live: a real model started only from touchpoints in the real editor (m7/touch_live_test.gd) - 解释 a node
# from the scene tree, then 修复这段 on a selected function with a real bug; the fix is reviewed in the Dock, applied
# (the written lines marked) and undone again. The Dock is never brought to the front.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m7_live.ps1 [-Provider deepseek]
#   deepseek: needs DEEPSEEK_API_KEY (user environment variable or credential store). Content of the test files is
#             sent to it; the egress confirmation is clicked in the Dock inside a throw-away data directory (the
#             developer's own grants are untouched). Costs a few cents.
param([string]$Provider = "deepseek")
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$godot = Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64_console.exe"
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$m7 = Join-Path $root "docs\m7"
$report = Join-Path $m7 "live_report_$Provider.json"
$instance = "m7live"
$data = Join-Path $env:TEMP ("gf_m7live_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$work = Join-Path $data "work"
New-Item -ItemType Directory -Force $work, $m7 | Out-Null
if (Test-Path $report) { Remove-Item $report }
Remove-Item (Join-Path $root "editor\.godot\editor\editor_layout.cfg") -ErrorAction SilentlyContinue
Remove-Item (Join-Path $root "editor\m7_live") -Recurse -Force -ErrorAction SilentlyContinue
if (-not $env:DEEPSEEK_API_KEY) { $env:DEEPSEEK_API_KEY = [Environment]::GetEnvironmentVariable("DEEPSEEK_API_KEY", "User") }
$rt = $null; $ed = $null
try {
    $env:GODOTFORGE_DATA_DIR = $data
    $env:GODOTFORGE_DEFAULT_PROVIDER = $Provider
    $env:GODOTFORGE_RECORD = Join-Path $root "tests\contract\recordings\m7_live_$Provider.jsonl"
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
    $env:GODOTFORGE_TEST_M7_LIVE = $Provider
    $ed = Start-Process -FilePath $godot -NoNewWindow -ArgumentList "--headless","--editor","--path","`"$(Join-Path $root 'editor')`"" -PassThru `
        -RedirectStandardOutput (Join-Path $work "editor_stdout.log") -RedirectStandardError (Join-Path $work "editor_stderr.log")
    $null = $ed.Handle
    if (-not $ed.WaitForExit(900000)) { $ed.Kill(); Write-Host "editor TIMEOUT" }
} finally {
    if ($ed -and -not $ed.HasExited) { $ed.Kill() }
    if ($rt -and -not $rt.HasExited) { $rt.Kill() }
    Remove-Item (Join-Path $root "editor\m7_live") -Recurse -Force -ErrorAction SilentlyContinue
}
if (-not (Test-Path $report)) { Write-Host "NO REPORT"; Get-Content (Join-Path $work "editor_stderr.log") -Tail 20; Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue; exit 1 }
Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue
$r = Get-Content $report -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($c in $r.checks) { Write-Host ("[{0}] {1}" -f $(if ($c.ok) { "PASS" } else { "FAIL" }), $c.name) }
Write-Host ("{0}: {1}s" -f $r.provider, [math]::Round($r.seconds, 1))
Write-Host ("overall: {0}" -f $(if ($r.ok) { "PASS" } else { "FAIL" }))
if ($r.ok) { exit 0 } else { exit 1 }
