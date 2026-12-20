# Shared helpers for the PrivCart external-access scripts.
$ErrorActionPreference = "Stop"
$AppDir   = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$RunDir   = Join-Path $AppDir "instance\run"
New-Item -ItemType Directory -Force -Path $RunDir | Out-Null

function Find-Python {
    $candidates = @(
        (Join-Path $AppDir ".venv\Scripts\python.exe"),
        (Join-Path $AppDir "..\.venv\Scripts\python.exe"),
        "python", "py"
    )
    foreach ($c in $candidates) {
        try {
            & $c -c "import flask, flask_socketio" 2>$null
            if ($LASTEXITCODE -eq 0) { return $c }
        } catch {}
    }
    throw "No Python with Flask-SocketIO found. Run: python -m pip install -r requirements.txt"
}

function Find-Cloudflared {
    $cmd = Get-Command cloudflared -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($p in @((Join-Path $AppDir "instance\bin\cloudflared.exe"), "$env:ProgramFiles\cloudflared\cloudflared.exe", "${env:ProgramFiles(x86)}\cloudflared\cloudflared.exe",
                     "$env:LOCALAPPDATA\Microsoft\WinGet\Links\cloudflared.exe")) {
        if (Test-Path $p) { return $p }
    }
    $pkg = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Recurse -Filter cloudflared.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($pkg) { return $pkg.FullName }
    throw "cloudflared not found. Install it with: winget install --id Cloudflare.cloudflared -e"
}

function Start-PrivCartServer([string[]]$Mode, [int]$Port) {
    $py = Find-Python
    $log = Join-Path $RunDir "server.log"
    $proc = Start-Process -FilePath $py -ArgumentList (@("serve.py") + $Mode + @("--port", $Port)) `
        -WorkingDirectory $AppDir -RedirectStandardOutput $log -RedirectStandardError (Join-Path $RunDir "server.err.log") `
        -WindowStyle Hidden -PassThru
    Set-Content (Join-Path $RunDir "server.pid") $proc.Id
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Milliseconds 500
        try { if ((Invoke-WebRequest "http://127.0.0.1:$Port/login" -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200) { break } } catch {}
        if ($proc.HasExited) { Get-Content (Join-Path $RunDir "server.err.log") -Tail 20; throw "Server failed to start" }
    }
    Get-Content $log | Where-Object { $_ -match "Local|LAN|Tunnel|Database|account|admin|customer|business|delivery|Credentials" }
    return $proc
}
