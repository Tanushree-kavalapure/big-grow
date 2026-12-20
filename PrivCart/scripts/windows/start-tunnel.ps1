# Start PrivCart and a Cloudflare Quick Tunnel; prints the public https://*.trycloudflare.com URL.
param([int]$Port = 5000, [switch]$AlsoLan)
. "$PSScriptRoot\_common.ps1"
$cf = Find-Cloudflared
$mode = @("--tunnel"); if ($AlsoLan) { $mode += "--lan" }
Write-Host "Starting PrivCart (tunnel mode, debug off, demo database)..." -ForegroundColor Green
$null = Start-PrivCartServer $mode $Port

$cfLog = Join-Path $RunDir "cloudflared.log"
if (Test-Path $cfLog) { Remove-Item $cfLog -Force }
Write-Host "Starting Cloudflare Quick Tunnel..." -ForegroundColor Green
$tunnel = Start-Process -FilePath $cf -ArgumentList @("tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:$Port", "--logfile", $cfLog) `
    -WindowStyle Hidden -PassThru
Set-Content (Join-Path $RunDir "cloudflared.pid") $tunnel.Id

$url = $null
for ($i = 0; $i -lt 90 -and -not $url; $i++) {
    Start-Sleep -Seconds 1
    if (Test-Path $cfLog) {
        $m = Select-String -Path $cfLog -Pattern "https://[a-z0-9-]+\.trycloudflare\.com" | Select-Object -First 1
        if ($m) { $url = $m.Matches[0].Value }
    }
    if ($tunnel.HasExited) { break }
}
if (-not $url) { Get-Content $cfLog -Tail 30 -ErrorAction SilentlyContinue; throw "Tunnel did not start (see $cfLog)" }
Set-Content (Join-Path $RunDir "public-url.txt") $url
Write-Host "`n  Public URL: $url" -ForegroundColor Cyan
Write-Host "  (temporary; changes every time the tunnel restarts)"
Write-Host "  Accounts: instance\external-credentials.txt"
Write-Host "Stop with: scripts\windows\stop-external.ps1"
