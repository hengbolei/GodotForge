# M1 Runtime lifecycle tests (ROADMAP G1-2, M1 exit criterion "Runtime down -> editor survives -> reconnects").
#   A: the plugin launches the Runtime itself; when the editor exits, the Runtime shuts itself down.
#   B: the Runtime is killed while the editor runs; the editor survives, relaunches it and reconnects.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m1_lifecycle.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
# Use the main executable (not the console wrapper) so the process id we see is the editor's own pid.
$godot = Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64.exe"
$data = Join-Path $env:LOCALAPPDATA "GodotForge"
$results = [ordered]@{}
Remove-Item Env:GODOTFORGE_INSTANCE -ErrorAction SilentlyContinue
Remove-Item Env:GODOTFORGE_M0_AUTOQUIT -ErrorAction SilentlyContinue

function Start-Editor([int]$quitAfter, [string]$stdout = "") {
    $env:GODOTFORGE_TEST_QUIT_AFTER_CONNECTS = "$quitAfter"
    $a = @{ FilePath = $godot; ArgumentList = @("--headless", "--editor", "--path", "`"$(Join-Path $root 'editor')`""); PassThru = $true; NoNewWindow = $true }
    if ($stdout) { $a.RedirectStandardOutput = $stdout }
    $p = Start-Process @a
    $null = $p.Handle   # keep a handle so ExitCode is still readable after the process exits
    $p
}
function Wait-LogLine([string]$log, [string]$pattern, [int]$seconds) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline) {
        if ((Test-Path $log) -and (Select-String -Path $log -Pattern $pattern -Quiet)) { return $true }
        Start-Sleep -Milliseconds 300
    }
    return $false
}
function Get-RuntimePid([string]$disc) {
    try { return [int]((Get-Content $disc -Raw | ConvertFrom-Json).pid) } catch { return -1 }
}

# ---- A ----------------------------------------------------------------------
$ed = Start-Editor 1
$log = Join-Path $data "logs\runtime-ed-$($ed.Id).log"
$disc = Join-Path $data "runtime\ed-$($ed.Id).json"
$results["A1 plugin launched runtime and connected"] = Wait-LogLine $log "editor connected" 90
$rtPid = Get-RuntimePid $disc
if (-not $ed.WaitForExit(30000)) { $ed.Kill() }
$results["A2 editor exited cleanly"] = ($ed.ExitCode -eq 0)
$results["A3 runtime shut down after editor exit"] = Wait-LogLine $log "shutting down|editor disconnected" 15
Start-Sleep -Seconds 3
$results["A4 runtime process gone"] = -not (Get-Process -Id $rtPid -ErrorAction SilentlyContinue)
$results["A5 discovery file removed"] = -not (Test-Path $disc)

# ---- B ----------------------------------------------------------------------
$edOut = Join-Path $env:TEMP "gf_lifecycle_b_stdout.log"
Remove-Item $edOut -ErrorAction SilentlyContinue
$ed = Start-Editor 2 $edOut
$log = Join-Path $data "logs\runtime-ed-$($ed.Id).log"
$disc = Join-Path $data "runtime\ed-$($ed.Id).json"
$results["B1 first connection"] = Wait-LogLine $log "editor connected" 90
$first = Get-RuntimePid $disc
Stop-Process -Id $first -Force
$results["B2 editor still alive after runtime killed"] = -not $ed.HasExited
$deadline = (Get-Date).AddSeconds(60)
$second = -1
while ((Get-Date) -lt $deadline -and -not $ed.HasExited) { Start-Sleep -Milliseconds 500 }
$second = Get-RuntimePid $disc
if (-not $ed.WaitForExit(5000)) { $ed.Kill() }
$results["B3 editor reconnected to a relaunched runtime (quit after 2nd connect)"] = ($ed.ExitCode -eq 0)
$connects = @(Select-String -Path $log -Pattern "editor connected").Count
$results["B4 runtime log shows a connection after relaunch"] = ($connects -ge 2)
Start-Sleep -Seconds 4
$results["B5 relaunched runtime exited with the editor (discovery file removed)"] = -not (Test-Path $disc)
# Dock state reported by the plugin (test hook): offline with sending disabled, then online again.
$dockLines = @(Select-String -Path $edOut -Pattern "GodotForge test: dock (online|offline) send_enabled=(\w+)" | ForEach-Object { $_.Matches[0].Groups[1].Value + "/" + $_.Matches[0].Groups[2].Value })
$results["B6 Dock showed offline with sending disabled, then online again ($($dockLines -join ' -> '))"] = (($dockLines -join ",") -eq "online/true,offline/false,online/true")

$ok = $true
foreach ($k in $results.Keys) { $mark = if ($results[$k]) { "PASS" } else { $ok = $false; "FAIL" }; Write-Host "[$mark] $k" }
Remove-Item Env:GODOTFORGE_TEST_QUIT_AFTER_CONNECTS -ErrorAction SilentlyContinue
if ($ok) { exit 0 } else { exit 1 }
