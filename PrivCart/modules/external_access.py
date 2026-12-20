"""Safe external access (LAN and Cloudflare Tunnel).

* Trusted proxy: X-Forwarded-* headers are honoured only when the request
  comes from a loopback address (cloudflared running on this machine). A
  laptop on the Wi-Fi talking to the server directly cannot spoof its IP or
  pretend the connection is HTTPS.
* Session cookies are marked Secure whenever the request arrived over HTTPS
  (through the tunnel) and stay usable over plain-HTTP LAN.
* HSTS is sent only on HTTPS responses.
"""
import ipaddress

from flask import request
from flask.sessions import SecureCookieSessionInterface
from werkzeug.middleware.proxy_fix import ProxyFix


class LoopbackProxyFix:
    """Apply ProxyFix only to requests from a local reverse proxy (cloudflared)."""

    def __init__(self, wsgi_app):
        self.raw = wsgi_app
        self.fixed = ProxyFix(wsgi_app, x_for=1, x_proto=1, x_host=1)

    def __call__(self, environ, start_response):
        try:
            peer = ipaddress.ip_address(environ.get("REMOTE_ADDR", ""))
            trusted = peer.is_loopback
        except ValueError:
            trusted = False
        if trusted and environ.get("HTTP_CF_CONNECTING_IP"):
            # Cloudflare's own header carries the real client IP; prefer it.
            environ["HTTP_X_FORWARDED_FOR"] = environ["HTTP_CF_CONNECTING_IP"]
        if not trusted:
            for header in ("HTTP_X_FORWARDED_FOR", "HTTP_X_FORWARDED_PROTO", "HTTP_X_FORWARDED_HOST",
                           "HTTP_CF_CONNECTING_IP"):
                environ.pop(header, None)  # never believe a direct client's proxy headers
            return self.raw(environ, start_response)
        return self.fixed(environ, start_response)


class RequestAwareSessionInterface(SecureCookieSessionInterface):
    def get_cookie_secure(self, app):
        return bool(app.config.get("SESSION_COOKIE_SECURE")) or request.is_secure


def configure(app):
    if app.config.get("TRUST_LOCAL_PROXY"):
        app.wsgi_app = LoopbackProxyFix(app.wsgi_app)
    app.session_interface = RequestAwareSessionInterface()

    @app.after_request
    def _hsts(resp):
        if request.is_secure:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return resp
