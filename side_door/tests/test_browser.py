# © 2026 Pintjes. All rights reserved. See LICENSE.
"""An app in Side Door, in a real Chrome (tests/browser.js).

Needs the same as test_live.py, and Chrome (its path in CHROME, or
google-chrome). Skipped without Chrome.
"""
import html
import http.client
import http.server
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest

INGRESS = "/api/hassio_ingress/TOKEN"
APP = INGRESS + "/app/one/"
CHROME = os.environ.get("CHROME") or shutil.which("google-chrome") or shutil.which("chromium")


class HomeAssistant(http.server.BaseHTTPRequestHandler):
    """What Home Assistant does between the browser and Side Door."""
    protocol_version = "HTTP/1.1"

    def relay(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        if not self.path.startswith(INGRESS + "/"):
            self.server.lost.append(self.path)
            self.send_error(404)
            return
        sent = {name: value for name, value in self.headers.items() if name.lower() not in ("host", "connection")}
        sent.update({"X-Ingress-Path": INGRESS, "X-Forwarded-Proto": "http", "X-Forwarded-Host": self.headers["Host"],
                     "X-Remote-User-Groups": "system-admin", "X-Remote-User-Name": "root"})
        door = http.client.HTTPConnection("127.0.0.1", 8792, timeout=20)
        door.request(self.command, self.path[len(INGRESS):], body, sent)
        answer = door.getresponse()
        data = answer.read()
        self.send_response(answer.status)
        for name, value in answer.getheaders():
            if name.lower() not in ("transfer-encoding", "content-length", "connection"):
                self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        door.close()

    do_GET = do_POST = relay

    def log_message(self, *args):
        pass


@unittest.skipUnless(CHROME, "Chrome is needed")
class Browser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), HomeAssistant)
        server.lost = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.home = f"http://127.0.0.1:{server.server_address[1]}"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
            done = subprocess.run(
                [CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--no-first-run", f"--user-data-dir={profile}",
                 "--virtual-time-budget=15000", "--dump-dom", cls.home + APP + "browser"],
                capture_output=True, text=True, encoding="utf-8", timeout=90)
        found = re.search(r'<pre id="seen">(.*?)</pre>', done.stdout, re.S)
        if not found:
            raise AssertionError(f"the app did not reach its last page:\n{done.stdout[-1500:]}\n{server.lost}")
        cls.seen = json.loads(html.unescape(found.group(1)))
        cls.lost = [path for path in server.lost if path != "/favicon.ico"]

    def test_the_routers_see_the_address_of_the_app(self):
        self.assertEqual(self.seen["react"], "/browser")
        self.assertEqual(self.seen["vue"], ["/browser", "/browser"])
        self.assertEqual(self.seen["nanostores"], "/browser")

    def test_the_page_is_loaded_once(self):
        self.assertEqual(self.seen["svelte"], 1)

    def test_what_the_app_sends_arrives(self):
        self.assertEqual(self.seen["request"], "saved")
        self.assertIn("bye", self.seen["beacon"])

    def test_addresses_put_on_elements(self):
        self.assertEqual(self.seen["srcset"], f"{APP}a.png 1x, {APP}b.png 2x")
        self.assertEqual(self.seen["object"], self.home + APP + "x.bin")
        self.assertEqual(self.seen["track"], self.home + APP + "x.vtt")
        self.assertEqual(self.seen["drawing"], [self.home + APP + "icons.svg#one", "#two"])

    def test_modules_are_found(self):
        self.assertEqual((self.seen["module"], self.seen["importmap"]), ("module", "module"))

    def test_channels_stay_in_the_app(self):
        self.assertEqual(self.seen["channel"], ["news", ["app hello"]])

    def test_nothing_goes_to_home_assistant(self):
        self.assertEqual(self.lost, [])


if __name__ == "__main__":
    unittest.main()
