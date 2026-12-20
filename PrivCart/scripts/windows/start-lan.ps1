# Start PrivCart for devices on the same Wi-Fi: http://<this-laptop-IP>:5000
param([int]$Port = 5000)
. "$PSScriptRoot\_common.ps1"
Write-Host "Starting PrivCart (LAN mode, debug off, demo database)..." -ForegroundColor Green
$null = Start-PrivCartServer @("--lan") $Port
Write-Host "`nIf other laptops cannot connect, allow the port once (as Administrator): scripts\windows\allow-lan-firewall.ps1" -ForegroundColor Yellow
Write-Host "Stop with: scripts\windows\stop-external.ps1"
