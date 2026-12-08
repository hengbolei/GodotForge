# M4 acceptance, live: A-10 (a project with egress "deny" sends nothing) and the budget stop, with the real
# DeepSeek adapter and two independent network monitors on the Runtime process:
#   1. Python audit hook (GODOTFORGE_NET_AUDIT): every socket.connect / getaddrinfo, however short-lived
#   2. the operating system: Get-NetTCPConnection for the Runtime's process, sampled every 100 ms
# Phases (benchmarks/evaluator/run_a10.py): deny -> control (one short DeepSeek call, so the monitors are
# shown to see it) -> budget (a daily limit below the control's cost: the next task stops before calling).
# Needs DEEPSEEK_API_KEY (user environment variable or credential store); the key is passed only to the
# Runtime process. Cost: one short question. Writes docs/m4/a10_report.json (no key, no local paths).
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m4_a10.ps1
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$work = Join-Path $env:TEMP ("gf_a10_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$data = Join-Path $work "data"
$project = Join-Path $work "project"
New-Item -ItemType Directory -Force $data, $project | Out-Null
if (-not $env:DEEPSEEK_API_KEY) { $env:DEEPSEEK_API_KEY = [Environment]::GetEnvironmentVariable("DEEPSEEK_API_KEY", "User") }
if (-not $env:DEEPSEEK_API_KEY) { Write-Host "DEEPSEEK_API_KEY not set: skipped"; exit 1 }

$instance = "a10test"
$net = Join-Path $work "net_audit.jsonl"
$os = Join-Path $work "os_connections.jsonl"
$phases = Join-Path $work "phases.json"
$env:GODOTFORGE_DATA_DIR = $data
$env:GODOTFORGE_NET_AUDIT = $net
$env:GODOTFORGE_DEFAULT_PROVIDER = "deepseek"
Remove-Item Env:GODOTFORGE_RECORD -ErrorAction SilentlyContinue
$rt = Start-Process -FilePath $py -ArgumentList "-m","godotforge_runtime","--mode","serve","--instance",$instance `
    -WorkingDirectory (Join-Path $root "runtime") -NoNewWindow -PassThru `
    -RedirectStandardError (Join-Path $work "runtime_stderr.log") -RedirectStandardOutput (Join-Path $work "runtime_stdout.log")
Remove-Item Env:GODOTFORGE_NET_AUDIT
$disc = Join-Path $data "runtime\$instance.json"
$deadline = (Get-Date).AddSeconds(20)
while (-not (Test-Path $disc)) {
    if ((Get-Date) -gt $deadline) { $rt.Kill(); throw "runtime did not write discovery file" }
    Start-Sleep -Milliseconds 200
}

# OS-level monitor: the Runtime's TCP connections, every 100 ms, in the background
$sampler = Start-Job -ArgumentList $rt.Id, $os -ScriptBlock {
    param($procId, $out)
    # the venv's python.exe is a launcher: the Runtime itself is its child process - watch both
    $ids = @($procId) + @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$procId" | ForEach-Object { $_.ProcessId })
    while ($true) {
        $t = [double]([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()) / 1000
        Get-NetTCPConnection -OwningProcess $ids -ErrorAction SilentlyContinue |
            Where-Object { $_.RemoteAddress -and $_.RemoteAddress -notin @("0.0.0.0", "::") } |
            ForEach-Object { (@{ t = $t; remote = $_.RemoteAddress; port = $_.RemotePort; state = "$($_.State)" } | ConvertTo-Json -Compress) |
                Add-Content -Path $out -Encoding UTF8 }
        Start-Sleep -Milliseconds 100
    }
}

$env:GODOTFORGE_DATA_DIR = $data
& $py (Join-Path $root "benchmarks\evaluator\run_a10.py") --instance $instance --data $data --project $project --out $phases
$driverOk = $LASTEXITCODE -eq 0
Stop-Job $sampler; Remove-Job $sampler
if (-not $rt.HasExited) { $rt.Kill() }

# split both monitors by phase; loopback (the editor link) is not egress
$p = Get-Content $phases -Raw -Encoding UTF8 | ConvertFrom-Json
$audit = @(if (Test-Path $net) { Get-Content $net -Encoding UTF8 | ForEach-Object { $_ | ConvertFrom-Json } })
$tcp = @(if (Test-Path $os) { Get-Content $os -Encoding UTF8 | ForEach-Object { $_ | ConvertFrom-Json } })
function In-Phase($t, $name) { $r = $p.phases.$name; return ($t -ge $r[0]) -and ($t -le $r[1]) }
function Remote($a) { return -not ($a -match '^(127\.|::1$|::ffff:127\.)') }
$summary = [ordered]@{}
foreach ($ph in "deny", "control", "budget") {
    $summary[$ph] = [ordered]@{
        audit_non_loopback = @($audit | Where-Object { (In-Phase $_.t $ph) -and -not $_.loopback } | ForEach-Object { "$($_.event) $($_.host)" } | Sort-Object -Unique)
        os_remote = @($tcp | Where-Object { (In-Phase $_.t $ph) -and (Remote $_.remote) } | ForEach-Object { "$($_.remote):$($_.port)" } | Sort-Object -Unique)
        audit_events = @($audit | Where-Object { In-Phase $_.t $ph }).Count
    }
}
$checks = @($p.checks)
$checks += [pscustomobject]@{ name = "A-10: no non-loopback attempt during deny (audit hook)"; ok = ($summary.deny.audit_non_loopback.Count -eq 0); detail = $summary.deny.audit_non_loopback }
$checks += [pscustomobject]@{ name = "A-10: no remote TCP connection during deny (operating system)"; ok = ($summary.deny.os_remote.Count -eq 0); detail = $summary.deny.os_remote }
$checks += [pscustomobject]@{ name = "control: the audit hook saw DeepSeek"; ok = (@($summary.control.audit_non_loopback | Where-Object { $_ -match "deepseek" }).Count -gt 0); detail = $summary.control.audit_non_loopback }
$checks += [pscustomobject]@{ name = "control: the operating system saw a remote connection"; ok = ($summary.control.os_remote.Count -gt 0); detail = $summary.control.os_remote }
$checks += [pscustomobject]@{ name = "budget stop: no DeepSeek attempt after the limit (audit hook)"; ok = (@($summary.budget.audit_non_loopback | Where-Object { $_ -match "getaddrinfo|connect" -and $_ -match "deepseek" }).Count -eq 0); detail = $summary.budget.audit_non_loopback }
foreach ($c in $checks) { Write-Host ("[{0}] {1}" -f $(if ($c.ok) { "PASS" } else { "FAIL" }), $c.name) }
$ok = $driverOk -and -not ($checks | Where-Object { -not $_.ok })
# the report keeps host names and addresses (no key, no local paths)
$json = [pscustomobject]@{ ok = $ok; checks = $checks; monitors = $summary; generated_at = (Get-Date).ToUniversalTime().ToString("s") } |
    ConvertTo-Json -Depth 6
# since M9 policy.get carries the MCP client configuration, with absolute paths: keep them out of the report (M10)
foreach ($pair in @(@($env:TEMP, "%TEMP%"), @($root, "<repo>"), @($env:USERPROFILE, "%USERPROFILE%"))) {
    if (-not $pair[0]) { continue }
    foreach ($form in @($pair[0], $pair[0].Replace("\", "\\"), $pair[0].Replace("\", "/"))) {
        $json = [regex]::Replace($json, [regex]::Escape($form), $pair[1].Replace("\", "\\"), "IgnoreCase")
    }
}
Set-Content -Path (Join-Path $root "docs\m4\a10_report.json") -Value $json -Encoding UTF8
Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
Write-Host ("overall: {0}" -f $(if ($ok) { "PASS" } else { "FAIL" }))
if ($ok) { exit 0 } else { exit 1 }
