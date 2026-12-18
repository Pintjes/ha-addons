# © 2026 Pintjes. All rights reserved. See LICENSE.
"""A small app for test_live.py: each address answers the way some real app
does (compressed anyway, not in UTF-8, with a cookie reserved to HTTPS...).

python side_door/tests/upstream.py   (listens on 127.0.0.1:8000)
"""
import gzip
import json
import pathlib
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Fixed: test_live.py imports this file to compare what it receives
PORT = 8000
OWN = f"http://127.0.0.1:{PORT}/"

PAGE = (
    '<html><head><title>café</title></head><body><a href="/x">l</a><a href="//other.example/y">o</a>'
    f'<img src="{OWN}i.png"><script integrity="sha256-abc" src="/s.js"></script>'
    '<script>r.resolveUrl("/web");e.baseHref="/";var h=window.location.href;</script></body></html>'
)
# The app of test_browser.py, and the page it ends on
BROWSER = ('<!doctype html><html><head><script type="importmap">{"imports": {"mapped": "/module.js"}}</script></head>'
           "<body><script src=/browser.js></script></body></html>")
BROWSER_END = ('<!doctype html><html><body><pre id="seen"></pre><script>'
               'document.getElementById("seen").textContent = sessionStorage.getItem("seen");</script></body></html>')
POSTED = []
LATIN1 = '<html><head></head><body>café crème <a href="/x">l</a></body></html>'.encode("latin-1")


class App(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def answer(self, status, body=b"", headers=()):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        POSTED.append(body.decode("utf-8", "replace"))
        self.answer(200, body, [("Content-Type", "text/plain")])

    def do_GET(self):
        path = self.path.split("?")[0]
        html = [("Content-Type", "text/html; charset=utf-8")]
        if path == "/page":
            if self.headers.get("If-None-Match") == '"abc"':
                self.answer(304, headers=[("ETag", '"abc"')])
            else:
                self.answer(200, PAGE.encode(), html + [("ETag", '"abc"'), ("X-Frame-Options", "DENY"), (
                    "Content-Security-Policy", "default-src 'self' 'unsafe-inline'; frame-ancestors 'none'")])
        elif path in ("/csp-hash", "/csp-hosts"):
            # A policy that refuses a script of its own address
            policy = "script-src 'sha256-AAAA='" if path == "/csp-hash" else "default-src https://cdn.example"
            self.answer(200, b"<html><head></head></html>", html + [
                ("ETag", '"abc"'), ("Content-Security-Policy", policy + "; frame-ancestors 'none'")])
        elif path == "/csp-meta":
            self.answer(200, b'<html><head><meta http-equiv="Content-Security-Policy" '
                             b'content="script-src \'self\'; frame-ancestors \'none\'"></head></html>', html)
        elif path == "/sw.js":
            self.answer(200, b"self.addEventListener('fetch', function () {});",
                        [("Content-Type", "text/javascript"), ("Service-Worker-Allowed", "/")])
        elif path == "/speaks-for-the-address":
            self.answer(200, b"ok", [("Content-Type", "text/plain"), ("Clear-Site-Data", '"*"'), ("Alt-Svc", 'h3=":443"'),
                                     ("Strict-Transport-Security", "max-age=31536000; includeSubDomains")])
        elif path in ("/browser", "/browser-end"):
            self.answer(200, (BROWSER if path == "/browser" else BROWSER_END).encode(), html)
        elif path in ("/browser.js", "/module.js"):
            text = (pathlib.Path(__file__).with_name("browser.js").read_bytes() if path == "/browser.js"
                    else b'export default "module";')
            self.answer(200, text, [("Content-Type", "text/javascript; charset=utf-8")])
        elif path == "/posted":
            self.answer(200, json.dumps(POSTED).encode(), [("Content-Type", "application/json")])
        elif path == "/router.js":
            # How the routers of single-page apps read the address
            self.answer(200, b"let{window:i=document.defaultView}=r;a=location.pathname+e.location.href;"
                             b"let{history:t,location:n}=window;I(e,location);",
                        [("Content-Type", "text/javascript")])
        elif path == "/gzip":
            # Compressed although nobody asked for it
            self.answer(200, gzip.compress(PAGE.encode()), html + [("Content-Encoding", "gzip")])
        elif path == "/latin1":
            self.answer(200, LATIN1, [("Content-Type", "text/html; charset=iso-8859-1")])
        elif path == "/latin1-unsaid":
            self.answer(200, LATIN1, [("Content-Type", "text/html")])
        elif path == "/redirect":
            self.answer(302, headers=[("Location", "/login")])
        elif path == "/moved":
            self.answer(301, headers=[("Location", "/x"), ("Cache-Control", "max-age=31536000")])
        elif path == "/cookie":
            self.answer(200, b"ok", [("Content-Type", "text/plain"),
                                     ("Set-Cookie", "S=1; Path=/; Domain=127.0.0.1; Secure; HttpOnly; SameSite=None; Partitioned")])
        elif path == "/prefixed":
            # Names a browser keeps only with "Secure" (and "Path=/" for "__Host-")
            self.answer(200, b"ok", [("Content-Type", "text/plain"),
                                     ("Set-Cookie", "__Secure-c=1; Path=/; Secure; HttpOnly"),
                                     ("Set-Cookie", "__Host-h=2; Path=/; Secure")])
        elif path == "/graphql":
            # Its own address, plain and with the slashes escaped as JSON allows
            body = '{"u": "' + OWN + 'a", "v": "' + OWN.replace("/", "\\/") + 'b"}'
            self.answer(200, body.encode(), [("Content-Type", "application/graphql-response+json")])
        elif path == "/stream":
            # A stream of data: a first line, then the next one 3 s later
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for line, pause in ((f'{{"link": "{OWN}a"}}\n', 3), (f'{{"link": "{OWN}b"}}\n', 0)):
                data = line.encode()
                self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                self.wfile.flush()
                time.sleep(pause)
            self.wfile.write(b"0\r\n\r\n")
        elif path == "/pieces":
            # A page in two pieces, the second one holding another "<head>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for piece in (b'<html><head></head><body>\n', b"<script>var s = '<head>';</script></body></html>\n"):
                self.wfile.write(f"{len(piece):x}\r\n".encode() + piece + b"\r\n")
                self.wfile.flush()
                time.sleep(0.3)
            self.wfile.write(b"0\r\n\r\n")
        elif path == "/long":
            # A script on one line of 8 MB, sent in pieces
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            piece = b'a=fetch("/api/x");' + b"b" * 82
            for _ in range(8 * 1024 * 1024 // len(piece) // 40):
                data = piece * 40
                self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
            self.wfile.write(b"1\r\n\n\r\n0\r\n\r\n")
        elif path == "/ws":
            # The answer that opens a WebSocket, with a cookie
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Set-Cookie", "ws=1; Path=/; HttpOnly")
            self.end_headers()
            self.close_connection = True
        elif path == "/bin":
            self.answer(200, b'\x00\xff href="/x" \xe9', [("Content-Type", "application/octet-stream")])
        elif path == "/accel":
            # Asks nginx to answer with another of its places
            self.answer(200, b"own answer", [("Content-Type", "text/plain"),
                                             ("X-Accel-Redirect", "/app/one/echo")])
        elif path == "/echo":
            self.answer(200, json.dumps({name.lower(): value for name, value in self.headers.items()}).encode(),
                        [("Content-Type", "text/plain")])
        else:
            self.answer(404, b"not found", [("Content-Type", "text/plain")])

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), App).serve_forever()
