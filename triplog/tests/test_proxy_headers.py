"""Behind a reverse proxy the app has to see the address the browser uses:
X-Forwarded-Proto and X-Forwarded-Host must get through the production server
(waitress) to ProxyFix. Waitress 3 drops them by default; passkeys then failed
on the origin check (the app saw http for an https page)."""
import socket
import threading

from waitress.server import create_server


def _ask(port, lines):
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        data = b""
        while True:
            part = s.recv(4096)
            if not part:
                break
            data += part
    return data.decode()


def _served(app_module, monkeypatch, lines):
    """The request as the app gets it: through waitress as it is started in
    production, and through the app's own ProxyFix."""
    seen = {}

    def probe(environ, start_response):
        seen.update(scheme=environ["wsgi.url_scheme"], host=environ["HTTP_HOST"],
                    addr=environ["REMOTE_ADDR"])
        start_response("200 OK", [("Content-Type", "text/plain"), ("Content-Length", "2")])
        return [b"ok"]

    # Exercise a deployment with an explicitly trusted proxy even when the default is direct.
    if not isinstance(app_module.app.wsgi_app, app_module.ProxyFix):
        monkeypatch.setattr(app_module.app, "wsgi_app", app_module.ProxyFix(app_module.app.wsgi_app, x_for=1, x_proto=1, x_host=1))
        monkeypatch.setitem(app_module.SERVE_OPTIONS, "clear_untrusted_proxy_headers", False)
    monkeypatch.setattr(app_module.app.wsgi_app, "app", probe)
    options = {k: v for k, v in app_module.SERVE_OPTIONS.items() if k != "_quiet"}
    server = create_server(app_module.app.wsgi_app, host="127.0.0.1", port=0, **options)
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    try:
        answer = _ask(server.effective_port, lines)
    finally:
        server.close()
        t.join(timeout=5)
    assert answer.startswith("HTTP/1.1 200"), answer
    return seen


def test_forwarded_headers_reach_the_app(app_module, monkeypatch):
    seen = _served(app_module, monkeypatch, [
        "GET / HTTP/1.1", "Host: 192.168.1.5:5000", "Connection: close",
        "X-Forwarded-Proto: https", "X-Forwarded-Host: car.example.org",
        "X-Forwarded-For: 203.0.113.7"])
    assert seen == {"scheme": "https", "host": "car.example.org", "addr": "203.0.113.7"}


def test_without_a_proxy_nothing_changes(app_module, monkeypatch):
    seen = _served(app_module, monkeypatch, [
        "GET / HTTP/1.1", "Host: localhost:5000", "Connection: close"])
    assert seen["scheme"] == "http" and seen["host"] == "localhost:5000"
