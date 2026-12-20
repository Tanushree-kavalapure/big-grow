"""Serve PrivCart to other devices: same Wi-Fi (LAN) and/or a Cloudflare Tunnel.

    python serve.py --lan            # http://<laptop-LAN-IP>:5000 for devices on the same network
    python serve.py --tunnel         # local only (127.0.0.1); cloudflared publishes it over HTTPS
    python serve.py --lan --tunnel   # both

Always: debug OFF, config "external" (trusted proxy = local cloudflared only), and a
separate demo database (instance/external-demo.db) seeded with demo data only. No
imported customer records. On first run the publicly documented demo passwords are
replaced with random ones, printed once and saved to instance/external-credentials.txt
(git-ignored).
"""
import argparse
import os
import secrets
import socket
import string
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ.setdefault("PRIVCART_ENV", "external")
os.environ["PRIVCART_AUTO_IMPORT_DATASET"] = "0"

from app import create_app  # noqa: E402
from modules.realtime import socketio  # noqa: E402

CRED_FILE = os.path.join(HERE, "instance", "external-credentials.txt")


def lan_addresses():
    """IPv4 addresses other devices can reach (primary route first)."""
    found = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))  # no packet is sent; picks the outbound interface
        found.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in found and not ip.startswith("127.") and not ip.startswith("169.254."):
                found.append(ip)
    except OSError:
        pass
    return found


def rotate_demo_passwords(app):
    """Replace the README-published demo passwords once per external database."""
    from werkzeug.security import generate_password_hash
    from database.db import connect
    from database.seed import DEMO_ACCOUNTS
    conn = connect(app.config["DATABASE"])
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS external_setup (key TEXT PRIMARY KEY, value TEXT)")
        if conn.execute("SELECT 1 FROM external_setup WHERE key = 'passwords_rotated'").fetchone():
            return None
        alphabet = string.ascii_letters + string.digits
        creds = []
        for email, _old, role, _name, _phone in DEMO_ACCOUNTS:
            pw = "".join(secrets.choice(alphabet) for _ in range(10)) + secrets.choice(string.digits)
            conn.execute("UPDATE users SET password_hash = ? WHERE email = ?", (generate_password_hash(pw), email))
            creds.append((role, email, pw))
        conn.execute("INSERT INTO external_setup VALUES ('passwords_rotated', datetime('now'))")
        conn.commit()
        os.makedirs(os.path.dirname(CRED_FILE), exist_ok=True)
        with open(CRED_FILE, "w", encoding="utf-8") as fh:
            fh.write("PrivCart external demo accounts (demo data only; keep this file private)\n")
            for role, email, pw in creds:
                fh.write(f"{role:<9} {email:<30} {pw}\n")
        return creds
    finally:
        conn.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lan", action="store_true", help="listen on all interfaces (0.0.0.0) for same-network devices")
    ap.add_argument("--tunnel", action="store_true", help="serve for a local Cloudflare Tunnel")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 5000)))
    args = ap.parse_args()
    if not (args.lan or args.tunnel):
        args.lan = True

    app = create_app(os.environ["PRIVCART_ENV"])
    assert not app.debug and not app.config.get("DEBUG"), "debug must be off when serving externally"
    creds = rotate_demo_passwords(app)
    host = "0.0.0.0" if args.lan else "127.0.0.1"

    print("\n=== PrivCart external access ===")
    print(f"Database : {app.config['DATABASE']} (demo data only)")
    print(f"Local    : http://127.0.0.1:{args.port}")
    if args.lan:
        for ip in lan_addresses():
            print(f"LAN      : http://{ip}:{args.port}   <- open this on other laptops on the same Wi-Fi")
    if args.tunnel:
        print("Tunnel   : start cloudflared (scripts/windows/start-tunnel.ps1); it prints the https URL")
    if creds:
        print("\nDemo accounts for this external database (new random passwords, shown once):")
        for role, email, pw in creds:
            print(f"  {role:<9} {email:<30} {pw}")
    print(f"Credentials file: {CRED_FILE}")
    print("Press Ctrl+C to stop.\n", flush=True)

    socketio.run(app, host=host, port=args.port, debug=False, use_reloader=False, allow_unsafe_werkzeug=True,
                 log_output=False)


if __name__ == "__main__":
    main()
