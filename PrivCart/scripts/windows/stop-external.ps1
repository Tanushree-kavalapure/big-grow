# Stop the PrivCart server and Cloudflare tunnel started by the start-*.ps1 scripts.
. "$PSScriptRoot\_common.ps1"
foreach ($name in @("cloudflared", "server")) {
    $pidFile = Join-Path $RunDir "$name.pid"
    if (Test-Path $pidFile) {
        $id = Get-Content $pidFile
        try { Stop-Process -Id $id -Force -ErrorAction Stop; Write-Host "Stopped $name (PID $id)" } catch { Write-Host "$name was not running" }
        Remove-Item $pidFile -Force
    }
}
Remove-Item (Join-Path $RunDir "public-url.txt") -ErrorAction SilentlyContinue
