# External access: LAN and Cloudflare Tunnel

`serve.py` exposes PrivCart to other devices **safely**:

- Debug mode is always **off**.
- It uses a separate demo database, `instance/external-demo.db`, seeded with demo data only. The PS6 dataset is never imported into it.
- The demo accounts get **new random passwords** on first run. They're printed once and saved to `instance/external-credentials.txt`, so the passwords published in the README don't work on an exposed server.
- The login page doesn't show demo credentials.
- Authentication, RBAC, CSRF, security headers, rate limiting and breach detection stay on.

Everything under `instance/` (databases, secret key, credentials, logs, PIDs) is git-ignored and never served.

## 1. Same Wi-Fi (LAN)

```powershell
cd PrivCart
scripts\windows\start-lan.bat           # or: python serve.py --lan
```

The console prints `LAN : http://<laptop-IP>:5000`. Open that URL on other laptops on the same Wi-Fi.

**One-time manual step (Administrator PowerShell):** allow the port through Windows Firewall, on Private networks only.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\windows\allow-lan-firewall.ps1
```

Also set the Wi-Fi network profile to **Private**. Guest or "client isolation" networks (common in offices, hotels and campuses) block device-to-device traffic; use the tunnel there.

## 2. Cloudflare Quick Tunnel (any network, HTTPS)

**One-time manual step:** install `cloudflared` with one of these:

```powershell
winget install --id Cloudflare.cloudflared -e      # needs an admin prompt
```

Or download `cloudflared-windows-amd64.exe` from https://github.com/cloudflare/cloudflared/releases, rename it to `cloudflared.exe`, and place it in `PrivCart\instance\bin\` (no install needed).

Then:

```powershell
scripts\windows\start-tunnel.bat          # app on 127.0.0.1 + tunnel; prints https://<random>.trycloudflare.com
scripts\windows\start-tunnel.ps1 -AlsoLan # same, plus LAN access
```

The public URL is also saved to `instance\run\public-url.txt`. It's temporary and changes on every start; Quick Tunnels need no Cloudflare account.

**How it stays secure through the tunnel:**
- **Trusted proxy:** `X-Forwarded-For/Proto/Host` and `CF-Connecting-IP` are honoured **only** from a loopback peer (cloudflared on this machine; see `modules/external_access.py`). Laptops talking to the server directly can't spoof their IP or pretend to be HTTPS; those headers are stripped.
- **HTTPS-aware:** behind the tunnel the app sees HTTPS. Session cookies are then marked `Secure` and HSTS is sent. Over plain-HTTP LAN, cookies stay usable.
- **Real-time:** Socket.IO checks the `Origin` against the public HTTPS host and refuses foreign origins. It works over `wss://` through the tunnel; the browser falls back to long-polling if WebSockets are blocked.
- **Correct client IPs:** audit logs, rate limiting and breach detection record the real visitor IP from Cloudflare, not `127.0.0.1`.

## 3. Shutdown

```powershell
scripts\windows\stop-external.bat
```

This stops the app and the tunnel; the public URL stops working immediately. In a console started with `python serve.py`, press **Ctrl+C**.

To reset the external demo database and its passwords, stop everything, delete `instance\external-demo.db` and `instance\external-credentials.txt`, and start again.

## 4. Testing checklist

| Test | How |
|---|---|
| LAN | From another laptop on the same Wi-Fi, open `http://<laptop-IP>:5000`, sign in with an account from `external-credentials.txt` |
| Tunnel | From a phone on mobile data (different network), open the `trycloudflare.com` URL |
| Login / roles | Sign in as customer, business, delivery and admin; each lands on its own dashboard |
| Navigation and APIs | Browse the store, add to cart, check out; the business accepts the order |
| Real-time | Keep the customer's Orders page open; when the business accepts, the status changes without a reload and the footer shows **Live** |
| Security | `/console`, `/instance/...` and `/config.py` return 404; old README passwords are rejected |

## 5. Troubleshooting

| Symptom | Fix |
|---|---|
| Other laptop can't reach the LAN URL | Run the firewall script, set the network to Private, and make sure both laptops are on the same Wi-Fi (not guest/isolated). Try `ping <laptop-IP>`. |
| Wrong IP printed | Several adapters exist (VPN, Hyper-V, WSL). Use the Wi-Fi adapter's IPv4 from `ipconfig`. |
| `cloudflared not found` | Install it (see section 2) or put `cloudflared.exe` in `instance\bin\`. |
| Tunnel starts but no URL | Check `instance\run\cloudflared.log`. Corporate networks may block outbound QUIC/7844; cloudflared retries over HTTP/2 automatically. Restart the script. |
| Footer shows "Reconnecting" | Real-time is falling back. Refresh; behind strict proxies the client uses long-polling (still live, slightly slower). |
| "Your session has expired" on forms | You opened the site under two hostnames (LAN IP and tunnel). Use one URL per browser session. |
| Port 5000 busy | `scripts\windows\start-lan.ps1 -Port 5050` (or `-Port` on start-tunnel). |
| Server failed to start | See `instance\run\server.err.log`. |

## Limits

The app uses Werkzeug's threaded development server with debug off, which is fine for demos and testing but not production traffic. Quick Tunnel URLs are temporary and unauthenticated: anyone with the link can reach the login page. Share it only with testers, and stop the tunnel when done.
