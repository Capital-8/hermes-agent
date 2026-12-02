$ErrorActionPreference = 'Stop'
$MarkerPath = Join-Path $env:TEMP 'pin-probe-marker'
. (Join-Path $PWD 'scripts/desktop-update/marker.ps1')
function Start-Short { Start-Process -FilePath cmd.exe -ArgumentList '/c', 'ping -n 2 127.0.0.1 >nul' -WindowStyle Hidden -PassThru }
$hits = 0; $listed = 0; $alive = 0; $reusedUnpinned = 0
for ($round = 0; $round -lt 10; $round++) {
    $p = Start-Short
    $pin = Open-ProcessPin $p.Id (Get-ProcessCreationCt $p.Id)
    if ($pin.State -ne 'pinned') { throw "round ${round}: pin state $($pin.State)" }
    $p.WaitForExit()
    $id = $p.Id
    for ($i = 0; $i -lt 100; $i++) {
        $q = Start-Process -FilePath cmd.exe -ArgumentList '/c', 'exit' -WindowStyle Hidden -PassThru
        if ($q.Id -eq $id) { $hits++ }
    }
    if (Get-Process -Id $id -ErrorAction SilentlyContinue) { $listed++ }
    if ((Get-LiveProcessCt $id -Fresh).Alive) { $alive++ }
    if ($pin.Process.HasExited -ne $true) { throw "round ${round}: pinned process not exited" }
    $pin.Process.Dispose(); $p.Dispose()
    for ($i = 0; $i -lt 100; $i++) {
        $q = Start-Process -FilePath cmd.exe -ArgumentList '/c', 'exit' -WindowStyle Hidden -PassThru
        if ($q.Id -eq $id) { $reusedUnpinned++; break }
    }
}
"PINPROBE rounds=10 reused_while_pinned=$hits listed_after_exit=$listed probed_alive_after_exit=$alive reused_within_100_after_unpin=$reusedUnpinned"
