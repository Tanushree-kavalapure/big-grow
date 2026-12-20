# Run once as Administrator: allow inbound TCP on the PrivCart port for PRIVATE networks only.
param([int]$Port = 5000)
New-NetFirewallRule -DisplayName "PrivCart LAN ($Port)" -Direction Inbound -Protocol TCP -LocalPort $Port `
    -Action Allow -Profile Private | Format-List DisplayName, Enabled, Profile
Write-Host "Make sure your Wi-Fi is set to 'Private' network (Settings > Network > Wi-Fi > Network profile type)."
