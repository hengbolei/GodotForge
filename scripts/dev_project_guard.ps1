# Dot-source from a live scenario (scripts/m1_s01.ps1, m2_s02.ps1, m3_s03.ps1): the dev editor project as it was
# before the run is put back afterwards. A real model in execute mode may also change files outside the scenario's
# own folder - the scripted developer applies every card, out-of-plan ones too - and the next scenario would then
# work on a polluted project (M10: an S-03 run changed editor/scripts/player.gd and editor/project.godot, and the
# following S-01 and S-03 runs failed on that).
#   $guard = Save-DevProject $root ... Restore-DevProject $guard
function Save-DevProject([string]$root) {
    $editor = Join-Path $root "editor"
    $files = @{}
    $files[(Join-Path $editor "project.godot")] = [System.IO.File]::ReadAllBytes((Join-Path $editor "project.godot"))
    foreach ($d in "scripts", "scenes") {
        $dir = Join-Path $editor $d
        if (Test-Path $dir) {
            Get-ChildItem $dir -Recurse -File | ForEach-Object { $files[$_.FullName] = [System.IO.File]::ReadAllBytes($_.FullName) }
        }
    }
    return @{ editor = $editor; files = $files }
}

function Restore-DevProject($guard) {
    $restored = 0; $removed = 0
    foreach ($kv in $guard.files.GetEnumerator()) {
        $now = if (Test-Path $kv.Key) { [System.IO.File]::ReadAllBytes($kv.Key) } else { $null }
        if ($null -eq $now -or -not [System.Linq.Enumerable]::SequenceEqual([byte[]]$now, [byte[]]$kv.Value)) {
            [System.IO.File]::WriteAllBytes($kv.Key, $kv.Value); $restored++
        }
    }
    foreach ($d in "scripts", "scenes") {
        $dir = Join-Path $guard.editor $d
        if (Test-Path $dir) {
            # a file the run created there (the editor's own .uid / .import companions included)
            Get-ChildItem $dir -Recurse -File | Where-Object { -not $guard.files.ContainsKey($_.FullName) } | ForEach-Object {
                Remove-Item $_.FullName -Force; $removed++
            }
        }
    }
    if ($restored -or $removed) { Write-Host ("dev project restored after the run: {0} file(s) put back, {1} new file(s) removed" -f $restored, $removed) }
}
