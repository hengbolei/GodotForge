# M1 Runtime lifecycle tests (ROADMAP G1-2, M1 exit criterion "Runtime down -> editor survives -> reconnects").
#   A: the plugin launches the Runtime itself; when the editor exits, the Runtime shuts itself down.
#   B: the Runtime is killed while the editor runs; the editor survives, relaunches it and reconnects.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m1_lifecycle.ps1
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$editorDir = if ($env:GODOTFORGE_TEST_PROJECT) { $env:GODOTFORGE_TEST_PROJECT } else { Join-Path $root "editor" }   # ci.ps1 runs suites side by side, each lane on its own copy of the project
# Use the main executable (not the console wrapper) so the process id we see is the editor's own pid.
$godot = Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64.exe"
$data = Join-Path $env:LOCALAPPDATA "GodotForge"
$results = [ordered]@{}
$editors = New-Object System.Collections.ArrayList
Remove-Item Env:GODOTFORGE_INSTANCE -ErrorAction SilentlyContinue
Remove-Item Env:GODOTFORGE_M0_AUTOQUIT -ErrorAction SilentlyContinue

function Start-Editor([int]$quitAfter, [string]$stdout = "") {
    $env:GODOTFORGE_TEST_QUIT_AFTER_CONNECTS = "$quitAfter"
    $a = @{ FilePath = $godot; ArgumentList = @("--headless", "--editor", "--path", "`"$($editorDir)`""); PassThru = $true; NoNewWindow = $true }
    if ($stdout) { $a.RedirectStandardOutput = $stdout }
    $p = Start-Process @a
    $null = $p.Handle   # keep a handle so ExitCode is still readable after the process exits
    [void]$editors.Add($p)
    $p
}
# Logs and discovery files are named after the editor's pid, and Windows reuses pids: an earlier editor's
# log with the same name may already hold the line we wait for. So count only the matches beyond those
# present when this editor started, and take a discovery file only if it was written after that.
function Count-LogLine([string]$log, [string]$pattern) {
    if (-not (Test-Path $log)) { return 0 }
    return @(Select-String -Path $log -Pattern $pattern).Count
}
function Wait-LogLine([string]$log, [string]$pattern, [int]$seconds, [int]$before) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline) {
        if ((Count-LogLine $log $pattern) -gt $before) { return $true }
        Start-Sleep -Milliseconds 300
    }
    return $false
}
function Get-RuntimePid([string]$disc, [datetime]$since) {
    try {
        if ((Get-Item $disc).LastWriteTime -lt $since) { return -1 }
        return [int]((Get-Content $disc -Raw | ConvertFrom-Json).pid)
    } catch { return -1 }
}
function Wait-RuntimePid([string]$disc, [datetime]$since, [int]$seconds) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline) {
        $p = Get-RuntimePid $disc $since
        if ($p -gt 0) { return $p }
        Start-Sleep -Milliseconds 300
    }
    return -1
}
$CONNECTED = "editor connected"
$LEFT = "shutting down|editor disconnected"

try {
    # ---- A ----------------------------------------------------------------------
    $since = (Get-Date).AddSeconds(-1)
    $ed = Start-Editor 1
    $log = Join-Path $data "logs\runtime-ed-$($ed.Id).log"
    $disc = Join-Path $data "runtime\ed-$($ed.Id).json"
    $nConn = Count-LogLine $log $CONNECTED
    $nLeft = Count-LogLine $log $LEFT
    # the pid first: this editor quits right after connecting, and the Runtime then removes its discovery file
    $rtPid = Wait-RuntimePid $disc $since 90
    $results["A1 plugin launched runtime and connected"] = Wait-LogLine $log $CONNECTED 90 $nConn
    if (-not $ed.WaitForExit(30000)) { $ed.Kill() }
    $results["A2 editor exited cleanly"] = ($ed.ExitCode -eq 0)
    $results["A3 runtime shut down after editor exit"] = Wait-LogLine $log $LEFT 15 $nLeft
    # gone within 15 s (it logged "shutting down"; under CI load the process itself can take a few seconds to end)
    $deadline = (Get-Date).AddSeconds(15)
    while ($rtPid -gt 0 -and (Get-Process -Id $rtPid -ErrorAction SilentlyContinue) -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 300 }
    $results["A4 runtime process gone (runtime pid $rtPid)"] = ($rtPid -gt 0) -and -not (Get-Process -Id $rtPid -ErrorAction SilentlyContinue)
    $results["A5 discovery file removed"] = -not (Test-Path $disc)

    # ---- B ----------------------------------------------------------------------
    $edOut = Join-Path $env:TEMP "gf_lifecycle_b_stdout.log"
    Remove-Item $edOut -ErrorAction SilentlyContinue
    $since = (Get-Date).AddSeconds(-1)
    $ed = Start-Editor 2 $edOut
    $log = Join-Path $data "logs\runtime-ed-$($ed.Id).log"
    $disc = Join-Path $data "runtime\ed-$($ed.Id).json"
    $nConn = Count-LogLine $log $CONNECTED
    $results["B1 first connection"] = Wait-LogLine $log $CONNECTED 90 $nConn
    $first = Wait-RuntimePid $disc $since 10
    if ($first -gt 0) { Stop-Process -Id $first -Force -ErrorAction SilentlyContinue }
    $results["B2 editor still alive after runtime killed (runtime pid $first)"] = ($first -gt 0) -and -not $ed.HasExited
    $deadline = (Get-Date).AddSeconds(60)
    while ((Get-Date) -lt $deadline -and -not $ed.HasExited) { Start-Sleep -Milliseconds 500 }
    if (-not $ed.WaitForExit(5000)) { $ed.Kill() }
    $results["B3 editor reconnected to a relaunched runtime (quit after 2nd connect)"] = ($ed.ExitCode -eq 0)
    $results["B4 runtime log shows a connection after relaunch"] = ((Count-LogLine $log $CONNECTED) - $nConn -ge 2)
    $deadline = (Get-Date).AddSeconds(15)
    while ((Test-Path $disc) -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 300 }
    $results["B5 relaunched runtime exited with the editor (discovery file removed)"] = -not (Test-Path $disc)
    # Dock state reported by the plugin (test hook): offline with sending disabled, then online again.
    $dockLines = @(Select-String -Path $edOut -Pattern "GodotForge test: dock (online|offline) send_enabled=(\w+)" | ForEach-Object { $_.Matches[0].Groups[1].Value + "/" + $_.Matches[0].Groups[2].Value })
    $results["B6 Dock showed offline with sending disabled, then online again ($($dockLines -join ' -> '))"] = (($dockLines -join ",") -eq "online/true,offline/false,online/true")
} catch {
    $results["script error: $($_.Exception.Message)"] = $false
} finally {
    # Never leave an editor behind: it would hold the caller's output pipe open and stall CI.
    foreach ($e in $editors) { if (-not $e.HasExited) { try { $e.Kill() } catch {} } }
    Remove-Item Env:GODOTFORGE_TEST_QUIT_AFTER_CONNECTS -ErrorAction SilentlyContinue
}

$ok = $true
foreach ($k in $results.Keys) { $mark = if ($results[$k]) { "PASS" } else { $ok = $false; "FAIL" }; Write-Host "[$mark] $k" }
if ($ok) { exit 0 } else { exit 1 }
