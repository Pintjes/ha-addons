# © 2026 Pintjes. All rights reserved. See LICENSE.
"""The add-on at work, in front of tests/upstream.py: real nginx, real script.

Needs the add-on running on port 8792 with tests/options_live.json, and
upstream.py on port 8000 (see the "Live test" step of .github/workflows/ci.yml).
"""
import gzip
import http.client
import importlib.util
import json
import pathlib
import re
import time
import unittest
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("upstream", HERE / "upstream.py")
upstream = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upstream)

DOOR = "http://127.0.0.1:8792"
INGRESS = "/api/hassio_ingress/TOKEN"
APP = INGRESS + "/app/one/"
PUBLIC = "http://ha.test:8123"
# What Home Assistant adds to a request it relays
RELAY = {"X-Ingress-Path": INGRESS, "X-Forwarded-Proto": "http", "X-Forwarded-Host": "ha.test:8123",
         "X-Forwarded-For": "192.168.1.50"}
# An administrator, unless a test says who is looking
FROM_HA = dict(RELAY, **{"X-Remote-User-Groups": "system-admin", "X-Remote-User-Name": "root"})
# Another way to write a path to the app "one", which alice does not have
AROUND = ("/app/one/echo", "/app/shared/../one/echo", "/app/shared/%2e%2e/one/echo",
          "/app/shared/%2E%2E%2Fone/echo", "/app/shared/..%2fone/echo", "//app//one//echo", "/app/./one/echo",
          "/app%2Fone%2Fecho", "/%61pp/one/echo", "/app/named/../one/echo", "/app/one/echo?/app/shared/",
          "/app/one/echo%0A", "/app/one/%0A/../echo", "http://elsewhere/app/one/echo")


def ask(path, user=None, groups="system-users", method="GET", headers=()):
    """(status, body) of a request sent with the path as it is written."""
    connection = http.client.HTTPConnection("127.0.0.1", 8792, timeout=10)
    connection.putrequest(method, path)
    sent = list(RELAY.items()) + list(headers)
    if user is not None:
        sent += [("X-Remote-User-Name", user.encode("utf-8")), ("X-Remote-User-Groups", groups)]
    for name, value in sent:
        connection.putheader(name, value)
    if method == "POST":
        connection.putheader("Content-Length", "0")
    connection.endheaders()
    answer = connection.getresponse()
    body = answer.read()
    connection.close()
    return answer.status, body


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


opener = urllib.request.build_opener(NoRedirect)


def get(path, headers=None):
    """(status, headers, body) of an address of the add-on."""
    request = urllib.request.Request(DOOR + path, headers=dict(FROM_HA, **(headers or {})))
    try:
        with opener.open(request, timeout=10) as answer:
            return answer.status, answer.headers, answer.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()


class Live(unittest.TestCase):
    def test_tabs_page_lists_the_apps_that_are_not_hidden(self):
        status, _, body = get("/")
        self.assertEqual(status, 200)
        self.assertIn(b'data-app="one"', body)
        self.assertNotIn(b'data-app="two"', body)

    def test_hidden_app_is_not_relayed(self):
        self.assertEqual(get("/app/two/page")[0], 404)

    def test_page_is_rewritten(self):
        status, headers, body = get("/app/one/page")
        text = body.decode("utf-8")
        self.assertEqual(status, 200)
        self.assertIn("<title>café</title>", text)
        self.assertIn(f'<a href="{APP}x">', text)
        self.assertIn('<a href="//other.example/y">', text)
        self.assertIn(f'<img src="{PUBLIC}{APP}i.png">', text)
        self.assertIn(f'<script src="{APP}s.js">', text)
        self.assertNotIn("integrity=", text)
        # Upper and lower case are told apart: these are not paths after 'url(' or 'href='
        self.assertIn('r.resolveUrl("/web");e.baseHref="/";', text)
        self.assertIn("var h=window.__sd_loc.href;", text)
        self.assertIn(f'<head><script src="{INGRESS}/side_door_shim.js" data-base="{APP}" '
                      f'data-own="http://127.0.0.1:8000/"></script>', text)
        self.assertIsNone(headers.get("X-Frame-Options"))
        self.assertEqual(headers.get("Content-Security-Policy"), "default-src 'self' 'unsafe-inline'")
        self.assertTrue(headers.get("ETag").startswith('W/"sd'))

    def test_unchanged_page_is_not_sent_again(self):
        etag = get("/app/one/page")[1].get("ETag")
        self.assertEqual(get("/app/one/page", {"If-None-Match": etag})[0], 304)
        # An ETag of another version or configuration is not passed on
        self.assertEqual(get("/app/one/page", {"If-None-Match": '"abc"'})[0], 200)

    def test_policy_of_fingerprints_gets_a_nonce_for_the_injected_script(self):
        nonces = set()
        for _ in range(2):
            _, headers, body = get("/app/one/csp-hash")
            nonce = re.search(rb' nonce="([A-Za-z0-9+/]{24})"></script>', body)
            self.assertIsNotNone(nonce, body)
            nonces.add(nonce.group(1))
            self.assertEqual(headers.get("Content-Security-Policy"),
                             f"script-src 'sha256-AAAA=' 'nonce-{nonce.group(1).decode()}'")
            self.assertIsNone(headers.get("ETag"))
            self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertEqual(len(nonces), 2)

    def test_policy_of_addresses_gets_the_address_of_the_injected_script(self):
        headers = get("/app/one/csp-hosts")[1]
        self.assertEqual(headers.get("Content-Security-Policy"),
                         f"default-src https://cdn.example {PUBLIC}{INGRESS}/side_door_shim.js")

    def test_policy_written_in_the_page_comes_after_the_injected_script(self):
        body = get("/app/one/csp-meta")[2]
        self.assertIn(b'content="script-src \'self\'">', body)
        self.assertLess(body.index(b"side_door_shim.js"), body.index(b"Content-Security-Policy"))

    def test_an_app_does_not_speak_for_the_whole_address(self):
        status, headers, _ = get("/app/one/speaks-for-the-address")
        self.assertEqual(status, 200)
        for name in ("Clear-Site-Data", "Strict-Transport-Security", "Alt-Svc"):
            self.assertIsNone(headers.get(name), name)

    def test_routers_read_the_address_of_the_app(self):
        self.assertEqual(get("/app/one/router.js")[2], b"let{window:i=document.__sd_view}=r;"
                         b"a=globalThis.__sd_here(location).pathname+globalThis.__sd_here(e.location).href;"
                         b"let{history:t,location:n}=document.__sd_view;I(e,globalThis.__sd_here(location));")

    def test_scope_of_a_service_worker_stays_in_the_app(self):
        self.assertEqual(get("/app/one/sw.js")[1].get("Service-Worker-Allowed"), APP)

    def test_script_of_a_worker_gets_the_script_of_side_door_first(self):
        for asked in ({"Sec-Fetch-Dest": "serviceworker"}, {"Sec-Fetch-Dest": "worker"}, {"Service-Worker": "script"}):
            status, headers, body = get("/app/one/sw.js", asked)
            text = body.decode("utf-8")
            self.assertEqual(status, 200)
            self.assertTrue(text.startswith('self.__sd_worker={"base":"' + APP + '","part":"side_door/one/",'), text[:200])
            self.assertIn("__sd_worker_done", text)
            self.assertTrue(text.endswith("self.addEventListener('fetch', function () {});"), text[-80:])
            self.assertIsNone(headers.get("ETag"))
        # Asked as any other script: left as it is
        self.assertEqual(get("/app/one/sw.js")[2], b"self.addEventListener('fetch', function () {});")

    def test_a_marked_address_is_the_script_of_a_worker(self):
        # What the browser says over plain HTTP (nothing), and after a service
        # worker asked for the script again ("empty")
        for asked in ({}, {"Sec-Fetch-Dest": "empty"}):
            status, headers, body = get("/app/one/sw.js?side_door_as=worker", asked)
            self.assertEqual(status, 200)
            self.assertTrue(body.startswith(b"self.__sd_worker={"), body[:200])
            self.assertIsNone(headers.get("ETag"))
        # A module worker imports Side Door first, from its own address
        body = get("/app/one/sw.js?v=1&side_door_as=module")[2]
        self.assertEqual(body, b'import "./sw.js?side_door_as=boot";\nself.addEventListener(\'fetch\', function () {});')
        body = get("/app/one/sw.js?side_door_as=boot")[2]
        self.assertTrue(body.startswith(b"self.__sd_worker={"), body[:200])
        self.assertIn(b"__sd_worker_done", body)
        self.assertNotIn(b"self.addEventListener('fetch', function () {});", body)

    def test_service_workers_turned_off_for_an_app(self):
        body = get("/app/three/sw.js", {"Sec-Fetch-Dest": "serviceworker"})[2]
        self.assertEqual(body.count(b"self.registration.unregister()"), 1)
        self.assertNotIn(b"__sd_worker", body)
        self.assertIn(b' data-sw="off"></script>', get("/app/three/page")[2])
        self.assertNotIn(b"data-sw", get("/app/one/page")[2])

    def test_device_changes_the_user_agent_of_its_app_only(self):
        asked = {"User-Agent": "Browser/1.0"}
        self.assertEqual(json.loads(get("/app/one/echo", asked)[2])["user-agent"], "Browser/1.0")
        told = json.loads(get("/app/three/echo", asked)[2])["user-agent"]
        self.assertIn("iPhone", told)
        self.assertNotIn("Browser/1.0", told)

    def test_scripts_of_side_door(self):
        status, headers, body = get("/side_door_shim.js")
        self.assertEqual(status, 200)
        self.assertRegex(body.decode("utf-8"), r'var MARK = "sd[0-9a-f]{10}";')
        self.assertEqual(headers.get("Cache-Control"), "no-cache")
        # The text of web/worker.js, for the workers made from a text
        self.assertRegex(body.decode("utf-8"), r'var WORKER_SOURCE = "// .+";')
        status, _, body = get("/side_door_worker.js")
        self.assertEqual(status, 200)
        self.assertIn(b"__sd_worker_done", body)

    def test_compressed_answer_is_left_alone(self):
        status, headers, body = get("/app/one/gzip")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Encoding"), "gzip")
        self.assertEqual(gzip.decompress(body).decode("utf-8"), upstream.PAGE)

    def test_page_not_in_utf8_is_left_alone(self):
        for path in ("/app/one/latin1", "/app/one/latin1-unsaid"):
            status, _, body = get(path)
            self.assertEqual(status, 200)
            self.assertEqual(body, upstream.LATIN1, path)

    def test_binary_answer_is_left_alone(self):
        self.assertEqual(get("/app/one/bin")[2], b'\x00\xff href="/x" \xe9')

    def test_stream_reaches_the_browser_as_it_comes(self):
        connection = http.client.HTTPConnection("127.0.0.1", 8792, timeout=10)
        connection.request("GET", "/app/one/stream", headers=FROM_HA)
        answer = connection.getresponse()
        started = time.monotonic()
        first = answer.readline()
        self.assertLess(time.monotonic() - started, 2, "the first line waited for the end of the stream")
        self.assertIn(f"{PUBLIC}{APP}a".encode(), first)
        self.assertIn(f"{PUBLIC}{APP}b".encode(), answer.read())
        connection.close()

    def test_script_is_injected_once_in_a_page_in_pieces(self):
        status, _, body = get("/app/one/pieces")
        self.assertEqual(status, 200)
        self.assertEqual(body.count(b"side_door_shim.js"), 1)
        self.assertIn(b"var s = '<head>';", body)

    def test_redirection_stays_in_the_panel(self):
        status, headers, _ = get("/app/one/redirect")
        self.assertEqual(status, 302)
        self.assertEqual(headers.get("Location"), APP + "login")

    def test_permanent_redirection_is_not_kept(self):
        status, headers, _ = get("/app/one/moved")
        self.assertEqual(status, 301)
        self.assertEqual(headers.get("Cache-Control"), "no-store")

    def test_cookie_in_plain_http(self):
        cookie = get("/app/one/cookie")[1].get("Set-Cookie")
        self.assertIn(f"Path={APP}", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertNotIn("secure", cookie.lower())
        self.assertNotIn("partitioned", cookie.lower())
        self.assertNotIn("domain", cookie.lower())

    def test_a_cookie_never_reaches_beyond_the_path_of_its_app(self):
        # "rewrite" off: nginx does not move "Path=/", Side Door still does
        cookie = get("/app/raw/cookie")[1].get("Set-Cookie")
        self.assertIn(f"Path={INGRESS}/app/raw/", cookie)
        self.assertNotIn("Path=/;", cookie)

    def test_the_cookie_of_a_websocket_never_reaches_beyond_the_path_of_its_app(self):
        # The answer 101 that opens a WebSocket goes through the same filter
        for name in ("one", "raw"):
            connection = http.client.HTTPConnection("127.0.0.1", 8792, timeout=10)
            connection.request("GET", f"/app/{name}/ws", headers=dict(
                FROM_HA, Upgrade="websocket", Connection="Upgrade", **{"Sec-WebSocket-Version": "13",
                                                                     "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="}))
            answer = connection.getresponse()
            cookie = answer.getheader("Set-Cookie")
            connection.close()
            self.assertEqual(answer.status, 101, name)
            self.assertEqual(cookie, f"ws=1; Path={INGRESS}/app/{name}/; HttpOnly", name)

    def test_a_long_line_reaches_the_browser_rewritten_and_in_time(self):
        started = time.monotonic()
        status, _, body = get("/app/one/long")
        took = time.monotonic() - started
        self.assertEqual(status, 200)
        self.assertEqual(body.count(f'fetch("{APP}api/x")'.encode()), 8 * 1024 * 1024 // 100 // 40 * 40)
        self.assertNotIn(b'fetch("/api/x")', body)
        self.assertLess(took, 5, f"{took:.1f} s")

    def test_cookie_over_https_is_left_alone(self):
        cookie = get("/app/one/cookie", {"X-Forwarded-Proto": "https"})[1].get("Set-Cookie")
        self.assertIn("Secure", cookie)
        self.assertIn("Partitioned", cookie)
        self.assertIn("SameSite=None", cookie)
        self.assertNotIn("domain", cookie.lower())

    def test_cookies_with_a_name_reserved_to_https(self):
        names = lambda headers: [value.split(";")[0] for value in headers.get_all("Set-Cookie")]
        _, headers, _ = get("/app/one/prefixed")
        self.assertEqual(names(headers), ["side_door.__Secure-c=1", "side_door.__Host-h=2"])
        self.assertNotIn("secure", " ".join(headers.get_all("Set-Cookie")).lower().replace("__secure-", ""))
        _, headers, _ = get("/app/one/prefixed", {"X-Forwarded-Proto": "https"})
        self.assertEqual(names(headers), ["__Secure-c=1", "side_door.__Host-h=2"])
        # The app gets them under their own names
        sent = {"Cookie": "side_door.__Secure-c=1; side_door.__Host-h=2; a=3"}
        self.assertEqual(json.loads(get("/app/one/echo", sent)[2])["cookie"], "__Secure-c=1; __Host-h=2; a=3")
        seen = json.loads(get("/app/one/echo", dict(sent, **{"X-Forwarded-Proto": "https"}))[2])
        self.assertEqual(seen["cookie"], "__Host-h=2; a=3")

    def test_own_addresses_in_an_api_answer(self):
        answer = json.loads(get("/app/one/graphql")[2])
        self.assertEqual(answer, {"u": f"{PUBLIC}{APP}a", "v": f"{PUBLIC}{APP}b"})

    def test_what_the_app_is_told(self):
        seen = json.loads(get("/app/one/echo", {"Origin": "http://ha.test:8123", "If-Modified-Since": "x"})[2])
        self.assertEqual(seen["host"], "127.0.0.1:8000")
        self.assertEqual(seen["origin"], "http://127.0.0.1:8000")
        self.assertTrue(seen["x-forwarded-for"].startswith("192.168.1.50"))
        self.assertEqual(seen["x-test"], "yes")
        self.assertNotIn("if-modified-since", seen)
        self.assertNotIn("accept-encoding", seen)

    def test_ingress_path_from_either_header_and_told_to_the_app_once(self):
        # Home Assistant 2026.12 sends both headers, an older one the first only,
        # and the first is removed in 2027.12
        old = {name: value for name, value in FROM_HA.items() if name != "X-Ingress-Path"}
        for label, sent in (("both", dict(FROM_HA, **{"X-Forwarded-Prefix": INGRESS})),
                            ("only X-Ingress-Path", FROM_HA),
                            ("only X-Forwarded-Prefix", dict(old, **{"X-Forwarded-Prefix": INGRESS}))):
            with self.subTest(label):
                request = urllib.request.Request(DOOR + "/app/one", headers=sent)
                with self.assertRaises(urllib.error.HTTPError) as error:
                    opener.open(request, timeout=10)
                self.assertEqual(error.exception.code, 301)
                self.assertEqual(error.exception.headers.get("Location"), APP)
                request = urllib.request.Request(DOOR + "/app/one/page", headers=sent)
                with opener.open(request, timeout=10) as answer:
                    self.assertIn(f'<a href="{APP}x">', answer.read().decode("utf-8"))
                request = urllib.request.Request(DOOR + "/app/one/echo", headers=sent)
                with opener.open(request, timeout=10) as answer:
                    seen = json.loads(answer.read())
                # One header only for the app, whatever Home Assistant sent: with
                # both, an app reading either would apply the path twice
                self.assertEqual(seen["x-ingress-path"], INGRESS)
                self.assertNotIn("x-forwarded-prefix", seen)
    def test_without_a_known_account_nothing_is_open(self):
        for path in ("/", "/app/one/echo", "/app/shared/echo", "/app/named/echo", "/app/three/page"):
            status, body = ask(path)
            self.assertEqual(status, 403, path)
            self.assertIn(b"Not shared with your account", body)

    def test_another_account_reaches_what_is_shared_with_it_alone(self):
        for name in ("alice", "Alice", "zoé"):
            status, body = ask("/app/shared/echo", name)
            self.assertEqual(status, 200, name)
            self.assertNotIn(b"x-test", body)
        # "Named" is given by a name: whether nginx can look it up depends on the
        # machine, but it is never refused to alice
        self.assertIn(ask("/app/named/echo", "alice")[0], (200, 502))
        self.assertEqual(ask("/app/named/echo", "zoé")[0], 403)
        self.assertEqual(ask("/app/shared/echo", "bob")[0], 403)
        self.assertEqual(ask("/", "bob")[0], 403)
        for method in ("GET", "POST", "HEAD", "OPTIONS", "DELETE"):
            self.assertEqual(ask("/app/one/echo", "alice", method=method)[0], 403, method)
        # A WebSocket asks the same way
        self.assertEqual(ask("/app/one/echo", "alice",
                             headers=[("Upgrade", "websocket"), ("Connection", "Upgrade")])[0], 403)

    def test_the_tabs_page_of_an_account_says_nothing_of_the_other_apps(self):
        status, body = ask("/", "alice")
        self.assertEqual(status, 200)
        self.assertEqual(re.findall(rb'data-app="([a-z]+)"', body), [b"shared", b"named"])
        for private in (b'class="app"', b"X-Test", b"127.0.0.1", b"does-not-exist", b"auto_settings:"):
            self.assertNotIn(private, body)
        self.assertEqual(re.findall(rb'data-app="([a-z]+)"', ask("/", "zoé")[1]), [b"shared"])
        # The pages of the accounts are only given at "/"
        for path in ("/index.html", "/user-1.html", "/user-2.html"):
            self.assertEqual(ask(path, "alice")[0], 404, path)

    def test_only_an_administrator_changes_the_folders(self):
        def save(user, groups):
            connection = http.client.HTTPConnection("127.0.0.1", 8792, timeout=10)
            connection.request("POST", "/side_door_tabs", json.dumps({"icons": False, "folders": ["Work"], "apps": {"one": "Work"}}),
                               dict(RELAY, **{"Content-Type": "application/json", "X-Remote-User-Name": user,
                                              "X-Remote-User-Groups": groups}))
            answer = connection.getresponse()
            body = answer.read()
            connection.close()
            return answer.status, body
        self.assertEqual(save("alice", "system-users")[0], 403)
        self.assertNotIn(b'"Work"', get("/")[2])
        status, body = save("root", "system-admin")
        self.assertEqual((status, json.loads(body)["apps"]), (200, {"one": "Work"}))
        self.assertIn(b'"Work"', get("/")[2])
        # The app in that folder is not one of alice's
        self.assertNotIn(b'"Work"', ask("/", "alice")[1])

    def test_no_other_way_to_write_a_path_gets_around(self):
        for path in AROUND:
            for user in (None, "alice"):
                status, body = ask(path, user)
                # Refused, not found, or served by the app asked for: never by
                # "one", the only one that gets the header X-Test
                self.assertNotIn(b"x-test", body.lower(), f"{path} {user}: {status}")

    def test_the_names_of_the_apps_cannot_be_guessed(self):
        for path in ("/app/one", "/app/one/", "/app/nothing", "/app/nothing/", "/app/two/page", "/app/"):
            self.assertEqual(ask(path, "alice")[0], 403, path)
        # An administrator is told what is not there, and is led to the app
        for path in ("/app/nothing/", "/app/two/page"):
            self.assertEqual(get(path)[0], 404, path)
        status, headers, _ = get("/app/one?a=1")
        self.assertEqual((status, headers.get("Location")), (301, APP + "?a=1"))

    def test_an_app_cannot_send_nginx_to_another_app(self):
        self.assertEqual(ask("/app/shared/accel", "alice"), (200, b"own answer"))

    def test_the_app_never_gets_the_cookie_of_home_assistant(self):
        def seen(cookie):
            return json.loads(get("/app/one/echo", {"Cookie": cookie})[2])

        self.assertEqual(seen("ingress_session=abc; app=1; b=2")["cookie"], "app=1; b=2")
        self.assertNotIn("cookie", seen("ingress_session=abc"))
        # Cookies sent in two lines, as HTTP/2 lets a browser do
        connection = http.client.HTTPConnection("127.0.0.1", 8792, timeout=10)
        connection.putrequest("GET", "/app/one/echo")
        for name, value in list(FROM_HA.items()) + [("Cookie", "app=1"), ("Cookie", "ingress_session=abc"),
                                                    ("Cookie", "b=2")]:
            connection.putheader(name, value)
        connection.endheaders()
        sent = {key: value for key, value in json.loads(connection.getresponse().read()).items() if key == "cookie"}
        connection.close()
        self.assertNotIn("ingress_session", sent.get("cookie", ""))
        self.assertIn("app=1", sent.get("cookie", ""))
        self.assertIn("b=2", sent.get("cookie", ""))

    def test_name_that_does_not_resolve_only_takes_down_its_own_tab(self):
        # The add-on started although this name does not exist: the other
        # tests reached it. Its tab says the app does not answer.
        status, _, body = get("/app/ghost/")
        self.assertEqual(status, 502)
        self.assertIn(b"does not answer", body)
        self.assertIn(b'data-app="ghost"', get("/")[2])

    def test_script_of_the_option_inject_script(self):
        status, _, body = get("/side_door_shim.js")
        self.assertEqual(status, 200)
        self.assertIn(b"__sd_loc", body)


if __name__ == "__main__":
    unittest.main()
